// SPDX-License-Identifier: BSD-2-Clause
// Copyright (c) 2026 Dirk Eibach
//
//! Console hub on a TCP port (replaces tools/consolehub.py): the service owns the console (console.rs), so several people and tools can use it without stealing
//! each other's bytes.
//! - everything the 6502 prints is appended to a log file (follow it with `tail -f`) and sent to every connected client,
//! - every client (127.0.0.1:2323 by default) can type: bytes it sends go to the 6502; Enter (LF or CRLF) is turned into CR, which the GeckOS console expects, and
//!   DEL (what terminals send for Backspace) into BS (8, TC_BS).
//!
//! The output is newline-normalised (a lone CR, a lone LF and CRLF all become CRLF) and, unless `raw`, GeckOS terminal codes ($80-$9F) become ANSI (tcterm.rs).
//! A client that connects later gets what is printed from then on; the log (and the web console's history) have the past.

use crate::console::ConsoleHub;
use crate::tcterm::TcDecoder;
use std::fs::OpenOptions;
use std::io::{self, Read, Write};
use std::net::{SocketAddr, TcpListener, TcpStream};
use std::path::PathBuf;
use std::sync::Arc;
use tokio::sync::broadcast;

/// Settings of the console hub.
pub struct HubConfig {
    /// TCP address to listen on (e.g. `127.0.0.1:2323`).
    pub listen: String,
    /// File the output is appended to.
    pub log: Option<PathBuf>,
    /// Do not translate GeckOS terminal codes to ANSI.
    pub raw: bool,
}

/// CR, LF and CRLF all become CRLF; `after_cr` carries a CR at the end of the previous chunk (so CR | LF split across chunks is one newline).
pub fn normalise_output(data: &[u8], after_cr: &mut bool) -> Vec<u8> {
    let mut out = Vec::with_capacity(data.len() + 8);
    for &b in data {
        match b {
            b'\r' => {
                out.extend_from_slice(b"\r\n");
                *after_cr = true;
            }
            b'\n' => {
                if !*after_cr {
                    out.extend_from_slice(b"\r\n");
                }
                *after_cr = false;
            }
            _ => {
                out.push(b);
                *after_cr = false;
            }
        }
    }
    out
}

/// What a client typed to what the 6502 wants: CRLF and LF -> CR, DEL -> BS. `after_cr` as above.
pub fn translate_input(data: &[u8], after_cr: &mut bool) -> Vec<u8> {
    let mut out = Vec::with_capacity(data.len());
    for &b in data {
        match b {
            b'\r' => {
                out.push(b'\r');
                *after_cr = true;
            }
            b'\n' => {
                if !*after_cr {
                    out.push(b'\r');
                }
                *after_cr = false;
            }
            0x7f => {
                out.push(0x08);
                *after_cr = false;
            }
            _ => {
                out.push(b);
                *after_cr = false;
            }
        }
    }
    out
}

/// Starts the hub: a feeder thread (console -> log + clients), an acceptor thread and a reader thread per client. Returns the bound address.
pub fn start(console: Arc<ConsoleHub>, cfg: HubConfig) -> io::Result<SocketAddr> {
    let listener = TcpListener::bind(&cfg.listen)?;
    let local = listener.local_addr()?;
    let mut log = match &cfg.log {
        Some(p) => Some(OpenOptions::new().create(true).append(true).open(p)?),
        None => None,
    };
    let (out_tx, _) = broadcast::channel::<Arc<Vec<u8>>>(1024);

    // console -> log and clients
    {
        let console = console.clone();
        let out_tx = out_tx.clone();
        let raw = cfg.raw;
        std::thread::spawn(move || {
            let (_history, mut rx) = console.subscribe(); // the past is not replayed to TCP clients
            let (mut dec, mut after_cr) = (TcDecoder::new(), false);
            loop {
                match rx.blocking_recv() {
                    Ok(chunk) => {
                        let text = normalise_output(&chunk, &mut after_cr);
                        let data = if raw { text } else { dec.feed(&text) };
                        if let Some(f) = log.as_mut() {
                            let _ = f.write_all(&data);
                        }
                        let _ = out_tx.send(Arc::new(data));
                    }
                    Err(broadcast::error::RecvError::Lagged(_)) => {}
                    Err(_) => break,
                }
            }
        });
    }

    // clients
    std::thread::spawn(move || {
        for conn in listener.incoming() {
            let Ok(stream) = conn else { continue };
            let _ = stream.set_nodelay(true);
            let (console, mut rx) = (console.clone(), out_tx.subscribe());
            let Ok(mut writer) = stream.try_clone() else { continue };
            // 6502 -> client
            std::thread::spawn(move || loop {
                match rx.blocking_recv() {
                    Ok(d) => {
                        if writer.write_all(&d).is_err() {
                            break;
                        }
                    }
                    Err(broadcast::error::RecvError::Lagged(_)) => {}
                    Err(_) => break,
                }
            });
            // client -> 6502
            std::thread::spawn(move || client_reader(stream, console));
        }
    });
    Ok(local)
}

fn client_reader(mut s: TcpStream, console: Arc<ConsoleHub>) {
    let mut buf = [0u8; 256];
    let mut after_cr = false;
    loop {
        match s.read(&mut buf) {
            Ok(0) | Err(_) => break,
            Ok(n) => {
                let data = translate_input(&buf[..n], &mut after_cr);
                if let Err(e) = console.send(&data) {
                    eprintln!("hub: {e:#}");
                }
            }
        }
    }
    let _ = s.shutdown(std::net::Shutdown::Both); // ends this client's writer too
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn output_newlines() {
        let mut c = false;
        assert_eq!(normalise_output(b"a\nb\rc\r\nd", &mut c), b"a\r\nb\r\nc\r\nd");
        let mut c = false;
        assert_eq!(normalise_output(b"x\r", &mut c), b"x\r\n");
        assert_eq!(normalise_output(b"\ny", &mut c), b"y"); // CR | LF across chunks is one newline
    }

    #[test]
    fn input_translation() {
        let mut c = false;
        assert_eq!(translate_input(b"ls\r\n", &mut c), b"ls\r");
        assert_eq!(translate_input(b"ls\n", &mut c), b"ls\r");
        assert_eq!(translate_input(b"ab\x7f", &mut c), b"ab\x08");
        let mut c = false;
        assert_eq!(translate_input(b"x\r", &mut c), b"x\r");
        assert_eq!(translate_input(b"\n", &mut c), b""); // CR | LF split
    }
}
