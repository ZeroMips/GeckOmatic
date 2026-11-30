// SPDX-License-Identifier: BSD-2-Clause
// Copyright (c) 2026 Dirk Eibach
//
//! Decoder for the 6502 bus trace (gateware/bus_trace.py; record format in gateware/bus_trace_fmt.py): records -> readable events. Port of tools/busdecode.py
//! (the Python tests' golden outputs are compared in tests/busdecode_golden.rs). What it does:
//!
//!   - classifies every cycle: BRAM / main RAM / flash window / Ethernet buffers / CSR slot / local register / MMU register / vector
//!   - names the LiteX CSRs (from csr.csv) and assembles the 32-bit accesses the bridge makes from 6502 byte accesses: a read of byte 0 reads the word, a write of
//!     byte 3 commits the bytes written before (gateware/csr_window.py)
//!   - tracks the MMU registers and reconstructs the UART output
//!   - follows the instruction stream and disassembles it (NMOS 6502, CMOS with cmos = true). With the SYNC bit of the W65C02S the instruction boundaries are exact;
//!     the soft core has no SYNC: then the follower syncs on the reset/interrupt vector reads and follows operand fetches (a heuristic: marked `exact: false`)

use crate::layout::Layout;
use crate::symbols::Symbols;
use serde::Serialize;
use std::collections::{BTreeMap, HashMap, HashSet};
use utoipa::ToSchema;

/// CPU address of CSR slot 0: the I/O window starts here.
pub const IO_BASE: u32 = 0xE800;
/// Bytes per 6502 CSR slot.
pub const SLOT: u32 = 0x80;
/// Bytes per LiteX CSR page (the 6502 slot is a 128 byte view of one).
pub const PAGE: u32 = 0x800;
/// CSR slots in the I/O window (slot 15 is the local registers).
pub const N_SLOTS: u32 = 15;

// Trace record format (gateware/bus_trace_fmt.py) -----------------------------------------------------

/// 32-bit words per trace record.
pub const WORDS_PER_RECORD: usize = 3;
/// Trigger state: idle.
pub const S_IDLE: u32 = 0;
/// Trigger state: armed, waiting for the trigger.
pub const S_ARMED: u32 = 1;
/// Trigger state: triggered, recording the post-trigger cycles.
pub const S_POST: u32 = 2;
/// Trigger state: the capture is done.
pub const S_DONE: u32 = 3;
/// Names of the trigger states, by number.
pub const STATE_NAMES: [&str; 4] = ["idle", "armed", "post-trigger", "done"];

/// One bus cycle of the 6502 as stored in the trace buffer, plus what the decoder worked out about it.
#[derive(Clone, Debug, Default, Serialize, ToSchema)]
pub struct Rec {
    /// sys clock counter when the cycle completed.
    pub ts: u32,
    /// CPU address.
    pub adr: u32,
    /// Data byte: written by the CPU, or read data returned to it.
    pub data: u32,
    /// 1 for a write cycle.
    pub we: u8,
    /// 1 for an opcode fetch (the real W65C02S has the SYNC pin; the soft core does not: always 0).
    pub sync: u8,
    /// IRQ line at the end of the cycle.
    pub irq: u8,
    /// NMI line.
    pub nmi: u8,
    /// CPU in reset.
    pub rst: u8,
    /// The address is in the I/O window ($E800-$EFFF): `phys` is not valid.
    pub io: u8,
    /// 20-bit physical address (MMU output), valid when `io` is 0.
    pub phys: u32,
    /// sys clocks since the previous record (saturates at 255).
    pub dt: u32,
    // filled in by the decoder
    /// Index in the decoded list (set by the decoder).
    pub i: usize,
    /// Time in sys clocks since the first record.
    pub t: u64,
    /// Memory region: `BRAM`, `RAM`, `ETH`, `FLASH`, `MMU`, `LOCAL` or `CSR:<module>`.
    pub region: String,
    /// What the decoder makes of the cycle (instruction text, CSR access, vector, MMU write).
    pub text: String,
    /// Role in the instruction stream: `op`, `arg`, `vec`, `dummy` or `data`.
    pub role: String,
    /// Index of the instruction that starts at this cycle.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub insn: Option<usize>,
    /// Index of the instruction this cycle belongs to (not its first cycle).
    #[serde(skip_serializing_if = "Option::is_none")]
    pub in_insn: Option<usize>,
}

