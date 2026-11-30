// SPDX-License-Identifier: BSD-2-Clause
// Copyright (c) 2026 Dirk Eibach
//
//! A simulated card, for the tests and for `--sim` (the whole service without hardware): the scanout capture (a moving Boing ball), the DDR3 behind the paged
//! window, and the frame DMA (descriptor table in loop mode, one frame per `framedma_start` into simulated host memory).

use crate::bar::Bar;
use crate::dma::Pinned;
use crate::frame::{FRAME_BYTES, HEIGHT, WIDTH};
use crate::layout::Layout;
use std::collections::VecDeque;
use std::sync::{Arc, Mutex};

/// csr.csv of the simulated card (the CSRs of the real bitstream that the service uses).
pub const SIM_CSV: &str = "\
csr_register,uart_xover_rxtx,0x00000020,1,rw\n\
csr_register,uart_xover_txfull,0x00000024,1,ro\n\
csr_register,uart_xover_rxempty,0x00000028,1,ro\n\
csr_register,ctrl_scratch,0x00003804,1,rw\n\
csr_register,pcie_phy_link_status,0x0000582c,1,ro\n\
csr_register,scanout_control,0x00008000,1,rw\n\
csr_register,scanout_status,0x00008004,1,ro\n\
csr_register,scanout_frame,0x00008008,1,ro\n\
csr_register,scanout_pixels,0x0000800c,1,ro\n\
csr_register,scanout_line_pixels,0x00008010,1,ro\n\
csr_register,scanout_fb_addr,0x00008014,1,ro\n\
csr_register,scanout_mode,0x00008018,1,rw\n\
csr_register,scanout_last_addr,0x0000801c,1,ro\n\
csr_register,barwin_page,0x00008800,1,rw\n\
csr_register,framedma_start,0x00009800,1,rw\n\
csr_register,framedma_status,0x00009804,1,ro\n\
csr_register,framedma_frames,0x00009808,1,ro\n\
csr_register,framedma_words,0x0000980c,1,ro\n\
csr_register,framedma_writer_enable,0x0000a000,1,rw\n\
csr_register,framedma_writer_table_value,0x0000a004,2,rw\n\
csr_register,framedma_writer_table_we,0x0000a00c,1,rw\n\
csr_register,framedma_writer_table_loop_prog_n,0x0000a010,1,rw\n\
csr_register,framedma_writer_table_loop_status,0x0000a014,1,ro\n\
csr_register,framedma_writer_table_level,0x0000a018,1,ro\n\
csr_register,framedma_writer_table_reset,0x0000a01c,1,rw\n\
memory_region,main_ram,0x40000000,134217728,cached\n\
memory_region,csr,0x00000000,65536,io\n";

/// Offset of the simulated frame buffer in the simulated DDR3.
pub const FB_OFFSET: usize = 0x0700_0000;
/// Physical address the simulated host memory pretends to have.
pub const HOST_PHYS: u64 = 0x1d20_0000;
const WINDOW: usize = 0x18000;

/// The simulated host memory the simulated frame DMA writes into.
#[derive(Clone)]
pub struct SimMem {
    /// The bytes.
    pub data: Arc<Mutex<Vec<u8>>>,
}

impl Pinned for SimMem {
    fn phys(&self) -> u64 {
        HOST_PHYS
    }

    fn len(&self) -> usize {
        self.data.lock().unwrap().len()
    }

    fn read(&self, off: usize, buf: &mut [u8]) {
        let d = self.data.lock().unwrap();
        buf.copy_from_slice(&d[off..off + buf.len()]);
    }
}

