// SPDX-License-Identifier: BSD-2-Clause
// Copyright (c) 2026 Dirk Eibach
//
//! Receiver of the FPGA's UDP video stream (gateware/udp_video.py, reference tools/udpvideo.py, plan docs/PLAN-udp-video.md): the lines are reassembled into a persistent
//! frame and published to the web page through the same channel as the PCIe pipeline's frames (`Source::Udp`), so the live view, the statistics and the WebSocket protocol of
//! the page work unchanged without a card in the PCIe slot (the Colorlight i9 has none).
//!
//! Packet format version 1 (big endian): `u16` magic `0x4756`, `u8` flags (bit 0 last line, bit 1 refresh line, bit 7 announce), `u8` format (0: RGB444 packed, 2 pixels in 3 bytes
//! `R0G0 B0R1 G1B1`), `u16` frame number, `u16` line number, then one line (960 bytes for 640 pixels) or, for an announce packet, 12 bytes: width `u16`, height `u16`, fps `u8`,
//! format `u8`, refresh log2 `u8`, mode `u8`, spare `u32`. [`Reassembler`] mirrors `tools/udpvideo.py` (the same behaviour for late, duplicate and garbage packets; `tests/udpvideo_golden.rs`
//! compares the two).

use crate::frame::{HEIGHT, WIDTH};
use crate::pipeline::{encode, Frame, Latest, Source};
use anyhow::{Context, Result};
use serde::Serialize;
use std::net::{SocketAddr, UdpSocket};
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};
use utoipa::ToSchema;

/// First two bytes of a video packet ("GV").
pub const MAGIC: u16 = 0x4756;
/// Pixel format 0: RGB444 packed, 2 pixels in 3 bytes.
pub const FMT_RGB444_PACKED: u8 = 0;
/// Flag: the last line of the frame.
pub const FLAG_LAST: u8 = 0x01;
/// Flag: a refresh line (sent although unchanged).
pub const FLAG_REFRESH: u8 = 0x02;
/// Flag: an announce packet.
pub const FLAG_ANNOUNCE: u8 = 0x80;
/// Bytes of the header.
pub const HEADER_LEN: usize = 8;
/// Bytes of the announce payload.
pub const ANNOUNCE_LEN: usize = 12;
/// Announce mode: dirty lines and refresh.
pub const MODE_DIRTY: u8 = 0;
/// Announce mode: every line of every frame.
pub const MODE_FULL: u8 = 1;

/// A parsed video packet.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Packet<'a> {
    /// Flags (`FLAG_*`).
    pub flags: u8,
    /// Pixel format.
    pub fmt: u8,
    /// Frame number (wraps).
    pub frame: u16,
    /// Line number.
    pub line: u16,
    /// Line bytes or announce payload.
    pub payload: &'a [u8],
}

/// Parses a datagram; anything that is not a version 1 video packet gives `None` (garbage never panics).
pub fn parse(d: &[u8]) -> Option<Packet<'_>> {
    if d.len() < HEADER_LEN || u16::from_be_bytes([d[0], d[1]]) != MAGIC {
        return None;
    }
    Some(Packet { flags: d[2], fmt: d[3], frame: u16::from_be_bytes([d[4], d[5]]), line: u16::from_be_bytes([d[6], d[7]]), payload: &d[HEADER_LEN..] })
}

/// What the announce packet says.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, ToSchema)]
pub struct Announce {
    /// Width in pixels.
    pub width: u16,
    /// Height in lines.
    pub height: u16,
    /// Frame rate the sender claims.
    pub fps: u8,
    /// Pixel format.
    pub fmt: u8,
    /// Refresh period of unchanged lines, log2 of frames.
    pub refresh_log2: u8,
    /// 0: dirty lines, 1: full frames.
    pub mode: u8,
}

/// Parses an announce payload.
pub fn parse_announce(p: &[u8]) -> Option<Announce> {
    if p.len() < ANNOUNCE_LEN {
        return None;
    }
    Some(Announce { width: u16::from_be_bytes([p[0], p[1]]), height: u16::from_be_bytes([p[2], p[3]]), fps: p[4], fmt: p[5], refresh_log2: p[6], mode: p[7] })
}