/// The three words of a record (tests and the replay of saved traces); `flags` is `[we, sync, irq, nmi, rst, io]`.
pub fn pack(ts: u32, adr: u32, data: u32, flags: [u8; 6], phys: u32, dt: u32) -> [u32; 3] {
    let [we, sync, irq, nmi, rst, io] = flags.map(|f| f as u32);
    [
        ts,
        (adr & 0xFFFF) | ((data & 0xFF) << 16) | (we << 24) | (sync << 25) | (irq << 26) | (nmi << 27) | (rst << 28) | (io << 29),
        (phys & 0xFFFFF) | (dt.min(255) << 20),
    ]
}

/// A record from its three words.
pub fn unpack(w0: u32, w1: u32, w2: u32) -> Rec {
    Rec {
        ts: w0,
        adr: w1 & 0xFFFF,
        data: (w1 >> 16) & 0xFF,
        we: ((w1 >> 24) & 1) as u8,
        sync: ((w1 >> 25) & 1) as u8,
        irq: ((w1 >> 26) & 1) as u8,
        nmi: ((w1 >> 27) & 1) as u8,
        rst: ((w1 >> 28) & 1) as u8,
        io: ((w1 >> 29) & 1) as u8,
        phys: w2 & 0xFFFFF,
        dt: (w2 >> 20) & 0xFF,
        ..Rec::default()
    }
}

/// Records oldest first from a ring of `depth` records: `count` valid records were written, `wr_ptr` is the next index.
pub fn order(words: &[u32], count: u32, wr_ptr: u32, depth: u32) -> Vec<Rec> {
    if depth == 0 {
        return Vec::new();
    }
    let n = count.min(depth);
    let start = (wr_ptr + depth - n % depth) % depth;
    (0..n)
        .map(|k| {
            let r = ((start + k) % depth) as usize;
            unpack(words[WORDS_PER_RECORD * r], words[WORDS_PER_RECORD * r + 1], words[WORDS_PER_RECORD * r + 2])
        })
        .collect()
}

// 6502 opcode table ---------------------------------------------------------------------------------

