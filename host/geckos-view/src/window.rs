// SPDX-License-Identifier: BSD-2-Clause
// Copyright (c) 2026 Dirk Eibach
//
//! Read-only reads of the DDR3 through the paged window in BAR0 (gateware/bar_window.py): BAR0 offset 0x18000 + o shows the DDR3 bytes page * 32 KB + o,
//! the page is the CSR `barwin_page`. One 32-bit load per word (about 2 us each: 2 MB/s).

use crate::regs::Regs;
use anyhow::{bail, Result};

/// Offset of the DDR3 window in BAR0.
pub const WINDOW_OFFSET: usize = 0x18000;
/// Size of the window: 32 KB, one page of `barwin_page`.
pub const WINDOW_SIZE: usize = 0x8000;

/// The DDR3 window reader; remembers the page it selected last.
#[derive(Default)]
pub struct Window {
    page: Option<u32>,
}

impl Window {
    /// Reads `buf.len()` bytes of the DDR3 at byte offset `off` from the start of the main RAM (any alignment).
    pub fn read(&mut self, regs: &mut Regs, off: u64, buf: &mut [u8]) -> Result<()> {
        let (_, ram_size) = *regs.layout.regions.get("main_ram").ok_or_else(|| anyhow::anyhow!("no main_ram region"))?;
        if off + buf.len() as u64 > ram_size {
            bail!("DDR3 range {off:#x}+{} is outside the {ram_size} bytes of main RAM", buf.len());
        }
        let page_off = regs.layout.offset("barwin_page")?;
        let mut pos = off & !3;
        let end = off + buf.len() as u64;
        while pos < end {
            let page = (pos / WINDOW_SIZE as u64) as u32;
            let in_page = (pos % WINDOW_SIZE as u64) as usize;
            if self.page != Some(page) {
                regs.bar.write32(page_off, page);
                self.page = Some(page);
            }
            let n = ((WINDOW_SIZE - in_page) as u64).min(end.div_ceil(4) * 4 - pos) as usize;
            for w in 0..n / 4 {
                let word = regs.bar.read32(WINDOW_OFFSET + in_page + 4 * w).to_le_bytes();
                let wpos = pos + 4 * w as u64;
                for (i, b) in word.iter().enumerate() {
                    let p = wpos + i as u64;
                    if p >= off && p < end {
                        buf[(p - off) as usize] = *b;
                    }
                }
            }
            pos += n as u64;
        }
        Ok(())
    }
}
