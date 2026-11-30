// SPDX-License-Identifier: BSD-2-Clause
// Copyright (c) 2026 Dirk Eibach
//
// The console hub on a TCP port against the simulated card's UART shell: output reaches the log and every client, typing reaches the 6502 (LF -> CR, DEL -> BS).

use geckos_view::console::ConsoleHub;
use geckos_view::hub::{self, HubConfig};
use geckos_view::sim::sim_hw_console;
use std::io::{Read, Write};
use std::net::TcpStream;
use std::time::{Duration, Instant};

fn read_until(s: &mut TcpStream, marker: &[u8], secs: u64) -> Vec<u8> {
    s.set_read_timeout(Some(Duration::from_millis(100))).unwrap();
    let end = Instant::now() + Duration::from_secs(secs);
    let mut got = Vec::new();
    let mut buf = [0u8; 256];
    while Instant::now() < end && !got.windows(marker.len()).any(|w| w == marker) {
        if let Ok(n) = s.read(&mut buf) {
            if n == 0 {
                break;
            }
            got.extend_from_slice(&buf[..n]);
        }
    }
    got
}

fn start(log: Option<std::path::PathBuf>) -> (std::net::SocketAddr, std::sync::Arc<ConsoleHub>) {
    let (_hw, regs) = sim_hw_console(false);
    let console = ConsoleHub::start(regs).unwrap();
    // The simulated shell prints its banner at once; clients that connect later only see what comes after (the log has the past).
    let addr = hub::start(console.clone(), HubConfig { listen: "127.0.0.1:0".into(), log, raw: false }).unwrap();
    (addr, console)
}

#[test]
fn two_clients_see_the_echo_and_the_log_has_it_translated() {
    let log = std::env::temp_dir().join(format!("geckos-hub-test-{}.log", std::process::id()));
    let _ = std::fs::remove_file(&log);
    let (addr, _console) = start(Some(log.clone()));
    let mut a = TcpStream::connect(addr).unwrap();
    let mut b = TcpStream::connect(addr).unwrap();
    std::thread::sleep(Duration::from_millis(200));
    a.write_all(b"ls\n").unwrap(); // LF from the terminal: the 6502 gets CR
    let seen_a = read_until(&mut a, b"> ", 5);
    let seen_b = read_until(&mut b, b"> ", 5);
    assert!(String::from_utf8_lossy(&seen_a).contains("ls"), "{seen_a:?}");
    assert_eq!(seen_a, seen_b, "both clients see the same bytes");
    assert!(seen_a.windows(2).any(|w| w == b"\r\n"), "a CR from the 6502 arrives as CRLF: {seen_a:?}");
    std::thread::sleep(Duration::from_millis(200));
    let logged = std::fs::read(&log).unwrap();
    assert!(logged.windows(seen_a.len()).any(|w| w == &seen_a[..]), "the log contains what the clients saw");
    let _ = std::fs::remove_file(&log);
}

#[test]
fn backspace_arrives_as_bs_and_a_closed_client_does_not_hurt_the_others() {
    let (addr, _console) = start(None);
    let mut a = TcpStream::connect(addr).unwrap();
    let gone = TcpStream::connect(addr).unwrap();
    std::thread::sleep(Duration::from_millis(200));
    drop(gone.try_clone());
    gone.shutdown(std::net::Shutdown::Both).unwrap();
    drop(gone);
    a.write_all(b"ab\x7f").unwrap(); // DEL -> BS: the shell erases with BS SP BS
    let seen = read_until(&mut a, b"\x08 \x08", 5);
    assert!(seen.windows(3).any(|w| w == b"\x08 \x08"), "{seen:?}");
    a.write_all(b"x\r").unwrap();
    let seen = read_until(&mut a, b"> ", 5);
    assert!(seen.ends_with(b"> "), "{seen:?}");
}