/// Opcode table: opcode to (mnemonic, addressing mode).
pub type Table = HashMap<u8, (String, &'static str)>;

/// length of an instruction of this mode
pub fn op_length(mode: &str) -> usize {
    match mode {
        "imp" | "acc" => 1,
        "imm" | "zp" | "zpx" | "zpy" | "izx" | "izy" | "rel" | "izp" => 2,
        _ => 3, // abs abx aby ind iax zpr
    }
}

/// The 6502 opcode table (NMOS), plus the 65C02 additions with `cmos`.
pub fn build_table(cmos: bool) -> Table {
    let mut t: Table = HashMap::new();
    let mut put = |code: usize, op: &str, mode: &'static str| {
        t.insert(code as u8, (op.to_string(), mode));
    };
    // cc = 01: ORA AND EOR ADC STA LDA CMP SBC
    let ops1 = ["ORA", "AND", "EOR", "ADC", "STA", "LDA", "CMP", "SBC"];
    let m1 = ["izx", "zp", "imm", "abs", "izy", "zpx", "aby", "abx"];
    for (a, op) in ops1.iter().enumerate() {
        for (b, m) in m1.iter().enumerate() {
            if *op == "STA" && *m == "imm" {
                continue;
            }
            put((a << 5) | (b << 2) | 1, op, m);
        }
    }
    // cc = 10: ASL ROL LSR ROR STX LDX DEC INC
    let ops2 = ["ASL", "ROL", "LSR", "ROR", "STX", "LDX", "DEC", "INC"];
    let m2: [Option<&'static str>; 8] = [Some("imm"), Some("zp"), Some("acc"), Some("abs"), None, Some("zpx"), None, Some("abx")];
    for (a, op) in ops2.iter().enumerate() {
        for (b, m) in m2.iter().enumerate() {
            let Some(mut m) = *m else { continue };
            let code = (a << 5) | (b << 2) | 2;
            if *op == "STX" || *op == "LDX" {
                m = match m {
                    "zpx" => "zpy",
                    "abx" => "aby",
                    o => o,
                };
                if b == 2 || (*op == "STX" && (b == 0 || b == 7)) {
                    continue; // TXA/TAX handled below; STX has no immediate and no abs,Y
                }
                if *op == "LDX" && b == 0 {
                    m = "imm";
                }
            } else if *op == "DEC" || *op == "INC" {
                if b == 0 || b == 2 {
                    continue; // DEX/NOP below
                }
            } else if b == 0 {
                continue; // no immediate for the shifts
            }
            put(code, op, m);
        }
    }
    // cc = 00: BIT JMP JMP(ind) STY LDY CPY CPX
    for (code, op, m) in [
        (0x24, "BIT", "zp"),
        (0x2C, "BIT", "abs"),
        (0x4C, "JMP", "abs"),
        (0x6C, "JMP", "ind"),
        (0x84, "STY", "zp"),
        (0x8C, "STY", "abs"),
        (0x94, "STY", "zpx"),
        (0xA0, "LDY", "imm"),
        (0xA4, "LDY", "zp"),
        (0xAC, "LDY", "abs"),
        (0xB4, "LDY", "zpx"),
        (0xBC, "LDY", "abx"),
        (0xC0, "CPY", "imm"),
        (0xC4, "CPY", "zp"),
        (0xCC, "CPY", "abs"),
        (0xE0, "CPX", "imm"),
        (0xE4, "CPX", "zp"),
        (0xEC, "CPX", "abs"),
    ] {
        put(code, op, m);
    }
    for (i, op) in ["BPL", "BMI", "BVC", "BVS", "BCC", "BCS", "BNE", "BEQ"].iter().enumerate() {
        put((i << 5) | 0x10, op, "rel");
    }
    for (code, op) in [
        (0x00, "BRK"),
        (0x40, "RTI"),
        (0x60, "RTS"),
        (0x08, "PHP"),
        (0x28, "PLP"),
        (0x48, "PHA"),
        (0x68, "PLA"),
        (0x88, "DEY"),
        (0xA8, "TAY"),
        (0xC8, "INY"),
        (0xE8, "INX"),
        (0x18, "CLC"),
        (0x38, "SEC"),
        (0x58, "CLI"),
        (0x78, "SEI"),
        (0x98, "TYA"),
        (0xB8, "CLV"),
        (0xD8, "CLD"),
        (0xF8, "SED"),
        (0x8A, "TXA"),
        (0x9A, "TXS"),
        (0xAA, "TAX"),
        (0xBA, "TSX"),
        (0xCA, "DEX"),
        (0xEA, "NOP"),
    ] {
        put(code, op, "imp");
    }
    put(0x20, "JSR", "abs");
    if cmos {
        for (code, op, m) in [
            (0x80, "BRA", "rel"),
            (0x64, "STZ", "zp"),
            (0x74, "STZ", "zpx"),
            (0x9C, "STZ", "abs"),
            (0x9E, "STZ", "abx"),
            (0xDA, "PHX", "imp"),
            (0x5A, "PHY", "imp"),
            (0xFA, "PLX", "imp"),
            (0x7A, "PLY", "imp"),
            (0x1A, "INC", "acc"),
            (0x3A, "DEC", "acc"),
            (0x04, "TSB", "zp"),
            (0x0C, "TSB", "abs"),
            (0x14, "TRB", "zp"),
            (0x1C, "TRB", "abs"),
            (0x7C, "JMP", "iax"),
            (0x89, "BIT", "imm"),
            (0x34, "BIT", "zpx"),
            (0x3C, "BIT", "abx"),
            (0xCB, "WAI", "imp"),
            (0xDB, "STP", "imp"),
        ] {
            put(code, op, m);
        }
        for (hi, op) in [(0x1, "ORA"), (0x3, "AND"), (0x5, "EOR"), (0x7, "ADC"), (0x9, "STA"), (0xB, "LDA"), (0xD, "CMP"), (0xF, "SBC")] {
            put((hi << 4) | 0x2, op, "izp");
        }
        for n in 0..8usize {
            put((n << 4) | 0x07, &format!("RMB{n}"), "zp");
            put(0x80 | (n << 4) | 0x07, &format!("SMB{n}"), "zp");
            put((n << 4) | 0x0F, &format!("BBR{n}"), "zpr");
            put(0x80 | (n << 4) | 0x0F, &format!("BBS{n}"), "zpr");
        }
    }
    t
}

fn signed(b: u8) -> i32 {
    if b > 127 {
        b as i32 - 256
    } else {
        b as i32
    }
}

/// `b` = the instruction bytes (opcode first). The text, or `.byte` for unknown opcodes.
pub fn disassemble(table: &Table, pc: u32, b: &[u8]) -> String {
    let Some((op, mode)) = table.get(&b[0]) else { return format!(".byte ${:02X}", b[0]) };
    let mut args = b[1..].to_vec();
    args.extend([0, 0]);
    let (a0, a1) = (args[0], args[1]);
    let rel = format!("${:04X}", (pc as i32 + 2 + signed(a0)) & 0xFFFF);
    let rel2 = format!("${:04X}", (pc as i32 + 3 + signed(args[1])) & 0xFFFF);
    let operand = match *mode {
        "imp" => String::new(),
        "acc" => "A".into(),
        "imm" => format!("#${a0:02X}"),
        "zp" => format!("${a0:02X}"),
        "zpx" => format!("${a0:02X},X"),
        "zpy" => format!("${a0:02X},Y"),
        "abs" => format!("${a1:02X}{a0:02X}"),
        "abx" => format!("${a1:02X}{a0:02X},X"),
        "aby" => format!("${a1:02X}{a0:02X},Y"),
        "ind" => format!("(${a1:02X}{a0:02X})"),
        "izx" => format!("(${a0:02X},X)"),
        "izy" => format!("(${a0:02X}),Y"),
        "rel" => rel,
        "izp" => format!("(${a0:02X})"),
        "iax" => format!("(${a1:02X}{a0:02X},X)"),
        _ => format!("${a0:02X},{rel2}"), // zpr
    };
    format!("{op} {operand}").trim().to_string()
}

// Decoder -------------------------------------------------------------------------------------------

/// An instruction the decoder followed in the trace.
#[derive(Clone, Debug)]
pub struct Insn {
    /// CPU address of the opcode.
    pub pc: u32,
    /// Opcode and operand bytes seen.
    pub bytes: Vec<u8>,
    need: usize,
    /// Index of the record with the opcode fetch.
    pub first: usize,
    /// Indices of all records that belong to it.
    pub cycles: Vec<usize>,
    /// Boundaries known from the SYNC pin (true) or found heuristically (false).
    pub exact: bool,
    pulls: u32,
    dreads: u32,
    /// Disassembly.
    pub text: String,
    /// `label+offset` of `pc` if a label is within 0x200 bytes below it.
    pub sym: Option<String>,
}

/// A 32-bit CSR access reassembled from the 6502's byte accesses (the bridge reads a word at byte 0 and commits a write at byte 3).
#[derive(Clone, Debug, Serialize, ToSchema)]
pub struct CsrEvent {
    /// Index of the record that started the access.
    pub i: usize,
    /// Time in sys clocks since the first record.
    pub t: u64,
    /// CSR name from csr.csv (or `slotN+0xOFF` if unknown).
    pub name: String,
    /// Write (true) or read (false).
    pub write: bool,
    /// The 32-bit value: complete for writes, accumulated byte by byte for reads (absent until the first read byte arrives).
    #[serde(skip_serializing_if = "Option::is_none")]
    pub value: Option<u64>,
    /// Bytes of a read seen so far, by byte lane.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub bytes: Option<BTreeMap<u32, u32>>,
}

/// Counters over a decoded trace.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, ToSchema)]
pub struct TraceStats {
    /// Number of records.
    pub cycles: usize,
    /// Cycles in the I/O window ($E800-$EFFF).
    pub io: usize,
    /// Write cycles.
    pub writes: usize,
    /// Instructions the follower found.
    pub instructions: usize,
    /// Cycles with the IRQ line asserted.
    pub irq_cycles: usize,
}

/// A write to an MMU register: (record index, register 0-15, value).
pub type MmuWrite = (usize, u32, u32);

/// A trace after decoding.
pub struct Decoded {
    /// The records, oldest first, annotated (region, text, role, instruction membership).
    pub records: Vec<Rec>,
    /// The instructions found in the stream.
    pub instructions: Vec<Insn>,
    /// What the 6502 wrote to a (non-crossover) UART, as text.
    pub console: String,
    /// CSR accesses, in order.
    pub csr_events: Vec<CsrEvent>,
    /// MMU register writes: (record index, MMU register 0-15, value).
    pub mmu_log: Vec<MmuWrite>,
    /// Counters.
    pub stats: TraceStats,
}

/// The trace decoder: classifies cycles, names CSR accesses, tracks the MMU, follows and disassembles the instruction stream.
pub struct Decoder {
    table: Table,
    labels: Symbols,
    csr_names: HashMap<(u32, u32), String>,
    slot_names: HashMap<u32, String>,
    has_layout: bool,
    eth: bool,
}

struct Follower<'a> {
    table: &'a Table,
    labels: &'a Symbols,
    insns: Vec<Insn>,
    cur: Option<Insn>,
}

