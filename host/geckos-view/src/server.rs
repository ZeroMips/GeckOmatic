// SPDX-License-Identifier: BSD-2-Clause
// Copyright (c) 2026 Dirk Eibach
//
//! The web service (actix-web): the page, a JSON API for CSRs and DDR3 reads, a single frame as PNG and a WebSocket that streams PNG frames. Bind it to
//! localhost (the default) and reach it through an SSH tunnel: there is no authentication and it can write CSRs.

use crate::api::{ErrorBody, OkBody};
use crate::console::ConsoleHub;
use crate::pipeline::{Frame, Hw, SRC_AUTO, SRC_DMA, SRC_WINDOW};
use actix_web::{web, App, HttpRequest, HttpResponse, HttpServer};
use serde::{Deserialize, Serialize};
use std::sync::atomic::{AtomicU8, AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};
use utoipa::{IntoParams, ToSchema};

/// The live view page (static/index.html).
pub const INDEX_HTML: &str = include_str!("../static/index.html");
const XTERM_JS: &[u8] = include_bytes!("../static/vendor/xterm.js");
const XTERM_CSS: &[u8] = include_bytes!("../static/vendor/xterm.css");
const FIT_JS: &[u8] = include_bytes!("../static/vendor/addon-fit.js");

/// Shared state of the routes.
pub struct AppState {
    /// The card.
    pub hw: Arc<Mutex<Hw>>,
    /// The newest frame, from the streamer.
    pub rx: tokio::sync::watch::Receiver<Option<Arc<Frame>>>,
    /// Connected screen WebSocket clients (the streamer only runs while there are some).
    pub clients: Arc<AtomicUsize>,
    /// Chosen frame source (`SRC_*`).
    pub source: Arc<AtomicU8>,
    /// The frame DMA is available.
    pub has_dma: bool,
    /// Running on the simulated card.
    pub sim: bool,
    /// The console hub, if the bitstream has a crossover UART.
    pub console: Option<Arc<ConsoleHub>>,
    /// The last measurements the page reported about itself (arrival and draw rate, decode time ...): what the browser actually manages.
    pub client_stats: Mutex<serde_json::Value>,
    /// The UDP video receiver (`--udp-video`): the screen comes from the stream, not from a card.
    pub udp: Option<Arc<crate::udpvideo::UdpShared>>,
}

fn err(status: actix_web::http::StatusCode, e: impl std::fmt::Display) -> HttpResponse {
    HttpResponse::build(status).json(ErrorBody { error: format!("{e}") })
}

fn bad_request(e: impl std::fmt::Display) -> HttpResponse {
    err(actix_web::http::StatusCode::BAD_REQUEST, e)
}

fn hw_error(e: impl std::fmt::Display) -> HttpResponse {
    err(actix_web::http::StatusCode::BAD_GATEWAY, e)
}

/// The live view page.
#[utoipa::path(get, path = "/", tag = "view", responses((status = 200, description = "The page", content_type = "text/html", body = String)))]
pub async fn index() -> HttpResponse {
    HttpResponse::Ok().content_type("text/html; charset=utf-8").insert_header(("Cache-Control", "no-store")).body(INDEX_HTML)
}

/// What the service is running on.
#[derive(Serialize, ToSchema)]
pub struct Info {
    /// Running on a simulated card (`--sim`).
    pub sim: bool,
    /// The frame DMA is in use.
    pub dma: bool,
    /// The bitstream has the Xosera scanout capture.
    pub capture: bool,
    /// The bitstream has a crossover UART (the console works).
    pub console: bool,
    /// Frame source in use: `auto`, `dma` or `window`.
    pub source: &'static str,
    /// Connected screen WebSocket clients.
    pub clients: usize,
    /// The `ctrl_scratch` CSR (a quick check that the card answers).
    pub scratch: Option<u32>,
    /// `pcie_phy_link_status`.
    pub link: Option<u32>,
    /// The screen comes from the FPGA's UDP video stream (`--udp-video`); the counters are at `/api/udp`.
    pub udp: bool,
}

