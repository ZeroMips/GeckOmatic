// SPDX-License-Identifier: BSD-2-Clause
// Copyright (c) 2026 Dirk Eibach
//
//! Frame DMA on the host: the card's LitePCIe DMA writer puts a captured frame into host memory. The real thing is the kernel driver geckos_dma
//! (driver/geckos-dma): it allocates the buffer, programs the descriptor table and stops the card when the device is closed, so the card never writes into
//! freed memory. This module talks to it through /dev/geckos0 (an ioctl sends one frame, the frame slots are mmapped read only).
//!
//! `RegDma` is the same sequence done through the registers with a given memory: it is what the simulated card uses (tests, `--sim`), the reference of what the
//! driver does.

use crate::frame::FRAME_BYTES;
use crate::regs::Regs;
use anyhow::{bail, Context, Result};
use std::os::unix::io::AsRawFd;
use std::time::{Duration, Instant};

/// Size of a hugepage (the old userspace DMA buffer).
pub const HUGE: usize = 2 * 1024 * 1024;
/// Frame slots in the DMA buffer.
pub const SLOTS: usize = 3;

/// Where frames come from.
pub trait FrameSource: Send {
    /// One frame from DDR3 into the next slot; returns the slot index.
    fn send(&mut self, regs: &mut Regs, timeout: Duration) -> Result<usize>;
    /// Copies frame slot `slot` out of the buffer.
    fn read_slot(&self, slot: usize, buf: &mut [u8]);
}

/// Memory the card writes into (the simulated card's host memory).
pub trait Pinned: Send {
    /// Physical address of the buffer.
    fn phys(&self) -> u64;
    /// Size of the buffer in bytes.
    fn len(&self) -> usize;
    /// Reads `buf.len()` bytes at offset `off`.
    fn read(&self, off: usize, buf: &mut [u8]);
    /// The buffer has no bytes.
    fn is_empty(&self) -> bool {
        self.len() == 0
    }
}

// ---- the kernel driver -------------------------------------------------------------------------------------------------------------------------------------

const IOC_INFO: libc::c_ulong = 0x8010_4701; // _IOR('G', 1, struct geckos_info)
const IOC_SEND: libc::c_ulong = 0x8004_4702; // _IOR('G', 2, __u32)

#[repr(C)]
#[derive(Default)]
struct GeckosInfo {
    slots: u32,
    slot_bytes: u32,
    mmap_bytes: u32,
    frames_sent: u32,
}

/// The frame DMA through the kernel driver (`/dev/geckos0`).
pub struct DriverDma {
    file: std::fs::File,
    map: *mut u8,
    slots: usize,
    slot_bytes: usize,
    len: usize,
}

unsafe impl Send for DriverDma {}

impl DriverDma {
    /// Opens the device (only one opener at a time) and maps the frame slots read only.
    pub fn open(path: &str) -> Result<DriverDma> {
        let file = std::fs::OpenOptions::new()
            .read(true)
            .write(true)
            .open(path)
            .with_context(|| format!("opening {path} (is the geckos_dma driver loaded? one opener at a time)"))?;
        let mut info = GeckosInfo::default();
        if unsafe { libc::ioctl(file.as_raw_fd(), IOC_INFO, &mut info as *mut GeckosInfo) } < 0 {
            bail!("GECKOS_IOC_INFO: {}", std::io::Error::last_os_error());
        }
        if info.slot_bytes as usize != FRAME_BYTES {
            bail!("the driver's frame is {} bytes, this service expects {FRAME_BYTES}", info.slot_bytes);
        }
        let len = info.mmap_bytes as usize;
        let map = unsafe { libc::mmap(std::ptr::null_mut(), len, libc::PROT_READ, libc::MAP_SHARED, file.as_raw_fd(), 0) };
        if map == libc::MAP_FAILED {
            bail!("mmap of the frame slots: {}", std::io::Error::last_os_error());
        }
        Ok(DriverDma { file, map: map as *mut u8, slots: info.slots as usize, slot_bytes: info.slot_bytes as usize, len })
    }

    /// Number of frame slots.
    pub fn slots(&self) -> usize {
        self.slots
    }
}

impl Drop for DriverDma {
    fn drop(&mut self) {
        unsafe { libc::munmap(self.map as *mut libc::c_void, self.len) };
    }
}

impl FrameSource for DriverDma {
    fn send(&mut self, _regs: &mut Regs, _timeout: Duration) -> Result<usize> {
        let mut slot: u32 = 0;
        if unsafe { libc::ioctl(self.file.as_raw_fd(), IOC_SEND, &mut slot as *mut u32) } < 0 {
            bail!("GECKOS_IOC_SEND: {}", std::io::Error::last_os_error());
        }
        Ok(slot as usize)
    }

    fn read_slot(&self, slot: usize, buf: &mut [u8]) {
        assert!(slot < self.slots && buf.len() >= self.slot_bytes);
        std::sync::atomic::fence(std::sync::atomic::Ordering::Acquire);
        unsafe { std::ptr::copy_nonoverlapping(self.map.add(slot * self.slot_bytes), buf.as_mut_ptr(), self.slot_bytes) };
    }
}

