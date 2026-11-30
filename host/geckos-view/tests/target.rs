// SPDX-License-Identifier: BSD-2-Clause
// Copyright (c) 2026 Dirk Eibach
//
// The Target (memory spaces, MMU view, CPU control, trace, ROM, FAT disk) on a fake BAR0: CSR words, a DDR3 behind the window, a trace buffer in BAR0.

mod common;

use common::*;
use geckos_view::busdecode::{pack, S_ARMED};
use geckos_view::target::TriggerCfg;
use std::sync::{Arc, Mutex};

fn ram_pattern(st: &Arc<Mutex<State>>) {
    let mut s = st.lock().unwrap();
    for (i, b) in s.ram.iter_mut().enumerate() {
        *b = (i * 7 + (i >> 8)) as u8;
    }
}

fn expect(i: usize) -> u8 {
    (i * 7 + (i >> 8)) as u8
}

#[test]
fn bus_reads_go_to_the_window_or_bar0_and_the_rest_is_an_error() {
    let (mut hw, t, st) = setup();
    ram_pattern(&st);
    // the DDR3 through the window, unaligned, across a window page (32 KB)
    let got = t.read_bus(&mut hw, 0x4000_0000 + 0x7ff0 + 1, 40).unwrap();
    assert_eq!(got, (0..40).map(|k| expect(0x7ff1 + k)).collect::<Vec<_>>());
    // a CSR word through BAR0, byte lanes
    set(&st, 0x1004, 0x1122_3344);
    assert_eq!(t.read_bus(&mut hw, 0x1004, 4).unwrap(), vec![0x44, 0x33, 0x22, 0x11]);
    assert_eq!(t.read_bus(&mut hw, 0x1005, 2).unwrap(), vec![0x33, 0x22]);
    // not reachable over PCIe: BRAM, flash window, the window's own BAR range
    for a in [0x0100_0000u64, 0x1000_0000, 0x18000, 0x20000] {
        let e = t.read_bus(&mut hw, a, 4).unwrap_err().to_string();
        assert!(e.contains("not reachable over PCIe"), "{a:#x}: {e}");
    }
    assert!(t.read_bus(&mut hw, 0x4000_0000 + RAM_SIZE as u64 - 2, 4).is_err());
}

#[test]
fn cpu_space_follows_the_mmu_and_hides_what_cannot_be_read() {
    let (mut hw, t, st) = setup();
    ram_pattern(&st);
    // map 0 -> block $00 (BRAM, unreachable), 1 -> $10 (RAM offset 0), 2 -> $12 (RAM offset $2000), the rest identity ($03..)
    set(&st, 0x100c, 0x0312_1000); // map0 bytes: [0]=$00 [1]=$10 [2]=$12 [3]=$03
    set(&st, 0x1010, 0x0706_0504);
    set(&st, 0x1014, 0x0b0a_0908);
    set(&st, 0x1018, 0x0f0e_0d0c);
    let v = t.read(&mut hw, "cpu", 0x1ff0, 0x20, false).unwrap();
    assert_eq!(&v[..0x10], &(0..0x10).map(|k| expect(0xff0 + k)).collect::<Vec<_>>()[..]);
    // page 2 maps to block $12: RAM offset $2000 (block $12 - $10 = 2 blocks)
    assert_eq!(&v[0x10..], &(0..0x10).map(|k| expect(0x2000 + k)).collect::<Vec<_>>()[..]);
    // page 0 -> BRAM block: unreachable -> $FF
    assert_eq!(t.read(&mut hw, "cpu", 0x0010, 4, false).unwrap(), vec![0xff; 4]);
    // I/O window: $FF unless io, then CSR slot bytes / MMU bytes
    assert_eq!(t.read(&mut hw, "cpu", 0xE800, 4, false).unwrap(), vec![0xff; 4]);
    set(&st, 0x0800, 0xAABB_CCDD); // slot 1 = $E880? no: slot n is at csr page n*0x800: slot 0 = uart_rxtx at 0x800? (page 1)
    set(&st, 0, 0x0102_0304); // slot 0 word 0
    assert_eq!(t.read(&mut hw, "cpu", 0xE800, 4, true).unwrap(), vec![0x04, 0x03, 0x02, 0x01]);
    assert_eq!(t.read(&mut hw, "cpu", 0xEFF1, 2, true).unwrap(), vec![0x10, 0x12]);
    assert!(t.read(&mut hw, "cpu", 0xFFFF, 2, false).is_err());
    assert!(t.read(&mut hw, "nope", 0, 1, false).is_err());
    // phys: main RAM; BRAM is an error here (the cpu space hid it)
    assert_eq!(t.read(&mut hw, "phys", 0x10000, 4, false).unwrap(), (0..4).map(expect).collect::<Vec<_>>());
    assert!(t.read(&mut hw, "phys", 0x100, 4, false).is_err());
    assert!(t.read(&mut hw, "phys", 0xF0000, 4, false).is_err());
    assert!(t.read(&mut hw, "flash", 0, 4, false).is_err());
}