/// State of the service and the card.
#[utoipa::path(get, path = "/api/info", tag = "view", responses((status = 200, body = Info)))]
pub async fn info(st: web::Data<AppState>) -> HttpResponse {
    let src = match st.source.load(Ordering::Relaxed) {
        SRC_DMA => "dma",
        SRC_WINDOW => "window",
        _ => "auto",
    };
    let (capture, scratch, link) = {
        let mut hw = st.hw.lock().unwrap();
        (hw.has_capture(), hw.regs.read("ctrl_scratch").ok(), hw.regs.read("pcie_phy_link_status").ok())
    };
    HttpResponse::Ok().json(Info {
        sim: st.sim,
        dma: st.has_dma,
        capture,
        console: st.console.is_some(),
        source: src,
        clients: st.clients.load(Ordering::Relaxed),
        scratch,
        link,
        udp: st.udp.is_some(),
    })
}

/// Counters of the UDP video receiver (`--udp-video`): packets, lines, lost lines in full mode, the announce packet, where the stream comes from.
#[utoipa::path(get, path = "/api/udp", tag = "view", responses((status = 200, body = crate::udpvideo::UdpStats), (status = 404, description = "Not started with --udp-video", body = ErrorBody)))]
pub async fn udp_stats(st: web::Data<AppState>) -> HttpResponse {
    match &st.udp {
        Some(u) => HttpResponse::Ok().json(u.snapshot()),
        None => err(actix_web::http::StatusCode::NOT_FOUND, "the service was not started with --udp-video"),
    }
}

/// Query of `GET /api/csr`.
#[derive(Deserialize, IntoParams)]
#[into_params(parameter_in = Query)]
pub struct CsrQuery {
    /// CSR name from csr.csv.
    pub name: String,
}

/// Reads the first word of a CSR (a single 32-bit access through BAR0).
#[utoipa::path(get, path = "/api/csr", tag = "api", params(CsrQuery), responses((status = 200, body = crate::scope::CsrValue), (status = 400, body = ErrorBody), (status = 502, body = ErrorBody)))]
pub async fn csr_get(st: web::Data<AppState>, q: web::Query<CsrQuery>) -> HttpResponse {
    let name = q.name.clone();
    let r = web::block(move || st.hw.lock().unwrap().regs.read(&name)).await;
    match r {
        Ok(Ok(v)) => HttpResponse::Ok().json(serde_json::json!({ "name": q.name, "value": v })),
        Ok(Err(e)) => bad_request(format!("{e:#}")),
        Err(e) => hw_error(e),
    }
}

/// Body of `POST /api/csr`.
#[derive(Deserialize, ToSchema)]
pub struct CsrWrite {
    /// CSR name (must be writable).
    pub name: String,
    /// The value.
    pub value: u32,
}

/// Writes the first word of a CSR.
#[utoipa::path(post, path = "/api/csr", tag = "api", request_body = CsrWrite, responses((status = 200, body = OkBody), (status = 400, body = ErrorBody), (status = 502, body = ErrorBody)))]
pub async fn csr_post(st: web::Data<AppState>, body: web::Json<CsrWrite>) -> HttpResponse {
    let (name, value) = (body.name.clone(), body.value);
    let r = web::block(move || st.hw.lock().unwrap().regs.write(&name, value)).await;
    match r {
        Ok(Ok(())) => HttpResponse::Ok().json(OkBody { ok: true }),
        Ok(Err(e)) => bad_request(format!("{e:#}")),
        Err(e) => hw_error(e),
    }
}

/// Query of `GET /api/mem`.
#[derive(Deserialize, IntoParams)]
#[into_params(parameter_in = Query)]
pub struct MemQuery {
    /// Bus address in the main RAM (decimal or `0x` hex).
    pub addr: String,
    /// Length in bytes, 1 to 65536 (default 256).
    pub len: Option<usize>,
}

