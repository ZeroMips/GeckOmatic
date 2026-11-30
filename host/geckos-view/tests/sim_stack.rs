// SPDX-License-Identifier: BSD-2-Clause
// Copyright (c) 2026 Dirk Eibach
//
// The whole service against the simulated card: the same checks as the hardware tests (DMA frame equals the window read, unaligned reads, slot rotation),
// the HTTP API through actix's test harness, and a live server with a raw WebSocket client.

use actix_web::{test as atest, web, App};
use geckos_view::console::{ConsoleHub, HISTORY};
use geckos_view::frame::FRAME_BYTES;
use geckos_view::pipeline::{spawn_streamer, Hw, Source, SRC_AUTO};
use geckos_view::server::{self, AppState};
use geckos_view::sim::{sim_hw, sim_hw_console, FB_OFFSET};
use std::sync::atomic::{AtomicU8, AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};
use std::time::Duration;

fn state(with_dma: bool) -> (web::Data<AppState>, Arc<AtomicUsize>) {
    let hw = Arc::new(Mutex::new(sim_hw(with_dma)));
    let (tx, rx) = tokio::sync::watch::channel(None);
    let clients = Arc::new(AtomicUsize::new(0));
    let source = Arc::new(AtomicU8::new(SRC_AUTO));
    spawn_streamer(hw.clone(), tx, clients.clone(), source.clone());
    (
        web::Data::new(AppState {
            hw,
            rx,
            clients: clients.clone(),
            source,
            has_dma: with_dma,
            sim: true,
            console: None,
            client_stats: Default::default(),
            udp: None,
        }),
        clients,
    )
}

#[test]
fn dma_frame_equals_the_window_read_of_the_same_frame() {
    let mut hw = sim_hw(true);
    let mut dma_buf = vec![0u8; FRAME_BYTES];
    let mut win_buf = vec![0u8; FRAME_BYTES];
    for n in 0..7 {
        hw.grab(Duration::from_secs(1)).unwrap();
        hw.fetch(Source::Dma, &mut dma_buf).unwrap();
        hw.fetch(Source::Window, &mut win_buf).unwrap();
        assert!(dma_buf == win_buf, "frame {n}");
        assert!(dma_buf.iter().any(|b| *b != 0));
    }
}

#[test]
fn frames_differ_between_grabs_and_rotate_through_the_three_slots() {
    let mut hw = sim_hw(true);
    let mut a = vec![0u8; FRAME_BYTES];
    let mut b = vec![0u8; FRAME_BYTES];
    hw.grab(Duration::from_secs(1)).unwrap();
    hw.fetch(Source::Dma, &mut a).unwrap();
    hw.grab(Duration::from_secs(1)).unwrap();
    hw.fetch(Source::Dma, &mut b).unwrap();
    assert_ne!(a, b, "the ball moves");
    let slots: Vec<usize> = (0..6)
        .map(|_| {
            hw.grab(Duration::from_secs(1)).unwrap();
            let d = hw.dma.as_mut().unwrap();
            d.send(&mut hw.regs, Duration::from_secs(1)).unwrap()
        })
        .collect();
    assert_eq!(slots, vec![2, 0, 1, 2, 0, 1]); // two frames were already sent: the next slot is 2
}

#[test]
fn unaligned_window_reads_match_the_aligned_frame() {
    let mut hw = sim_hw(false);
    hw.grab(Duration::from_secs(1)).unwrap();
    let mut full = vec![0u8; FRAME_BYTES];
    hw.fetch(Source::Window, &mut full).unwrap();
    let (origin, _) = hw.regs.layout.regions["main_ram"];
    for (off, len) in [(1usize, 5usize), (3, 1), (0x7ffe, 9), (0x7fff, 2), (0x8000 * 3 + 2, 0x8000 + 7), (FRAME_BYTES - 3, 3)] {
        let mut part = vec![0u8; len];
        let Hw { regs, window, .. } = &mut hw;
        window.read(regs, (FB_OFFSET + off) as u64, &mut part).unwrap();
        assert_eq!(part, &full[off..off + len], "offset {off:#x} len {len}");
    }
    let _ = origin;
}

#[test]
fn window_rejects_reads_outside_the_ram() {
    let mut hw = sim_hw(false);
    let mut buf = [0u8; 8];
    let Hw { regs, window, .. } = &mut hw;
    assert!(window.read(regs, 128 << 20, &mut buf).is_err());
}