#[test]
fn writes_need_a_halted_cpu_and_never_touch_the_window() {
    let (mut hw, t, st) = setup();
    set(&st, 0x1004, 0); // status: running
    assert!(t.write(&mut hw, "bus", 0x1000, &[1], false).unwrap_err().to_string().contains("halt it first"));
    // forced, to a CSR word (read-modify-write, byte lane 1)
    set(&st, 0x2024, 0x1111_1111);
    t.write(&mut hw, "bus", 0x2025, &[0xAB], true).unwrap();
    assert_eq!(st.lock().unwrap().words[&0x2024], 0x1111_AB11);
    // DDR3 is read only, BRAM is not reachable, the I/O window cannot be written
    assert!(t.write(&mut hw, "bus", 0x4000_0000, &[1], true).unwrap_err().to_string().contains("read only"));
    assert!(t.write(&mut hw, "phys", 0x10000, &[1], true).unwrap_err().to_string().contains("read only"));
    assert!(t.write(&mut hw, "cpu", 0xE800, &[1], true).unwrap_err().to_string().contains("I/O window"));
    // halted: allowed without force
    set(&st, 0x1004, 2);
    t.write(&mut hw, "bus", 0x2024, &[0x55], false).unwrap();
}

#[test]
fn cpu_control_bits_and_the_history_ring() {
    let (mut hw, t, st) = setup();
    set(&st, 0x1004, 0);
    let s = t.cpu_status(&mut hw).unwrap();
    assert!(s.running && !s.reset);
    set(&st, 0x1000, 0);
    set(&st, 0x2000, S_ARMED); // trace armed: halt freezes it
    st.lock().unwrap().writes.clear();
    t.halt(&mut hw).unwrap();
    {
        let w = st.lock().unwrap().writes.clone();
        assert_eq!(w, vec![(0x1000, 2), (0x201c, 1)], "host halt bit, then bustrace stop");
    }
    set(&st, 0x1004, 2);
    assert!(t.is_halted(&mut hw).unwrap());
    st.lock().unwrap().writes.clear();
    t.resume(&mut hw).unwrap();
    assert_eq!(
        st.lock().unwrap().writes.clone(),
        vec![(0x2020, 0), (0x1000, 0), (0x2020, 2), (0x2018, 1)],
        "trace control 0, halt cleared, ring restarted (free run)"
    );
    st.lock().unwrap().writes.clear();
    t.reset(&mut hw).unwrap();
    t.release(&mut hw).unwrap();
    assert_eq!(st.lock().unwrap().writes.clone(), vec![(0x1000, 1), (0x1000, 0)]);
}

#[test]
fn breakpoints_and_triggers_program_the_trace_unit() {
    let (mut hw, t, st) = setup();
    t.breakpoint(&mut hw, 0x8010, "w", 3).unwrap();
    let words = st.lock().unwrap().words.clone();
    assert_eq!(
        (words[&0x2024], words[&0x2028], words[&0x2034], words[&0x2038], words[&0x203c], words[&0x2020], words[&0x2018]),
        (0xFFFF, 0x8010, 1, 1, 3, 1, 1)
    );
    t.breakpoint(&mut hw, 0x8000, "x", 0).unwrap();
    let words = st.lock().unwrap().words.clone();
    assert_eq!((words[&0x2034], words[&0x2038]), (1, 0), "execute: reads only");
    t.breakpoint(&mut hw, 0x8000, "rw", 0).unwrap();
    assert_eq!(st.lock().unwrap().words[&0x2034], 0);
    assert!(t.breakpoint(&mut hw, 0, "q", 0).is_err());
    t.trace_arm(&mut hw, &TriggerCfg { adr_mask: 0xF000, adr_value: 0x8000, halt_on_done: false, free_run: true, ..Default::default() }, None, Some(true))
        .unwrap();
    let words = st.lock().unwrap().words.clone();
    assert_eq!((words[&0x2034], words[&0x2038], words[&0x2020]), (4, 4, 2), "irq must be set, free run");
}