/// Bytes read from the DDR3.
#[derive(Serialize, ToSchema)]
pub struct MemReply {
    /// The start address.
    pub addr: u64,
    /// The bytes as lower case hex.
    pub hex: String,
}

fn parse_addr(s: &str) -> Option<u64> {
    let s = s.trim();
    s.strip_prefix("0x").map_or_else(|| s.parse().ok(), |h| u64::from_str_radix(h, 16).ok())
}

/// DDR3 bytes through the BAR0 window (read only). The 6502's BRAM and anything else outside the main RAM is not reachable over PCIe.
#[utoipa::path(get, path = "/api/mem", tag = "api", params(MemQuery), responses((status = 200, body = MemReply), (status = 400, body = ErrorBody), (status = 502, body = ErrorBody)))]
pub async fn mem_get(st: web::Data<AppState>, q: web::Query<MemQuery>) -> HttpResponse {
    let Some(addr) = parse_addr(&q.addr) else { return bad_request("addr: a decimal or 0x number") };
    let len = q.len.unwrap_or(256);
    if len == 0 || len > 0x10000 {
        return bad_request("len: 1..65536");
    }
    let r = web::block(move || -> anyhow::Result<Vec<u8>> {
        let mut hw = st.hw.lock().unwrap();
        let (origin, size) = hw.regs.layout.regions["main_ram"];
        if addr < origin || addr + len as u64 > origin + size {
            anyhow::bail!("{addr:#x}+{len} is not in the main RAM ({origin:#x}+{size:#x}): over PCIe only the DDR3 window is readable (not the 6502 BRAM)");
        }
        let mut buf = vec![0u8; len];
        let Hw { regs, window, .. } = &mut *hw;
        window.read(regs, addr - origin, &mut buf)?;
        Ok(buf)
    })
    .await;
    match r {
        Ok(Ok(b)) => HttpResponse::Ok().json(MemReply { addr, hex: b.iter().map(|x| format!("{x:02x}")).collect() }),
        Ok(Err(e)) => bad_request(format!("{e:#}")),
        Err(e) => hw_error(e),
    }
}

/// Body of `POST /api/screen/source`.
#[derive(Deserialize, Serialize, ToSchema)]
pub struct SourceBody {
    /// `auto` (frame DMA if available, else the window), `dma` or `window`.
    pub source: String,
}

/// Chooses where frames are fetched from.
#[utoipa::path(post, path = "/api/screen/source", tag = "view", request_body = SourceBody, responses((status = 200, body = SourceBody), (status = 400, body = ErrorBody)))]
pub async fn source_post(st: web::Data<AppState>, body: web::Json<SourceBody>) -> HttpResponse {
    let v = match body.source.as_str() {
        "auto" => SRC_AUTO,
        "dma" if st.has_dma => SRC_DMA,
        "dma" => return bad_request("frame DMA is not available"),
        "window" => SRC_WINDOW,
        _ => return bad_request("source: auto, dma or window"),
    };
    st.source.store(v, Ordering::Relaxed);
    HttpResponse::Ok().json(SourceBody { source: body.source.clone() })
}

/// One frame, captured now, as a PNG. `X-Source` says where it came from and `X-Fetch-Ms` how long the fetch took.
#[utoipa::path(get, path = "/api/screen/frame.png", tag = "view",
    responses((status = 200, description = "The frame", content_type = "image/png", body = Vec<u8>), (status = 502, body = ErrorBody)))]
