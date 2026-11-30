// SPDX-License-Identifier: BSD-2-Clause
// Copyright (c) 2026 Dirk Eibach
//
//! Hardware state and the frame pipeline: grab (scanout capture into the DDR3 frame buffer), fetch (frame DMA into a pinned hugepage, or the BAR0 window at
//! 2 MB/s), convert, PNG. One thread owns the loop and publishes the newest frame; it runs while at least one client watches.

use crate::dma::FrameSource;
use crate::frame::{compress_words, encode_png, rgb_from_words, rle_encode, FRAME_BYTES, HEIGHT, WIDTH};
use crate::regs::Regs;
use crate::window::Window;
use anyhow::{bail, Result};
use std::sync::atomic::{AtomicU8, AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

/// Where a frame is fetched from.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Source {
    /// The frame DMA into host memory (fast).
    Dma,
    /// The DDR3 window in BAR0 (slow, read only).
    Window,
    /// The FPGA's UDP video stream (`--udp-video`, [`crate::udpvideo`]): no card access.
    Udp,
}

/// Source choice: the DMA if the bitstream has it, else the window.
pub const SRC_AUTO: u8 = 0;
/// Source choice: the frame DMA.
pub const SRC_DMA: u8 = 1;
/// Source choice: the BAR0 window.
pub const SRC_WINDOW: u8 = 2;

/// The card as the screen pipeline and the APIs use it, behind one lock: the registers, the DDR3 window state and the frame DMA.
pub struct Hw {
    /// CSRs of the card.
    pub regs: Regs,
    /// The DDR3 window (its page register is shared hardware state: this is the only place that selects pages).
    pub window: Window,
    /// The frame DMA, if the bitstream has it and the driver is loaded.
    pub dma: Option<Box<dyn FrameSource>>,
    /// Continuous capture is running (`scanout_mode`); the value is the frame counter at the last frame taken.
    cont: Option<u32>,
    /// Bus address of the buffer the last continuous frame was taken from (`scanout_last_addr` when the frame counter moved).
    pub last_buffer_addr: u64,
}

/// Timing and origin of a frame.
#[derive(Debug, Clone, serde::Serialize)]
pub struct FrameInfo {
    /// Sequence number.
    pub seq: u64,
    /// `dma` or `window`.
    pub source: &'static str,
    /// Time to capture the frame (ms).
    pub grab_ms: f64,
    /// Time to fetch it into host memory (ms).
    pub fetch_ms: f64,
    /// Time to encode it (ms).
    pub encode_ms: f64,
    /// "z16": zlib of the raw 16-bit words (the stream); "png": a PNG (one frame on request).
    pub format: &'static str,
    /// Size of the payload in bytes.
    pub bytes: usize,
}

/// A frame as streamed to the clients.
pub struct Frame {
    /// What the text message to the client says about it.
    pub info: FrameInfo,
    /// The payload in the format named by `info.format`.
    pub data: Vec<u8>,
    /// The same frame in the `rle16` format (empty for PNG frames).
    pub rle: Vec<u8>,
}

impl Hw {
    /// The pipeline's hardware, for a card with `regs` and an optional frame DMA.
    pub fn new(regs: Regs, dma: Option<Box<dyn FrameSource>>) -> Hw {
        Hw { regs, window: Window::default(), dma, cont: None, last_buffer_addr: 0 }
    }

    /// The bitstream has the scanout capture.
    pub fn has_capture(&self) -> bool {
        self.regs.has("scanout_control")
    }

    /// The bitstream can capture continuously into two buffers (`scanout_mode`, `scanout_last_addr`) and has the frame DMA to read them: 60 fps.
    pub fn continuous_capable(&self) -> bool {
        self.dma.is_some() && self.regs.has("scanout_mode") && self.regs.has("scanout_last_addr")
    }

    /// The double-buffered continuous capture is running.
    pub fn continuous_running(&self) -> bool {
        self.cont.is_some()
    }

    /// Starts the continuous capture (two frame buffers, the capture alternates between them).
    pub fn start_continuous(&mut self) -> Result<()> {
        self.regs.write("scanout_control", 2)?; // clear done / bad
        self.regs.write("scanout_mode", 1)?;
        self.cont = Some(self.regs.read("scanout_frame")?);
        Ok(())
    }

    /// Stops the continuous capture and waits until it is idle (it finishes the frame it is in): a one-shot grab is only taken from idle.
    pub fn stop_continuous(&mut self) {
        if self.cont.take().is_none() {
            return;
        }
        let _ = self.regs.write("scanout_mode", 0);
        let end = Instant::now() + Duration::from_millis(200);
        while Instant::now() < end && self.regs.read("scanout_status").map(|s| s & 1 != 0).unwrap_or(false) {
            std::thread::sleep(Duration::from_micros(250));
        }
    }

