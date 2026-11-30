// SPDX-License-Identifier: BSD-2-Clause
// Copyright (c) 2026 Dirk Eibach
//
//! Minimal read-only TFTP server (RFC 1350: RRQ, octet, 512 byte blocks, no options) for the boot firmware's `tftp` / `netboot` commands (firmware/boot/net.c).
//! Port 69 needs root; the firmware's `server <ip> <port>` takes another port, so a normal user can run it. Every transfer runs in its own thread on its own
//! socket (the TID), retransmits after 1 s up to 10 times and logs one line. Replaces tools/tftpd.py.
//!
//! What is refused: writes (ERROR 2), modes other than octet (ERROR 4), names that leave the served directory (absolute, `..`, or a symlink that points out: ERROR 2).
//! Options in a request (RFC 2347) are ignored, which the RFC allows: the client gets plain 512 byte blocks.

use std::collections::HashMap;
use std::fs;
use std::io;
use std::net::{SocketAddr, UdpSocket};
use std::path::{Path, PathBuf};
use std::sync::Arc;
use std::time::{Duration, Instant};

const BLOCK: usize = 512;
const RETRY_AFTER: Duration = Duration::from_secs(1);
const MAX_RETRIES: u32 = 10;

const OP_RRQ: u16 = 1;
const OP_WRQ: u16 = 2;
const OP_DATA: u16 = 3;
const OP_ACK: u16 = 4;
const OP_ERROR: u16 = 5;

const ERR_NOT_FOUND: u16 = 1;
const ERR_ACCESS: u16 = 2;
const ERR_ILLEGAL: u16 = 4;

/// Where the server logs: one line at a time.
pub type Log = Arc<dyn Fn(String) + Send + Sync>;

/// What the server serves: the directory, aliases and the log.
pub struct Config {
    root: PathBuf,
    aliases: HashMap<String, String>,
    log: Log,
}

impl Config {
    /// `aliases`: requested name -> file name below `root` (e.g. `gkfl.bin` -> `gkfl_s9.bin`).
    pub fn new(root: &Path, aliases: HashMap<String, String>, log: Log) -> io::Result<Config> {
        Ok(Config { root: fs::canonicalize(root)?, aliases, log })
    }

    /// The served directory (resolved).
    pub fn root(&self) -> &Path {
        &self.root
    }

    fn say(&self, m: String) {
        (self.log)(m)
    }

    /// The file a requested name stands for, or the error code and text for the client.
    fn resolve(&self, name: &str) -> Result<PathBuf, (u16, &'static str)> {
        let name = self.aliases.get(name).map(String::as_str).unwrap_or(name);
        let rel = Path::new(name);
        if name.is_empty() || name.contains('\0') || rel.is_absolute() || rel.components().any(|c| matches!(c, std::path::Component::ParentDir)) {
            return Err((ERR_ACCESS, "Access violation"));
        }
        let path = self.root.join(rel);
        match fs::canonicalize(&path) {
            Ok(real) if real.starts_with(&self.root) && real.is_file() => Ok(real),
            Ok(real) if !real.starts_with(&self.root) => Err((ERR_ACCESS, "Access violation")), // a symlink out of the directory
            _ => Err((ERR_NOT_FOUND, "File not found")),
        }
    }
}

fn error_packet(code: u16, text: &str) -> Vec<u8> {
    let mut p = Vec::with_capacity(5 + text.len());
    p.extend_from_slice(&OP_ERROR.to_be_bytes());
    p.extend_from_slice(&code.to_be_bytes());
    p.extend_from_slice(text.as_bytes());
    p.push(0);
    p
}

/// A request packet: opcode, file name, mode (lower case).
fn parse_request(pkt: &[u8]) -> Option<(u16, String, String)> {
    if pkt.len() < 4 {
        return None;
    }
    let op = u16::from_be_bytes([pkt[0], pkt[1]]);
    let mut it = pkt[2..].split(|b| *b == 0);
    let name = String::from_utf8_lossy(it.next()?).into_owned();
    let mode = String::from_utf8_lossy(it.next().unwrap_or(b"")).to_ascii_lowercase();
    Some((op, name, mode))
}

