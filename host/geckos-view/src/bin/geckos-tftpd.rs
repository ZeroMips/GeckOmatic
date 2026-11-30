// SPDX-License-Identifier: BSD-2-Clause
// Copyright (c) 2026 Dirk Eibach
//
// geckos-tftpd: read-only TFTP server for the boot firmware's `tftp` / `netboot` commands (replaces tools/tftpd.py).
//
//   geckos-tftpd --dir build --port 6969                                  # then at the litex> prompt: server <this PC> 6969, netboot gkfl_s9.bin
//   geckos-tftpd --dir build --port 6969 --alias gkfl.bin=gkfl_s9.bin     # `netboot` without an argument asks for gkfl.bin

use anyhow::{Context, Result};
use clap::Parser;
use geckos_view::tftp::{self, Config};
use std::collections::HashMap;
use std::path::PathBuf;
use std::sync::Arc;

#[derive(Parser)]
#[command(about = "Minimal read-only TFTP server (RFC 1350, octet, 512 byte blocks)")]
struct Args {
    /// directory of the served files
    #[arg(long, default_value = ".")]
    dir: PathBuf,
    /// UDP port (69 needs root; the firmware's `server <ip> <port>` takes any)
    #[arg(long, default_value_t = 69)]
    port: u16,
    /// address to listen on
    #[arg(long, default_value = "0.0.0.0")]
    bind: String,
    /// name=file: serve file when name is requested (repeatable)
    #[arg(long = "alias")]
    aliases: Vec<String>,
}

fn main() -> Result<()> {
    let args = Args::parse();
    let mut aliases = HashMap::new();
    for a in &args.aliases {
        let (k, v) = a.split_once('=').with_context(|| format!("--alias {a:?}: expected name=file"))?;
        aliases.insert(k.to_string(), v.to_string());
    }
    let log: tftp::Log = Arc::new(|m| println!("{} {m}", clock()));
    let cfg = Arc::new(Config::new(&args.dir, aliases, log)?);
    let addr = tftp::spawn(&args.bind, args.port, cfg.clone())?;
    println!("{} tftpd: serving {} on UDP port {}", clock(), cfg.root().display(), addr.port());
    loop {
        std::thread::park();
    }
}

fn clock() -> String {
    // HH:MM:SS (UTC) without a time crate
    let s = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map(|d| d.as_secs()).unwrap_or(0) % 86400;
    format!("{:02}:{:02}:{:02}", s / 3600, s / 60 % 60, s % 60)
}