impl Follower<'_> {
    fn close(&mut self) {
        if let Some(mut c) = self.cur.take() {
            c.text = disassemble(self.table, c.pc, &c.bytes);
            c.sym = self.labels.name(c.pc, 0x200);
            self.insns.push(c);
        }
    }

    fn begin(&mut self, r: &mut Rec, exact: bool) {
        self.close();
        let need = self.table.get(&(r.data as u8)).map_or(1, |(_, m)| op_length(m));
        self.cur = Some(Insn {
            pc: r.adr,
            bytes: vec![r.data as u8],
            need,
            first: r.i,
            cycles: vec![r.i],
            exact,
            pulls: 0,
            dreads: 0,
            text: String::new(),
            sym: None,
        });
        r.role = "op".into();
    }

    /// The possible addresses of the next opcode, or None if the successor is unknown.
    fn candidates(&self, c: &Insn) -> Option<Vec<u32>> {
        let Some((op, mode)) = self.table.get(&c.bytes[0]) else { return Some(vec![c.pc + 1]) };
        let mut b = c.bytes.clone();
        b.extend([0, 0]);
        let pc = c.pc as i32;
        if *mode == "rel" && op != "BRA" {
            let off = signed(b[1]);
            let (x, y) = (((pc + 2) & 0xFFFF) as u32, ((pc + 2 + off) & 0xFFFF) as u32);
            return Some(if x == y { vec![x] } else { vec![x, y] });
        }
        if op == "BRA" {
            return Some(vec![((pc + 2 + signed(b[1])) & 0xFFFF) as u32]);
        }
        if (op == "JMP" || op == "JSR") && *mode == "abs" {
            return Some(vec![b[1] as u32 | (b[2] as u32) << 8]);
        }
        if op == "RTS" || op == "RTI" || op == "BRK" || op == "JMP" {
            return None; // unknown successor
        }
        Some(vec![(c.pc + c.need as u32) & 0xFFFF])
    }
}

