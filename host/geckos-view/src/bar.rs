// SPDX-License-Identifier: BSD-2-Clause
// Copyright (c) 2026 Dirk Eibach
//
//! BAR0 of the card: 128 KB of 32-bit registers and the DDR3 window. The endpoint handles single-dword accesses only (a wider load could hang the CPU),
//! so every access is one volatile 32-bit load or store.

use anyhow::{bail, Context, Result};
use std::fs::OpenOptions;
use std::os::unix::fs::OpenOptionsExt;

/// Size of BAR0 (128 KB): the SoC bus from address 0.
pub const BAR_SIZE: usize = 0x20000;

/// A 32-bit register window onto the card: BAR0 of the real card, or a simulated one.
pub trait Bar: Send {
    /// Reads the 32-bit word at byte offset `off` (aligned, inside BAR0).
    fn read32(&mut self, off: usize) -> u32;
    /// Writes the 32-bit word at byte offset `off` (aligned, inside BAR0).
    fn write32(&mut self, off: usize, value: u32);
}

/// No card (`--udp-video` without `--csr-csv` or `--sim`): reads give 0 and writes are dropped; with an empty layout no CSR resolves, so the card routes answer with errors.
pub struct NullBar;

impl Bar for NullBar {
    fn read32(&mut self, _off: usize) -> u32 {
        0
    }
    fn write32(&mut self, _off: usize, _value: u32) {}
}

/// BAR0 mapped through sysfs (`/sys/bus/pci/devices/<bdf>/resource0`), needs root.
pub struct Mmio {
    map: memmap2::MmapMut,
}

impl Mmio {
    /// Maps BAR0 of the card at PCI address `bdf` (`01:00.0` or `0000:01:00.0`) through sysfs; needs root.
    pub fn open(bdf: &str) -> Result<Mmio> {
        let bdf = if bdf.matches(':').count() == 1 { format!("0000:{bdf}") } else { bdf.to_string() };
        let path = format!("/sys/bus/pci/devices/{bdf}/resource0");
        let file = OpenOptions::new()
            .read(true)
            .write(true)
            .custom_flags(libc::O_SYNC)
            .open(&path)
            .with_context(|| format!("opening {path} (root needed; is the card there?)"))?;
        let map = unsafe { memmap2::MmapOptions::new().len(BAR_SIZE).map_mut(&file) }.with_context(|| format!("mapping {path}"))?;
        Ok(Mmio { map })
    }

    fn check(&self, off: usize) {
        assert!(off.is_multiple_of(4) && off + 4 <= BAR_SIZE, "BAR0 offset {off:#x} out of range or unaligned");
    }
}

impl Bar for Mmio {
    fn read32(&mut self, off: usize) -> u32 {
        self.check(off);
        unsafe { std::ptr::read_volatile(self.map.as_ptr().add(off) as *const u32) }
    }

    fn write32(&mut self, off: usize, value: u32) {
        self.check(off);
        unsafe { std::ptr::write_volatile(self.map.as_mut_ptr().add(off) as *mut u32, value) }
    }
}

/// Checks that a BAR offset is inside BAR0 (for offsets that come from outside).
pub fn check_offset(off: usize) -> Result<()> {
    if !off.is_multiple_of(4) || off + 4 > BAR_SIZE {
        bail!("BAR0 offset {off:#x} is unaligned or outside the 128 KB");
    }
    Ok(())
}