/// True if the 16 bit frame number `a` is newer than `b` (serial number arithmetic).
pub fn frame_newer(a: u16, b: u16) -> bool {
    a != b && a.wrapping_sub(b) < 0x8000
}

/// Counters of the receiver.
#[derive(Debug, Clone, Default, Serialize, ToSchema)]
pub struct Stats {
    /// Line packets accepted (applied or late).
    pub packets: u64,
    /// Packets that are not valid video packets (garbage, wrong format, wrong size, line out of range).
    pub bad: u64,
    /// Line packets of an older frame than the current one (dropped).
    pub late: u64,
    /// Lines applied to the picture.
    pub lines: u64,
    /// Of those, lines sent only because their refresh was due.
    pub refresh_lines: u64,
    /// Frames seen (a newer frame number than the current one arrived).
    pub frames: u64,
    /// Announce packets.
    pub announces: u64,
    /// In full mode: lines that did not arrive of every completed frame (the first frame seen is not counted: it may have been joined half way).
    pub missing_lines: u64,
}

/// What a fed packet was.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Fed {
    /// A line was applied; `last` is the last-line flag.
    Line {
        /// The packet carried the last-line flag.
        last: bool,
    },
    /// An announce packet.
    Announce,
    /// A line of an older frame: dropped.
    Late,
    /// Not a valid packet.
    Bad,
}

/// The persistent frame: packed lines, updated as packets arrive.
pub struct Reassembler {
    width: usize,
    height: usize,
    lines: Vec<u8>,
    frame: Option<u16>,
    seen: Vec<bool>,
    seen_count: usize,
    /// The newest announce packet.
    pub announce: Option<Announce>,
    /// Counters.
    pub stats: Stats,
}

impl Reassembler {
    /// A black frame of `width` x `height` (width a multiple of 2).
    pub fn new(width: usize, height: usize) -> Reassembler {
        Reassembler {
            width,
            height,
            lines: vec![0; height * width * 3 / 2],
            frame: None,
            seen: vec![false; height],
            seen_count: 0,
            announce: None,
            stats: Stats::default(),
        }
    }

    /// Bytes of one packed line.
    pub fn line_bytes(&self) -> usize {
        self.width * 3 / 2
    }

    /// Applies one datagram.
    pub fn feed(&mut self, d: &[u8]) -> Fed {
        let Some(p) = parse(d) else {
            self.stats.bad += 1;
            return Fed::Bad;
        };
        if p.flags & FLAG_ANNOUNCE != 0 {
            return match parse_announce(p.payload) {
                Some(a) => {
                    self.announce = Some(a);
                    self.stats.announces += 1;
                    Fed::Announce
                }
                None => {
                    self.stats.bad += 1;
                    Fed::Bad
                }
            };
        }
        let line = p.line as usize;
        if p.fmt != FMT_RGB444_PACKED || p.payload.len() != self.line_bytes() || line >= self.height {
            self.stats.bad += 1;
            return Fed::Bad;
        }
        self.stats.packets += 1;
        match self.frame {
            Some(cur) if p.frame == cur => {}
            Some(cur) if !frame_newer(p.frame, cur) => {
                self.stats.late += 1;
                return Fed::Late;
            }
            prev => {
                if prev.is_some() {
                    // In full mode every line of every frame is sent: the lines of the frame that just ended that never came were lost.
                    if self.stats.frames > 0 && self.announce.is_some_and(|a| a.mode == MODE_FULL) {
                        self.stats.missing_lines += (self.height - self.seen_count) as u64;
                    }
                    self.stats.frames += 1;
                }
                self.frame = Some(p.frame);
                self.seen.iter_mut().for_each(|s| *s = false);
                self.seen_count = 0;
            }
        }
        let lb = self.line_bytes();
        self.lines[line * lb..(line + 1) * lb].copy_from_slice(p.payload);
        if !self.seen[line] {
            self.seen[line] = true;
            self.seen_count += 1;
        }
        self.stats.lines += 1;
        if p.flags & FLAG_REFRESH != 0 {
            self.stats.refresh_lines += 1;
        }
        Fed::Line { last: p.flags & FLAG_LAST != 0 }
    }