impl Decoder {
    /// A decoder. `layout` names the CSRs and their modules, `labels` the code symbols, `cmos` selects the W65C02S opcodes, `eth` marks blocks $EE-$EF as the Ethernet buffers.
    pub fn new(layout: Option<&Layout>, labels: Symbols, cmos: bool, eth: bool) -> Decoder {
        let mut csr_names = HashMap::new();
        let mut slot_names = HashMap::new();
        if let Some(l) = layout {
            let mut regs: Vec<_> = l.registers.iter().collect();
            regs.sort_by_key(|(n, r)| (r.addr, n.to_string()));
            for (name, r) in regs {
                let rel = r.addr.saturating_sub(l.csr_origin) as u32;
                let (page, off) = (rel / PAGE, rel % PAGE);
                if r.addr >= l.csr_origin && page < N_SLOTS {
                    for w in 0..r.nwords as u32 {
                        csr_names.entry((page, off + 4 * w)).or_insert_with(|| if r.nwords == 1 { name.clone() } else { format!("{name}[{w}]") });
                    }
                }
            }
            for (bank, addr) in &l.banks {
                slot_names.insert(((*addr - l.csr_origin) / PAGE as u64) as u32, bank.clone());
            }
        }
        Decoder { table: build_table(cmos), labels, csr_names, slot_names, has_layout: layout.is_some(), eth }
    }

    /// The memory region of a cycle.
    pub fn region(&self, r: &Rec) -> String {
        self.region_of(r.adr, r.io != 0, r.phys)
    }