struct SimInner {
    off: std::collections::HashMap<&'static str, usize>,
    ddr: Vec<u8>,
    host: Arc<Mutex<Vec<u8>>>,
    page: u32,
    frame: u32,
    grabbed: bool,
    bad_frames: bool,
    table: Vec<(u64, usize)>,
    queue: VecDeque<(u64, usize)>,
    loop_mode: bool,
    value: [u32; 2],
    dma_done: bool,
    dma_frames: u32,
    scratch: u32,
    pub frame_counter: u32,
    uart_rx: VecDeque<u8>,
    line: usize,
    mode: bool,
    mode_since: Option<std::time::Instant>,
    mode_base: u32,
    last_buf: usize,
}

const NAMES: &[&str] = &[
    "uart_xover_rxtx",
    "uart_xover_txfull",
    "uart_xover_rxempty",
    "scanout_mode",
    "scanout_last_addr",
    "ctrl_scratch",
    "pcie_phy_link_status",
    "scanout_control",
    "scanout_status",
    "scanout_frame",
    "scanout_pixels",
    "scanout_line_pixels",
    "scanout_fb_addr",
    "barwin_page",
    "framedma_start",
    "framedma_status",
    "framedma_frames",
    "framedma_words",
    "framedma_writer_enable",
    "framedma_writer_table_value",
    "framedma_writer_table_we",
    "framedma_writer_table_loop_prog_n",
    "framedma_writer_table_level",
    "framedma_writer_table_reset",
];

impl SimDevice {
    /// A simulated card with its host memory and layout.
    pub fn new() -> (SimDevice, SimMem, Layout) {
        let (inner, mem, layout) = SimInner::new();
        (SimDevice(Arc::new(Mutex::new(inner))), mem, layout)
    }
}

/// A handle on the simulated card; clones share the one card (the console service has its own handle, like its own BAR0 mapping on the real card).
#[derive(Clone)]
pub struct SimDevice(Arc<Mutex<SimInner>>);

impl Bar for SimDevice {
    fn read32(&mut self, off: usize) -> u32 {
        self.0.lock().unwrap().read32(off)
    }

    fn write32(&mut self, off: usize, v: u32) {
        self.0.lock().unwrap().write32(off, v)
    }
}

impl SimInner {
    pub fn new() -> (SimInner, SimMem, Layout) {
        let layout = Layout::parse(SIM_CSV).unwrap();
        let off = NAMES.iter().map(|n| (*n, layout.offset(n).unwrap())).collect();
        let host = Arc::new(Mutex::new(vec![0u8; crate::dma::HUGE]));
        let dev = SimInner {
            off,
            ddr: vec![0u8; 128 << 20],
            host: host.clone(),
            page: 0,
            frame: 0,
            grabbed: false,
            bad_frames: false,
            table: Vec::new(),
            queue: VecDeque::new(),
            loop_mode: false,
            value: [0, 0],
            dma_done: false,
            dma_frames: 0,
            scratch: 0x1234_5678,
            frame_counter: 0,
            uart_rx: b"GeckOS simulated console\r\n> ".iter().copied().collect(),
            line: 0,
            mode: false,
            mode_since: None,
            mode_base: 0,
            last_buf: 0,
        };
        (dev, SimMem { data: host }, layout)
    }

    fn name_of(&self, off: usize) -> Option<(&'static str, usize)> {
        // (register, word index)
        self.off.iter().find_map(|(n, o)| {
            let words = if *n == "framedma_writer_table_value" { 2 } else { 1 };
            if off >= *o && off < o + 4 * words {
                Some((*n, (off - o) / 4))
            } else {
                None
            }
        })
    }