pub async fn frame_png(st: web::Data<AppState>) -> HttpResponse {
    let wanted = st.source.load(Ordering::Relaxed);
    let r = web::block(move || {
        if let Some(u) = &st.udp {
            // The screen comes from the UDP stream: the picture as it is now.
            let mut raw = Vec::new();
            u.rep.lock().unwrap().words(&mut raw);
            return crate::pipeline::encode_png_frame(&raw, 0, crate::pipeline::Source::Udp, 0.0, 0.0);
        }
        let mut hw = st.hw.lock().unwrap();
        let s = hw.choose(wanted)?;
        let mut buf = Vec::new();
        hw.frame(s, 0, &mut buf)
    })
    .await;
    match r {
        Ok(Ok(f)) => HttpResponse::Ok()
            .content_type("image/png")
            .insert_header(("Cache-Control", "no-store"))
            .insert_header(("X-Source", f.info.source))
            .insert_header(("X-Fetch-Ms", format!("{:.1}", f.info.fetch_ms)))
            .body(f.data),
        Ok(Err(e)) => hw_error(format!("{e:#}")),
        Err(e) => hw_error(e),
    }
}

/// Result of the DMA self-check.
#[derive(Serialize, ToSchema)]
pub struct ScreenVerify {
    /// Both fetches returned the same bytes.
    pub equal: bool,
    /// Bytes that differ.
    pub differing_bytes: usize,
    /// Non-zero bytes in the DMA frame (zero means the frame is empty).
    pub nonzero_bytes: usize,
    /// Frame size in bytes.
    pub bytes: usize,
    /// Time of the grab plus the DMA fetch.
    pub dma_ms: f64,
    /// Time of the window fetch.
    pub window_ms: f64,
}

/// Self-check: one capture, the frame fetched by DMA and through the BAR0 window, compared byte for byte.
#[utoipa::path(get, path = "/api/screen/verify", tag = "view", responses((status = 200, body = ScreenVerify), (status = 502, body = ErrorBody)))]
pub async fn screen_verify(st: web::Data<AppState>) -> HttpResponse {
    let r = web::block(move || -> anyhow::Result<ScreenVerify> {
        let mut hw = st.hw.lock().unwrap();
        if hw.dma.is_none() {
            anyhow::bail!("no frame DMA to verify");
        }
        let n = crate::frame::FRAME_BYTES;
        let (mut a, mut b) = (vec![0u8; n], vec![0u8; n]);
        let t0 = std::time::Instant::now();
        hw.grab(std::time::Duration::from_secs(1))?;
        hw.fetch(crate::pipeline::Source::Dma, &mut a)?;
        let t1 = std::time::Instant::now();
        hw.fetch(crate::pipeline::Source::Window, &mut b)?;
        let t2 = std::time::Instant::now();
        let diff = a.iter().zip(b.iter()).filter(|(x, y)| x != y).count();
        let nonzero = a.iter().filter(|x| **x != 0).count();
        Ok(ScreenVerify {
            equal: diff == 0,
            differing_bytes: diff,
            nonzero_bytes: nonzero,
            bytes: n,
            dma_ms: (t1 - t0).as_secs_f64() * 1e3,
            window_ms: (t2 - t1).as_secs_f64() * 1e3,
        })
    })
    .await;
    match r {
        Ok(Ok(v)) => HttpResponse::Ok().json(v),
        Ok(Err(e)) => hw_error(format!("{e:#}")),
        Err(e) => hw_error(e),
    }
}

fn asset(body: &'static [u8], ctype: &'static str) -> HttpResponse {
    HttpResponse::Ok().content_type(ctype).insert_header(("Cache-Control", "public, max-age=86400")).body(body)
}

async fn xterm_js() -> HttpResponse {
    asset(XTERM_JS, "text/javascript; charset=utf-8")
}

async fn xterm_css() -> HttpResponse {
    asset(XTERM_CSS, "text/css; charset=utf-8")
}

async fn fit_js() -> HttpResponse {
    asset(FIT_JS, "text/javascript; charset=utf-8")
}