#[actix_web::test]
async fn http_api() {
    let (st, _) = state(true);
    let app = atest::init_service(App::new().app_data(st.clone()).configure(server::configure)).await;

    // page and info
    let r = atest::call_service(&app, atest::TestRequest::get().uri("/").to_request()).await;
    assert!(r.status().is_success());
    let info: serde_json::Value = atest::call_and_read_body_json(&app, atest::TestRequest::get().uri("/api/info").to_request()).await;
    assert_eq!(info["dma"], true);
    assert_eq!(info["scratch"], 0x1234_5678u32);

    // CSR read, write, read back; read-only and unknown names are errors, not silent
    let v: serde_json::Value = atest::call_and_read_body_json(&app, atest::TestRequest::get().uri("/api/csr?name=ctrl_scratch").to_request()).await;
    assert_eq!(v["value"], 0x1234_5678u32);
    let w = atest::TestRequest::post().uri("/api/csr").set_json(serde_json::json!({"name": "ctrl_scratch", "value": 0xa5c3e10fu32})).to_request();
    assert!(atest::call_service(&app, w).await.status().is_success());
    let v: serde_json::Value = atest::call_and_read_body_json(&app, atest::TestRequest::get().uri("/api/csr?name=ctrl_scratch").to_request()).await;
    assert_eq!(v["value"], 0xa5c3e10fu32);
    let w = atest::TestRequest::post().uri("/api/csr").set_json(serde_json::json!({"name": "pcie_phy_link_status", "value": 1})).to_request();
    assert_eq!(atest::call_service(&app, w).await.status(), 400);
    let r = atest::call_service(&app, atest::TestRequest::get().uri("/api/csr?name=nope").to_request()).await;
    assert_eq!(r.status(), 400);

    // DDR3 through the window; the BRAM and other buses are refused with an explanation
    let _ = atest::call_service(&app, atest::TestRequest::get().uri("/api/screen/frame.png").to_request()).await; // fills the frame buffer
    let m: serde_json::Value = atest::call_and_read_body_json(&app, atest::TestRequest::get().uri("/api/mem?addr=0x47000000&len=16").to_request()).await;
    assert_eq!(m["hex"].as_str().unwrap().len(), 32);
    let r = atest::call_service(&app, atest::TestRequest::get().uri("/api/mem?addr=0x01000200&len=16").to_request()).await;
    assert_eq!(r.status(), 400);
    let body: serde_json::Value = atest::read_body_json(r).await;
    assert!(body["error"].as_str().unwrap().contains("BRAM"));
    assert_eq!(atest::call_service(&app, atest::TestRequest::get().uri("/api/mem?addr=0x47000000&len=0").to_request()).await.status(), 400);

    // one frame as PNG: decodes to 640x480
    let r = atest::call_service(&app, atest::TestRequest::get().uri("/api/screen/frame.png").to_request()).await;
    assert_eq!(r.headers().get("X-Source").unwrap(), "dma");
    let png = atest::read_body(r).await;
    let dec = png::Decoder::new(std::io::Cursor::new(png.to_vec()));
    let reader = dec.read_info().unwrap();
    assert_eq!((reader.info().width, reader.info().height), (640, 480));

    // self-check: DMA and window frames of the same capture are identical
    let v: serde_json::Value = atest::call_and_read_body_json(&app, atest::TestRequest::get().uri("/api/screen/verify").to_request()).await;
    assert_eq!(v["equal"], true);
    assert_eq!(v["differing_bytes"], 0);
    assert!(v["nonzero_bytes"].as_u64().unwrap() > 1000);

    // source switching
    let s = |b: &str| atest::TestRequest::post().uri("/api/screen/source").set_json(serde_json::json!({"source": b})).to_request();
    assert!(atest::call_service(&app, s("window")).await.status().is_success());
    let r = atest::call_service(&app, atest::TestRequest::get().uri("/api/screen/frame.png").to_request()).await;
    assert_eq!(r.headers().get("X-Source").unwrap(), "window");
    assert_eq!(atest::call_service(&app, s("bogus")).await.status(), 400);
}