    fn region_of(&self, a: u32, io: bool, phys: u32) -> String {
        if io {
            if a >= 0xEFF0 {
                return "MMU".into();
            }
            if a >= 0xEF80 {
                return "LOCAL".into();
            }
            let slot = (a - IO_BASE) / SLOT;
            return format!("CSR:{}", if self.has_layout { self.slot_names.get(&slot).cloned().unwrap_or_else(|| slot.to_string()) } else { slot.to_string() });
        }
        let blk = phys >> 12;
        if blk < 0x10 {
            "BRAM"
        } else if self.eth && (0xEE..0xF0).contains(&blk) {
            "ETH"
        } else if blk < 0xF0 {
            "RAM"
        } else {
            "FLASH"
        }
        .into()
    }

    /// Records (oldest first) -> annotated records, instructions, console text, CSR events, MMU writes, statistics.
    pub fn decode(&self, records: &[Rec]) -> Decoded {
        let mut recs: Vec<Rec> = records.to_vec();
        // time axis
        let (mut t, mut prev): (u64, Option<u32>) = (0, None);
        for r in recs.iter_mut() {
            if let Some(p) = prev {
                t += r.ts.wrapping_sub(p) as u64;
            }
            prev = Some(r.ts);
            r.t = t;
        }
        let mut wlat: [Option<u32>; 3] = [None; 3];
        let mut pending_read: Option<usize> = None; // index into csr_events
        let mut console: Vec<u32> = Vec::new();
        let mut csr_events: Vec<CsrEvent> = Vec::new();
        let mut mmu_log: Vec<MmuWrite> = Vec::new();
        for (i, r) in recs.iter_mut().enumerate() {
            r.i = i;
            r.region = self.region_of(r.adr, r.io != 0, r.phys);
            r.text.clear();
            let (a, d, we, t) = (r.adr, r.data, r.we != 0, r.t);
            if r.io != 0 && a < 0xEF80 {
                let (slot, off) = ((a - IO_BASE) / SLOT, (a - IO_BASE) % SLOT);
                let (word, lane) = (off & !3, off & 3);
                let name = self.csr_names.get(&(slot, word)).cloned().unwrap_or_else(|| format!("slot{slot}+{word:#04x}"));
                if we {
                    if lane < 3 {
                        wlat[lane as usize] = Some(d);
                    }
                    if lane == 3 {
                        let val = wlat[0].unwrap_or(0) | wlat[1].unwrap_or(0) << 8 | wlat[2].unwrap_or(0) << 16 | d << 24;
                        r.text = format!("{name} := {val:#010x}");
                        csr_events.push(CsrEvent { i, t, name: name.clone(), write: true, value: Some(val as u64), bytes: None });
                        let lower = name.to_lowercase();
                        if lower.ends_with("rxtx") && lower.starts_with("uart") && !lower.contains("xover") {
                            let ch = val & 0xFF;
                            console.push(ch);
                            r.text += &if (32..127).contains(&ch) { format!(" '{}'", ch as u8 as char) } else { format!(" (\\x{ch:02x})") };
                        }
                    } else {
                        r.text = format!("{name}[{lane}] <= {d:#04x} (latch)");
                    }
                } else if lane == 0 {
                    csr_events.push(CsrEvent { i, t, name: name.clone(), write: false, value: None, bytes: Some(BTreeMap::from([(0, d)])) });
                    pending_read = Some(csr_events.len() - 1);
                    r.text = format!("{name} = {d:#04x}..");
                } else if let Some(p) = pending_read.filter(|p| csr_events[*p].name == name) {
                    let ev = &mut csr_events[p];
                    let bytes = ev.bytes.get_or_insert_with(BTreeMap::new);
                    bytes.insert(lane, d);
                    ev.value = Some(bytes.iter().map(|(k, v)| (*v as u64) << (8 * k)).sum());
                    r.text = format!("{name}[{lane}] = {d:#04x} (latch)");
                } else {
                    r.text = format!("{name}[{lane}] = {d:#04x}");
                }
            } else if r.io != 0 && a >= 0xEFF0 {
                let n = a & 0xF;
                if we {
                    r.text = format!("MMU[{n}] := ${d:02X}  (CPU ${:04X}-${:04X} -> phys ${:05X})", n << 12, (n << 12) | 0xFFF, d << 12);
                    mmu_log.push((i, n, d));
                } else {
                    r.text = format!("MMU[{n}] = ${d:02X}");
                }
            } else if r.io != 0 {
                r.text = format!("LOCAL[{:#04x}] {} {d:#04x}", a - 0xEF80, if we { ":=" } else { "=" });
            } else if a >= 0xFFFA {
                r.text = format!(
                    "{} = ${d:02X}",
                    ["NMI vector lo", "NMI vector hi", "RESET vector lo", "RESET vector hi", "IRQ/BRK vector lo", "IRQ/BRK vector hi"][(a - 0xFFFA) as usize]
                );
            }
        }
        let insns = self.follow(&mut recs);
        let stats = TraceStats {
            cycles: recs.len(),
            io: recs.iter().filter(|r| r.io != 0).count(),
            writes: recs.iter().map(|r| r.we as usize).sum(),
            instructions: insns.len(),
            irq_cycles: recs.iter().map(|r| r.irq as usize).sum(),
        };
        let console = console.iter().map(|c| if *c == 10 || *c == 13 || (32..127).contains(c) { *c as u8 as char } else { '.' }).collect();
        Decoded { records: recs, instructions: insns, console, csr_events, mmu_log, stats }
    }