// ---- the same sequence through the registers (simulated card) ----------------------------------------------------------------------------------------------

/// The 64-bit table value of the LitePCIe scatter-gather table as two CSR words, high word first:
/// bits 31:0 address, 55:32 length, 56 irq_disable, 57 last_disable.
pub fn descriptor_words(addr: u64, length: u64, irq_disable: bool, last_disable: bool) -> Result<(u32, u32)> {
    if length == 0 || length >= 1 << 24 {
        bail!("descriptor length {length} is outside 1..2^24");
    }
    if addr >= 1 << 32 {
        bail!("descriptor address {addr:#x} does not fit 32 bits");
    }
    let v = addr | (length << 32) | ((irq_disable as u64) << 56) | ((last_disable as u64) << 57);
    Ok(((v >> 32) as u32, v as u32))
}

/// The driver's register sequence done directly through the registers on a given memory: the simulated card's frame DMA and the reference of the driver.
pub struct RegDma {
    /// The memory the card writes into.
    pub mem: Box<dyn Pinned>,
    /// Number of frame slots.
    pub slots: usize,
    /// Bytes per frame.
    pub frame_bytes: usize,
    sent: u64,
}

impl RegDma {
    /// A DMA on `mem` with `slots` slots; fails if the memory is too small.
    pub fn new(mem: Box<dyn Pinned>, slots: usize, frame_bytes: usize) -> Result<RegDma> {
        if slots * frame_bytes > mem.len() {
            bail!("the buffer is too small for {slots} slots of {frame_bytes} bytes");
        }
        Ok(RegDma { mem, slots, frame_bytes, sent: 0 })
    }

    /// Programs the descriptor table and enables the writer.
    pub fn program(&mut self, regs: &mut Regs) -> Result<()> {
        regs.write("framedma_writer_enable", 0)?;
        regs.write("framedma_writer_table_reset", 1)?;
        regs.write("framedma_writer_table_loop_prog_n", 0)?; // program mode
        for i in 0..self.slots {
            let (hi, lo) = descriptor_words(self.mem.phys() + (i * self.frame_bytes) as u64, self.frame_bytes as u64, true, true)?;
            regs.write_word("framedma_writer_table_value", 0, hi)?;
            regs.write_word("framedma_writer_table_value", 1, lo)?;
            // The value CSR reads back what was stored (26 bits in the high word: length, irq_disable, last_disable). A wrong table would make the card write
            // a frame to a wrong physical address: check before it is pushed, and before the writer is enabled.
            let (rb_hi, rb_lo) = (regs.read_word("framedma_writer_table_value", 0)?, regs.read_word("framedma_writer_table_value", 1)?);
            if rb_hi != hi & 0x03ff_ffff || rb_lo != lo {
                bail!("descriptor {i} reads back as {rb_hi:#x}:{rb_lo:#x}, wrote {hi:#x}:{lo:#x}: not enabling the DMA");
            }
            regs.write("framedma_writer_table_we", 0)?; // pushes the descriptor
        }
        let level = regs.read("framedma_writer_table_level")?;
        if level as usize != self.slots {
            bail!("the descriptor table holds {level} entries, expected {}", self.slots);
        }
        regs.write("framedma_writer_table_loop_prog_n", 1)?; // loop mode
        regs.write("framedma_writer_enable", 1)?;
        self.sent = 0;
        Ok(())
    }

    /// Starts one frame transfer and waits for it; returns the slot written.
    pub fn send_regs(&mut self, regs: &mut Regs, timeout: Duration) -> Result<usize> {
        if regs.read("framedma_status")? & 1 != 0 {
            bail!("the sender is busy");
        }
        regs.write("framedma_start", 1)?;
        let end = Instant::now() + timeout;
        while Instant::now() < end {
            if regs.read("framedma_status")? & 2 != 0 {
                let slot = (self.sent % self.slots as u64) as usize;
                self.sent += 1;
                return Ok(slot);
            }
        }
        bail!("the frame did not arrive (status {:#x}, words {})", regs.read("framedma_status")?, regs.read("framedma_words")?);
    }
}

impl FrameSource for RegDma {
    fn send(&mut self, regs: &mut Regs, timeout: Duration) -> Result<usize> {
        self.send_regs(regs, timeout)
    }

    fn read_slot(&self, slot: usize, buf: &mut [u8]) {
        self.mem.read(slot * self.frame_bytes, &mut buf[..self.frame_bytes]);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn descriptor_layout() {
        let (hi, lo) = descriptor_words(0x1d2a5000, 614_400, true, true).unwrap();
        assert_eq!(lo, 0x1d2a5000);
        assert_eq!(hi & 0xff_ffff, 614_400);
        assert_eq!((hi >> 24) & 3, 3);
        assert!(descriptor_words(0, 1 << 24, true, true).is_err());
        assert!(descriptor_words(0, 0, true, true).is_err());
        assert!(descriptor_words(1 << 32, 16, true, true).is_err());
    }
}
