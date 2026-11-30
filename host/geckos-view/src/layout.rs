// SPDX-License-Identifier: BSD-2-Clause
// Copyright (c) 2026 Dirk Eibach
//
//! The generated csr.csv of the SoC: CSR names and addresses, memory regions, constants.

use anyhow::{anyhow, bail, Context, Result};
use std::collections::HashMap;
use std::path::Path;

/// A CSR of the bitstream.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Reg {
    /// Bus address.
    pub addr: u64,
    /// 32-bit words.
    pub nwords: usize,
    /// Writable (`rw`).
    pub writable: bool,
}

/// What csr.csv says about the bitstream: CSRs, memory regions, constants, module pages.
#[derive(Debug, Clone, Default)]
pub struct Layout {
    /// CSRs by name.
    pub registers: HashMap<String, Reg>,
    /// Memory regions by name: `(origin, size)`.
    pub regions: HashMap<String, (u64, u64)>,
    /// Constants (`constant` rows).
    pub constants: HashMap<String, String>,
    /// csr_base rows: the CSR page of every module (name -> bus address)
    pub banks: HashMap<String, u64>,
    /// Origin of the CSR region (BAR0 offset 0 is the bus address `csr_origin`).
    pub csr_origin: u64,
}

fn num(s: &str) -> Result<u64> {
    let s = s.trim();
    if let Some(h) = s.strip_prefix("0x") {
        u64::from_str_radix(h, 16).with_context(|| format!("bad number {s:?}"))
    } else {
        s.parse::<u64>().with_context(|| format!("bad number {s:?}"))
    }
}

impl Layout {
    /// Reads and parses a csr.csv.
    pub fn load(path: &Path) -> Result<Layout> {
        let text = std::fs::read_to_string(path).with_context(|| format!("reading {}", path.display()))?;
        Layout::parse(&text)
    }

    /// Parses csr.csv text; fails if there is no `csr` region.
    pub fn parse(text: &str) -> Result<Layout> {
        let mut l = Layout::default();
        for (n, line) in text.lines().enumerate() {
            let line = line.trim();
            if line.is_empty() || line.starts_with('#') {
                continue;
            }
            let f: Vec<&str> = line.split(',').collect();
            let ctx = || format!("csr.csv line {}", n + 1);
            match f[0] {
                "csr_register" if f.len() >= 5 => {
                    l.registers.insert(
                        f[1].to_string(),
                        Reg { addr: num(f[2]).with_context(ctx)?, nwords: num(f[3]).with_context(ctx)? as usize, writable: f[4] == "rw" },
                    );
                }
                "memory_region" if f.len() >= 4 => {
                    l.regions.insert(f[1].to_string(), (num(f[2]).with_context(ctx)?, num(f[3]).with_context(ctx)?));
                }
                "csr_base" if f.len() >= 3 => {
                    l.banks.insert(f[1].to_string(), num(f[2]).with_context(ctx)?);
                }
                "constant" if f.len() >= 3 => {
                    l.constants.insert(f[1].to_string(), f[2].to_string());
                }
                _ => {}
            }
        }
        l.csr_origin = l.regions.get("csr").map(|r| r.0).ok_or_else(|| anyhow!("csr.csv has no csr memory region"))?;
        Ok(l)
    }

    /// The bitstream has this CSR.
    pub fn has(&self, name: &str) -> bool {
        self.registers.contains_key(name)
    }

    /// A CSR by name.
    pub fn reg(&self, name: &str) -> Result<Reg> {
        self.registers.get(name).copied().ok_or_else(|| anyhow!("no CSR named {name:?} in this bitstream"))
    }

    /// Byte offset of a CSR inside BAR0 (the BAR maps the bus from address 0; the CSR region starts at csr_origin).
    pub fn offset(&self, name: &str) -> Result<usize> {
        let r = self.reg(name)?;
        if r.addr < self.csr_origin {
            bail!("{name} is below the CSR region");
        }
        Ok((r.addr - self.csr_origin) as usize)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const CSV: &str = "csr_base,ctrl,0x00003800,,\n\
csr_register,ctrl_scratch,0x00003804,1,rw\n\
csr_register,framedma_writer_table_value,0x0000a004,2,rw\n\
csr_register,pcie_phy_link_status,0x0000582c,1,ro\n\
constant,CONFIG_CLOCK_FREQUENCY,75000000\n\
memory_region,main_ram,0x40000000,134217728,cached\n\
memory_region,csr,0x00000000,65536,io\n";

    #[test]
    fn parses_registers_regions_and_constants() {
        let l = Layout::parse(CSV).unwrap();
        assert_eq!(l.reg("ctrl_scratch").unwrap(), Reg { addr: 0x3804, nwords: 1, writable: true });
        assert_eq!(l.reg("framedma_writer_table_value").unwrap().nwords, 2);
        assert!(!l.reg("pcie_phy_link_status").unwrap().writable);
        assert_eq!(l.regions["main_ram"], (0x4000_0000, 134_217_728));
        assert_eq!(l.constants["CONFIG_CLOCK_FREQUENCY"], "75000000");
        assert_eq!(l.offset("ctrl_scratch").unwrap(), 0x3804);
        assert!(l.reg("nope").is_err());
    }

    #[test]
    fn rejects_a_csv_without_csr_region() {
        assert!(Layout::parse("csr_register,a,0x10,1,rw\n").is_err());
        assert!(Layout::parse("memory_region,csr,zz,4,io\n").is_err());
    }

    #[test]
    fn reads_the_real_csv_of_the_working_build_if_present() {
        let p = Path::new(env!("CARGO_MANIFEST_DIR")).join("../../build/geckos_rs_s13/csr.csv");
        if !p.exists() {
            return;
        }
        let l = Layout::load(&p).unwrap();
        assert_eq!(l.offset("ctrl_scratch").unwrap(), 0x3804);
        assert_eq!(l.offset("barwin_page").unwrap(), 0x8800);
        assert!(l.regions["main_ram"].1 >= 128 << 20);
    }
}