    /// The next frame of the continuous capture, by DMA from the buffer of the last completed frame. Returns (wait ms, fetch ms).
    pub fn acquire_continuous(&mut self, buf: &mut Vec<u8>) -> Result<(f64, f64)> {
        let mut seen = match self.cont {
            Some(f) => f,
            None => bail!("continuous capture is not running"),
        };
        buf.resize(FRAME_BYTES, 0);
        let t0 = Instant::now();
        let end = t0 + Duration::from_millis(500);
        loop {
            let f = self.regs.read("scanout_frame")?;
            if f != seen {
                seen = f;
                break;
            }
            if Instant::now() > end {
                bail!("no new frame from the continuous capture (is Xosera running?)");
            }
            std::thread::sleep(Duration::from_micros(250));
        }
        self.cont = Some(seen);
        self.last_buffer_addr = self.regs.read("scanout_last_addr")? as u64;
        let t1 = Instant::now();
        // The sender latches the buffer of the last completed frame when it starts, and the capture does not write that buffer until the sender is done.
        let dma = self.dma.as_mut().ok_or_else(|| anyhow::anyhow!("no frame DMA"))?;
        let slot = dma.send(&mut self.regs, Duration::from_secs(1))?;
        dma.read_slot(slot, buf);
        if self.regs.read("scanout_status")? & 4 != 0 {
            self.regs.write("scanout_control", 2)?; // a bad frame happened (FIFO overflow): clear the sticky flag, the next frame is fine
        }
        Ok(((t1 - t0).as_secs_f64() * 1e3, t1.elapsed().as_secs_f64() * 1e3))
    }

    /// Resolves a source choice (`SRC_*`) to a source that is available.
    pub fn choose(&self, wanted: u8) -> Result<Source> {
        match wanted {
            SRC_DMA => {
                if self.dma.is_some() {
                    Ok(Source::Dma)
                } else {
                    bail!("frame DMA is not available (bitstream without --with-frame-dma, or no hugepage)")
                }
            }
            SRC_WINDOW => Ok(Source::Window),
            _ => Ok(if self.dma.is_some() { Source::Dma } else { Source::Window }),
        }
    }

    /// One capture of the scanout into the frame buffer.
    pub fn grab(&mut self, timeout: Duration) -> Result<()> {
        if !self.has_capture() {
            bail!("this bitstream has no scanout capture");
        }
        self.stop_continuous();
        self.regs.write("scanout_control", 2)?;
        self.regs.write("scanout_control", 1)?;
        let end = Instant::now() + timeout;
        while Instant::now() < end {
            let st = self.regs.read("scanout_status")?;
            if st & 2 != 0 {
                if st & 4 != 0 {
                    bail!("the capture reported a bad frame");
                }
                return Ok(());
            }
            // A capture takes up to two frame times (about 33 ms): do not spin on a 2-core host (it was 92% of a core, and a delay of the spinning thread by
            // anything else cost a whole frame).
            std::thread::sleep(Duration::from_micros(250));
        }
        bail!("scanout capture did not finish (is Xosera running?)")
    }

    /// The raw frame (FRAME_BYTES) from the frame buffer, by the chosen source.
    pub fn fetch(&mut self, src: Source, buf: &mut [u8]) -> Result<()> {
        match src {
            Source::Dma => {
                let dma = self.dma.as_mut().ok_or_else(|| anyhow::anyhow!("no frame DMA"))?;
                let slot = dma.send(&mut self.regs, Duration::from_secs(1))?;
                dma.read_slot(slot, buf);
                Ok(())
            }
            Source::Udp => bail!("the UDP stream is not fetched from the card"),
            Source::Window => {
                let (origin, _) = self.regs.layout.regions["main_ram"];
                let fb = self.regs.read("scanout_fb_addr")? as u64;
                self.window.read(&mut self.regs, fb - origin, &mut buf[..FRAME_BYTES])
            }
        }
    }

    /// Grab and fetch: the raw frame and how long each step took (ms).
    pub fn acquire(&mut self, src: Source, buf: &mut Vec<u8>) -> Result<(f64, f64)> {
        buf.resize(FRAME_BYTES, 0);
        let t0 = Instant::now();
        self.grab(Duration::from_secs(1))?;
        let t1 = Instant::now();
        self.fetch(src, buf)?;
        let t2 = Instant::now();
        Ok(((t1 - t0).as_secs_f64() * 1e3, (t2 - t1).as_secs_f64() * 1e3))
    }

