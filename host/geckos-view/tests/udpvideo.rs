// SPDX-License-Identifier: BSD-2-Clause
// Copyright (c) 2026 Dirk Eibach
//
// The UDP video receiver end to end: datagrams over a real socket on localhost -> reassembler -> frame published to the page's channel (z16, inflated and compared with the pixels sent),
// the counters at /api/udp, and the service without a card.

use actix_web::test as atest;
use actix_web::{web, App};
use geckos_view::bar::NullBar;
use geckos_view::frame::{FRAME_BYTES, HEIGHT, WIDTH};
use geckos_view::layout::Layout;
use geckos_view::pipeline::{Hw, SRC_AUTO};
use geckos_view::regs::Regs;
use geckos_view::server::{self, AppState};
use geckos_view::udpvideo::{self, FLAG_ANNOUNCE, FLAG_LAST, MAGIC, MODE_FULL};
use std::io::Read;
use std::net::UdpSocket;
use std::sync::atomic::{AtomicU8, AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

fn pixel(y: usize, x: usize) -> u16 {
    ((y * 7 + x * 3) as u16) & 0xfff
}

fn packed_line(y: usize) -> Vec<u8> {
    let mut out = Vec::new();
    for x in (0..WIDTH).step_by(2) {
        let (a, b) = (pixel(y, x), pixel(y, x + 1));
        out.push((((a >> 8) & 15) << 4 | ((a >> 4) & 15)) as u8);
        out.push(((a & 15) << 4 | ((b >> 8) & 15)) as u8);
        out.push((((b >> 4) & 15) << 4 | (b & 15)) as u8);
    }
    out
}

fn packet(flags: u8, frame: u16, line: u16, payload: &[u8]) -> Vec<u8> {
    let mut d = MAGIC.to_be_bytes().to_vec();
    d.extend([flags, 0]);
    d.extend(frame.to_be_bytes());
    d.extend(line.to_be_bytes());
    d.extend(payload);
    d
}

fn announce_full() -> Vec<u8> {
    let mut p = Vec::new();
    p.extend((WIDTH as u16).to_be_bytes());
    p.extend((HEIGHT as u16).to_be_bytes());
    p.extend([60, 0, 5, MODE_FULL, 0, 0, 0, 0]);
    packet(FLAG_ANNOUNCE, 0, 0, &p)
}

fn inflate(z: &[u8]) -> Vec<u8> {
    let mut out = Vec::new();
    flate2::read::ZlibDecoder::new(z).read_to_end(&mut out).unwrap();
    out
}

fn expected_words() -> Vec<u8> {
    (0..HEIGHT).flat_map(|y| (0..WIDTH).flat_map(move |x| pixel(y, x).to_le_bytes())).collect()
}

#[test]
fn stream_reaches_the_channel_and_the_counters() {
    let (tx, mut rx) = tokio::sync::watch::channel(None);
    let clients = Arc::new(AtomicUsize::new(1));
    let shared = udpvideo::spawn("127.0.0.1:0", tx, clients.clone(), 60).unwrap();
    let tx_sock = UdpSocket::bind("127.0.0.1:0").unwrap();
    tx_sock.send_to(&announce_full(), shared.bound).unwrap();
    for frame in 1..=3u16 {
        for y in 0..HEIGHT {
            let flags = if y == HEIGHT - 1 { FLAG_LAST } else { 0 };
            tx_sock.send_to(&packet(flags, frame, y as u16, &packed_line(y)), shared.bound).unwrap();
            if y % 64 == 63 {
                std::thread::sleep(Duration::from_millis(1)); // loopback has no flow control: do not overrun the socket buffer in a test
            }
        }
    }
    tx_sock.send_to(b"garbage", shared.bound).unwrap();

    // The publisher runs at 60 Hz: poll until the published picture is the complete one (earlier ones may be partial).
    let want = expected_words();
    let deadline = Instant::now() + Duration::from_secs(5);
    let mut last = None;
    while Instant::now() < deadline {
        std::thread::sleep(Duration::from_millis(50));
        if shared.snapshot().stats.lines < 3 * HEIGHT as u64 || shared.snapshot().stats.bad != 1 {
            continue;
        }
        if let Some(f) = rx.borrow_and_update().clone() {
            if inflate(&f.data) == want {
                last = Some(f);
                break;
            }
        }
    }
    let f = last.expect("the complete picture was not published");
    assert_eq!(f.info.source, "udp");
    assert_eq!(f.info.format, "z16");
    assert_eq!(inflate(&f.data).len(), FRAME_BYTES);
    let s = shared.snapshot();
    assert_eq!((s.stats.lines, s.stats.bad, s.stats.late), (3 * HEIGHT as u64, 1, 0));
    assert_eq!(s.stats.missing_lines, 0);
    assert!(s.announce.is_some_and(|a| a.mode == MODE_FULL && a.width as usize == WIDTH));
    assert!(s.bytes > 3 * (HEIGHT * 968) as u64);
    assert!(s.from.unwrap().starts_with("127.0.0.1:"));
}

#[test]
fn nothing_is_published_while_no_client_watches() {
    let (tx, rx) = tokio::sync::watch::channel(None);
    let clients = Arc::new(AtomicUsize::new(0));
    let shared = udpvideo::spawn("127.0.0.1:0", tx, clients.clone(), 100).unwrap();
    let tx_sock = UdpSocket::bind("127.0.0.1:0").unwrap();
    for y in 0..8 {
        tx_sock.send_to(&packet(0, 1, y, &packed_line(y as usize)), shared.bound).unwrap();
    }
    std::thread::sleep(Duration::from_millis(300));
    assert!(rx.borrow().is_none());
    assert_eq!(shared.snapshot().stats.lines, 8);
    clients.fetch_add(1, Ordering::Relaxed); // a client connects: the picture follows
    std::thread::sleep(Duration::from_millis(300));
    assert!(rx.borrow().is_some());
}

fn no_card_state(udp: Option<Arc<udpvideo::UdpShared>>) -> web::Data<AppState> {
    let (_tx, rx) = tokio::sync::watch::channel(None);
    let hw = Hw::new(Regs::new(Box::new(NullBar), Layout::default()), None);
    web::Data::new(AppState {
        hw: Arc::new(Mutex::new(hw)),
        rx,
        clients: Arc::new(AtomicUsize::new(0)),
        source: Arc::new(AtomicU8::new(SRC_AUTO)),
        has_dma: false,
        sim: false,
        console: None,
        client_stats: Default::default(),
        udp,
    })
}

#[actix_web::test]
async fn api_udp_and_info_without_a_card() {
    let (tx, _rx) = tokio::sync::watch::channel(None);
    let shared = udpvideo::spawn("127.0.0.1:0", tx, Arc::new(AtomicUsize::new(0)), 60).unwrap();
    let app = atest::init_service(App::new().app_data(no_card_state(Some(shared.clone()))).configure(server::configure)).await;
    let info: serde_json::Value = atest::call_and_read_body_json(&app, atest::TestRequest::get().uri("/api/info").to_request()).await;
    assert_eq!(info["udp"], true);
    assert_eq!(info["capture"], false);
    assert!(info["scratch"].is_null());
    let udp: serde_json::Value = atest::call_and_read_body_json(&app, atest::TestRequest::get().uri("/api/udp").to_request()).await;
    assert_eq!(udp["listen"], shared.bound.to_string());
    assert_eq!(udp["stats"]["lines"], 0);
    // the PNG of the current picture comes from the stream
    let r = atest::call_service(&app, atest::TestRequest::get().uri("/api/screen/frame.png").to_request()).await;
    assert_eq!(r.status(), 200);
    assert_eq!(r.headers().get("content-type").unwrap(), "image/png");
    // the card routes fail cleanly
    let r = atest::call_service(&app, atest::TestRequest::get().uri("/api/csr?name=ctrl_scratch").to_request()).await;
    assert!(r.status().is_client_error() || r.status().is_server_error());

    let app2 = atest::init_service(App::new().app_data(no_card_state(None)).configure(server::configure)).await;
    let r = atest::call_service(&app2, atest::TestRequest::get().uri("/api/udp").to_request()).await;
    assert_eq!(r.status(), 404);
}
