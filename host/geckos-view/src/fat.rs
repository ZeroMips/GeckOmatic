// SPDX-License-Identifier: BSD-2-Clause
// Copyright (c) 2026 Dirk Eibach
//
//! Read-only FAT12/FAT16 images (the GeckOS disk), the GeckOS ROM module chain and the flash boot table (replaces FATImage, parse_rom and the boot table
//! reading of tools/geckos_target.py and tools/flash_layout.py).

use anyhow::{anyhow, bail, Result};
use serde::Serialize;
use utoipa::ToSchema;

fn le16(d: &[u8], o: usize) -> u32 {
    u16::from_le_bytes([d[o], d[o + 1]]) as u32
}

fn le32(d: &[u8], o: usize) -> u32 {
    u32::from_le_bytes([d[o], d[o + 1], d[o + 2], d[o + 3]])
}

/// A directory entry of the FAT disk.
#[derive(Clone, Debug, Serialize, PartialEq, ToSchema)]
pub struct DirEntry {
    /// 8.3 name, `NAME.EXT`.
    pub name: String,
    /// FAT attribute byte.
    pub attr: u8,
    /// A directory.
    pub dir: bool,
    /// First cluster (0 for an empty file and for the root).
    pub cluster: u32,
    /// Size in bytes.
    pub size: u32,
    /// Modification date, `YYYY-MM-DD`.
    pub date: String,
    /// Modification time, `HH:MM`.
    pub time: String,
}

/// A FAT12/FAT16 image (read only).
pub struct FatImage {
    data: Vec<u8>,
    bps: usize,
    fat_start: usize,
    root_start: usize,
    root_secs: usize,
    data_start: usize,
    /// Bytes per cluster.
    pub clus_bytes: usize,
    /// Data clusters in the image.
    pub nclusters: usize,
    fat12: bool,
    /// Volume label.
    pub label: String,
    /// Free clusters.
    pub free_clusters: usize,
}

/// The size of the image a boot sector announces (bytes per sector * total sectors), or None if it is not a FAT boot sector.
pub fn image_size(boot: &[u8]) -> Option<usize> {
    if boot.len() < 36 {
        return None;
    }
    let bps = le16(boot, 11) as usize;
    let total = if le16(boot, 19) != 0 { le16(boot, 19) } else { le32(boot, 32) } as usize;
    if ![512, 1024, 2048, 4096].contains(&bps) || total == 0 || bps * total > 16 * 1024 * 1024 {
        return None;
    }
    Some(bps * total)
}

impl FatImage {
    /// Parses the boot sector; fails if `data` is not a FAT image.
    pub fn new(data: Vec<u8>) -> Result<FatImage> {
        if data.len() < 512 {
            bail!("not a FAT image (too short)");
        }
        let d = &data;
        let bps = le16(d, 11) as usize;
        let spc = d[13] as usize;
        let res = le16(d, 14) as usize;
        let nfats = d[16] as usize;
        let rootent = le16(d, 17) as usize;
        let total = if le16(d, 19) != 0 { le16(d, 19) } else { le32(d, 32) } as usize;
        let spf = le16(d, 22) as usize;
        if ![128, 256, 512, 1024, 2048, 4096].contains(&bps) || spc == 0 || spf == 0 || nfats == 0 {
            bail!("not a FAT image (bad boot sector)");
        }
        let fat_start = res * bps;
        let root_start = (res + nfats * spf) * bps;
        let root_secs = (rootent * 32).div_ceil(bps);
        let data_start = root_start + root_secs * bps;
        let clus_bytes = spc * bps;
        let used = res + nfats * spf + root_secs;
        if total < used {
            bail!("not a FAT image (bad boot sector)");
        }
        let nclusters = (total - used) / spc;
        let label = String::from_utf8_lossy(&d[43..54].iter().map(|b| if *b >= 0x80 { b'?' } else { *b }).collect::<Vec<_>>()).trim().to_string();
        let mut f =
            FatImage { data, bps, fat_start, root_start, root_secs, data_start, clus_bytes, nclusters, fat12: nclusters < 4085, label, free_clusters: 0 };
        f.free_clusters = (2..nclusters + 2).filter(|c| f.fat_entry(*c) == 0).count();
        Ok(f)
    }

