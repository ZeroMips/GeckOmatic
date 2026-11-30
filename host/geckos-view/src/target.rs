// SPDX-License-Identifier: BSD-2-Clause
// Copyright (c) 2026 Dirk Eibach
//
//! Access to the running GeckOS SoC through the PCIe BAR0: memory in several address spaces, the ROM modules, the flash, the FAT disk, the CPU (halt, step,
//! breakpoints) and the bus trace. Port of tools/geckos_target.py for the Futro (no litex_server, no UARTBone). All calls take the shared `Hw` (the BAR0 mapping
//! with its DDR3 window state), so they never fight the screen pipeline over `barwin_page`.
//!
//! Address spaces:
//!   bus    32-bit address on the SoC bus. Over PCIe the host sees BAR0 only: bus addresses $0-$1FFFF (CSRs, the trace buffer) and, read only, the DDR3 through the
//!          window. Everything else (the 6502's BRAM at $01000000, the flash window, the Ethernet buffers) is not reachable: an error, not zeros.
//!   phys   6502 physical address (20 bit): BRAM $00000-$0FFFF, main RAM $10000-, Ethernet buffers $EE000
//!   cpu    6502 CPU address (16 bit) through the live MMU mapping (cpu_ctrl_mmu_map0..3); the I/O window $E800-$EFFF is the CSR slots. Pages that cannot be read
//!          (BRAM, flash window, unmapped) read as $FF.
//!   flash  offset into the SPI flash (read only; not reachable over PCIe)

use crate::busdecode::{self, order, Decoded, Decoder, WORDS_PER_RECORD};
use crate::fat::{self, BootEntry, FatImage, RomModule, FLASH_BOOT_OFFSET, FLASH_FAT_OFFSET, FLASH_HEADER_SIZE};
use crate::layout::Layout;
use crate::pipeline::Hw;
use crate::symbols::Symbols;
use crate::window::WINDOW_OFFSET;
use anyhow::{anyhow, bail, Result};
use serde::{Deserialize, Serialize};
use std::time::{Duration, Instant};
use utoipa::ToSchema;

/// Size of BAR0.
pub const BAR0_SIZE: u64 = 0x20000;
/// Size of a 6502 MMU page.
pub const PAGE: u32 = 0x1000;
/// End of the BRAM in physical memory.
pub const BRAM_END: u64 = 0x10000;
/// End of the main RAM in physical memory (the flash window follows).
pub const RAM_END: u64 = 0xF0000;
/// End of the 1 MB physical space.
pub const PHYS_END: u64 = 0x100000;

/// The CPU control block's state (`cpu_ctrl_status` and `cpu_ctrl_control`).
#[derive(Clone, Debug, Serialize, ToSchema)]
pub struct CpuStatus {
    /// Held in reset.
    pub reset: bool,
    /// Halted by the host.
    pub halt: bool,
    /// A bus cycle is in progress.
    pub busy: bool,
    /// Halted by the trace unit (a hardware breakpoint fired).
    pub trace_halt: bool,
    /// The raw control register.
    pub control: u32,
    /// Not in reset and not halted.
    pub running: bool,
}

/// The raw trace buffer: what the scope's Export writes and Load reads (record format in gateware/bus_trace_fmt.py).
#[derive(Clone, Debug, Serialize, Deserialize, ToSchema)]
pub struct TraceRaw {
    /// Three little-endian 32-bit words per record, `depth` records.
    pub words: Vec<u32>,
    /// Records written since arming (more than `depth` once the ring has wrapped).
    pub count: u32,
    /// Index of the next record to be written.
    pub wr_ptr: u32,
    /// Index of the trigger record.
    #[serde(default)]
    pub trig_ptr: u32,
    /// Ring size in records.
    pub depth: u32,
    /// Trigger state: 0 idle, 1 armed, 2 post-trigger, 3 done.
    #[serde(default)]
    pub state: u32,
    /// Records lost to overruns.
    #[serde(default)]
    pub lost: u32,
}

