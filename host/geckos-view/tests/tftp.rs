// SPDX-License-Identifier: BSD-2-Clause
// Copyright (c) 2026 Dirk Eibach
//
// The TFTP server against a client written here (RFC 1350): sizes around the block boundary, a missing file, `..`, a symlink out of the directory, an alias,
// a write request, a lost packet, a duplicated ACK.

use geckos_view::tftp::{self, Config};
use std::collections::HashMap;
use std::fs;
use std::net::{SocketAddr, UdpSocket};
use std::path::PathBuf;
use std::sync::{Arc, Mutex};
use std::time::Duration;

struct Server {
    addr: SocketAddr,
    log: Arc<Mutex<Vec<String>>>,
    dir: PathBuf,
}

fn pattern(n: usize) -> Vec<u8> {
    (0..n).map(|i| (i * 13 + 5) as u8).collect()
}

fn start(name: &str, files: &[(&str, usize)]) -> Server {
    let dir = std::env::temp_dir().join(format!("geckos-tftp-test-{}-{name}", std::process::id()));
    let _ = fs::remove_dir_all(&dir);
    fs::create_dir_all(dir.join("sub")).unwrap();
    for (f, n) in files {
        fs::write(dir.join(f), pattern(*n)).unwrap();
    }
    let log = Arc::new(Mutex::new(Vec::new()));
    let l = log.clone();
    let mut aliases = HashMap::new();
    aliases.insert("gkfl.bin".to_string(), "sub/real.bin".to_string());
    fs::write(dir.join("sub/real.bin"), pattern(700)).unwrap();
    let cfg = Arc::new(Config::new(&dir, aliases, Arc::new(move |m| l.lock().unwrap().push(m))).unwrap());
    let addr = tftp::spawn("127.0.0.1", 0, cfg).unwrap();
    Server { addr, log, dir }
}

fn rrq(name: &str, mode: &str) -> Vec<u8> {
    let mut p = vec![0, 1];
    p.extend_from_slice(name.as_bytes());
    p.push(0);
    p.extend_from_slice(mode.as_bytes());
    p.push(0);
    p
}

enum Got {
    Data(Vec<u8>),
    Error(u16, String),
}

/// A client: requests `name`, acknowledges, calls `hook(block, attempt)` to decide whether to drop (false) the ACK of a block, returns the data or the error.
fn get(srv: &Server, name: &str, mode: &str, mut hook: impl FnMut(u16, u32, &UdpSocket, SocketAddr) -> bool) -> Got {
    let sock = UdpSocket::bind("127.0.0.1:0").unwrap();
    sock.set_read_timeout(Some(Duration::from_secs(5))).unwrap();
    sock.send_to(&rrq(name, mode), srv.addr).unwrap();
    let mut out = Vec::new();
    let mut expect = 1u16;
    let mut seen_of_block = 0u32;
    let mut buf = [0u8; 1024];
    loop {
        let (n, from) = sock.recv_from(&mut buf).expect("the server answers");
        let op = u16::from_be_bytes([buf[0], buf[1]]);
        if op == 5 {
            return Got::Error(u16::from_be_bytes([buf[2], buf[3]]), String::from_utf8_lossy(&buf[4..n - 1]).into_owned());
        }
        assert_eq!(op, 3);
        let blk = u16::from_be_bytes([buf[2], buf[3]]);
        if blk != expect {
            continue; // a retransmission of an earlier block
        }
        seen_of_block += 1;
        if !hook(blk, seen_of_block, &sock, from) {
            continue; // pretend the ACK got lost: the server must resend
        }
        let payload = &buf[4..n];
        sock.send_to(&[0, 4, buf[2], buf[3]], from).unwrap();
        out.extend_from_slice(payload);
        expect = expect.wrapping_add(1);
        seen_of_block = 0;
        if payload.len() < 512 {
            return Got::Data(out);
        }
    }
}

fn plain(_: u16, _: u32, _: &UdpSocket, _: SocketAddr) -> bool {
    true
}

#[test]
fn sizes_around_the_block_boundary() {
    let sizes = [0usize, 1, 511, 512, 513, 1023, 1024, 1300, 5120];
    let files: Vec<(String, usize)> = sizes.iter().map(|n| (format!("f{n}.bin"), *n)).collect();
    let refs: Vec<(&str, usize)> = files.iter().map(|(a, b)| (a.as_str(), *b)).collect();
    let srv = start("sizes", &refs);
    for n in sizes {
        match get(&srv, &format!("f{n}.bin"), "octet", plain) {
            Got::Data(d) => assert_eq!(d, pattern(n), "size {n}"),
            Got::Error(c, t) => panic!("size {n}: error {c} {t}"),
        }
    }
    let _ = fs::remove_dir_all(&srv.dir);
}