#[actix_web::test]
async fn without_dma_the_dma_source_is_refused_and_the_window_is_used() {
    let (st, _) = state(false);
    let app = atest::init_service(App::new().app_data(st.clone()).configure(server::configure)).await;
    let s = |b: &str| atest::TestRequest::post().uri("/api/screen/source").set_json(serde_json::json!({"source": b})).to_request();
    assert_eq!(atest::call_service(&app, s("dma")).await.status(), 400);
    let r = atest::call_service(&app, atest::TestRequest::get().uri("/api/screen/frame.png").to_request()).await;
    assert_eq!(r.headers().get("X-Source").unwrap(), "window");
}

/// Reads one WebSocket frame (server frames are not masked); returns (opcode, payload).
async fn read_frame(s: &mut tokio::net::TcpStream) -> (u8, Vec<u8>) {
    use tokio::io::AsyncReadExt;
    let mut h = [0u8; 2];
    s.read_exact(&mut h).await.unwrap();
    let op = h[0] & 0x0f;
    let mut len = (h[1] & 0x7f) as usize;
    if len == 126 {
        let mut e = [0u8; 2];
        s.read_exact(&mut e).await.unwrap();
        len = u16::from_be_bytes(e) as usize;
    } else if len == 127 {
        let mut e = [0u8; 8];
        s.read_exact(&mut e).await.unwrap();
        len = u64::from_be_bytes(e) as usize;
    }
    let mut p = vec![0u8; len];
    s.read_exact(&mut p).await.unwrap();
    (op, p)
}

#[actix_web::test]
async fn websocket_streams_png_frames_and_the_pipeline_stops_without_clients() {
    use tokio::io::{AsyncReadExt, AsyncWriteExt};
    let (st, clients) = state(true);
    let srv = actix_web::HttpServer::new({
        let st = st.clone();
        move || App::new().app_data(st.clone()).configure(server::configure)
    })
    .workers(1)
    .bind("127.0.0.1:0")
    .unwrap();
    let addr = srv.addrs()[0];
    let handle = srv.run();
    actix_web::rt::spawn(handle);

    let mut s = tokio::net::TcpStream::connect(addr).await.unwrap();
    let req = format!("GET /ws/screen HTTP/1.1\r\nHost: {addr}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\nSec-WebSocket-Version: 13\r\n\r\n");
    s.write_all(req.as_bytes()).await.unwrap();
    let mut head = Vec::new();
    while !head.ends_with(b"\r\n\r\n") {
        let mut b = [0u8; 1];
        s.read_exact(&mut b).await.unwrap();
        head.push(b[0]);
    }
    assert!(String::from_utf8_lossy(&head).starts_with("HTTP/1.1 101"));

    let mut seqs = Vec::new();
    for _ in 0..3 {
        let (op, p) = tokio::time::timeout(Duration::from_secs(10), read_frame(&mut s)).await.unwrap();
        assert_eq!(op, 1, "text frame with the frame info first");
        let info: serde_json::Value = serde_json::from_slice(&p).unwrap();
        seqs.push(info["seq"].as_u64().unwrap());
        assert_eq!(info["source"], "dma");
        let (op, p) = tokio::time::timeout(Duration::from_secs(10), read_frame(&mut s)).await.unwrap();
        assert_eq!(op, 2, "then the frame");
        assert_eq!(info["format"], "z16");
        assert_eq!(p[0], 0x78, "a zlib stream");
        let mut raw = Vec::new();
        std::io::Read::read_to_end(&mut flate2::read::ZlibDecoder::new(&p[..]), &mut raw).unwrap();
        assert_eq!(raw.len(), FRAME_BYTES, "inflates to one whole frame of 16-bit words");
        assert!(raw.iter().any(|b| *b != 0));
    }
    assert!(seqs.windows(2).all(|w| w[1] > w[0]), "frames advance: {seqs:?}");
    assert_eq!(clients.load(Ordering::Relaxed), 1);

    drop(s);
    for _ in 0..100 {
        if clients.load(Ordering::Relaxed) == 0 {
            return;
        }
        tokio::time::sleep(Duration::from_millis(50)).await;
    }
    panic!("the client count did not drop to 0 after the socket closed");
}

fn console_state() -> web::Data<AppState> {
    let (hw, console_regs) = sim_hw_console(true);
    let hub = ConsoleHub::start(console_regs).unwrap();
    let (_tx, rx) = tokio::sync::watch::channel(None);
    web::Data::new(AppState {
        hw: Arc::new(Mutex::new(hw)),
        rx,
        clients: Arc::new(AtomicUsize::new(0)),
        source: Arc::new(AtomicU8::new(SRC_AUTO)),
        has_dma: true,
        sim: true,
        console: Some(hub),
        client_stats: Default::default(),
        udp: None,
    })
}