/// Trigger setup of the trace unit: a cycle matches when `(adr & adr_mask) == adr_value`, the same for data and the flag bits
/// (bit 0 write, 1 sync, 2 irq, 3 nmi, 4 reset, 5 I/O window).
#[derive(Clone, Debug, Default, Deserialize, ToSchema)]
pub struct TriggerCfg {
    /// Bits of the CPU address that are compared.
    #[serde(default)]
    pub adr_mask: u32,
    /// Value of those bits.
    #[serde(default)]
    pub adr_value: u32,
    /// Bits of the data byte that are compared.
    #[serde(default)]
    pub data_mask: u32,
    /// Value of those bits.
    #[serde(default)]
    pub data_value: u32,
    /// Flag bits that are compared.
    #[serde(default)]
    pub flags_mask: u32,
    /// Value of those flag bits.
    #[serde(default)]
    pub flags_value: u32,
    /// Cycles recorded after the trigger.
    #[serde(default)]
    pub post_count: u32,
    /// Halt the CPU when the capture is done (a hardware breakpoint).
    #[serde(default)]
    pub halt_on_done: bool,
    /// Ignore the trigger: record continuously.
    #[serde(default)]
    pub free_run: bool,
}

/// The target: address spaces, CPU control and the bus trace, over BAR0.
pub struct Target {
    /// Code labels.
    pub symbols: Symbols,
    /// 4 KB block of the FAT disk image in physical memory.
    pub disk_block: u32,
    /// CPU address of the ROM module chain.
    pub rom_base: u32,
    /// The trace decoder.
    pub decoder: Decoder,
}

fn le_words(bytes: &[u8]) -> Vec<u32> {
    bytes.chunks(4).map(|c| u32::from_le_bytes([c[0], *c.get(1).unwrap_or(&0), *c.get(2).unwrap_or(&0), *c.get(3).unwrap_or(&0)])).collect()
}

impl Target {
    /// A target for the bitstream in `layout`.
    pub fn new(layout: &Layout, symbols: Symbols, disk_block: u32, cmos: bool) -> Target {
        let decoder = Decoder::new(Some(layout), symbols.clone(), cmos, layout.regions.contains_key("ethmac"));
        Target { symbols, disk_block, rom_base: 0x8000, decoder }
    }

    // raw bus -------------------------------------------------------------------------------------
    fn in_window(addr: u64, n: usize) -> bool {
        addr < BAR0_SIZE && addr + n as u64 > WINDOW_OFFSET as u64
    }

    /// `n` bytes at a bus address: the DDR3 through the window, or BAR0 (CSRs, trace buffer). Reading CSR addresses can have side effects (the UART's rxtx pops).
    pub fn read_bus(&self, hw: &mut Hw, addr: u64, n: usize) -> Result<Vec<u8>> {
        if n == 0 {
            return Ok(Vec::new());
        }
        if let Some(&(origin, size)) = hw.regs.layout.regions.get("main_ram") {
            if addr >= origin && addr + n as u64 <= origin + size {
                let mut buf = vec![0u8; n];
                let Hw { regs, window, .. } = hw;
                window.read(regs, addr - origin, &mut buf)?;
                return Ok(buf);
            }
        }
        if addr + n as u64 > BAR0_SIZE || Self::in_window(addr, n) {
            bail!("bus address {addr:#x}+{n} is not reachable over PCIe (BAR0 maps $0-${:x}; the DDR3 is read through the window; the 6502 BRAM, the flash window and the Ethernet buffers are not visible)", BAR0_SIZE - 1);
        }
        let start = addr & !3;
        let end = (addr + n as u64 + 3) & !3;
        let mut raw = Vec::with_capacity((end - start) as usize);
        for a in (start..end).step_by(4) {
            raw.extend_from_slice(&hw.regs.bar.read32(a as usize).to_le_bytes());
        }
        let off = (addr - start) as usize;
        Ok(raw[off..off + n].to_vec())
    }