/// State of the console.
#[derive(Serialize, ToSchema)]
pub struct ConsoleInfo {
    /// The bitstream has a crossover UART.
    pub available: bool,
    /// Bytes the 6502 has printed since the service started.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub rx_bytes: Option<u64>,
    /// Bytes sent to the 6502.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub tx_bytes: Option<u64>,
}

/// Whether there is a console and how much went through it.
#[utoipa::path(get, path = "/api/console", tag = "console", responses((status = 200, body = ConsoleInfo)))]
pub async fn console_info(st: web::Data<AppState>) -> HttpResponse {
    HttpResponse::Ok().json(match &st.console {
        Some(c) => ConsoleInfo { available: true, rx_bytes: Some(c.rx_bytes.load(Ordering::Relaxed)), tx_bytes: Some(c.tx_bytes.load(Ordering::Relaxed)) },
        None => ConsoleInfo { available: false, rx_bytes: None, tx_bytes: None },
    })
}

/// WebSocket console: binary messages from the server are what the 6502 printed (the history first), messages from the client (text or binary) are sent to
/// the 6502 as typed.
#[utoipa::path(get, path = "/ws/console", tag = "console", responses((status = 101, description = "Switching to WebSocket"), (status = 400, body = ErrorBody)))]
pub async fn ws_console(req: HttpRequest, body: web::Payload, st: web::Data<AppState>) -> Result<HttpResponse, actix_web::Error> {
    let Some(hub) = st.console.clone() else { return Ok(bad_request("this bitstream has no crossover UART")) };
    let (res, mut session, mut msgs) = actix_ws::handle(&req, body)?;
    actix_web::rt::spawn(async move {
        let (history, mut rx) = hub.subscribe();
        if !history.is_empty() && session.binary(history).await.is_err() {
            return;
        }
        loop {
            tokio::select! {
                chunk = rx.recv() => match chunk {
                    Ok(c) => { if session.binary(c.to_vec()).await.is_err() { break; } }
                    Err(tokio::sync::broadcast::error::RecvError::Lagged(_)) => {}
                    Err(_) => break,
                },
                msg = msgs.recv() => match msg {
                    Some(Ok(actix_ws::Message::Text(t))) => {
                        let (h, data) = (hub.clone(), t.as_bytes().to_vec());
                        if let Ok(Err(e)) = web::block(move || h.send(&data)).await { let _ = session.text(format!("{e:#}")).await; }
                    }
                    Some(Ok(actix_ws::Message::Binary(b))) => {
                        let (h, data) = (hub.clone(), b.to_vec());
                        if let Ok(Err(e)) = web::block(move || h.send(&data)).await { let _ = session.text(format!("{e:#}")).await; }
                    }
                    Some(Ok(actix_ws::Message::Ping(b))) => { if session.pong(&b).await.is_err() { break; } }
                    Some(Ok(actix_ws::Message::Close(_))) | None | Some(Err(_)) => break,
                    _ => {}
                },
            }
        }
        let _ = session.close(None).await;
    });
    Ok(res)
}

/// Measurements the page reports about itself (frame rate, decode time ...), kept for `GET /api/clientstats`.
#[utoipa::path(post, path = "/api/clientstats", tag = "view", request_body(content = Object, description = "Any JSON object"), responses((status = 200, body = OkBody)))]
pub async fn client_stats_post(st: web::Data<AppState>, body: web::Json<serde_json::Value>) -> HttpResponse {
    *st.client_stats.lock().unwrap() = body.into_inner();
    HttpResponse::Ok().json(OkBody { ok: true })
}

/// The last measurements the page reported.
#[utoipa::path(get, path = "/api/clientstats", tag = "view", responses((status = 200, description = "What the page posted last (or null)", body = Object)))]
pub async fn client_stats_get(st: web::Data<AppState>) -> HttpResponse {
    HttpResponse::Ok().json(&*st.client_stats.lock().unwrap())
}

struct ClientGuard(Arc<AtomicUsize>);