fn collect(rx: &mut tokio::sync::broadcast::Receiver<Arc<Vec<u8>>>, want: &[u8], limit: Duration) -> Vec<u8> {
    let end = std::time::Instant::now() + limit;
    let mut got = Vec::new();
    while std::time::Instant::now() < end && !got.windows(want.len()).any(|w| w == want) {
        match rx.try_recv() {
            Ok(c) => got.extend(c.iter()),
            Err(_) => std::thread::sleep(Duration::from_millis(5)),
        }
    }
    got
}

#[test]
fn console_hub_echoes_typed_text_and_keeps_a_bounded_history() {
    let (_hw, regs) = sim_hw_console(false);
    let hub = ConsoleHub::start(regs).unwrap();
    let (history, mut rx) = hub.subscribe();
    // the banner of the simulated shell may already be in the history or still arrive: either way it is there exactly once
    let banner = b"GeckOS simulated console\r\n> ";
    let mut all = history;
    all.extend(collect(&mut rx, banner, Duration::from_secs(2)));
    assert_eq!(all.windows(banner.len()).filter(|w| *w == banner).count(), 1, "{:?}", String::from_utf8_lossy(&all));
    hub.send(b"abc\r").unwrap();
    let got = collect(&mut rx, b"abc\r\n> ", Duration::from_secs(2));
    assert!(got.windows(7).any(|w| w == b"abc\r\n> "), "{:?}", String::from_utf8_lossy(&got));
    assert_eq!(hub.tx_bytes.load(Ordering::Relaxed), 4);

    // far more output than the history holds: the history keeps the newest HISTORY bytes, and a new subscriber gets exactly those
    let text = vec![b'x'; 3000];
    for _ in 0..(HISTORY / 3000 + 5) {
        hub.send(&text).unwrap();
        hub.send(b"\r").unwrap();
    }
    std::thread::sleep(Duration::from_millis(300));
    let (h, _) = hub.subscribe();
    assert_eq!(h.len(), HISTORY);
    assert!(h.ends_with(b"\r\n> "));
}

#[actix_web::test]
async fn console_websocket_two_clients_share_the_console_and_the_late_one_gets_the_history() {
    use tokio::io::{AsyncReadExt, AsyncWriteExt};
    let st = console_state();
    let srv = actix_web::HttpServer::new({
        let st = st.clone();
        move || App::new().app_data(st.clone()).configure(server::configure)
    })
    .workers(1)
    .bind("127.0.0.1:0")
    .unwrap();
    let addr = srv.addrs()[0];
    actix_web::rt::spawn(srv.run());

    async fn connect(addr: std::net::SocketAddr) -> tokio::net::TcpStream {
        let mut s = tokio::net::TcpStream::connect(addr).await.unwrap();
        let req = format!("GET /ws/console HTTP/1.1\r\nHost: {addr}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\nSec-WebSocket-Version: 13\r\n\r\n");
        s.write_all(req.as_bytes()).await.unwrap();
        let mut head = Vec::new();
        while !head.ends_with(b"\r\n\r\n") {
            let mut b = [0u8; 1];
            s.read_exact(&mut b).await.unwrap();
            head.push(b[0]);
        }
        assert!(String::from_utf8_lossy(&head).starts_with("HTTP/1.1 101"));
        s
    }
    /// A client text frame (masked, as a browser sends it).
    async fn send_text(s: &mut tokio::net::TcpStream, text: &str) {
        let key = [1u8, 2, 3, 4];
        let mut f = vec![0x81, 0x80 | text.len() as u8];
        f.extend(key);
        f.extend(text.bytes().enumerate().map(|(i, b)| b ^ key[i % 4]));
        s.write_all(&f).await.unwrap();
    }
    async fn read_until(s: &mut tokio::net::TcpStream, want: &str) -> String {
        let mut got = String::new();
        for _ in 0..50 {
            let (op, p) = tokio::time::timeout(Duration::from_secs(5), read_frame(s)).await.unwrap();
            assert_eq!(op, 2, "binary frames carry the console output");
            got.push_str(&String::from_utf8_lossy(&p));
            if got.contains(want) {
                return got;
            }
        }
        panic!("never saw {want:?}: {got:?}");
    }

    let mut a = connect(addr).await;
    assert!(read_until(&mut a, "GeckOS simulated console").await.contains("> "));
    send_text(&mut a, "hello\r").await;
    let echoed = read_until(&mut a, "hello\r\n> ").await;
    assert!(echoed.contains("hello"));

    // a second terminal that connects later: the history first (the banner and what the first one typed)
    let mut b = connect(addr).await;
    let hist = read_until(&mut b, "hello\r\n> ").await;
    assert!(hist.contains("GeckOS simulated console"), "{hist:?}");
    // typing in the second one is seen by both
    send_text(&mut b, "x").await;
    assert!(read_until(&mut a, "x").await.contains('x'));
    assert!(read_until(&mut b, "x").await.contains('x'));
}