    /// Byte-accurate write into BAR0 (read-modify-write at the edges). The DDR3 window is read only.
    pub fn write_bus(&self, hw: &mut Hw, addr: u64, data: &[u8]) -> Result<()> {
        if data.is_empty() {
            return Ok(());
        }
        if let Some(&(origin, size)) = hw.regs.layout.regions.get("main_ram") {
            if addr >= origin && addr + data.len() as u64 <= origin + size {
                bail!("the DDR3 window is read only: write main RAM through UARTBone or the 6502");
            }
        }
        if addr + data.len() as u64 > BAR0_SIZE || Self::in_window(addr, data.len()) {
            bail!("bus address {addr:#x}+{} is not writable over PCIe", data.len());
        }
        let start = addr & !3;
        let end = (addr + data.len() as u64 + 3) & !3;
        let mut buf = self.read_bus(hw, start, (end - start) as usize)?;
        let off = (addr - start) as usize;
        buf[off..off + data.len()].copy_from_slice(data);
        for (k, w) in le_words(&buf).into_iter().enumerate() {
            hw.regs.bar.write32(start as usize + 4 * k, w);
        }
        Ok(())
    }

    // spaces --------------------------------------------------------------------------------------
    /// Bus address of a 6502 physical address (BRAM, main RAM, Ethernet buffers).
    pub fn phys_bus(&self, layout: &Layout, phys: u64, n: usize) -> Result<u64> {
        if let Some(&(origin, _)) = layout.regions.get("ethmac") {
            if (0xEE000..0xF0000).contains(&phys) {
                return Ok(origin + phys - 0xEE000);
            }
        }
        if phys + n as u64 > PHYS_END {
            bail!("physical range ${phys:05x}+{n} outside the 1 MB space");
        }
        if phys + n as u64 <= BRAM_END {
            let (origin, _) = layout.regions.get("bram6502").ok_or_else(|| anyhow!("no bram6502 region"))?;
            return Ok(origin + phys);
        }
        if phys >= BRAM_END && phys + n as u64 <= RAM_END {
            let (origin, size) = layout.regions.get("main_ram").ok_or_else(|| anyhow!("no main_ram region"))?;
            let off = phys - BRAM_END;
            if off + n as u64 > *size {
                bail!("physical ${phys:05x}+{n} beyond the {size} bytes of main RAM");
            }
            return Ok(origin + off);
        }
        if phys >= RAM_END {
            bail!("physical ${phys:05x} is in the SPI flash window (read only)");
        }
        bail!("physical range ${phys:05x}+{n} crosses a region boundary")
    }

    /// The 16 MMU entries: the physical 4 KB block of each CPU page.
    pub fn mmu_map(&self, hw: &mut Hw) -> Result<Vec<u8>> {
        let mut w = Vec::new();
        for k in 0..4 {
            w.push(hw.regs.read(&format!("cpu_ctrl_mmu_map{k}"))?);
        }
        Ok((0..16).map(|k| ((w[k / 4] >> (8 * (k % 4))) & 0xFF) as u8).collect())
    }

    /// Reads `n` bytes: `space` is `bus`, `phys`, `cpu` (through the MMU; I/O pages read as $FF unless `io`) or `flash`.
    pub fn read(&self, hw: &mut Hw, space: &str, addr: u64, n: usize, io: bool) -> Result<Vec<u8>> {
        match space {
            "bus" => self.read_bus(hw, addr, n),
            "phys" => {
                let a = self.phys_bus(&hw.regs.layout, addr, n)?;
                self.read_bus(hw, a, n)
            }
            "flash" => {
                if addr + n as u64 > 16 * 1024 * 1024 {
                    bail!("outside the flash");
                }
                let origin = hw.regs.layout.regions.get("spiflash").ok_or_else(|| anyhow!("no spiflash region"))?.0;
                self.read_bus(hw, origin + addr, n)
            }
            "cpu" => {
                if addr + n as u64 > 0x10000 {
                    bail!("CPU addresses are 16 bit");
                }
                let mmu = self.mmu_map(hw)?;
                let (mut addr, mut n, mut out) = (addr as u32, n, Vec::new());
                while n > 0 {
                    let (page, off) = ((addr / PAGE) as usize, addr % PAGE);
                    let take = n.min((PAGE - off) as usize);
                    if (0xE800..0xF000).contains(&addr) {
                        // the I/O window: the CSR slots, the local registers, the MMU
                        if io {
                            out.extend(self.read_io(hw, addr, take, &mmu)?);
                        } else {
                            out.extend(std::iter::repeat_n(0xFF, take));
                        }
                    } else {
                        let phys = ((mmu[page] as u64) << 12) | off as u64;
                        let got = self.phys_bus(&hw.regs.layout, phys, take).and_then(|a| self.read_bus(hw, a, take));
                        match got {
                            Ok(d) => out.extend(d),
                            Err(_) => out.extend(std::iter::repeat_n(0xFF, take)),
                        }
                    }
                    addr += take as u32;
                    n -= take;
                }
                Ok(out)
            }
            _ => bail!("unknown address space {space:?}"),
        }
    }