    /// The picture as 16 bit little endian words 0x0RGB, row after row (the format of the PCIe pipeline's frames: `out` gets width x height x 2 bytes).
    pub fn words(&self, out: &mut Vec<u8>) {
        out.clear();
        out.reserve(self.width * self.height * 2);
        for t in self.lines.chunks_exact(3) {
            let (b0, b1, b2) = (t[0], t[1], t[2]);
            let p0 = (u16::from(b0 >> 4) << 8) | (u16::from(b0 & 15) << 4) | u16::from(b1 >> 4);
            let p1 = (u16::from(b1 & 15) << 8) | (u16::from(b2 >> 4) << 4) | u16::from(b2 & 15);
            out.extend_from_slice(&p0.to_le_bytes());
            out.extend_from_slice(&p1.to_le_bytes());
        }
    }
}

/// The receiver's state shared with the web server.
pub struct UdpShared {
    /// The reassembler (the receiver thread feeds it, the publisher reads it).
    pub rep: Mutex<Reassembler>,
    /// Source address of the last packet.
    pub last_peer: Mutex<Option<SocketAddr>>,
    /// Bytes received in total (UDP payload).
    pub bytes: std::sync::atomic::AtomicU64,
    /// Frames published to the page.
    pub published: std::sync::atomic::AtomicU64,
    /// When the receiver started.
    pub started: Instant,
    /// Address the socket is bound to.
    pub bound: SocketAddr,
}

/// The receiver's counters for `/api/udp`.
#[derive(Serialize, ToSchema)]
pub struct UdpStats {
    /// Address the receiver listens on.
    pub listen: String,
    /// Where the last packet came from.
    pub from: Option<String>,
    /// Seconds since the receiver started.
    pub seconds: f64,
    /// Bytes received (UDP payload).
    pub bytes: u64,
    /// Frames published to the page.
    pub published: u64,
    /// What the announce packet says, if one arrived.
    pub announce: Option<Announce>,
    /// Counters of the reassembler.
    pub stats: Stats,
}

impl UdpShared {
    /// A snapshot of the counters.
    pub fn snapshot(&self) -> UdpStats {
        let rep = self.rep.lock().unwrap();
        UdpStats {
            listen: self.bound.to_string(),
            from: self.last_peer.lock().unwrap().map(|a| a.to_string()),
            seconds: self.started.elapsed().as_secs_f64(),
            bytes: self.bytes.load(Ordering::Relaxed),
            published: self.published.load(Ordering::Relaxed),
            announce: rep.announce,
            stats: rep.stats.clone(),
        }
    }
}

