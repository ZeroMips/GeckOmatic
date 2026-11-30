// SPDX-License-Identifier: BSD-2-Clause
// Copyright (c) 2026 Dirk Eibach
//
//! Code labels from xa label files (build/os*/lxkernel.lab ...), for the debugger views (replaces Symbols and load_labels of tools/geckos_target.py and
//! tools/busdecode.py). An xa label file has `name, 0xADDR, ...` lines.

use anyhow::{anyhow, bail, Result};
use std::path::Path;

/// Code labels, sorted by address.
#[derive(Default, Clone)]
pub struct Symbols {
    /// sorted by address, then name
    pub items: Vec<(u32, String)>,
}

/// `name, 0xADDR, ...` lines; labels that start with a digit are local labels of xa and are skipped; addresses outside lo..hi too.
pub fn parse_labels(text: &str, lo: u32, hi: u32) -> Vec<(u32, String)> {
    let mut out = Vec::new();
    for line in text.lines() {
        let p: Vec<&str> = line.split(',').map(str::trim).collect();
        if p.len() >= 2 && p[1].to_ascii_lowercase().starts_with("0x") {
            let Ok(a) = u32::from_str_radix(&p[1][2..], 16) else { continue };
            if a >= lo && a < hi && !p[0].chars().next().is_none_or(|c| c.is_ascii_digit()) {
                out.push((a, p[0].to_string()));
            }
        }
    }
    out.sort();
    out
}

/// A number the way Python's `int(text, 0)` reads it: 0x.., 0o.., 0b.., or decimal; `$` hex is handled by the caller.
fn parse_int(t: &str) -> Option<i64> {
    let (neg, t) = match t.strip_prefix('-') {
        Some(r) => (true, r),
        None => (false, t),
    };
    let v = if let Some(h) = t.strip_prefix("0x").or_else(|| t.strip_prefix("0X")) {
        i64::from_str_radix(h, 16).ok()?
    } else if let Some(o) = t.strip_prefix("0o") {
        i64::from_str_radix(o, 8).ok()?
    } else if let Some(b) = t.strip_prefix("0b") {
        i64::from_str_radix(b, 2).ok()?
    } else {
        t.parse::<i64>().ok()?
    };
    Some(if neg { -v } else { v })
}

impl Symbols {
    /// No labels.
    pub fn new() -> Symbols {
        Symbols::default()
    }

    /// Labels of xa label files (`.lab`).
    pub fn load<P: AsRef<Path>>(files: &[P]) -> Result<Symbols> {
        let mut items = Vec::new();
        for f in files {
            let text = std::fs::read(f.as_ref()).map_err(|e| anyhow!("{}: {e}", f.as_ref().display()))?;
            items.extend(parse_labels(&String::from_utf8_lossy(&text), 0, 0x10000));
        }
        items.sort();
        Ok(Symbols { items })
    }

    /// Labels from a list.
    pub fn from_items(mut items: Vec<(u32, String)>) -> Symbols {
        items.sort();
        Symbols { items }
    }

    /// The first address of a name (the first file's label wins).
    fn by_name(&self, name: &str) -> Option<u32> {
        // `items` is sorted by address: keep Python's "first one seen in file order wins" as "lowest address wins" only if a name is duplicated
        self.items.iter().find(|(_, n)| n == name).map(|(a, _)| *a)
    }

    /// '0x8000' / '$8000' / 'name' / 'name+0x10' -> address.
    pub fn resolve(&self, text: &str) -> Result<u32> {
        let t = text.trim();
        let (t, off) = match t.split_once('+') {
            Some((a, o)) if !t.starts_with("0x") && !t.starts_with('$') => (a, parse_int(o.trim()).ok_or_else(|| anyhow!("bad offset in {text:?}"))?),
            _ => (t, 0),
        };
        let v = if let Some(h) = t.strip_prefix('$') {
            i64::from_str_radix(h, 16).ok().map(|v| v + off)
        } else if let Some(v) = parse_int(t) {
            Some(v + off)
        } else {
            self.by_name(t).map(|a| a as i64 + off)
        };
        match v {
            Some(v) if v >= 0 && v <= u32::MAX as i64 => Ok(v as u32),
            Some(_) => bail!("address out of range: {text:?}"),
            None => bail!("unknown symbol or address: {text:?}"),
        }
    }

    /// `name+0xOFF` for the nearest label at or below `addr` (within `max_off`), or None.
    pub fn name(&self, addr: u32, max_off: u32) -> Option<String> {
        let i = self.items.partition_point(|(a, _)| *a <= addr);
        if i == 0 {
            return None;
        }
        let (a, n) = &self.items[i - 1];
        let off = addr - a;
        if off > max_off {
            return None;
        }
        Some(if off != 0 { format!("{n}+{off:#x}") } else { n.clone() })
    }

    /// Labels whose name contains `q` (case-insensitive), at most `limit`.
    pub fn search(&self, q: &str, limit: usize) -> Vec<(u32, String)> {
        let q = q.to_lowercase();
        self.items.iter().filter(|(_, n)| n.to_lowercase().contains(&q)).take(limit).cloned().collect()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const LAB: &str = "kmain, 0x8000, 1, 2\nloop, 0x8010\n1local, 0x8020\nzp, 0x0080\nbig, 0x12345\nnoise\nbad, 0xZZ\n  spaced , 0x9000 ,x\n";

    #[test]
    fn labels_parse_like_busdecode_load_labels() {
        let l = parse_labels(LAB, 0, 0x10000);
        assert_eq!(l, vec![(0x80, "zp".into()), (0x8000, "kmain".into()), (0x8010, "loop".into()), (0x9000, "spaced".into())]);
    }

    #[test]
    fn resolve_forms() {
        let s = Symbols::from_items(parse_labels(LAB, 0, 0x10000));
        assert_eq!(s.resolve("0x8000").unwrap(), 0x8000);
        assert_eq!(s.resolve("$8000").unwrap(), 0x8000);
        assert_eq!(s.resolve("32768").unwrap(), 0x8000);
        assert_eq!(s.resolve("kmain").unwrap(), 0x8000);
        assert_eq!(s.resolve(" kmain+0x10 ").unwrap(), 0x8010);
        assert_eq!(s.resolve("kmain+16").unwrap(), 0x8010);
        assert!(s.resolve("nope").is_err());
        assert!(s.resolve("kmain+zz").is_err());
    }

    #[test]
    fn name_of_an_address_and_search() {
        let s = Symbols::from_items(parse_labels(LAB, 0, 0x10000));
        assert_eq!(s.name(0x8000, 0x200).as_deref(), Some("kmain"));
        assert_eq!(s.name(0x8012, 0x200).as_deref(), Some("loop+0x2"));
        assert_eq!(s.name(0x7000, 0x200), None); // zp is 0x6f80 below
        assert_eq!(s.name(0x0010, 0x200), None);
        assert_eq!(s.search("OOP", 10), vec![(0x8010, "loop".to_string())]);
    }
}
