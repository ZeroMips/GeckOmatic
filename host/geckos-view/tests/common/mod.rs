// SPDX-License-Identifier: BSD-2-Clause
// Copyright (c) 2026 Dirk Eibach
//
// A fake BAR0 for the Target and bus scope tests: CSR words, a DDR3 behind the window, a trace buffer in BAR0.
#![allow(dead_code)]

use geckos_view::bar::Bar;
use geckos_view::layout::Layout;
use geckos_view::pipeline::Hw;
use geckos_view::regs::Regs;
use geckos_view::symbols::Symbols;
use geckos_view::target::Target;
use std::collections::HashMap;
use std::sync::{Arc, Mutex};

pub const CSV: &str = "\
csr_base,cpu_ctrl,0x00001000,,
csr_register,cpu_ctrl_control,0x00001000,1,rw
csr_register,cpu_ctrl_status,0x00001004,1,ro
csr_register,cpu_ctrl_step,0x00001008,1,rw
csr_register,cpu_ctrl_mmu_map0,0x0000100c,1,ro
csr_register,cpu_ctrl_mmu_map1,0x00001010,1,ro
csr_register,cpu_ctrl_mmu_map2,0x00001014,1,ro
csr_register,cpu_ctrl_mmu_map3,0x00001018,1,ro
csr_register,uart_rxtx,0x00000800,1,rw
csr_register,barwin_page,0x00001800,1,rw
csr_register,bustrace_status,0x00002000,1,ro
csr_register,bustrace_count,0x00002004,1,ro
csr_register,bustrace_wr_ptr,0x00002008,1,ro
csr_register,bustrace_trig_ptr,0x0000200c,1,ro
csr_register,bustrace_depth,0x00002010,1,ro
csr_register,bustrace_lost,0x00002014,1,ro
csr_register,bustrace_arm,0x00002018,1,rw
csr_register,bustrace_stop,0x0000201c,1,rw
csr_register,bustrace_control,0x00002020,1,rw
csr_register,bustrace_adr_mask,0x00002024,1,rw
csr_register,bustrace_adr_value,0x00002028,1,rw
csr_register,bustrace_data_mask,0x0000202c,1,rw
csr_register,bustrace_data_value,0x00002030,1,rw
csr_register,bustrace_flags_mask,0x00002034,1,rw
csr_register,bustrace_flags_value,0x00002038,1,rw
csr_register,bustrace_post_count,0x0000203c,1,rw
memory_region,csr,0x00000000,65536,io
memory_region,bustrace,0x00010000,16384,cached
memory_region,barwin,0x00018000,32768,cached
memory_region,main_ram,0x40000000,1048576,cached
memory_region,bram6502,0x01000000,65536,cached
memory_region,spiflash,0x10000000,16777216,cached
";

pub const RAM_SIZE: usize = 1 << 20;

#[derive(Default)]
pub struct State {
    pub words: HashMap<usize, u32>,
    pub ram: Vec<u8>,
    pub writes: Vec<(usize, u32)>,
}

#[derive(Clone)]
struct FakeBar(Arc<Mutex<State>>);

const PAGE_REG: usize = 0x1800;

impl Bar for FakeBar {
    fn read32(&mut self, off: usize) -> u32 {
        let s = self.0.lock().unwrap();
        if off >= 0x18000 {
            let page = *s.words.get(&PAGE_REG).unwrap_or(&0) as usize;
            let a = page * 0x8000 + (off - 0x18000);
            return u32::from_le_bytes(s.ram[a..a + 4].try_into().unwrap());
        }
        *s.words.get(&off).unwrap_or(&0)
    }
    fn write32(&mut self, off: usize, v: u32) {
        let mut s = self.0.lock().unwrap();
        s.writes.push((off, v));
        s.words.insert(off, v);
    }
}

pub fn setup() -> (Hw, Target, Arc<Mutex<State>>) {
    let layout = Layout::parse(CSV).unwrap();
    let st = Arc::new(Mutex::new(State { ram: vec![0; RAM_SIZE], ..Default::default() }));
    let regs = Regs::new(Box::new(FakeBar(st.clone())), layout.clone());
    let target = Target::new(&layout, Symbols::from_items(vec![(0x8000, "start".into()), (0x8010, "loop".into())]), 0x50, false);
    (Hw::new(regs, None), target, st)
}

pub fn set(st: &Arc<Mutex<State>>, off: usize, v: u32) {
    st.lock().unwrap().words.insert(off, v);
}