    fn fat_entry(&self, n: usize) -> usize {
        let get = |o: usize| self.data.get(o).copied().unwrap_or(0) as usize;
        if self.fat12 {
            let off = self.fat_start + n + n / 2;
            let v = get(off) | (get(off + 1) << 8);
            if n & 1 != 0 {
                v >> 4
            } else {
                v & 0xFFF
            }
        } else {
            let off = self.fat_start + 2 * n;
            get(off) | (get(off + 1) << 8)
        }
    }

    fn chain(&self, first: usize) -> Vec<usize> {
        let (mut out, mut n) = (Vec::new(), first);
        let eof = if self.fat12 { 0xFF8 } else { 0xFFF8 };
        while (2..self.nclusters + 2).contains(&n) && !out.contains(&n) && out.len() <= self.nclusters {
            out.push(n);
            n = self.fat_entry(n);
            if n >= eof {
                break;
            }
        }
        out
    }

    fn cluster_data(&self, n: usize) -> &[u8] {
        let off = self.data_start + (n - 2) * self.clus_bytes;
        let end = (off + self.clus_bytes).min(self.data.len());
        &self.data[off.min(end)..end]
    }

    /// Directory entries of a directory; `first_cluster` None (or 0) is the root directory. Long names and the volume label are skipped.
    pub fn entries(&self, first_cluster: Option<u32>) -> Vec<DirEntry> {
        let raw: Vec<u8> = match first_cluster {
            None | Some(0) => self.data[self.root_start.min(self.data.len())..(self.root_start + self.root_secs * self.bps).min(self.data.len())].to_vec(),
            Some(c) => self.chain(c as usize).iter().flat_map(|c| self.cluster_data(*c).to_vec()).collect(),
        };
        let mut out = Vec::new();
        for e in raw.chunks_exact(32) {
            if e[0] == 0 {
                break;
            }
            if e[0] == 0xE5 || e[11] == 0x0F || e[11] & 0x08 != 0 {
                continue;
            }
            let s = |b: &[u8]| b.iter().map(|c| *c as char).collect::<String>().trim_end().to_string();
            let (name, ext) = (s(&e[..8]), s(&e[8..11]));
            let (t, d) = (le16(e, 22), le16(e, 24));
            out.push(DirEntry {
                name: if ext.is_empty() { name } else { format!("{name}.{ext}") },
                attr: e[11],
                dir: e[11] & 0x10 != 0,
                cluster: le16(e, 26),
                size: le32(e, 28),
                date: format!("{}-{:02}-{:02}", 1980 + (d >> 9), (d >> 5) & 15, d & 31),
                time: format!("{:02}:{:02}", t >> 11, (t >> 5) & 63),
            });
        }
        out
    }

    /// The entry for 'dir/file' (case-insensitive, '/' or '\\'); the root is a pseudo entry. None if it does not exist.
    pub fn find(&self, path: &str) -> Option<DirEntry> {
        let mut cur = DirEntry { name: "/".into(), attr: 0x10, dir: true, cluster: 0, size: 0, date: String::new(), time: String::new() };
        for p in path.replace('\\', "/").split('/').filter(|p| !p.is_empty() && *p != ".") {
            if !cur.dir {
                return None;
            }
            cur = self.entries(Some(cur.cluster)).into_iter().find(|e| e.name.eq_ignore_ascii_case(p))?;
        }
        Some(cur)
    }

    /// Lists a directory (or returns the single entry if `path` is a file).
    pub fn ls(&self, path: &str) -> Result<Vec<DirEntry>> {
        let e = self.find(path).ok_or_else(|| anyhow!("no such file or directory: {path}"))?;
        Ok(if e.dir { self.entries(Some(e.cluster)) } else { vec![e] })
    }

    /// The bytes of a file.
    pub fn read(&self, path: &str) -> Result<Vec<u8>> {
        let e = self.find(path).filter(|e| !e.dir).ok_or_else(|| anyhow!("no such file: {path}"))?;
        if e.size == 0 {
            return Ok(Vec::new());
        }
        let mut data: Vec<u8> = self.chain(e.cluster as usize).iter().flat_map(|c| self.cluster_data(*c).to_vec()).collect();
        data.truncate(e.size as usize);
        Ok(data)
    }
}