    // Instruction follower ------------------------------------------------------------------------
    fn follow(&self, recs: &mut [Rec]) -> Vec<Insn> {
        let exact = recs.iter().any(|r| r.sync != 0);
        let (mut insns, hits) = self.follow_pass(recs, exact, 0, None);
        let score = |insns: &[Insn], hits: usize| -> i64 {
            // consistent chains score high; an unknown opcode means the alignment is wrong (the trace started inside an instruction)
            let ops: HashSet<u32> = insns.iter().map(|i| i.pc).collect();
            let args: HashSet<u32> = insns.iter().flat_map(|i| (1..i.bytes.len() as u32).map(move |k| (i.pc + k) & 0xFFFF)).collect();
            // ... and so does an address that is an opcode in one place and an operand byte in another
            hits as i64 - 5 * insns.iter().filter(|i| !self.table.contains_key(&i.bytes[0])).count() as i64 - 5 * ops.intersection(&args).count() as i64
        };
        if !exact && insns.len() < 3 && recs.len() > 8 {
            // No vector read to sync on (the capture starts mid-run): try the first plausible fetch addresses as starting points and keep the one whose
            // instruction chain is the most consistent (most instruction starts found at the predicted address).
            let mut best_score = score(&insns, hits);
            let mut best_start = None;
            let starts: Vec<usize> =
                recs.iter().take(48).enumerate().filter(|(_, r)| r.we == 0 && r.io == 0 && r.adr < 0xFFFA).map(|(i, _)| i).take(48).collect();
            for start in starts {
                let expect = recs[start].adr;
                let (trial, h) = self.follow_pass(recs, false, start, Some(expect));
                let sc = score(&trial, h);
                if sc > best_score {
                    best_score = sc;
                    best_start = Some(start);
                }
            }
            if let Some(start) = best_start {
                let expect = recs[start].adr;
                insns = self.follow_pass(recs, false, start, Some(expect)).0;
            } else {
                // the last trial left its marks in the records: run the first pass again like Python's `best = (insns, hits)` (whose marks were overwritten too)
                insns = self.follow_pass(recs, exact, 0, None).0;
            }
        }
        // annotate records with the instruction text at its opcode cycle
        for (n, ins) in insns.iter().enumerate() {
            recs[ins.first].insn = Some(n);
            recs[ins.first].text = ins.sym.as_ref().map(|s| format!("{s}: ")).unwrap_or_default() + &ins.text;
            for c in &ins.cycles[1..] {
                if recs[*c].in_insn.is_none() {
                    recs[*c].in_insn = Some(n);
                }
            }
        }
        insns
    }

