// SPDX-License-Identifier: BSD-2-Clause
// Copyright (c) 2026 Dirk Eibach
//
// geckos-view: host service for the GeckOS SoC on the ECP5 Versa. Runs as root on the machine with the card (BAR0 through sysfs), or with `--sim` without
// any hardware. Serves a web UI with a live view of the Xosera scanout (frame DMA or the BAR0 window), CSR access and DDR3 reads on 127.0.0.1:8780.

use anyhow::{Context, Result};
use clap::Parser;
use geckos_view::bar::{Bar, Mmio};
use geckos_view::console::{self, ConsoleHub};
use geckos_view::dma::{DriverDma, FrameSource, RegDma};
use geckos_view::layout::Layout;
use geckos_view::pipeline::{spawn_streamer, Hw};
use geckos_view::regs::Regs;
use geckos_view::server::{self, AppState};
use geckos_view::sim::{SimDevice, SIM_CSV};
use std::path::PathBuf;
use std::sync::atomic::{AtomicU8, AtomicUsize};
use std::sync::{Arc, Mutex};

#[derive(Parser)]
#[command(about = "Host service for the GeckOS SoC: BAR0 access, DDR3 window, frame DMA, web UI")]
struct Args {
    /// csr.csv of the bitstream that runs on the card
    #[arg(long)]
    csr_csv: Option<PathBuf>,
    /// PCI address of the card
    #[arg(long, default_value = "01:00.0")]
    bdf: String,
    /// address to listen on (no authentication: keep it on localhost and use an SSH tunnel)
    #[arg(long, default_value = "127.0.0.1:8780")]
    bind: String,
    /// run on a simulated card (no hardware, no csr.csv needed)
    #[arg(long)]
    sim: bool,
    /// do not use the frame DMA even if the bitstream has it
    #[arg(long)]
    no_dma: bool,
    /// device node of the geckos_dma kernel driver
    #[arg(long, default_value = "/dev/geckos0")]
    device: String,
    /// console hub on this TCP address (clients: `geckos-console`, telnet, nc; replaces tools/consolehub.py); off if not given
    #[arg(long)]
    hub_listen: Option<String>,
    /// file the console hub appends everything the 6502 prints to
    #[arg(long)]
    hub_log: Option<PathBuf>,
    /// the console hub does not translate GeckOS terminal codes ($80-$9F) to ANSI
    #[arg(long)]
    hub_raw: bool,
    /// xa label file (.lab) with code symbols for the bus scope at /scope (repeatable)
    #[arg(long = "labels")]
    labels: Vec<PathBuf>,
    /// 4 KB block of the FAT disk image in physical memory (the bus scope's file view)
    #[arg(long, default_value_t = 0x50, value_parser = parse_u32)]
    disk_block: u32,
    /// the bus scope decodes the W65C02S opcodes (the real CPU)
    #[arg(long)]
    cmos: bool,
    /// receive the FPGA's UDP video stream on this address (e.g. `0.0.0.0:5004`) and show it in the live view instead of the card's screen: for a board without PCIe (the
    /// Colorlight i9). Without `--csr-csv` and `--sim` the service then runs without a card (the card routes answer with errors).
    #[arg(long)]
    udp_video: Option<String>,
    /// serve this directory over TFTP (the boot firmware's tftp/netboot commands; replaces tools/tftpd.py); off if not given
    #[arg(long)]
    tftp_dir: Option<PathBuf>,
    /// UDP port of the TFTP server (69 needs root; the firmware's `server <ip> <port>` takes another)
    #[arg(long, default_value_t = 69)]
    tftp_port: u16,
    /// TFTP: name=file, serve file when name is requested (repeatable)
    #[arg(long = "tftp-alias")]
    tftp_aliases: Vec<String>,
}

fn parse_u32(s: &str) -> Result<u32, String> {
    let (digits, radix) = match s.strip_prefix("0x") {
        Some(h) => (h, 16),
        None => (s, 10),
    };
    u32::from_str_radix(digits, radix).map_err(|e| format!("{s:?}: {e}"))
}