    fn read_io(&self, hw: &mut Hw, addr: u32, n: usize, mmu: &[u8]) -> Result<Vec<u8>> {
        let mut out = Vec::new();
        for a in addr..addr + n as u32 {
            out.push(if a >= 0xEFF0 {
                mmu[(a & 0xF) as usize]
            } else if a >= 0xEF80 {
                0xFF // local registers: not visible to the host
            } else {
                let (slot, off) = ((a - 0xE800) / 0x80, (a - 0xE800) % 0x80);
                let word = hw.regs.bar.read32((slot as u64 * 0x800 + (off & !3) as u64) as usize);
                (word >> (8 * (off & 3))) as u8
            });
        }
        Ok(out)
    }

    /// Writes bytes (the CPU has to be halted unless `force`); only into BAR0 over PCIe, never into the DDR3.
    pub fn write(&self, hw: &mut Hw, space: &str, addr: u64, data: &[u8], force: bool) -> Result<()> {
        if !force && !self.is_halted(hw)? {
            bail!("the 6502 is running: halt it first, or force the write (the 6502 may modify the bytes meanwhile)");
        }
        match space {
            "bus" => self.write_bus(hw, addr, data),
            "phys" => {
                let a = self.phys_bus(&hw.regs.layout, addr, data.len())?;
                self.write_bus(hw, a, data)
            }
            "cpu" => {
                let mmu = self.mmu_map(hw)?;
                let (mut addr, mut data) = (addr as u32, data);
                while !data.is_empty() {
                    let (page, off) = ((addr / PAGE) as usize, addr % PAGE);
                    let take = data.len().min((PAGE - off) as usize);
                    if (0xE800..0xF000).contains(&addr) {
                        bail!("the I/O window cannot be written from the host (write CSRs by name)");
                    }
                    let a = self.phys_bus(&hw.regs.layout, ((mmu[page] as u64) << 12) | off as u64, take)?;
                    self.write_bus(hw, a, &data[..take])?;
                    addr += take as u32;
                    data = &data[take..];
                }
                Ok(())
            }
            _ => bail!("cannot write the {space:?} space"),
        }
    }

    // CPU -----------------------------------------------------------------------------------------
    /// Reset, halt and busy state of the CPU.
    pub fn cpu_status(&self, hw: &mut Hw) -> Result<CpuStatus> {
        let s = hw.regs.read("cpu_ctrl_status")?;
        let c = hw.regs.read("cpu_ctrl_control")?;
        let (reset, halt, busy, trace_halt) = (s & 1 != 0, s & 2 != 0, s & 4 != 0, s & 8 != 0);
        Ok(CpuStatus { reset, halt, busy, trace_halt, control: c, running: !reset && !halt && !trace_halt })
    }

    /// The CPU is held in reset or halted.
    pub fn is_halted(&self, hw: &mut Hw) -> Result<bool> {
        let s = self.cpu_status(hw)?;
        Ok(s.reset || s.halt || s.trace_halt)
    }

    fn has_trace(hw: &Hw) -> bool {
        hw.regs.has("bustrace_arm")
    }

    /// Free-running trace ring: the newest cycles are always in the buffer (trigger ignored, bustrace control.free_run).
    pub fn history_on(&self, hw: &mut Hw) -> Result<()> {
        hw.regs.write("bustrace_control", 2)?;
        hw.regs.write("bustrace_arm", 1)
    }