    /// Follows the instruction stream from record `start`; `expect` = address of the first opcode (heuristic mode), None = wait for a vector read.
    /// Returns (instructions, hits): hits = instruction starts found where they were predicted.
    fn follow_pass(&self, recs: &mut [Rec], exact: bool, start: usize, mut expect: Option<u32>) -> (Vec<Insn>, usize) {
        let mut hits = 0usize;
        for r in recs.iter_mut() {
            r.insn = None;
            r.in_insn = None;
            r.role = "data".into();
        }
        let mut f = Follower { table: &self.table, labels: &self.labels, insns: Vec::new(), cur: None };
        let mut vec: HashMap<u32, u32> = HashMap::new(); // pending vector bytes
        for idx in start..recs.len() {
            let a = recs[idx].adr;
            let next = recs.get(idx + 1).map(|n| (n.we != 0, n.adr));
            let (is_read, io, sync, data, i) = (recs[idx].we == 0, recs[idx].io != 0, recs[idx].sync != 0, recs[idx].data, recs[idx].i);
            // a read repeated at the same address in the next cycle: the first one is the dummy read of an implied-mode instruction
            let dummy = matches!(next, Some((nwe, nadr)) if !nwe && nadr == a) && is_read;
            // vectors: a pair of reads of an interrupt vector syncs the follower to its target
            if is_read && a >= 0xFFFA && !io {
                vec.insert(a & 1, data);
                if vec.len() == 2 && (a & 1) != 0 {
                    f.close();
                    expect = Some(vec[&0] | (vec[&1] << 8));
                    vec.clear();
                }
                recs[idx].role = "vec".into();
                continue;
            }
            if exact {
                if sync && is_read {
                    f.begin(&mut recs[idx], true);
                    continue;
                }
                if let Some(c) = f.cur.as_mut() {
                    if is_read && c.bytes.len() < c.need && a == c.pc + c.bytes.len() as u32 {
                        c.bytes.push(data as u8);
                        c.cycles.push(i);
                        recs[idx].role = "arg".into();
                        continue;
                    }
                    c.cycles.push(i);
                }
                continue;
            }
            // heuristic mode
            if let Some(c) = f.cur.as_mut() {
                if is_read && c.bytes.len() < c.need && a == c.pc + c.bytes.len() as u32 {
                    c.bytes.push(data as u8);
                    c.cycles.push(i);
                    recs[idx].role = "arg".into();
                    continue;
                }
            }
            if is_read && !io && dummy {
                recs[idx].role = "dummy".into();
                if let Some(c) = f.cur.as_mut() {
                    c.cycles.push(i);
                }
                continue;
            }
            if is_read && !io {
                match f.cur.as_ref() {
                    None => {
                        if expect == Some(a) {
                            f.begin(&mut recs[idx], false);
                            expect = None;
                            hits += 1;
                            continue;
                        }
                    }
                    Some(c) => {
                        if c.bytes.len() >= c.need {
                            let cands = f.candidates(c);
                            let nxt;
                            match &cands {
                                Some(cs) => {
                                    let mut n = cs.contains(&a);
                                    // a taken branch reads the fall-through opcode once as a dummy, then fetches the target
                                    if n && cs.len() == 2
                                        && matches!(next, Some((nwe, nadr)) if !nwe && a == (c.pc + 2) & 0xFFFF && cs.contains(&nadr) && nadr != a)
                                    {
                                        n = false;
                                        recs[idx].role = "dummy".into();
                                    }
                                    nxt = n;
                                }
                                None => {
                                    // successor unknown (RTS/RTI/BRK/JMP indirect): wait for the stack pulls / pointer reads, then the next read outside zero
                                    // page, stack and I/O is the new opcode
                                    let op = self.table.get(&c.bytes[0]).map(|(o, _)| o.as_str()).unwrap_or("");
                                    let need_pulls = match op {
                                        "RTS" => 2,
                                        "RTI" => 3,
                                        _ => 0,
                                    };
                                    let ready = c.pulls >= need_pulls && (op != "JMP" || c.dreads >= 2);
                                    nxt = ready && a >= 0x200 && !(0xE800..0xF000).contains(&a);
                                }
                            }
                            if nxt {
                                f.begin(&mut recs[idx], false);
                                if cands.is_some() {
                                    hits += 1;
                                }
                                continue;
                            }
                        }
                    }
                }
            }
            if let Some(c) = f.cur.as_mut() {
                c.cycles.push(i);
                if is_read {
                    c.dreads += 1;
                    if (0x100..0x200).contains(&a) {
                        c.pulls += 1;
                    }
                }
            }
        }
        f.close();
        (f.insns, hits)
    }
}