    /// One frame on request, as PNG.
    pub fn frame(&mut self, src: Source, seq: u64, buf: &mut Vec<u8>) -> Result<Frame> {
        let (grab_ms, fetch_ms) = self.acquire(src, buf)?;
        encode_png_frame(buf, seq, src, grab_ms, fetch_ms)
    }
}

fn source_name(src: Source) -> &'static str {
    match src {
        Source::Dma => "dma",
        Source::Window => "window",
        Source::Udp => "udp",
    }
}

/// Raw frame to the stream format (zlib of the raw words) with the timing info.
pub fn encode(raw: &[u8], seq: u64, src: Source, grab_ms: f64, fetch_ms: f64) -> Result<Frame> {
    let t = Instant::now();
    let data = compress_words(raw)?;
    let rle = rle_encode(raw);
    let encode_ms = t.elapsed().as_secs_f64() * 1e3;
    Ok(Frame { info: FrameInfo { seq, source: source_name(src), grab_ms, fetch_ms, encode_ms, format: "z16", bytes: data.len() }, data, rle })
}

/// Raw frame to PNG with the timing info.
pub fn encode_png_frame(raw: &[u8], seq: u64, src: Source, grab_ms: f64, fetch_ms: f64) -> Result<Frame> {
    let t = Instant::now();
    let data = encode_png(WIDTH, HEIGHT, &rgb_from_words(raw))?;
    let encode_ms = t.elapsed().as_secs_f64() * 1e3;
    Ok(Frame { info: FrameInfo { seq, source: source_name(src), grab_ms, fetch_ms, encode_ms, format: "png", bytes: data.len() }, data, rle: Vec::new() })
}

/// The sender side of the channel that carries the newest frame to the clients.
pub type Latest = tokio::sync::watch::Sender<Option<Arc<Frame>>>;

/// Two threads: the acquire thread grabs and fetches frames while at least one client watches and hands each raw frame over; the encoder thread makes PNGs and
/// publishes the newest. The next grab is armed right after the fetch, not after the encode: the one-shot capture starts at the next frame start, and the encode
/// (and any hiccup of it) must not eat the margin. If the encoder is still busy the frame is dropped, the acquire loop never waits for it.
pub fn spawn_streamer(hw: Arc<Mutex<Hw>>, tx: Latest, clients: Arc<AtomicUsize>, source: Arc<AtomicU8>) -> std::thread::JoinHandle<()> {
    let (raw_tx, raw_rx) = std::sync::mpsc::sync_channel::<(u64, Source, f64, f64, Vec<u8>)>(1);
    std::thread::spawn(move || {
        while let Ok((seq, src, grab_ms, fetch_ms, raw)) = raw_rx.recv() {
            match encode(&raw, seq, src, grab_ms, fetch_ms) {
                Ok(f) => {
                    if tx.send(Some(Arc::new(f))).is_err() {
                        return; // every receiver is gone: the server stopped
                    }
                }
                Err(e) => eprintln!("frame encoder: {e:#}"),
            }
        }
    });
    std::thread::spawn(move || {
        let mut seq = 0u64;
        let mut last_error = String::new();
        loop {
            if clients.load(Ordering::Relaxed) == 0 {
                hw.lock().unwrap().stop_continuous(); // nobody watches: the capture stops writing DDR3
                std::thread::sleep(Duration::from_millis(20));
                continue;
            }
            let mut raw = Vec::new();
            let result = {
                let mut h = hw.lock().unwrap();
                h.choose(source.load(Ordering::Relaxed)).and_then(|s| {
                    if s == Source::Dma && h.continuous_capable() {
                        if !h.continuous_running() {
                            h.start_continuous()?;
                        }
                        h.acquire_continuous(&mut raw).map(|t| (s, t))
                    } else {
                        h.stop_continuous();
                        h.acquire(s, &mut raw).map(|t| (s, t))
                    }
                })
            };
            match result {
                Ok((src, (grab_ms, fetch_ms))) => {
                    last_error.clear();
                    match raw_tx.try_send((seq, src, grab_ms, fetch_ms, raw)) {
                        Ok(()) => seq += 1,
                        Err(std::sync::mpsc::TrySendError::Full(_)) => {} // the encoder has not finished the previous frame: drop this one
                        Err(std::sync::mpsc::TrySendError::Disconnected(_)) => return,
                    }
                }
                Err(e) => {
                    let msg = format!("{e:#}");
                    if msg != last_error {
                        eprintln!("frame pipeline: {msg}");
                        last_error = msg;
                    }
                    std::thread::sleep(Duration::from_millis(200));
                }
            }
        }
    })
}