    /// Stops the trace ring (keeps what the CPU did up to now) if it is running.
    pub fn history_freeze(&self, hw: &mut Hw) -> Result<()> {
        if Self::has_trace(hw) && matches!(self.trace_state(hw)?, busdecode::S_ARMED | busdecode::S_POST) {
            hw.regs.write("bustrace_stop", 1)?;
        }
        Ok(())
    }

    /// Halts the CPU and freezes the history ring.
    pub fn halt(&self, hw: &mut Hw) -> Result<()> {
        let c = hw.regs.read("cpu_ctrl_control")?;
        hw.regs.write("cpu_ctrl_control", c | 2)?;
        self.history_freeze(hw) // keep what the CPU did up to now
    }

    /// Continue: clears the host halt and the breakpoint halt, and restarts the history ring.
    pub fn resume(&self, hw: &mut Hw) -> Result<()> {
        if Self::has_trace(hw) {
            hw.regs.write("bustrace_control", 0)?;
        }
        let c = hw.regs.read("cpu_ctrl_control")?;
        hw.regs.write("cpu_ctrl_control", c & !2)?;
        if Self::has_trace(hw) {
            self.history_on(hw)?;
        }
        Ok(())
    }

    /// Holds the CPU in reset.
    pub fn reset(&self, hw: &mut Hw) -> Result<()> {
        let c = hw.regs.read("cpu_ctrl_control")?;
        hw.regs.write("cpu_ctrl_control", c | 1)
    }

    /// Releases the CPU from reset.
    pub fn release(&self, hw: &mut Hw) -> Result<()> {
        let c = hw.regs.read("cpu_ctrl_control")?;
        hw.regs.write("cpu_ctrl_control", c & !1)
    }

    /// Runs `n` bus cycles with the CPU halted (the bridge stalls the CPU between cycles); returns the decoded trace when `trace` is set.
    pub fn step(&self, hw: &mut Hw, n: u32, trace: bool) -> Result<Option<Decoded>> {
        if !self.is_halted(hw)? {
            self.halt(hw)?;
        }
        if trace {
            self.trace_arm(hw, &TriggerCfg { post_count: n, ..Default::default() }, None, None)?;
        }
        for _ in 0..n {
            hw.regs.write("cpu_ctrl_step", 1)?;
        }
        if trace {
            std::thread::sleep(Duration::from_millis(20));
            return Ok(Some(self.trace_fetch(hw, None)?.0));
        }
        Ok(None)
    }

    // trace ---------------------------------------------------------------------------------------
    /// Arms the trigger. `we`/`irq` restrict the flags (Some(true) = must be 1).
    pub fn trace_arm(&self, hw: &mut Hw, cfg: &TriggerCfg, we: Option<bool>, irq: Option<bool>) -> Result<()> {
        let (mut fm, mut fv) = (cfg.flags_mask, cfg.flags_value);
        if let Some(w) = we {
            fm |= 1;
            fv = if w { fv | 1 } else { fv & !1 };
        }
        if let Some(i) = irq {
            fm |= 4;
            fv = if i { fv | 4 } else { fv & !4 };
        }
        for (name, v) in [
            ("adr_mask", cfg.adr_mask),
            ("adr_value", cfg.adr_value),
            ("data_mask", cfg.data_mask),
            ("data_value", cfg.data_value),
            ("flags_mask", fm),
            ("flags_value", fv),
            ("post_count", cfg.post_count),
        ] {
            hw.regs.write(&format!("bustrace_{name}"), v)?;
        }
        // control: halt_on_done = hardware breakpoint (the CPU stops when the capture is done), free_run = ignore the trigger
        hw.regs.write("bustrace_control", cfg.halt_on_done as u32 | (cfg.free_run as u32) << 1)?;
        hw.regs.write("bustrace_arm", 1)
    }

    /// Stops the trace unit.
    pub fn trace_stop(&self, hw: &mut Hw) -> Result<()> {
        hw.regs.write("bustrace_stop", 1)
    }