// ROM modules -----------------------------------------------------------------------------------------

/// A module of the GeckOS ROM chain (kdefs.i65 "Prg-Header, ROM style").
#[derive(Clone, Debug, Serialize, PartialEq, ToSchema)]
pub struct RomModule {
    /// Module name (16 bytes in the header).
    pub name: String,
    /// CPU address of the header.
    pub address: u32,
    /// CPU address of the next module's header.
    pub end: u32,
    /// `end - address`.
    pub size: u32,
    /// `prg`, `dev`, `fs`, `init`, `lib`, `bin`, or `?N`.
    pub kind: String,
    /// Started automatically at boot.
    pub autoexec: bool,
    /// Restarted if it exits.
    pub restart: bool,
    /// RAM pages it asks for.
    pub ram_pages: u8,
    /// Default standard input device.
    pub stdin: u8,
    /// Default standard output device.
    pub stdout: u8,
}

/// The GeckOS ROM module chain (kdefs.i65 'Prg-Header, ROM style'): .word end, kind, load address, ram, shared, priority, two device bytes (stdin, stdout), name.
pub fn parse_rom(data: &[u8], base: u32) -> Vec<RomModule> {
    let (mut mods, mut a) = (Vec::new(), base);
    while (a - base) as usize + 12 <= data.len() {
        let o = (a - base) as usize;
        let end = data[o] as u32 | (data[o + 1] as u32) << 8;
        if end == 0xFFFF || end == 0 || end <= a || o + 26 > data.len() {
            break;
        }
        let kind = data[o + 2];
        let name: String = data[o + 10..o + 26].iter().take_while(|b| **b != 0).map(|b| *b as char).collect();
        let k = kind & 0x3F;
        let kind_name = match k {
            0 => "prg".to_string(),
            1 => "dev".into(),
            2 => "fs".into(),
            3 => "init".into(),
            4 => "lib".into(),
            5 => "bin".into(),
            _ => format!("?{k}"),
        };
        mods.push(RomModule {
            name,
            address: a,
            end,
            size: end - a,
            kind: kind_name,
            autoexec: kind & 0x80 != 0,
            restart: kind & 0x40 != 0,
            ram_pages: data[o + 5],
            stdin: data[o + 8],
            stdout: data[o + 9],
        });
        a = end;
    }
    mods
}

// Flash boot table (tools/flash_layout.py) ---------------------------------------------------------------

/// Flash offset of the boot area (the GKFL table).
pub const FLASH_BOOT_OFFSET: u32 = 0x200000;
/// Flash offset of the FAT disk image.
pub const FLASH_FAT_OFFSET: u32 = 0x240000;
/// Size of the boot table header.
pub const FLASH_HEADER_SIZE: usize = 0x1000;

/// An entry of the boot table at the start of the flash data area (tools/flash_layout.py).
#[derive(Clone, Debug, Serialize, PartialEq, ToSchema)]
pub struct BootEntry {
    /// Image name (12 bytes).
    pub name: String,
    /// Absolute flash offset.
    pub offset: u32,
    /// Length in bytes.
    pub length: u32,
    /// Physical load address.
    pub phys: u32,
    /// Flags (bit 0: the image with the reset vector).
    pub flags: u32,
}

/// Parses the GKFL boot table at the start of the boot area.
pub fn unpack_boot_table(d: &[u8]) -> Result<Vec<BootEntry>> {
    if d.len() < 8 {
        bail!("boot table too short");
    }
    let (version, count) = (le16(d, 4), le16(d, 6) as usize);
    if &d[..4] != b"GKFL" || version != 1 {
        bail!("no boot table (magic {:?}, version {version})", &d[..4]);
    }
    let mut out = Vec::new();
    for k in 0..count {
        let o = 8 + 32 * k;
        if o + 24 > d.len() {
            bail!("boot table entry {k} is cut off");
        }
        out.push(BootEntry {
            name: d[o..o + 12].iter().take_while(|b| **b != 0).map(|b| *b as char).collect(),
            offset: le32(d, o + 12),
            length: le32(d, o + 16),
            phys: le32(d, o + 20),
            flags: le32(d, o + 24),
        });
    }
    Ok(out)
}