    /// The scanout capture: render a frame into buffer `buf` (a Boing-like ball on a grid; moves with the frame number).
    fn render(&mut self, buf: usize) {
        let t = self.frame as f32 * 0.07;
        let (bx, by) = (320.0 + 200.0 * t.sin(), 220.0 + 90.0 * (t * 1.7).cos().abs());
        let base = FB_OFFSET + buf * FRAME_BYTES;
        let fb = &mut self.ddr[base..base + FRAME_BYTES];
        for y in 0..HEIGHT {
            for x in 0..WIDTH {
                let (mut r, mut g, mut b) = (0xb, 0xb, 0xb);
                if x % 32 == 0 || y % 32 == 0 {
                    (r, g, b) = (0xb, 0x0, 0xb);
                }
                let (dx, dy) = (x as f32 - bx, y as f32 - by);
                if dx * dx + dy * dy < 70.0 * 70.0 {
                    let check = ((dx + 70.0) as i32 / 28 + (dy + 70.0) as i32 / 28) % 2 == 0;
                    (r, g, b) = if check { (0xf, 0x0, 0x0) } else { (0xf, 0xf, 0xf) };
                }
                let w = (r << 8 | g << 4 | b) as u16;
                let i = (y * WIDTH + x) * 2;
                fb[i..i + 2].copy_from_slice(&w.to_le_bytes());
            }
        }
        self.frame_counter = self.frame;
    }

    /// One-shot grab: the next frame into buffer A.
    fn grab(&mut self) {
        self.frame += 1;
        self.render(0);
        self.last_buf = 0;
        self.grabbed = true;
    }

    /// Continuous mode: frames come at 60 Hz of wall-clock time into alternating buffers; when polled late, the frames in between are simply gone.
    fn advance(&mut self) {
        if let (true, Some(since)) = (self.mode, self.mode_since) {
            let target = self.mode_base + (since.elapsed().as_secs_f64() * 60.0) as u32;
            if target != self.frame {
                self.frame = target;
                let buf = (target % 2) as usize;
                self.render(buf);
                self.last_buf = buf;
                self.grabbed = true;
            }
        }
    }

    fn execute_start(&mut self) {
        if !self.loop_mode {
            return;
        }
        if let Some(d) = self.queue.pop_front() {
            self.queue.push_back(d);
            let (addr, len) = d;
            let mut h = self.host.lock().unwrap();
            let o = (addr - HOST_PHYS) as usize;
            let src = FB_OFFSET + self.last_buf * FRAME_BYTES;
            h[o..o + len].copy_from_slice(&self.ddr[src..src + len]);
            self.dma_done = true;
            self.dma_frames += 1;
        }
    }
}

impl SimInner {
    fn read32(&mut self, off: usize) -> u32 {
        if (WINDOW..WINDOW + 0x8000).contains(&off) {
            let a = self.page as usize * 0x8000 + (off - WINDOW);
            return u32::from_le_bytes(self.ddr[a..a + 4].try_into().unwrap());
        }
        match self.name_of(off) {
            Some(("ctrl_scratch", _)) => self.scratch,
            Some(("uart_xover_rxtx", _)) => self.uart_rx.pop_front().unwrap_or(0) as u32,
            Some(("uart_xover_txfull", _)) => 0,
            Some(("uart_xover_rxempty", _)) => self.uart_rx.is_empty() as u32,
            Some(("scanout_mode", _)) => self.mode as u32,
            Some(("scanout_last_addr", _)) => (0x4000_0000 + FB_OFFSET + self.last_buf * FRAME_BYTES) as u32,
            Some(("pcie_phy_link_status", _)) => 0x201,
            // Time advances when the frame counter is read (not on a status poll): a reader that polls the counter sees whole frames, and what it
            // reads out of the buffer between two polls does not change under it.
            Some(("scanout_status", _)) => (self.mode as u32) | (self.grabbed as u32) << 1 | (self.bad_frames as u32) << 2,
            Some(("scanout_frame", _)) => {
                self.advance();
                self.frame
            }
            Some(("scanout_pixels", _)) => (WIDTH * HEIGHT) as u32,
            Some(("scanout_line_pixels", _)) => WIDTH as u32,
            Some(("scanout_fb_addr", _)) => 0x4000_0000 + FB_OFFSET as u32,
            Some(("barwin_page", _)) => self.page,
            Some(("framedma_status", _)) => (self.dma_done as u32) << 1,
            Some(("framedma_frames", _)) => self.dma_frames,
            Some(("framedma_words", _)) => (FRAME_BYTES / 8) as u32,
            Some(("framedma_writer_table_level", _)) => self.table.len() as u32,
            Some(("framedma_writer_table_value", w)) => self.value[w],
            _ => 0,
        }
    }