/// Opens the UDP socket (4 MB receive buffer: 29,000 packets per second arrive in bursts) and starts the two threads: the receiver feeds the reassembler, the publisher turns the
/// newest picture into a [`Frame`] for the page at most `max_fps` times per second, while at least one client watches (`clients`) and something changed. Returns the shared state.
pub fn spawn(bind: &str, tx: Latest, clients: Arc<AtomicUsize>, max_fps: u32) -> Result<Arc<UdpShared>> {
    let sock = UdpSocket::bind(bind).with_context(|| format!("binding UDP {bind}"))?;
    set_recv_buffer(&sock, 4 << 20);
    let shared = Arc::new(UdpShared {
        rep: Mutex::new(Reassembler::new(WIDTH, HEIGHT)),
        last_peer: Mutex::new(None),
        bytes: Default::default(),
        published: Default::default(),
        started: Instant::now(),
        bound: sock.local_addr()?,
    });
    sock.set_read_timeout(Some(Duration::from_millis(200)))?;
    let stop = Arc::new(AtomicBool::new(false));

    let rx_shared = shared.clone();
    let rx_stop = stop.clone();
    std::thread::spawn(move || {
        let mut buf = [0u8; 4096];
        let mut n_since_peer = 0u32;
        while !rx_stop.load(Ordering::Relaxed) {
            match sock.recv_from(&mut buf) {
                Ok((n, from)) => {
                    rx_shared.bytes.fetch_add(n as u64, Ordering::Relaxed);
                    rx_shared.rep.lock().unwrap().feed(&buf[..n]);
                    n_since_peer += 1;
                    if n_since_peer >= 4096 {
                        n_since_peer = 0;
                        *rx_shared.last_peer.lock().unwrap() = Some(from);
                    } else if n_since_peer == 1 {
                        *rx_shared.last_peer.lock().unwrap() = Some(from);
                    }
                }
                Err(e) if matches!(e.kind(), std::io::ErrorKind::WouldBlock | std::io::ErrorKind::TimedOut) => {}
                Err(_) => break,
            }
        }
    });

    let pub_shared = shared.clone();
    std::thread::spawn(move || {
        let period = Duration::from_micros(1_000_000 / u64::from(max_fps.max(1)));
        let (mut seq, mut last_lines) = (0u64, u64::MAX);
        let mut raw = Vec::new();
        loop {
            std::thread::sleep(period);
            if clients.load(Ordering::Relaxed) == 0 {
                continue;
            }
            let t = Instant::now();
            {
                let rep = pub_shared.rep.lock().unwrap();
                if rep.stats.lines == last_lines {
                    continue; // nothing new since the last picture
                }
                last_lines = rep.stats.lines;
                rep.words(&mut raw);
            }
            let fetch_ms = t.elapsed().as_secs_f64() * 1e3;
            match encode(&raw, seq, Source::Udp, 0.0, fetch_ms) {
                Ok(f) => {
                    seq += 1;
                    pub_shared.published.fetch_add(1, Ordering::Relaxed);
                    if tx.send(Some(Arc::new(f))).is_err() {
                        stop.store(true, Ordering::Relaxed);
                        return; // every receiver is gone: the server stopped
                    }
                }
                Err(e) => eprintln!("udp video encoder: {e:#}"),
            }
        }
    });
    Ok(shared)
}

/// A frame for tests and tools: `Frame` of the reassembler's current picture.
pub fn frame_of(rep: &Reassembler, seq: u64) -> Result<Frame> {
    let mut raw = Vec::new();
    rep.words(&mut raw);
    encode(&raw, seq, Source::Udp, 0.0, 0.0)
}