/// Sends `data` to `addr` from `sock` (a socket of its own: the TID) block by block; Ok(true) if the client acknowledged the last block.
fn send_blocks(sock: &UdpSocket, addr: SocketAddr, data: &[u8], log: &dyn Fn(String), name: &str) -> io::Result<bool> {
    sock.set_read_timeout(Some(RETRY_AFTER))?;
    let blocks = data.len() / BLOCK + 1; // the last block is shorter than 512 (an empty one if the size is a multiple)
    let mut blk = 1usize;
    let mut retries = 0u32;
    let mut buf = [0u8; 1024];
    while blk <= blocks {
        let lo = (blk - 1) * BLOCK;
        let hi = (lo + BLOCK).min(data.len());
        let mut p = Vec::with_capacity(4 + hi - lo);
        p.extend_from_slice(&OP_DATA.to_be_bytes());
        p.extend_from_slice(&((blk & 0xffff) as u16).to_be_bytes());
        p.extend_from_slice(&data[lo..hi]);
        sock.send_to(&p, addr)?;
        // Wait for this block's ACK; anything else (stale ACKs, other hosts) does not resend: that would double every block.
        let deadline = Instant::now() + RETRY_AFTER;
        loop {
            let left = deadline.saturating_duration_since(Instant::now());
            if left.is_zero() {
                retries += 1;
                if retries > MAX_RETRIES {
                    log(format!("{}: {name}: timeout at block {blk}", addr.ip()));
                    return Ok(false);
                }
                break; // resend
            }
            sock.set_read_timeout(Some(left))?;
            match sock.recv_from(&mut buf) {
                Ok((n, src)) if src == addr && n >= 4 => {
                    let op = u16::from_be_bytes([buf[0], buf[1]]);
                    let n_ack = u16::from_be_bytes([buf[2], buf[3]]);
                    if op == OP_ACK && n_ack == (blk & 0xffff) as u16 {
                        blk += 1;
                        retries = 0;
                        break;
                    } else if op == OP_ERROR {
                        log(format!("{}: {name}: client error", addr.ip()));
                        return Ok(false);
                    }
                }
                Ok(_) => {}
                Err(e) if matches!(e.kind(), io::ErrorKind::WouldBlock | io::ErrorKind::TimedOut) => {}
                Err(e) => return Err(e),
            }
        }
    }
    Ok(true)
}

fn transfer(cfg: Arc<Config>, addr: SocketAddr, name: String, path: PathBuf) {
    let sock = match UdpSocket::bind(("0.0.0.0", 0)) {
        Ok(s) => s,
        Err(e) => return cfg.say(format!("{}: {name}: cannot open a socket: {e}", addr.ip())),
    };
    let data = match fs::read(&path) {
        Ok(d) => d,
        Err(e) => {
            let _ = sock.send_to(&error_packet(ERR_NOT_FOUND, "File not found"), addr);
            return cfg.say(format!("{}: {name}: not readable ({e})", addr.ip()));
        }
    };
    let t0 = Instant::now();
    let log = |m: String| cfg.say(m);
    match send_blocks(&sock, addr, &data, &log, &name) {
        Ok(true) => {
            let dt = t0.elapsed().as_secs_f64().max(1e-3);
            cfg.say(format!("{}: {name}: {} bytes in {:.1} s ({:.0} KB/s)", addr.ip(), data.len(), dt, data.len() as f64 / 1024.0 / dt));
        }
        Ok(false) => {}
        Err(e) => cfg.say(format!("{}: {name}: {e}", addr.ip())),
    }
}

/// Handles requests on `srv` forever (one thread per transfer).
pub fn serve(srv: UdpSocket, cfg: Arc<Config>) -> io::Result<()> {
    let mut buf = [0u8; 1024];
    loop {
        let (n, addr) = srv.recv_from(&mut buf)?;
        let Some((op, name, mode)) = parse_request(&buf[..n]) else { continue };
        match op {
            OP_RRQ => {
                if mode != "octet" {
                    let _ = srv.send_to(&error_packet(ERR_ILLEGAL, "Only octet mode"), addr);
                    cfg.say(format!("{}: refused mode {mode:?}", addr.ip()));
                    continue;
                }
                match cfg.resolve(&name) {
                    Ok(path) => {
                        let cfg = cfg.clone();
                        std::thread::spawn(move || transfer(cfg, addr, name, path));
                    }
                    Err((code, text)) => {
                        let _ = srv.send_to(&error_packet(code, text), addr);
                        cfg.say(format!("{}: {name:?}: {text}", addr.ip()));
                    }
                }
            }
            OP_WRQ => {
                let _ = srv.send_to(&error_packet(ERR_ACCESS, "Read only"), addr);
                cfg.say(format!("{}: refused write {name:?}", addr.ip()));
            }
            _ => {}
        }
    }
}

/// Binds the server socket and starts `serve` in a thread; returns the bound address (port 0 picks a free one).
pub fn spawn(bind: &str, port: u16, cfg: Arc<Config>) -> io::Result<SocketAddr> {
    let srv = UdpSocket::bind((bind, port))?;
    let local = srv.local_addr()?;
    std::thread::spawn(move || {
        if let Err(e) = serve(srv, cfg.clone()) {
            cfg.say(format!("tftpd stopped: {e}"));
        }
    });
    Ok(local)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn requests_parse() {
        let mut p = vec![0, 1];
        p.extend_from_slice(b"gkfl.bin\0OCTET\0");
        assert_eq!(parse_request(&p), Some((1, "gkfl.bin".into(), "octet".into())));
        assert_eq!(parse_request(&[0, 1]), None);
    }

    #[test]
    fn error_packets_are_zero_terminated() {
        assert_eq!(error_packet(1, "x"), vec![0, 5, 0, 1, b'x', 0]);
    }
}