    fn write32(&mut self, off: usize, v: u32) {
        match self.name_of(off) {
            Some(("ctrl_scratch", _)) => self.scratch = v,
            Some(("scanout_mode", _)) => {
                let on = v & 1 != 0;
                if on && !self.mode {
                    self.mode_since = Some(std::time::Instant::now());
                    self.mode_base = self.frame;
                }
                self.mode = on;
            }
            Some(("uart_xover_rxtx", _)) => {
                // A tiny shell: echoes what is typed, a line ends with a new prompt; backspace erases.
                let c = (v & 0xff) as u8;
                match c {
                    b'\r' | b'\n' => {
                        self.uart_rx.extend(b"\r\n> ".iter());
                        self.line = 0;
                    }
                    0x7f | 0x08 if self.line > 0 => {
                        self.uart_rx.extend(b"\x08 \x08".iter());
                        self.line -= 1;
                    }
                    0x20..=0x7e => {
                        self.uart_rx.push_back(c);
                        self.line += 1;
                    }
                    _ => {}
                }
            }
            Some(("scanout_control", _)) => {
                if v & 2 != 0 {
                    self.grabbed = false;
                }
                if v & 1 != 0 {
                    self.grab();
                }
            }
            Some(("barwin_page", _)) => self.page = v,
            Some(("framedma_start", _)) if v & 1 != 0 => {
                self.dma_done = false;
                self.execute_start();
            }
            Some(("framedma_writer_table_reset", _)) if v & 1 != 0 => {
                self.table.clear();
                self.queue.clear();
            }
            Some(("framedma_writer_table_loop_prog_n", _)) => {
                self.loop_mode = v & 1 != 0;
                if self.loop_mode {
                    self.queue = self.table.iter().copied().collect();
                }
            }
            Some(("framedma_writer_table_value", w)) => self.value[w] = v,
            Some(("framedma_writer_table_we", _)) if !self.loop_mode => {
                let val = (self.value[0] as u64) << 32 | self.value[1] as u64;
                self.table.push((val & 0xffff_ffff, ((val >> 32) & 0xff_ffff) as usize));
            }
            _ => {}
        }
    }
}

/// The same simulated card with a second register mapping for the console service.
pub fn sim_hw_console(with_dma: bool) -> (crate::pipeline::Hw, crate::regs::Regs) {
    let (dev, mem, layout) = SimDevice::new();
    let mut regs = crate::regs::Regs::new(Box::new(dev.clone()), layout.clone());
    let console = crate::regs::Regs::new(Box::new(dev), layout);
    let dma = if with_dma {
        let mut d = crate::dma::RegDma::new(Box::new(mem), crate::dma::SLOTS, FRAME_BYTES).unwrap();
        d.program(&mut regs).unwrap();
        Some(Box::new(d) as Box<dyn crate::dma::FrameSource>)
    } else {
        None
    };
    (crate::pipeline::Hw::new(regs, dma), console)
}

/// A complete simulated card as the hardware layer the service uses (with or without the frame DMA programmed).
pub fn sim_hw(with_dma: bool) -> crate::pipeline::Hw {
    use crate::dma::{RegDma, SLOTS};
    use crate::regs::Regs;
    let (dev, mem, layout) = SimDevice::new();
    let mut regs = Regs::new(Box::new(dev), layout);
    let dma = if with_dma {
        let mut d = RegDma::new(Box::new(mem), SLOTS, FRAME_BYTES).unwrap();
        d.program(&mut regs).unwrap();
        Some(Box::new(d) as Box<dyn crate::dma::FrameSource>)
    } else {
        None
    };
    crate::pipeline::Hw::new(regs, dma)
}