#[test]
fn a_big_image_wraps_the_block_number() {
    let n = 512 * 70000 + 100; // more than 65535 blocks: the 16 bit block number wraps
    let srv = start("big", &[("big.bin", n)]);
    match get(&srv, "big.bin", "octet", plain) {
        Got::Data(d) => assert!(d == pattern(n)),
        Got::Error(c, t) => panic!("error {c} {t}"),
    }
    let _ = fs::remove_dir_all(&srv.dir);
}

#[test]
fn errors_for_missing_files_dotdot_symlinks_modes_and_writes() {
    let srv = start("errors", &[("a.bin", 10)]);
    #[cfg(unix)]
    std::os::unix::fs::symlink("/etc/hostname", srv.dir.join("out.bin")).unwrap();
    assert!(matches!(get(&srv, "nope.bin", "octet", plain), Got::Error(1, _)));
    assert!(matches!(get(&srv, "../a.bin", "octet", plain), Got::Error(2, _)));
    assert!(matches!(get(&srv, "sub/../../a.bin", "octet", plain), Got::Error(2, _)));
    assert!(matches!(get(&srv, "/etc/passwd", "octet", plain), Got::Error(2, _)));
    #[cfg(unix)]
    assert!(matches!(get(&srv, "out.bin", "octet", plain), Got::Error(2, _)));
    assert!(matches!(get(&srv, "sub", "octet", plain), Got::Error(1, _)), "a directory is not a file");
    assert!(matches!(get(&srv, "a.bin", "netascii", plain), Got::Error(4, _)));
    let sock = UdpSocket::bind("127.0.0.1:0").unwrap();
    sock.set_read_timeout(Some(Duration::from_secs(5))).unwrap();
    let mut w = rrq("a.bin", "octet");
    w[1] = 2; // WRQ
    sock.send_to(&w, srv.addr).unwrap();
    let mut buf = [0u8; 64];
    let (n, _) = sock.recv_from(&mut buf).unwrap();
    assert_eq!((buf[1], buf[3], n > 5), (5, 2, true));
    let _ = fs::remove_dir_all(&srv.dir);
}

#[test]
fn an_alias_serves_another_file() {
    let srv = start("alias", &[]);
    match get(&srv, "gkfl.bin", "octet", plain) {
        Got::Data(d) => assert_eq!(d, pattern(700)),
        Got::Error(c, t) => panic!("error {c} {t}"),
    }
    let _ = fs::remove_dir_all(&srv.dir);
}

#[test]
fn a_lost_ack_makes_the_server_resend_and_the_transfer_completes() {
    let srv = start("lost", &[("a.bin", 1300)]);
    // drop the ACK of block 2 the first time: the data must come again after the 1 s timeout
    let t0 = std::time::Instant::now();
    match get(&srv, "a.bin", "octet", |blk, attempt, _, _| !(blk == 2 && attempt == 1)) {
        Got::Data(d) => assert_eq!(d, pattern(1300)),
        Got::Error(c, t) => panic!("error {c} {t}"),
    }
    assert!(t0.elapsed() >= Duration::from_millis(900), "the resend waited for the timeout");
    let _ = fs::remove_dir_all(&srv.dir);
}

#[test]
fn a_duplicate_ack_does_not_double_the_blocks() {
    let srv = start("dup", &[("a.bin", 2000)]);
    let mut blocks_seen = 0u32;
    match get(&srv, "a.bin", "octet", |blk, _, sock, from| {
        blocks_seen += 1;
        if blk == 1 {
            sock.send_to(&[0, 4, 0, 1], from).unwrap(); // the ACK twice
        }
        true
    }) {
        Got::Data(d) => assert_eq!(d, pattern(2000)),
        Got::Error(c, t) => panic!("error {c} {t}"),
    }
    assert_eq!(blocks_seen, 4, "2000 bytes are 4 blocks: no block was sent twice");
    let _ = fs::remove_dir_all(&srv.dir);
}

#[test]
fn the_server_logs_one_line_per_transfer() {
    let srv = start("log", &[("a.bin", 600)]);
    let _ = get(&srv, "a.bin", "octet", plain);
    std::thread::sleep(Duration::from_millis(200));
    let log = srv.log.lock().unwrap().clone();
    assert!(log.iter().any(|l| l.contains("a.bin") && l.contains("600 bytes")), "{log:?}");
    let _ = fs::remove_dir_all(&srv.dir);
}