#[actix_web::main]
async fn main() -> Result<()> {
    let args = Args::parse();

    // The console has its own register mapping (BAR0 is just memory: a second mapping costs nothing, and the screen pipeline's lock never blocks the console).
    let no_card = !args.sim && args.csr_csv.is_none() && args.udp_video.is_some();
    let (mut regs, console_regs, sim_mem) = if no_card {
        let null = || Regs::new(Box::new(geckos_view::bar::NullBar) as Box<dyn Bar>, Layout::default());
        eprintln!("no card: the screen comes from the UDP video stream");
        (null(), null(), None)
    } else if args.sim {
        let (dev, mem, layout) = SimDevice::new();
        (Regs::new(Box::new(dev.clone()) as Box<dyn Bar>, layout.clone()), Regs::new(Box::new(dev) as Box<dyn Bar>, layout), Some(mem))
    } else {
        let csv = args.csr_csv.as_ref().context("--csr-csv is required (the csr.csv of the running bitstream), or use --sim")?;
        let layout = Layout::load(csv)?;
        (Regs::new(Box::new(Mmio::open(&args.bdf)?), layout.clone()), Regs::new(Box::new(Mmio::open(&args.bdf)?), layout), None)
    };

    // The card has to answer before anything else is trusted.
    let scratch = regs.read("ctrl_scratch").ok();
    match scratch {
        Some(v) => eprintln!("card: ctrl_scratch = {v:#010x}"),
        None => eprintln!("card: no ctrl_scratch CSR in this csr.csv"),
    }

    let dma: Option<Box<dyn FrameSource>> = if args.no_dma || !regs.has("framedma_start") {
        None
    } else if let Some(m) = &sim_mem {
        // Simulated card: the register sequence the kernel driver does, with simulated host memory.
        let mut d = RegDma::new(Box::new(m.clone()), geckos_view::dma::SLOTS, geckos_view::frame::FRAME_BYTES)?;
        d.program(&mut regs)?;
        eprintln!("frame DMA: simulated ({} slots)", d.slots);
        Some(Box::new(d))
    } else {
        match DriverDma::open(&args.device) {
            Ok(d) => {
                eprintln!("frame DMA: {} ({} slots, kernel driver geckos_dma)", args.device, d.slots());
                Some(Box::new(d))
            }
            Err(e) => {
                eprintln!("frame DMA: not used ({e:#}); the BAR0 window is the fallback");
                None
            }
        }
    };
    let console = if console::available(&console_regs) {
        let hub = ConsoleHub::start(console_regs)?;
        eprintln!("console: crossover UART");
        Some(hub)
    } else {
        eprintln!("console: this bitstream has no crossover UART");
        None
    };
    if let Some(listen) = &args.hub_listen {
        let Some(c) = console.clone() else { anyhow::bail!("--hub-listen needs a crossover UART in this bitstream") };
        let addr = geckos_view::hub::start(c, geckos_view::hub::HubConfig { listen: listen.clone(), log: args.hub_log.clone(), raw: args.hub_raw })?;
        eprintln!("console hub on {addr}");
    }
    if let Some(dir) = &args.tftp_dir {
        let mut aliases = std::collections::HashMap::new();
        for a in &args.tftp_aliases {
            let (k, v) = a.split_once('=').with_context(|| format!("--tftp-alias {a:?}: expected name=file"))?;
            aliases.insert(k.to_string(), v.to_string());
        }
        let log: geckos_view::tftp::Log = Arc::new(|m| eprintln!("tftp: {m}"));
        let cfg = Arc::new(geckos_view::tftp::Config::new(dir, aliases, log)?);
        let addr = geckos_view::tftp::spawn("0.0.0.0", args.tftp_port, cfg.clone())?;
        eprintln!("tftp: serving {} on UDP port {}", cfg.root().display(), addr.port());
    }
    let has_dma = dma.is_some();
    let hw = Arc::new(Mutex::new(Hw::new(regs, dma)));

    let (tx, rx) = tokio::sync::watch::channel(None);
    let clients = Arc::new(AtomicUsize::new(0));
    let source = Arc::new(AtomicU8::new(geckos_view::pipeline::SRC_AUTO));
    let udp = match &args.udp_video {
        Some(bind) => {
            let shared = geckos_view::udpvideo::spawn(bind, tx, clients.clone(), 60)?;
            eprintln!("UDP video: listening on {}", shared.bound);
            Some(shared)
        }
        None => {
            spawn_streamer(hw.clone(), tx, clients.clone(), source.clone());
            None
        }
    };

    let layout = hw.lock().unwrap().regs.layout.clone();
    let symbols = geckos_view::symbols::Symbols::load(&args.labels)?;
    let target = geckos_view::target::Target::new(&layout, symbols, args.disk_block, args.cmos);
    let scope = actix_web::web::Data::new(geckos_view::scope::ScopeState::new(hw.clone(), target, console.clone(), args.cmos));

    let state = actix_web::web::Data::new(AppState { hw, rx, clients, source, has_dma, sim: args.sim, console, client_stats: Default::default(), udp });
    eprintln!("geckos-view on http://{} (bus scope: /scope)", args.bind);
    let _ = SIM_CSV;
    actix_web::HttpServer::new(move || {
        actix_web::App::new()
            .app_data(state.clone())
            .app_data(scope.clone())
            .configure(server::configure)
            .configure(geckos_view::scope::configure)
            .configure(geckos_view::api::configure)
    })
    .workers(2)
    .bind(&args.bind)?
    .run()
    .await?;
    Ok(())
}