/// Asks for a larger receive buffer (best effort: the kernel caps it at `net.core.rmem_max`).
fn set_recv_buffer(sock: &UdpSocket, bytes: i32) {
    use std::os::fd::AsRawFd;
    // SAFETY: setsockopt on a valid fd with a pointer to an i32 of the stated size.
    unsafe {
        libc::setsockopt(
            sock.as_raw_fd(),
            libc::SOL_SOCKET,
            libc::SO_RCVBUF,
            &bytes as *const i32 as *const libc::c_void,
            std::mem::size_of::<i32>() as libc::socklen_t,
        );
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn pack(pixels: &[u16]) -> Vec<u8> {
        let mut out = Vec::new();
        for p in pixels.chunks(2) {
            let (a, b) = (p[0], p.get(1).copied().unwrap_or(0));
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

    fn announce(mode: u8) -> Vec<u8> {
        let mut p = Vec::new();
        p.extend(4u16.to_be_bytes());
        p.extend(3u16.to_be_bytes());
        p.extend([60, 0, 5, mode, 0, 0, 0, 0]);
        packet(FLAG_ANNOUNCE, 0, 0, &p)
    }

    const W: usize = 4;
    const H: usize = 3;

    fn row(y: u16) -> Vec<u16> {
        (0..W as u16).map(|x| ((y + 1) << 8 | x << 4 | (y ^ x)) & 0xfff).collect()
    }

    fn send_frame(rep: &mut Reassembler, frame: u16, drop: &[usize]) {
        for y in 0..H {
            if !drop.contains(&y) {
                let flags = if y == H - 1 { FLAG_LAST } else { 0 };
                rep.feed(&packet(flags, frame, y as u16, &pack(&row(y as u16))));
            }
        }
    }

    #[test]
    fn packet_parse_and_garbage() {
        let d = packet(FLAG_LAST | FLAG_REFRESH, 0x1234, 479, &[1, 2]);
        let p = parse(&d).unwrap();
        assert_eq!((p.flags, p.frame, p.line, p.payload), (3, 0x1234, 479, &[1u8, 2][..]));
        assert!(parse(b"").is_none() && parse(b"GV").is_none() && parse(b"XXXXXXXXXXXX").is_none());
        let mut seed = 1u32;
        for _ in 0..2000 {
            seed = seed.wrapping_mul(1664525).wrapping_add(1013904223);
            let len = (seed >> 24) as usize % 40;
            let junk: Vec<u8> = (0..len).map(|i| (seed >> (i % 24)) as u8).collect();
            let _ = Reassembler::new(W, H).feed(&junk); // must not panic
        }
    }

    #[test]
    fn full_frame_and_words() {
        let mut rep = Reassembler::new(W, H);
        send_frame(&mut rep, 7, &[]);
        let mut raw = Vec::new();
        rep.words(&mut raw);
        let want: Vec<u8> = (0..H as u16).flat_map(row).flat_map(|p| p.to_le_bytes()).collect();
        assert_eq!(raw, want);
        assert_eq!(rep.stats.lines, 3);
    }

    #[test]
    fn lost_line_keeps_old_content_and_refresh_repairs() {
        let mut rep = Reassembler::new(W, H);
        send_frame(&mut rep, 1, &[]);
        let before = {
            let mut r = Vec::new();
            rep.words(&mut r);
            r
        };
        rep.feed(&packet(0, 2, 0, &pack(&[0xfff; W])));
        rep.feed(&packet(FLAG_REFRESH, 3, 1, &pack(&row(1))));
        let mut after = Vec::new();
        rep.words(&mut after);
        assert_eq!(&after[..W * 2], &[0xff, 0x0f].repeat(W)[..]); // line 0 of frame 2
        assert_eq!(&after[W * 2..], &before[W * 2..]); // the others as they were
        assert_eq!(rep.stats.refresh_lines, 1);
    }

    #[test]
    fn late_duplicate_and_wrap() {
        let mut rep = Reassembler::new(W, H);
        send_frame(&mut rep, 10, &[]);
        send_frame(&mut rep, 11, &[1]);
        assert_eq!(rep.feed(&packet(0, 10, 1, &pack(&[0; W]))), Fed::Late);
        assert_eq!(rep.stats.late, 1);
        send_frame(&mut rep, 11, &[]); // duplicates of frame 11: harmless
        let mut r = Reassembler::new(W, H);
        send_frame(&mut r, 0xffff, &[]);
        send_frame(&mut r, 0, &[]);
        assert_eq!(r.stats.late, 0);
        assert!(frame_newer(0, 0xffff) && !frame_newer(0xffff, 0) && !frame_newer(5, 5));
    }

    #[test]
    fn missing_lines_only_in_full_mode_and_not_for_the_first_frame() {
        let mut rep = Reassembler::new(W, H);
        rep.feed(&announce(MODE_FULL));
        send_frame(&mut rep, 1, &[0]); // joined half way: not counted
        send_frame(&mut rep, 2, &[1, 2]); // two lost
        send_frame(&mut rep, 3, &[]);
        send_frame(&mut rep, 4, &[]);
        assert_eq!(rep.stats.missing_lines, 2);
        assert_eq!(rep.announce.unwrap().width, 4);
        let mut dirty = Reassembler::new(W, H);
        dirty.feed(&announce(MODE_DIRTY));
        for f in 1..5 {
            send_frame(&mut dirty, f, &[1]);
        }
        assert_eq!(dirty.stats.missing_lines, 0);
    }

    #[test]
    fn wrong_sizes_and_formats_are_bad() {
        let mut rep = Reassembler::new(W, H);
        assert_eq!(rep.feed(&packet(0, 1, 0, &[0; 5])), Fed::Bad);
        assert_eq!(rep.feed(&packet(0, 1, H as u16, &pack(&row(0)))), Fed::Bad);
        let mut d = packet(0, 1, 0, &pack(&row(0)));
        d[3] = 2;
        assert_eq!(rep.feed(&d), Fed::Bad);
        assert_eq!(rep.feed(&packet(FLAG_ANNOUNCE, 0, 0, &[1, 2])), Fed::Bad);
        assert_eq!(rep.stats.bad, 4);
    }
}