#[actix_web::test]
async fn static_assets_and_console_info() {
    let st = console_state();
    let app = atest::init_service(App::new().app_data(st.clone()).configure(server::configure)).await;
    for (uri, ctype) in [("/static/xterm.js", "javascript"), ("/static/xterm.css", "css"), ("/static/addon-fit.js", "javascript")] {
        let r = atest::call_service(&app, atest::TestRequest::get().uri(uri).to_request()).await;
        assert!(r.status().is_success(), "{uri}");
        assert!(r.headers().get("content-type").unwrap().to_str().unwrap().contains(ctype), "{uri}");
        assert!(atest::read_body(r).await.len() > 1000, "{uri}");
    }
    let info: serde_json::Value = atest::call_and_read_body_json(&app, atest::TestRequest::get().uri("/api/console").to_request()).await;
    assert_eq!(info["available"], true);
    let i: serde_json::Value = atest::call_and_read_body_json(&app, atest::TestRequest::get().uri("/api/info").to_request()).await;
    assert_eq!(i["console"], true);
}

#[actix_web::test]
async fn without_a_crossover_uart_the_console_is_unavailable() {
    let (st, _) = state(true);
    let app = atest::init_service(App::new().app_data(st.clone()).configure(server::configure)).await;
    let info: serde_json::Value = atest::call_and_read_body_json(&app, atest::TestRequest::get().uri("/api/console").to_request()).await;
    assert_eq!(info["available"], false);
    let r = atest::call_service(&app, atest::TestRequest::get().uri("/ws/console").insert_header(("Upgrade", "websocket")).to_request()).await;
    assert_eq!(r.status(), 400);
}

#[test]
fn continuous_capture_delivers_the_last_completed_buffer_and_alternates() {
    let mut hw = sim_hw(true);
    assert!(hw.continuous_capable());
    let (origin, _) = hw.regs.layout.regions["main_ram"];
    let mut frames: Vec<Vec<u8>> = Vec::new();
    let mut bufs = Vec::new();
    for _ in 0..6 {
        hw.start_continuous().unwrap();
        let mut dma = Vec::new();
        hw.acquire_continuous(&mut dma).unwrap();
        hw.stop_continuous(); // freeze the (simulated) capture, then look at the buffer the frame came from
        let mut win = vec![0u8; FRAME_BYTES];
        let addr = hw.last_buffer_addr;
        let Hw { regs, window, .. } = &mut hw;
        window.read(regs, addr - origin, &mut win).unwrap();
        assert!(dma == win, "the DMA frame equals the buffer scanout_last_addr named");
        bufs.push((addr - origin - FB_OFFSET as u64) / FRAME_BYTES as u64);
        frames.push(dma);
    }
    assert!(frames.windows(2).all(|w| w[0] != w[1]), "every frame is a new one");
    assert!(bufs.iter().all(|b| *b < 2), "{bufs:?}");
    assert!(!hw.continuous_running());
    assert_eq!(hw.regs.read("scanout_mode").unwrap(), 0);
}

#[test]
fn continuous_frames_alternate_between_the_two_buffers_while_running() {
    let mut hw = sim_hw(true);
    hw.start_continuous().unwrap();
    let mut seen = Vec::new();
    for _ in 0..8 {
        let mut f = Vec::new();
        hw.acquire_continuous(&mut f).unwrap();
        seen.push(hw.last_buffer_addr);
    }
    let distinct: std::collections::BTreeSet<_> = seen.iter().copied().collect();
    assert_eq!(distinct.len(), 2, "both buffers are used: {seen:x?}");
    hw.stop_continuous();
}

