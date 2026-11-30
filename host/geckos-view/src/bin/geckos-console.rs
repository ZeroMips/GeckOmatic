// SPDX-License-Identifier: BSD-2-Clause
// Copyright (c) 2026 Dirk Eibach
//
// geckos-console: client of the console hub of geckos-view (`--hub-listen`; replaces `tools/consolehub.py send` and `attach`).
//
//   geckos-console send 'ls\r'      send text (C escapes: \r \n \t \\ \0 \e \xHH) to a running hub, paced: the 6502 console loses characters that arrive back to back
//   geckos-console attach           interactive client (raw terminal, Ctrl-] leaves)

use anyhow::{bail, Context, Result};
use clap::{Parser, Subcommand};
use std::io::{Read, Write};
use std::net::TcpStream;
use std::time::Duration;

#[derive(Parser)]
#[command(about = "Client of the geckos-view console hub")]
struct Args {
    /// the hub's address
    #[arg(long, default_value = "127.0.0.1:2323")]
    hub: String,
    #[command(subcommand)]
    cmd: Cmd,
}

#[derive(Subcommand)]
enum Cmd {
    /// send text (with C escapes) to the console
    Send {
        text: String,
        /// seconds between characters
        #[arg(long, default_value_t = 0.08)]
        delay: f64,
    },
    /// interactive terminal on the console (Ctrl-] leaves)
    Attach,
}

/// `\r \n \t \\ \0 \e \xHH` -> bytes; anything else after a backslash is kept as it is.
pub fn unescape(s: &str) -> Result<Vec<u8>> {
    let mut out = Vec::new();
    let b = s.as_bytes();
    let mut i = 0;
    while i < b.len() {
        if b[i] != b'\\' || i + 1 == b.len() {
            out.push(b[i]);
            i += 1;
            continue;
        }
        i += 1;
        match b[i] {
            b'r' => out.push(b'\r'),
            b'n' => out.push(b'\n'),
            b't' => out.push(b'\t'),
            b'0' => out.push(0),
            b'e' => out.push(0x1b),
            b'\\' => out.push(b'\\'),
            b'x' => {
                let hex = s.get(i + 1..i + 3).context("\\x needs two hex digits")?;
                out.push(u8::from_str_radix(hex, 16).with_context(|| format!("bad \\x escape {hex:?}"))?);
                i += 2;
            }
            c => {
                out.push(b'\\');
                out.push(c);
            }
        }
        i += 1;
    }
    Ok(out)
}

fn attach(mut s: TcpStream) -> Result<()> {
    // raw terminal: restored on every way out
    let fd = 0;
    let mut old: libc::termios = unsafe { std::mem::zeroed() };
    if unsafe { libc::tcgetattr(fd, &mut old) } != 0 {
        bail!("stdin is not a terminal");
    }
    let mut raw = old;
    unsafe { libc::cfmakeraw(&mut raw) };
    unsafe { libc::tcsetattr(fd, libc::TCSADRAIN, &raw) };
    struct Restore(libc::termios);
    impl Drop for Restore {
        fn drop(&mut self) {
            unsafe { libc::tcsetattr(0, libc::TCSADRAIN, &self.0) };
        }
    }
    let _restore = Restore(old);

    let mut rd = s.try_clone()?;
    let t = std::thread::spawn(move || {
        let mut buf = [0u8; 4096];
        let mut out = std::io::stdout();
        while let Ok(n) = rd.read(&mut buf) {
            if n == 0 || out.write_all(&buf[..n]).is_err() || out.flush().is_err() {
                break;
            }
        }
        // the hub closed: leave the keyboard loop through the process exit
        std::process::exit(0);
    });
    let mut b = [0u8; 1];
    let mut stdin = std::io::stdin();
    while stdin.read(&mut b)? == 1 {
        if b[0] == 0x1d {
            break;
        }
        s.write_all(&b)?;
    }
    let _ = s.shutdown(std::net::Shutdown::Both);
    drop(t);
    Ok(())
}

fn main() -> Result<()> {
    let args = Args::parse();
    let mut s = TcpStream::connect(&args.hub).with_context(|| format!("no console hub on {}", args.hub))?;
    match args.cmd {
        Cmd::Send { text, delay } => {
            for b in unescape(&text)? {
                s.write_all(&[b])?;
                std::thread::sleep(Duration::from_secs_f64(delay));
            }
            std::thread::sleep(Duration::from_millis(200));
            Ok(())
        }
        Cmd::Attach => attach(s),
    }
}

#[cfg(test)]
mod tests {
    use super::unescape;

    #[test]
    fn escapes() {
        assert_eq!(unescape("ls\\r").unwrap(), b"ls\r");
        assert_eq!(unescape("a\\n\\t\\\\\\0\\e\\x41").unwrap(), b"a\n\t\\\0\x1bA");
        assert_eq!(unescape("a\\q").unwrap(), b"a\\q");
        assert_eq!(unescape("end\\").unwrap(), b"end\\");
        assert!(unescape("\\x4").is_err());
    }
}
