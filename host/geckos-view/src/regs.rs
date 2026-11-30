// SPDX-License-Identifier: BSD-2-Clause
// Copyright (c) 2026 Dirk Eibach
//
//! CSR access by name on top of a Bar: 32-bit words, multi-word registers most significant word first (LiteX "big" CSR order).

use crate::bar::Bar;
use crate::layout::Layout;
use anyhow::{bail, Result};

/// CSR access by name on a card: a BAR0 window and the csr.csv that says where the CSRs are.
pub struct Regs {
    /// The BAR0 window.
    pub bar: Box<dyn Bar>,
    /// The bitstream's layout.
    pub layout: Layout,
}

impl Regs {
    /// CSRs of `bar` as described by `layout`.
    pub fn new(bar: Box<dyn Bar>, layout: Layout) -> Regs {
        Regs { bar, layout }
    }

    /// One 32-bit word of a CSR (`word` 0 is the first word, the most significant one of a multi-word CSR).
    pub fn read_word(&mut self, name: &str, word: usize) -> Result<u32> {
        let r = self.layout.reg(name)?;
        if word >= r.nwords {
            bail!("{name} has {} words", r.nwords);
        }
        let off = self.layout.offset(name)? + 4 * word;
        Ok(self.bar.read32(off))
    }

    /// The first word of a CSR (the most significant one for a multi-word CSR).
    pub fn read(&mut self, name: &str) -> Result<u32> {
        self.read_word(name, 0)
    }

    /// Writes word `word` of a writable CSR.
    pub fn write_word(&mut self, name: &str, word: usize, value: u32) -> Result<()> {
        let r = self.layout.reg(name)?;
        if word >= r.nwords {
            bail!("{name} has {} words", r.nwords);
        }
        if !r.writable {
            bail!("{name} is read only");
        }
        let off = self.layout.offset(name)? + 4 * word;
        self.bar.write32(off, value);
        Ok(())
    }

    /// Writes the first word of a writable CSR.
    pub fn write(&mut self, name: &str, value: u32) -> Result<()> {
        self.write_word(name, 0, value)
    }

    /// The bitstream has this CSR.
    pub fn has(&self, name: &str) -> bool {
        self.layout.has(name)
    }
}