    /// Trigger state (0 idle, 1 armed, 2 post-trigger, 3 done).
    pub fn trace_state(&self, hw: &mut Hw) -> Result<u32> {
        Ok(hw.regs.read("bustrace_status")? & 3)
    }

    /// Reads the trace buffer and its pointers.
    pub fn trace_raw(&self, hw: &mut Hw) -> Result<TraceRaw> {
        let depth = hw.regs.read("bustrace_depth")?;
        let (count, wr_ptr) = (hw.regs.read("bustrace_count")?, hw.regs.read("bustrace_wr_ptr")?);
        let trig_ptr = hw.regs.read("bustrace_trig_ptr")?;
        let (state, lost) = (self.trace_state(hw)?, hw.regs.read("bustrace_lost")?);
        let origin = hw.regs.layout.regions.get("bustrace").ok_or_else(|| anyhow!("this SoC has no bus trace buffer"))?.0;
        let bytes = self.read_bus(hw, origin, 4 * WORDS_PER_RECORD * depth as usize)?;
        Ok(TraceRaw { words: le_words(&bytes), count, wr_ptr, trig_ptr, depth, state, lost })
    }

    /// The trace buffer decoded; `last` keeps only the newest records. Returns the decoded trace and the raw buffer.
    pub fn trace_fetch(&self, hw: &mut Hw, last: Option<usize>) -> Result<(Decoded, TraceRaw)> {
        let raw = self.trace_raw(hw)?;
        let mut recs = order(&raw.words, raw.count, raw.wr_ptr, raw.depth);
        if let Some(l) = last {
            let skip = recs.len().saturating_sub(l);
            recs.drain(..skip);
        }
        Ok((self.decoder.decode(&recs), raw))
    }

    /// Halt the CPU when `addr` is read (kind x/r), written (w) or accessed (rw): a hardware breakpoint/watchpoint through the bus trace (the CPU stops after
    /// the matching cycle). Resume with `resume`.
    pub fn breakpoint(&self, hw: &mut Hw, addr: u32, kind: &str, post: u32) -> Result<()> {
        let we = match kind {
            "x" | "r" => Some(false),
            "w" => Some(true),
            "rw" => None,
            k => bail!("breakpoint kind {k:?}: x, r, w or rw"),
        };
        self.trace_arm(hw, &TriggerCfg { adr_value: addr, adr_mask: 0xFFFF, post_count: post, halt_on_done: true, ..Default::default() }, we, None)
    }

    /// A hardware breakpoint has halted the CPU.
    pub fn break_hit(&self, hw: &mut Hw) -> Result<bool> {
        Ok(self.trace_state(hw)? == busdecode::S_DONE && hw.regs.read("cpu_ctrl_status")? & 8 != 0)
    }

    /// Waits until the CPU is halted; false on timeout.
    pub fn wait_halt(&self, hw: &mut Hw, timeout: Duration) -> Result<bool> {
        let end = Instant::now() + timeout;
        while Instant::now() < end {
            if self.is_halted(hw)? {
                return Ok(true);
            }
            std::thread::sleep(Duration::from_millis(50));
        }
        Ok(false)
    }

    /// The last `n` instructions (decoded from the trace buffer) and the number of cycles in the buffer.
    pub fn where_(&self, hw: &mut Hw, n: usize) -> Result<(Vec<busdecode::Insn>, usize)> {
        self.history_freeze(hw)?;
        let (d, _) = self.trace_fetch(hw, None)?;
        let skip = d.instructions.len().saturating_sub(n);
        Ok((d.instructions[skip..].to_vec(), d.records.len()))
    }

    // ROM / flash ---------------------------------------------------------------------------------
    /// The ROM module chain and the bytes it was parsed from.
    pub fn rom_modules(&self, hw: &mut Hw) -> Result<(Vec<RomModule>, Vec<u8>)> {
        let data = self.read(hw, "phys", self.rom_base as u64, (0xC800 - self.rom_base) as usize, false)?;
        Ok((fat::parse_rom(&data, self.rom_base), data))
    }