impl Drop for ClientGuard {
    fn drop(&mut self) {
        self.0.fetch_sub(1, Ordering::Relaxed);
    }
}

/// Query of `GET /ws/screen`.
#[derive(Deserialize, IntoParams)]
#[into_params(parameter_in = Query)]
pub struct ScreenQuery {
    /// `rle` for the run-length format (`rle16`); otherwise zlib of the raw 16-bit words (`z16`).
    pub fmt: Option<String>,
}

/// WebSocket: each text message is the frame's JSON info, followed by the frame as a binary message. A slow client skips frames (only the newest is kept).
#[utoipa::path(get, path = "/ws/screen", tag = "view", params(ScreenQuery), responses((status = 101, description = "Switching to WebSocket")))]
pub async fn ws_screen(req: HttpRequest, body: web::Payload, st: web::Data<AppState>, q: web::Query<ScreenQuery>) -> Result<HttpResponse, actix_web::Error> {
    let rle = q.fmt.as_deref() == Some("rle");
    let (res, mut session, mut msgs) = actix_ws::handle(&req, body)?;
    st.clients.fetch_add(1, Ordering::Relaxed);
    let guard = ClientGuard(st.clients.clone());
    let mut rx = st.rx.clone();
    actix_web::rt::spawn(async move {
        let _guard = guard;
        let mut last = 0u64;
        loop {
            tokio::select! {
                changed = rx.changed() => {
                    if changed.is_err() { break; }
                    let frame = rx.borrow_and_update().clone();
                    if let Some(f) = frame {
                        if f.info.seq == last && last != 0 { continue; }
                        last = f.info.seq;
                        let (info, payload) = if rle && !f.rle.is_empty() {
                            let mut i = f.info.clone();
                            i.format = "rle16";
                            i.bytes = f.rle.len();
                            (i, f.rle.clone())
                        } else {
                            (f.info.clone(), f.data.clone())
                        };
                        if session.text(serde_json::to_string(&info).unwrap_or_default()).await.is_err() { break; }
                        if session.binary(payload).await.is_err() { break; }
                    }
                }
                msg = msgs.recv() => {
                    match msg {
                        Some(Ok(actix_ws::Message::Ping(b))) => { if session.pong(&b).await.is_err() { break; } }
                        Some(Ok(actix_ws::Message::Close(_))) | None | Some(Err(_)) => break,
                        _ => {}
                    }
                }
            }
        }
        let _ = session.close(None).await;
    });
    Ok(res)
}

/// Registers the routes of the live view and the API.
pub fn configure(cfg: &mut web::ServiceConfig) {
    cfg.route("/", web::get().to(index))
        .route("/api/info", web::get().to(info))
        .route("/api/udp", web::get().to(udp_stats))
        .route("/api/csr", web::get().to(csr_get))
        .route("/api/csr", web::post().to(csr_post))
        .route("/api/mem", web::get().to(mem_get))
        .route("/api/screen/source", web::post().to(source_post))
        .route("/api/screen/frame.png", web::get().to(frame_png))
        .route("/api/screen/verify", web::get().to(screen_verify))
        .route("/ws/screen", web::get().to(ws_screen))
        .route("/ws/console", web::get().to(ws_console))
        .route("/api/console", web::get().to(console_info))
        .route("/api/clientstats", web::post().to(client_stats_post))
        .route("/api/clientstats", web::get().to(client_stats_get))
        .route("/static/xterm.js", web::get().to(xterm_js))
        .route("/static/xterm.css", web::get().to(xterm_css))
        .route("/static/addon-fit.js", web::get().to(fit_js));
}

/// Runs the service on `bind` until it is stopped (the main program builds its own server to add the bus scope and the API docs).
pub async fn run(state: web::Data<AppState>, bind: &str) -> std::io::Result<()> {
    HttpServer::new(move || App::new().app_data(state.clone()).configure(configure)).workers(2).bind(bind)?.run().await
}