#[cfg(test)]
mod tests {
    use super::*;

    /// The FAT image inside the flash image of the distro (flash layout: FAT at 0x40000 of the boot area), if it has been built.
    fn distro() -> Option<Vec<u8>> {
        let p = std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("../../build/flash_data_distro.bin");
        let d = std::fs::read(p).ok()?;
        let fat = &d[(FLASH_FAT_OFFSET - FLASH_BOOT_OFFSET) as usize..];
        Some(fat[..image_size(fat)?].to_vec())
    }

    #[test]
    fn the_distro_disk_lists_and_reads() {
        let Some(img) = distro() else { return eprintln!("no build/flash_data_distro.bin: skipped") };
        let fat = FatImage::new(img).unwrap();
        let names: Vec<String> = fat.ls("/").unwrap().into_iter().map(|e| e.name).collect();
        assert!(names.iter().any(|n| n.eq_ignore_ascii_case("lsh")), "{names:?}");
        assert!(names.iter().any(|n| n.eq_ignore_ascii_case("ls")));
        let lsh = fat.find("/LSH").unwrap();
        let data = fat.read("/lsh").unwrap();
        assert_eq!(data.len(), lsh.size as usize);
        assert!(!data.is_empty());
        assert!(fat.read("/no/such").is_err());
        assert!(fat.read("/").is_err());
        assert!(fat.free_clusters > 0);
    }

    fn boot_table() -> Vec<u8> {
        let mut t = b"GKFL".to_vec();
        t.extend_from_slice(&1u16.to_le_bytes());
        t.extend_from_slice(&2u16.to_le_bytes());
        for (n, off, len, phys, fl) in [("lxrom.bin", 0x201000u32, 0x2800u32, 0x8000u32, 0u32), ("lxkernel.bin", 0x206000, 0x1c00, 0xe200, 1)] {
            let mut name = n.as_bytes().to_vec();
            name.resize(12, 0);
            t.extend(name);
            for v in [off, len, phys, fl, 0] {
                t.extend_from_slice(&v.to_le_bytes());
            }
        }
        t.resize(FLASH_HEADER_SIZE, 0xff);
        t
    }

    #[test]
    fn boot_table_roundtrip() {
        let e = unpack_boot_table(&boot_table()).unwrap();
        assert_eq!(e.len(), 2);
        assert_eq!(e[0], BootEntry { name: "lxrom.bin".into(), offset: 0x201000, length: 0x2800, phys: 0x8000, flags: 0 });
        assert_eq!(e[1].flags, 1);
        assert!(unpack_boot_table(&[0xff; 64]).is_err());
    }

    #[test]
    fn rom_chain() {
        let mut rom = vec![0u8; 0x100];
        // module 1 at $8000: end $8040, kind prg|autoexec, ram 2 pages, stdin 1, stdout 2, name "init"
        rom[0] = 0x40;
        rom[1] = 0x80;
        rom[2] = 0x80 | 3;
        rom[5] = 2;
        rom[8] = 1;
        rom[9] = 2;
        rom[10..14].copy_from_slice(b"init");
        // module 2 at $8040: end $8080, kind lib
        rom[0x40] = 0x80;
        rom[0x41] = 0x80;
        rom[0x42] = 4;
        rom[0x4a..0x4e].copy_from_slice(b"libx");
        let m = parse_rom(&rom, 0x8000);
        assert_eq!(m.len(), 2);
        assert_eq!((m[0].name.as_str(), m[0].kind.as_str(), m[0].autoexec, m[0].size, m[0].ram_pages), ("init", "init", true, 0x40, 2));
        assert_eq!((m[1].name.as_str(), m[1].kind.as_str(), m[1].address), ("libx", "lib", 0x8040));
    }

    #[test]
    fn a_non_fat_image_is_refused() {
        assert!(FatImage::new(vec![0; 100]).is_err());
        assert!(FatImage::new(vec![0; 1024]).is_err());
        assert_eq!(image_size(&[0u8; 512]), None);
    }
}