#[test]
fn a_one_shot_grab_after_continuous_capture_stops_it_and_works() {
    let mut hw = sim_hw(true);
    hw.start_continuous().unwrap();
    let mut a = Vec::new();
    hw.acquire_continuous(&mut a).unwrap();
    let mut dma = vec![0u8; FRAME_BYTES];
    let mut win = vec![0u8; FRAME_BYTES];
    hw.grab(Duration::from_secs(1)).unwrap(); // stops the continuous mode first
    assert!(!hw.continuous_running());
    hw.fetch(Source::Dma, &mut dma).unwrap();
    hw.fetch(Source::Window, &mut win).unwrap();
    assert!(dma == win);
}

#[actix_web::test]
async fn the_capture_runs_only_while_somebody_watches() {
    use tokio::io::{AsyncReadExt, AsyncWriteExt};
    let (st, clients) = state(true);
    let srv = actix_web::HttpServer::new({
        let st = st.clone();
        move || App::new().app_data(st.clone()).configure(server::configure)
    })
    .workers(1)
    .bind("127.0.0.1:0")
    .unwrap();
    let addr = srv.addrs()[0];
    actix_web::rt::spawn(srv.run());
    assert!(!st.hw.lock().unwrap().continuous_running());

    let mut s = tokio::net::TcpStream::connect(addr).await.unwrap();
    let req = format!("GET /ws/screen HTTP/1.1\r\nHost: {addr}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\nSec-WebSocket-Version: 13\r\n\r\n");
    s.write_all(req.as_bytes()).await.unwrap();
    let mut head = Vec::new();
    while !head.ends_with(b"\r\n\r\n") {
        let mut b = [0u8; 1];
        s.read_exact(&mut b).await.unwrap();
        head.push(b[0]);
    }
    let (op, p) = tokio::time::timeout(Duration::from_secs(10), read_frame(&mut s)).await.unwrap();
    assert_eq!(op, 1);
    let info: serde_json::Value = serde_json::from_slice(&p).unwrap();
    assert_eq!(info["source"], "dma");
    assert!(st.hw.lock().unwrap().continuous_running(), "a viewer: the capture runs continuously");
    assert_eq!(clients.load(Ordering::Relaxed), 1);

    drop(s);
    for _ in 0..100 {
        if !st.hw.lock().unwrap().continuous_running() {
            return;
        }
        tokio::time::sleep(Duration::from_millis(50)).await;
    }
    panic!("the continuous capture kept running after the last viewer left");
}

#[actix_web::test]
async fn websocket_can_stream_the_rle_format() {
    use tokio::io::{AsyncReadExt, AsyncWriteExt};
    let (st, _clients) = state(true);
    let srv = actix_web::HttpServer::new({
        let st = st.clone();
        move || App::new().app_data(st.clone()).configure(server::configure)
    })
    .workers(1)
    .bind("127.0.0.1:0")
    .unwrap();
    let addr = srv.addrs()[0];
    actix_web::rt::spawn(srv.run());
    let mut s = tokio::net::TcpStream::connect(addr).await.unwrap();
    let req = format!("GET /ws/screen?fmt=rle HTTP/1.1\r\nHost: {addr}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\nSec-WebSocket-Version: 13\r\n\r\n");
    s.write_all(req.as_bytes()).await.unwrap();
    let mut head = Vec::new();
    while !head.ends_with(b"\r\n\r\n") {
        let mut b = [0u8; 1];
        s.read_exact(&mut b).await.unwrap();
        head.push(b[0]);
    }
    for _ in 0..3 {
        let (op, p) = tokio::time::timeout(Duration::from_secs(10), read_frame(&mut s)).await.unwrap();
        assert_eq!(op, 1);
        let info: serde_json::Value = serde_json::from_slice(&p).unwrap();
        assert_eq!(info["format"], "rle16");
        let (op, p) = tokio::time::timeout(Duration::from_secs(10), read_frame(&mut s)).await.unwrap();
        assert_eq!(op, 2);
        assert_eq!(info["bytes"].as_u64().unwrap() as usize, p.len());
        let raw = geckos_view::frame::rle_decode(&p).unwrap();
        assert_eq!(raw.len(), FRAME_BYTES);
        assert!(raw.iter().any(|b| *b != 0));
    }
}