#[test]
fn the_trace_buffer_is_read_over_bar0_ordered_and_decoded() {
    let (mut hw, t, st) = setup();
    // a ring of 8 records, 5 written: reset vector, LDA #$41, STA $1234 (+ the write)
    let recs = [
        pack(100, 0xFFFC, 0x00, [0; 6], 0xFFFC, 1),
        pack(101, 0xFFFD, 0x80, [0; 6], 0xFFFD, 1),
        pack(102, 0x8000, 0xA9, [0; 6], 0x18000, 1),
        pack(103, 0x8001, 0x41, [0; 6], 0x18001, 1),
        pack(104, 0x8002, 0xEA, [0; 6], 0x18002, 1),
    ];
    {
        let mut s = st.lock().unwrap();
        for (k, r) in recs.iter().enumerate() {
            for (w, v) in r.iter().enumerate() {
                s.words.insert(0x10000 + 4 * (3 * k + w), *v);
            }
        }
    }
    for (n, v) in [(0x2000usize, 3u32), (0x2004, 5), (0x2008, 5), (0x200c, 2), (0x2010, 8), (0x2014, 0)] {
        set(&st, n, v);
    }
    let (d, raw) = t.trace_fetch(&mut hw, None).unwrap();
    assert_eq!((raw.count, raw.depth, raw.state, raw.trig_ptr), (5, 8, 3, 2));
    assert_eq!(d.records.len(), 5);
    assert_eq!(d.records[0].region, "BRAM"); // phys $0FFFC: the vector is in the BRAM
    assert_eq!(d.records[0].text, "RESET vector lo = $00");
    assert_eq!(d.instructions[0].text, "LDA #$41");
    assert_eq!(d.instructions[0].sym.as_deref(), Some("start"));
    let (d, _) = t.trace_fetch(&mut hw, Some(2)).unwrap();
    assert_eq!(d.records.len(), 2);
    let (ins, cycles) = t.where_(&mut hw, 1).unwrap();
    assert_eq!((ins.len(), cycles), (1, 5));
    // a ring of 0 records is not an error
    set(&st, 0x2010, 0);
    assert!(t.trace_fetch(&mut hw, None).unwrap().0.records.is_empty());
}

#[test]
fn the_ram_disk_is_found_through_the_window_and_listed() {
    let img = std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("../../build/flash_data_distro.bin");
    let Ok(flash) = std::fs::read(img) else { return eprintln!("no build/flash_data_distro.bin: skipped") };
    let (mut hw, t, st) = setup();
    let fat = &flash[0x40000..];
    let size = geckos_view::fat::image_size(fat).unwrap();
    // phys $50000 = main RAM offset $40000
    st.lock().unwrap().ram[0x40000..0x40000 + size].copy_from_slice(&fat[..size]);
    let fs = t.fs(&mut hw, "ram").unwrap();
    assert!(fs.ls("/").unwrap().iter().any(|e| e.name.eq_ignore_ascii_case("lsh")));
    assert!(t.disk_image(&mut hw, "flash").is_err(), "the flash is not reachable over PCIe");
    assert!(t.disk_image(&mut hw, "bogus").is_err());
    // a changed disk cannot be written back over PCIe: the error says why, and mtools may not even be installed: either way an Err and no write
    set(&st, 0x1004, 2); // halted
    st.lock().unwrap().writes.clear();
    let r = t.fs_modify(&mut hw, "ram", &["mdel".to_string(), "::/NOSUCH".to_string()]);
    assert!(r.is_err() || matches!(r, Ok(0)));
    assert!(st.lock().unwrap().writes.iter().all(|(off, _)| *off < 0x18000), "nothing written into the window range");
    assert!(t.fs_modify(&mut hw, "flash", &[]).is_err());
}

#[test]
fn the_rom_chain_is_read_from_physical_memory_or_reported_as_unreachable() {
    let (mut hw, t, _st) = setup();
    // the ROM is in the BRAM: not reachable over PCIe, an error (not an empty module list)
    assert!(t.rom_modules(&mut hw).is_err());
    assert!(t.flash_boot_table(&mut hw).is_err());
}