    /// The bytes of one ROM module.
    pub fn rom_module_data(&self, hw: &mut Hw, name: &str) -> Result<Vec<u8>> {
        let (mods, data) = self.rom_modules(hw)?;
        match mods.iter().find(|m| m.name == name) {
            Some(m) => Ok(data[(m.address - self.rom_base) as usize..(m.end - self.rom_base) as usize].to_vec()),
            None => bail!("no ROM module {name:?}: {}", mods.iter().map(|m| m.name.as_str()).collect::<Vec<_>>().join(", ")),
        }
    }

    /// The boot table at the start of the flash data area.
    pub fn flash_boot_table(&self, hw: &mut Hw) -> Result<Vec<BootEntry>> {
        fat::unpack_boot_table(&self.read(hw, "flash", FLASH_BOOT_OFFSET as u64, FLASH_HEADER_SIZE, false)?)
    }

    // FS ------------------------------------------------------------------------------------------
    /// The FAT image bytes: "ram" (physical memory at `disk_block`, size from the boot sector), "flash" (flash offset 0x240000) or "file:PATH".
    pub fn disk_image(&self, hw: &mut Hw, src: &str) -> Result<Vec<u8>> {
        if let Some(p) = src.strip_prefix("file:") {
            return Ok(std::fs::read(p)?);
        }
        let (space, base) = match src {
            "ram" => ("phys", (self.disk_block as u64) << 12),
            "flash" => ("flash", FLASH_FAT_OFFSET as u64),
            _ => bail!("disk source: ram, flash or file:PATH"),
        };
        let head = self.read(hw, space, base, 512, false)?;
        let size = fat::image_size(&head).ok_or_else(|| anyhow!("no FAT boot sector at the disk location (is the disk loaded? --disk-block / src)"))?;
        self.read(hw, space, base, size, false)
    }

    /// The FAT disk from `ram`, `flash` or `file:PATH`.
    pub fn fs(&self, hw: &mut Hw, src: &str) -> Result<FatImage> {
        FatImage::new(self.disk_image(hw, src)?)
    }

    /// Runs an mtools command on a copy of the disk image (mcopy/mdel/mmd ...) and writes the changed 4 KB blocks back (RAM disk only, CPU halted).
    /// `args`: the mtools command line without `-i image`, e.g. ["mcopy", "-o", "local", "::/dest"]. Returns the number of blocks written.
    /// Not possible over PCIe (the DDR3 window is read only): the writes fail with that message, nothing is changed before the first write.
    pub fn fs_modify(&self, hw: &mut Hw, src: &str, args: &[String]) -> Result<usize> {
        if src != "ram" {
            bail!("only the RAM disk can be modified from the host (the flash image is rebuilt with tools/flash_image.py)");
        }
        if !self.is_halted(hw)? {
            bail!("halt the 6502 first: fsfat caches sectors and does not notice host writes (after the change, reset it)");
        }
        let old = self.disk_image(hw, "ram")?;
        let path = std::env::temp_dir().join(format!("geckos-disk-{}-{}.img", std::process::id(), Instant::now().elapsed().as_nanos()));
        std::fs::write(&path, &old)?;
        let result = (|| -> Result<Vec<u8>> {
            let out = std::process::Command::new(&args[0]).arg("-i").arg(&path).args(&args[1..]).output().map_err(|e| anyhow!("{}: {e}", args[0]))?;
            if !out.status.success() {
                bail!("{} failed: {}", args[0], String::from_utf8_lossy(if out.stderr.is_empty() { &out.stdout } else { &out.stderr }).trim());
            }
            Ok(std::fs::read(&path)?)
        })();
        let _ = std::fs::remove_file(&path);
        let new = result?;
        let mut changed = 0;
        for off in (0..new.len()).step_by(PAGE as usize) {
            let end = (off + PAGE as usize).min(new.len());
            if new[off..end] != old[off..end.min(old.len())] {
                let a = self.phys_bus(&hw.regs.layout, ((self.disk_block as u64) << 12) + off as u64, 1)?;
                self.write_bus(hw, a, &new[off..end])?;
                changed += 1;
            }
        }
        Ok(changed)
    }
}
