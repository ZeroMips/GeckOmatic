// SPDX-License-Identifier: BSD-2-Clause
// Copyright (c) 2026 Dirk Eibach
//
//! The bus scope: a web UI for the 6502 bus trace (a logic analyzer: arm a trigger, fetch the trace buffer, decode and browse it) and the debugger views of the
//! target (memory spaces with the MMU, CSRs, CPU control, ROM modules, FAT disk, symbols, console, screen). Replaces `tools/busscope.py`.
//!
//! The page is served at `/scope` (the page of `tools/busscope_ui.html` with its paths moved) and its API lives below `/scope/api`. Every route is a thin handler
//! over a typed method of [`ScopeState`]; all hardware access goes through the shared [`Hw`] and the [`Target`] of `target.rs`, so the scope, the screen pipeline
//! and the rest of the API never fight over the DDR3 window's page register. Errors are `{"error": "..."}` with status 500, like the Python tool's.
//!
//! The routes are documented for OpenAPI (`#[utoipa::path]`); see `api.rs` for the document and the Swagger UI.

use crate::api::{ErrorBody, OkBody};
use crate::busdecode::{self, CsrEvent, Rec, TraceStats, STATE_NAMES};
use crate::console::ConsoleHub;
use crate::fat::{BootEntry, DirEntry, RomModule};
use crate::pipeline::{Hw, SRC_AUTO};
use crate::target::{CpuStatus, Target, TraceRaw, TriggerCfg};
use actix_web::{web, HttpResponse};
use anyhow::{anyhow, bail, Result};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::collections::BTreeMap;
use std::sync::{Arc, Mutex};
use utoipa::{IntoParams, ToSchema};

/// The scope's page (tools/busscope_ui.html); its absolute `/api/` paths are rewritten to `/scope/api/` when it is served.
pub const SCOPE_HTML: &str = include_str!("../static/busscope.html");

/// State of the bus scope, shared by its routes.
pub struct ScopeState {
    /// The card (shared with the screen pipeline and the main API).
    pub hw: Arc<Mutex<Hw>>,
    /// Address spaces, CPU control and trace access.
    pub target: Target,
    /// The crossover UART, if the bitstream has one.
    pub console: Option<Arc<ConsoleHub>>,
    /// The decoder knows the W65C02S opcodes.
    pub cmos: bool,
    /// Number of code labels loaded.
    pub labels: usize,
    /// The trace buffer last fetched or loaded (the UI decodes it again without fetching).
    last_raw: Mutex<Option<TraceRaw>>,
    /// The console output seen so far (the last 20000 characters).
    console_text: Mutex<String>,
    /// Console output not yet handed to the UI.
    console_rx: Mutex<Option<tokio::sync::broadcast::Receiver<Arc<Vec<u8>>>>>,
}

// Request and response bodies ----------------------------------------------------------------------------

/// What the scope is connected to.
#[derive(Serialize, ToSchema)]
pub struct ScopeInfo {
    /// A live card (always true here; the Python tool also had a replay mode).
    pub live: bool,
    /// The decoder knows the W65C02S opcodes (`--cmos`).
    pub cmos: bool,
    /// Number of code labels loaded (`--labels`).
    pub labels: usize,
    /// The CSR list is available.
    pub csr: bool,
    /// The target views (memory, CPU, ...) are available.
    pub target: bool,
}

/// The trace unit's registers.
#[derive(Serialize, ToSchema)]
pub struct TraceStatus {
    /// 0 idle, 1 armed, 2 post-trigger, 3 done.
    pub state: u32,
    /// Records written since arming.
    pub count: u32,
    /// Next record index.
    pub wr_ptr: u32,
    /// Trigger record index.
    pub trig_ptr: u32,
    /// Ring size in records.
    pub depth: u32,
    /// Records lost to overruns.
    pub lost: u32,
    /// sys clock counter.
    pub timestamp: u32,
    /// Raw `cpu_ctrl_status`.
    pub cpu_status: u32,
    /// Name of `state`.
    pub state_name: &'static str,
}

/// An instruction found in the trace.
#[derive(Serialize, ToSchema)]
pub struct InsnView {
    /// Address of the opcode.
    pub pc: u32,
    /// Opcode and operand bytes.
    pub bytes: Vec<u8>,
    /// Disassembly.
    pub text: String,
    /// `label+offset` of the address, if a label is near.
    pub sym: Option<String>,
    /// Index of the record with the opcode fetch.
    pub first: usize,
    /// Bus cycles the instruction took.
    pub ncycles: usize,
    /// The boundaries come from the SYNC pin (true) or from the follower's heuristic (false).
    pub exact: bool,
}

/// Facts about the trace buffer that are not in the records.
#[derive(Serialize, ToSchema)]
pub struct TraceMeta {
    /// Ring size in records.
    pub depth: u32,
    /// Records written since arming.
    pub count: u32,
    /// Index of the trigger record in `records`, if it is in the buffer.
    pub trigger_index: Option<u32>,
    /// Trigger state at the time of the fetch.
    pub state: u32,
    /// Records lost to overruns.
    pub lost: u32,
}

/// A decoded trace buffer.
#[derive(Serialize, ToSchema)]
pub struct TraceResponse {
    /// The bus cycles, oldest first.
    pub records: Vec<Rec>,
    /// The instructions the decoder followed.
    pub instructions: Vec<InsnView>,
    /// What the 6502 wrote to a (non-crossover) UART.
    pub console: String,
    /// MMU register writes as `[record index, register, value]`.
    pub mmu_log: Vec<(usize, u32, u32)>,
    /// CSR accesses (at most 2000).
    pub csr_events: Vec<CsrEvent>,
    /// Counters.
    pub stats: TraceStats,
    /// Buffer facts.
    pub meta: TraceMeta,
}

/// The target at a glance.
#[derive(Serialize, ToSchema)]
pub struct TargetInfo {
    /// CPU state.
    pub cpu: CpuStatus,
    /// The 16 MMU entries: physical 4 KB block of each CPU page.
    pub mmu: Vec<u8>,
    /// Memory regions of the SoC as `[origin, size]`.
    pub regions: BTreeMap<String, [u64; 2]>,
    /// CPU address of the ROM module chain.
    pub rom_base: u32,
    /// 4 KB block of the FAT disk image in physical memory.
    pub disk_block: u32,
    /// Number of code labels.
    pub symbols: usize,
}

/// Bytes read from an address space.
#[derive(Serialize, ToSchema)]
pub struct MemResponse {
    /// The space that was read.
    pub space: String,
    /// The (resolved) start address.
    pub addr: u64,
    /// The bytes as lower case hex.
    pub hex: String,
    /// Code labels inside the range (CPU space only), by address.
    pub labels: BTreeMap<String, String>,
}

/// One CSR's value.
#[derive(Serialize, ToSchema)]
pub struct CsrValue {
    /// CSR name.
    pub name: String,
    /// Value of its first word.
    pub value: u32,
}

/// A CSR in the list.
#[derive(Serialize, ToSchema)]
pub struct CsrInfo {
    /// CSR name.
    pub name: String,
    /// Bus address.
    pub addr: u64,
    /// 32-bit words.
    pub words: usize,
    /// `rw` or `ro`.
    pub mode: &'static str,
}

/// All CSRs of the bitstream, by address.
#[derive(Serialize, ToSchema)]
pub struct CsrList {
    /// The CSRs.
    pub csrs: Vec<CsrInfo>,
}

/// Answer of `GET /scope/api/csr`: one value if `name` was given, else the list (documentation only: the handler builds the two directly).
#[derive(Serialize, ToSchema)]
#[serde(untagged)]
pub enum CsrReply {
    /// With `name`.
    Value(CsrValue),
    /// Without.
    List(CsrList),
}

/// ROM modules and the flash boot table.
#[derive(Serialize, ToSchema)]
pub struct RomListing {
    /// The module chain in the ROM at `rom_base`.
    pub modules: Vec<RomModule>,
    /// The flash boot table, if the flash is reachable and has one.
    pub flash: Option<Vec<BootEntry>>,
}

/// Flash bytes.
#[derive(Serialize, ToSchema)]
pub struct FlashRead {
    /// The bytes as lower case hex.
    pub hex: String,
    /// The flash offset.
    pub offset: u64,
}

/// A directory of the FAT disk.
#[derive(Serialize, ToSchema)]
pub struct FsListing {
    /// The path that was listed.
    pub path: String,
    /// Its entries (a single entry for a file).
    pub entries: Vec<DirEntry>,
    /// Volume label.
    pub label: String,
    /// Free space in bytes.
    pub free: usize,
}

/// Result of a change to the disk image.
#[derive(Serialize, ToSchema)]
pub struct FsChange {
    /// Always true.
    pub ok: bool,
    /// 4 KB blocks written.
    pub blocks: usize,
}

/// CPU state with the MMU and the trace unit.
#[derive(Serialize, ToSchema)]
pub struct CpuState {
    /// Control block state.
    #[serde(flatten)]
    pub status: CpuStatus,
    /// The 16 MMU entries.
    pub mmu: Vec<u8>,
    /// Trace unit state (0 idle, 1 armed, 2 post-trigger, 3 done), if the SoC has the unit.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub trace_state: Option<u32>,
    /// A hardware breakpoint halted the CPU.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub break_hit: Option<bool>,
}

/// A bus cycle executed by `step`.
#[derive(Serialize, ToSchema)]
pub struct StepCycle {
    /// Record index.
    pub i: usize,
    /// Time in sys clocks.
    pub t: u64,
    /// CPU address.
    pub adr: u32,
    /// 1 for a write.
    pub we: u8,
    /// Data byte.
    pub data: u32,
    /// Memory region.
    pub region: String,
    /// Decoder annotation.
    pub text: String,
    /// 1 if the address is in the I/O window.
    pub io: u8,
}

/// An instruction in the answer of `where`.
#[derive(Serialize, ToSchema)]
pub struct WhereInsn {
    /// Address of the opcode.
    pub pc: u32,
    /// Opcode and operand bytes.
    pub bytes: Vec<u8>,
    /// Disassembly.
    pub text: String,
    /// `label+offset`.
    pub sym: Option<String>,
    /// SYNC-exact boundaries.
    pub exact: bool,
}

/// Answer of a CPU action.
#[derive(Serialize, ToSchema)]
pub struct CpuActionResult {
    /// The CPU state after the action.
    pub state: CpuState,
    /// `step`: the cycles executed. `where`: the number of cycles in the trace buffer.
    #[serde(skip_serializing_if = "Option::is_none")]
    #[schema(value_type = Option<Object>)]
    pub cycles: Option<Value>,
    /// `where`: the last instructions.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub instructions: Option<Vec<WhereInsn>>,
}

/// Console text.
#[derive(Serialize, ToSchema)]
pub struct ConsoleText {
    /// What arrived since the last request.
    pub new: String,
    /// The last 20000 characters.
    pub text: String,
}

/// Capture state of the Xosera scanout (`scanout_*` CSRs).
#[derive(Serialize, ToSchema)]
pub struct ScreenStatus {
    /// The bitstream has a scanout capture.
    pub available: bool,
    /// A capture is running.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub busy: Option<bool>,
    /// A frame has been captured.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub done: Option<bool>,
    /// The captured frame is bad (a line was lost).
    #[serde(skip_serializing_if = "Option::is_none")]
    pub bad: Option<bool>,
    /// Frame counter.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub frame: Option<u32>,
    /// Pixels captured.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub pixels: Option<u32>,
    /// Pixels per line.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub width: Option<u32>,
    /// Bus address of the frame buffer.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub fb_addr: Option<u32>,
}

/// Query of `GET /scope/api/trace`.
#[derive(Deserialize, IntoParams)]
#[into_params(parameter_in = Query)]
pub struct TraceQuery {
    /// Present: decode the buffer fetched last (or loaded) instead of reading the hardware again.
    pub nofetch: Option<String>,
}

/// Query of `GET /scope/api/mem`.
#[derive(Deserialize, IntoParams)]
#[into_params(parameter_in = Query)]
pub struct MemQuery {
    /// Address space: `cpu` (default), `phys`, `bus` or `flash`.
    pub space: Option<String>,
    /// Start: a number (`0x8000`, `$8000`, decimal), a label, or `label+0x10`.
    pub addr: Option<String>,
    /// Length in bytes, 1 to 65536 (default 256).
    pub len: Option<String>,
    /// `1`: read I/O window pages too (CPU space; CSR reads can have side effects).
    pub io: Option<String>,
}

/// Query of `GET /scope/api/csr`.
#[derive(Deserialize, IntoParams)]
#[into_params(parameter_in = Query)]
pub struct CsrQuery {
    /// A CSR name: its value is returned. Without it the list of all CSRs is.
    pub name: Option<String>,
}

/// Query of `GET /scope/api/rom/get`.
#[derive(Deserialize, IntoParams)]
#[into_params(parameter_in = Query)]
pub struct RomGetQuery {
    /// Module name.
    pub name: String,
}

/// Query of `GET /scope/api/flash/read`.
#[derive(Deserialize, IntoParams)]
#[into_params(parameter_in = Query)]
pub struct FlashQuery {
    /// Flash offset (default 0).
    pub offset: Option<String>,
    /// Length in bytes (default 256).
    pub len: Option<String>,
}

/// Query of the file system routes.
#[derive(Deserialize, IntoParams)]
#[into_params(parameter_in = Query)]
pub struct FsQuery {
    /// Disk source: `ram` (default), `flash`, or `file:PATH`.
    pub src: Option<String>,
    /// Path inside the disk (default `/`).
    pub path: Option<String>,
}

/// Query of `GET /scope/api/symbols`.
#[derive(Deserialize, IntoParams)]
#[into_params(parameter_in = Query)]
pub struct SymbolQuery {
    /// Part of a label name (case-insensitive); at most 50 hits.
    pub q: Option<String>,
}

/// Body of `POST /scope/api/mem`.
#[derive(Deserialize, ToSchema)]
pub struct MemWrite {
    /// Address space: `cpu`, `phys` or `bus`.
    pub space: String,
    /// Start address: a number or a label (text or number).
    #[schema(value_type = String, example = "0x8000")]
    pub addr: Value,
    /// The bytes as hex.
    pub hex: String,
    /// Write although the CPU is running.
    #[serde(default)]
    pub force: bool,
}

/// Body of `POST /scope/api/csr`.
#[derive(Deserialize, ToSchema)]
pub struct CsrWrite {
    /// CSR name.
    pub name: String,
    /// The value: a number, or text such as `"0x10"`.
    #[schema(value_type = String, example = "0x10")]
    pub value: Value,
}

/// Body of `POST /scope/api/cpu`.
#[derive(Deserialize, ToSchema)]
pub struct CpuAction {
    /// `halt`, `resume`, `reset`, `release`, `step`, `break` or `where`.
    pub action: String,
    /// `step`: bus cycles (default 1). `where`: instructions (default 12).
    pub count: Option<u32>,
    /// `break`: the address (number or label).
    #[schema(value_type = Option<String>)]
    pub addr: Option<Value>,
    /// `break`: `x` (default), `r`, `w` or `rw`.
    pub kind: Option<String>,
}

/// Body of `POST /scope/api/console`.
#[derive(Deserialize, ToSchema)]
pub struct ConsoleInput {
    /// Typed text; end a line with `\r`.
    pub text: String,
}

/// Body of `POST /scope/api/fs/rm` and `/fs/mkdir`.
#[derive(Deserialize, ToSchema)]
pub struct PathBody {
    /// Path inside the disk.
    pub path: String,
}

/// Body of `POST /scope/api/screen`.
#[derive(Deserialize, ToSchema)]
pub struct ScreenAction {
    /// `grab` (default) or `clear`.
    pub action: Option<String>,
}

// Implementation ------------------------------------------------------------------------------------------

fn hex(d: &[u8]) -> String {
    d.iter().map(|b| format!("{b:02x}")).collect()
}

fn unhex(s: &str) -> Result<Vec<u8>> {
    if !s.len().is_multiple_of(2) || !s.is_ascii() {
        bail!("hex: an even number of hex digits");
    }
    (0..s.len()).step_by(2).map(|i| u8::from_str_radix(&s[i..i + 2], 16).map_err(|_| anyhow!("hex: bad digits {:?}", &s[i..i + 2]))).collect()
}

/// A JSON number or string as text (the UI sends addresses as strings, values as either).
fn value_text(v: &Value) -> String {
    match v {
        Value::String(s) => s.clone(),
        other => other.to_string(),
    }
}

fn parse_num(s: &str) -> Result<u64> {
    let t = s.trim();
    let r = if let Some(h) = t.strip_prefix("0x").or_else(|| t.strip_prefix("0X")).or_else(|| t.strip_prefix('$')) {
        u64::from_str_radix(h, 16)
    } else {
        t.parse()
    };
    r.map_err(|_| anyhow!("not a number: {s:?}"))
}

/// Bytes with the extra response headers that describe them.
pub type Download = (Vec<u8>, Vec<(&'static str, String)>);

/// A file name safe for a `Content-Disposition` header.
fn sanitize(name: &str) -> String {
    name.chars().filter(|c| c.is_ascii_alphanumeric() || "._-".contains(*c)).take(64).collect()
}

impl ScopeState {
    /// The scope for a card; `console` is the shared crossover UART hub, if the bitstream has one.
    pub fn new(hw: Arc<Mutex<Hw>>, target: Target, console: Option<Arc<ConsoleHub>>, cmos: bool) -> ScopeState {
        let labels = target.symbols.items.len();
        let (text, rx) = match &console {
            Some(c) => {
                let (h, rx) = c.subscribe();
                (String::from_utf8_lossy(&h).into_owned(), Some(rx))
            }
            None => (String::new(), None),
        };
        ScopeState { hw, target, console, cmos, labels, last_raw: Mutex::new(None), console_text: Mutex::new(text), console_rx: Mutex::new(rx) }
    }

    fn lock(&self) -> std::sync::MutexGuard<'_, Hw> {
        self.hw.lock().unwrap()
    }

    /// What the scope is connected to.
    pub fn info(&self) -> ScopeInfo {
        ScopeInfo { live: true, cmos: self.cmos, labels: self.labels, csr: true, target: true }
    }

    /// The trace unit's registers.
    pub fn status(&self) -> Result<TraceStatus> {
        let mut hw = self.lock();
        if !hw.regs.has("bustrace_status") {
            bail!("this SoC has no bus trace unit");
        }
        let r = &mut hw.regs;
        let state = r.read("bustrace_status")? & 3;
        Ok(TraceStatus {
            state,
            count: r.read("bustrace_count")?,
            wr_ptr: r.read("bustrace_wr_ptr")?,
            trig_ptr: r.read("bustrace_trig_ptr")?,
            depth: r.read("bustrace_depth")?,
            lost: r.read("bustrace_lost")?,
            timestamp: r.read("bustrace_timestamp").unwrap_or(0),
            cpu_status: r.read("cpu_ctrl_status")?,
            state_name: STATE_NAMES[state as usize],
        })
    }

    /// Decodes a raw buffer.
    pub fn decode(&self, raw: &TraceRaw) -> TraceResponse {
        let recs = busdecode::order(&raw.words, raw.count, raw.wr_ptr, raw.depth);
        let n = recs.len();
        let d = self.target.decoder.decode(&recs);
        // index of the trigger record in the ordered list
        let mut trigger_index = None;
        if n > 0 && raw.state != busdecode::S_ARMED && raw.state != busdecode::S_IDLE && raw.depth > 0 {
            let start = (raw.wr_ptr + raw.depth - raw.count.min(raw.depth) % raw.depth) % raw.depth;
            let t = (raw.trig_ptr + raw.depth - start) % raw.depth;
            if (t as usize) < n {
                trigger_index = Some(t);
            }
        }
        TraceResponse {
            records: d.records,
            instructions: d
                .instructions
                .iter()
                .map(|i| InsnView {
                    pc: i.pc,
                    bytes: i.bytes.clone(),
                    text: i.text.clone(),
                    sym: i.sym.clone(),
                    first: i.first,
                    ncycles: i.cycles.len(),
                    exact: i.exact,
                })
                .collect(),
            console: d.console,
            mmu_log: d.mmu_log,
            csr_events: d.csr_events.into_iter().take(2000).collect(),
            stats: d.stats,
            meta: TraceMeta { depth: raw.depth, count: raw.count, trigger_index, state: raw.state, lost: raw.lost },
        }
    }

    /// The decoded trace buffer: read from the hardware, or the one fetched/loaded last when `nofetch` is set.
    pub fn trace(&self, nofetch: bool) -> Result<TraceResponse> {
        let cached = if nofetch { self.last_raw.lock().unwrap().clone() } else { None };
        let raw = match cached {
            Some(r) => r,
            None => {
                let r = self.target.trace_raw(&mut self.lock())?;
                *self.last_raw.lock().unwrap() = Some(r.clone());
                r
            }
        };
        Ok(self.decode(&raw))
    }

    /// The raw buffer (the one fetched last, or the hardware's).
    pub fn export(&self) -> Result<TraceRaw> {
        let cached = self.last_raw.lock().unwrap().clone();
        match cached {
            Some(r) => Ok(r),
            None => self.target.trace_raw(&mut self.lock()),
        }
    }

    /// Replaces the buffer the UI looks at with a saved one.
    pub fn load(&self, raw: TraceRaw) {
        *self.last_raw.lock().unwrap() = Some(raw);
    }

    /// Target overview.
    pub fn target_info(&self) -> Result<TargetInfo> {
        let mut hw = self.lock();
        let regions = hw.regs.layout.regions.iter().map(|(k, v)| (k.clone(), [v.0, v.1])).collect();
        Ok(TargetInfo {
            cpu: self.target.cpu_status(&mut hw)?,
            mmu: self.target.mmu_map(&mut hw)?,
            regions,
            rom_base: self.target.rom_base,
            disk_block: self.target.disk_block,
            symbols: self.target.symbols.items.len(),
        })
    }

    /// Reads memory in an address space.
    pub fn mem(&self, q: &MemQuery) -> Result<MemResponse> {
        let space = q.space.clone().unwrap_or_else(|| "cpu".into());
        let n = parse_num(q.len.as_deref().unwrap_or("256"))? as usize;
        let addr_text = q.addr.as_deref().unwrap_or("0");
        let addr = self.target.symbols.resolve(addr_text).map(u64::from).or_else(|_| parse_num(addr_text))?;
        if !(1..=0x10000).contains(&n) {
            bail!("length 1..65536");
        }
        let data = self.target.read(&mut self.lock(), &space, addr, n, q.io.as_deref() == Some("1"))?;
        let mut labels = BTreeMap::new();
        if space == "cpu" {
            for (a, name) in &self.target.symbols.items {
                if addr <= *a as u64 && (*a as u64) < addr + n as u64 {
                    labels.insert(a.to_string(), name.clone());
                }
            }
        }
        Ok(MemResponse { space, addr, hex: hex(&data), labels })
    }

    /// Writes memory (the CPU has to be halted unless `force`).
    pub fn mem_write(&self, w: &MemWrite) -> Result<()> {
        let addr = self.target.symbols.resolve(&value_text(&w.addr))? as u64;
        self.target.write(&mut self.lock(), &w.space, addr, &unhex(&w.hex)?, w.force)
    }

    /// One CSR's value.
    pub fn csr_value(&self, name: &str) -> Result<CsrValue> {
        Ok(CsrValue { name: name.to_string(), value: self.lock().regs.read(name)? })
    }

    /// All CSRs, by address.
    pub fn csr_list(&self) -> CsrList {
        let hw = self.lock();
        let mut regs: Vec<_> = hw.regs.layout.registers.iter().collect();
        regs.sort_by_key(|(n, r)| (r.addr, n.to_string()));
        CsrList {
            csrs: regs
                .iter()
                .map(|(n, r)| CsrInfo { name: n.to_string(), addr: r.addr, words: r.nwords, mode: if r.writable { "rw" } else { "ro" } })
                .collect(),
        }
    }

    /// Writes a CSR.
    pub fn csr_write(&self, w: &CsrWrite) -> Result<()> {
        let v = parse_num(&value_text(&w.value))? as u32;
        self.lock().regs.write(&w.name, v)
    }

    /// The ROM module chain and the flash boot table.
    pub fn rom(&self) -> Result<RomListing> {
        let mut hw = self.lock();
        let (modules, _) = self.target.rom_modules(&mut hw)?;
        let flash = self.target.flash_boot_table(&mut hw).ok();
        Ok(RomListing { modules, flash })
    }

    /// Reads flash bytes.
    pub fn flash_read(&self, q: &FlashQuery) -> Result<FlashRead> {
        let (offset, n) = (parse_num(q.offset.as_deref().unwrap_or("0"))?, parse_num(q.len.as_deref().unwrap_or("256"))? as usize);
        Ok(FlashRead { hex: hex(&self.target.read(&mut self.lock(), "flash", offset, n, false)?), offset })
    }

    /// Lists a directory of the FAT disk.
    pub fn fs_ls(&self, q: &FsQuery) -> Result<FsListing> {
        let fat = self.target.fs(&mut self.lock(), q.src.as_deref().unwrap_or("ram"))?;
        let path = q.path.clone().unwrap_or_else(|| "/".into());
        Ok(FsListing { entries: fat.ls(&path)?, label: fat.label.clone(), free: fat.free_clusters * fat.clus_bytes, path })
    }

    /// Reads a file of the FAT disk; returns its name and content.
    pub fn fs_get(&self, q: &FsQuery) -> Result<(String, Vec<u8>)> {
        let p = q.path.clone().unwrap_or_else(|| "/".into());
        let data = self.target.fs(&mut self.lock(), q.src.as_deref().unwrap_or("ram"))?.read(&p)?;
        Ok((sanitize(p.rsplit('/').next().filter(|s| !s.is_empty()).unwrap_or("file")), data))
    }

    /// Runs an mtools command on the disk image and writes the changed blocks back.
    fn fs_change(&self, src: Option<&str>, args: Vec<String>) -> Result<FsChange> {
        Ok(FsChange { ok: true, blocks: self.target.fs_modify(&mut self.lock(), src.unwrap_or("ram"), &args)? })
    }

    /// Copies a file onto the disk (`mcopy`).
    pub fn fs_put(&self, q: &FsQuery, body: &[u8]) -> Result<FsChange> {
        let dest = q.path.clone().unwrap_or_default();
        if !dest.starts_with('/') {
            bail!("path must start with /");
        }
        let tmp = std::env::temp_dir().join(format!(
            "geckos-put-{}-{}",
            std::process::id(),
            std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH)?.as_nanos()
        ));
        std::fs::write(&tmp, body)?;
        let r = self.fs_change(q.src.as_deref(), vec!["mcopy".into(), "-o".into(), tmp.display().to_string(), format!("::{dest}")]);
        let _ = std::fs::remove_file(&tmp);
        r
    }

    /// Deletes a file (`mdel`).
    pub fn fs_rm(&self, q: &FsQuery, b: &PathBody) -> Result<FsChange> {
        self.fs_change(q.src.as_deref(), vec!["mdel".into(), format!("::{}", b.path)])
    }

    /// Makes a directory (`mmd`).
    pub fn fs_mkdir(&self, q: &FsQuery, b: &PathBody) -> Result<FsChange> {
        self.fs_change(q.src.as_deref(), vec!["mmd".into(), format!("::{}", b.path)])
    }

    fn cpu_state_of(&self, hw: &mut Hw) -> Result<CpuState> {
        let status = self.target.cpu_status(hw)?;
        let mmu = self.target.mmu_map(hw)?;
        let has_trace = hw.regs.has("bustrace_status");
        Ok(CpuState {
            status,
            mmu,
            trace_state: if has_trace { Some(self.target.trace_state(hw)?) } else { None },
            break_hit: if has_trace { Some(self.target.break_hit(hw)?) } else { None },
        })
    }

    /// CPU state.
    pub fn cpu_state(&self) -> Result<CpuState> {
        self.cpu_state_of(&mut self.lock())
    }

    /// Performs a CPU action and returns the new state.
    pub fn cpu_action(&self, a: &CpuAction) -> Result<CpuActionResult> {
        let mut hw = self.lock();
        let hw = &mut *hw;
        let count = a.count.unwrap_or(if a.action == "where" { 12 } else { 1 }) as usize;
        let (mut cycles, mut instructions) = (None, None);
        match a.action.as_str() {
            "halt" => self.target.halt(hw)?,
            "resume" => self.target.resume(hw)?,
            "reset" => self.target.reset(hw)?,
            "release" => self.target.release(hw)?,
            "step" => {
                let d = self.target.step(hw, count as u32, true)?.ok_or_else(|| anyhow!("no trace"))?;
                let skip = d.records.len().saturating_sub(count);
                let cs: Vec<StepCycle> = d.records[skip..]
                    .iter()
                    .map(|r| StepCycle { i: r.i, t: r.t, adr: r.adr, we: r.we, data: r.data, region: r.region.clone(), text: r.text.clone(), io: r.io })
                    .collect();
                cycles = Some(serde_json::to_value(cs)?);
            }
            "break" => {
                let addr = self.target.symbols.resolve(&a.addr.as_ref().map(value_text).ok_or_else(|| anyhow!("addr missing"))?)?;
                self.target.breakpoint(hw, addr, a.kind.as_deref().unwrap_or("x"), 0)?;
            }
            "where" => {
                let (ins, n) = self.target.where_(hw, count)?;
                instructions = Some(
                    ins.iter().map(|i| WhereInsn { pc: i.pc, bytes: i.bytes.clone(), text: i.text.clone(), sym: i.sym.clone(), exact: i.exact }).collect(),
                );
                cycles = Some(json!(n));
            }
            other => bail!("unknown cpu action {other:?}"),
        }
        Ok(CpuActionResult { state: self.cpu_state_of(hw)?, cycles, instructions })
    }

    /// Arms the trace unit.
    pub fn arm(&self, cfg: &TriggerCfg) -> Result<()> {
        self.target.trace_arm(&mut self.lock(), cfg, None, None)
    }

    /// Stops the trace unit.
    pub fn stop(&self) -> Result<()> {
        self.target.trace_stop(&mut self.lock())
    }

    /// New console output and the recent text.
    pub fn console(&self) -> Result<ConsoleText> {
        if self.console.is_none() {
            bail!("this bitstream has no crossover UART");
        }
        let mut new = Vec::new();
        if let Some(rx) = self.console_rx.lock().unwrap().as_mut() {
            while let Ok(chunk) = rx.try_recv() {
                new.extend_from_slice(&chunk);
            }
        }
        let new = String::from_utf8_lossy(&new).into_owned();
        let mut text = self.console_text.lock().unwrap();
        text.push_str(&new);
        let surplus = text.chars().count().saturating_sub(20000);
        if surplus > 0 {
            *text = text.chars().skip(surplus).collect();
        }
        Ok(ConsoleText { new, text: text.clone() })
    }

    /// Types text at the 6502's console.
    pub fn console_send(&self, text: &str) -> Result<()> {
        let Some(c) = &self.console else { bail!("this bitstream has no crossover UART") };
        c.send(text.as_bytes())?;
        Ok(())
    }

    /// Label search.
    pub fn symbols(&self, q: &str) -> Vec<(u32, String)> {
        self.target.symbols.search(q, 50)
    }

    fn screen_status_of(hw: &mut Hw) -> Result<ScreenStatus> {
        if !hw.regs.has("scanout_status") {
            return Ok(ScreenStatus { available: false, busy: None, done: None, bad: None, frame: None, pixels: None, width: None, fb_addr: None });
        }
        let st = hw.regs.read("scanout_status")?;
        Ok(ScreenStatus {
            available: true,
            busy: Some(st & 1 != 0),
            done: Some(st & 2 != 0),
            bad: Some(st & 4 != 0),
            frame: Some(hw.regs.read("scanout_frame")?),
            pixels: Some(hw.regs.read("scanout_pixels")?),
            width: Some(hw.regs.read("scanout_line_pixels")?),
            fb_addr: Some(hw.regs.read("scanout_fb_addr")?),
        })
    }

    /// Scanout capture state.
    pub fn screen_status(&self) -> Result<ScreenStatus> {
        Self::screen_status_of(&mut self.lock())
    }

    /// Grabs a frame (`grab`) or clears the capture (`clear`).
    pub fn screen_action(&self, a: &ScreenAction) -> Result<ScreenStatus> {
        let mut hw = self.lock();
        match a.action.as_deref().unwrap_or("grab") {
            "clear" => {
                hw.regs.write("scanout_control", 2)?;
            }
            "grab" => {
                if !hw.has_capture() {
                    bail!("this SoC has no scanout capture");
                }
                hw.grab(std::time::Duration::from_secs(3))?;
            }
            _ => bail!("action: grab or clear"),
        }
        Self::screen_status_of(&mut hw)
    }

    /// A PNG of the screen and the headers that describe it.
    pub fn screen_frame(&self) -> Result<Download> {
        let mut hw = self.lock();
        if !hw.has_capture() {
            bail!("this SoC has no scanout capture");
        }
        let s = hw.choose(SRC_AUTO)?;
        let mut buf = Vec::new();
        let f = hw.frame(s, 0, &mut buf)?;
        let st = Self::screen_status_of(&mut hw)?;
        Ok((
            f.data,
            vec![
                ("X-Frame", st.frame.unwrap_or(0).to_string()),
                ("X-Bad", if st.bad == Some(true) { "1" } else { "0" }.into()),
                ("X-Width", crate::frame::WIDTH.to_string()),
                ("X-Height", crate::frame::HEIGHT.to_string()),
            ],
        ))
    }
}

// HTTP ----------------------------------------------------------------------------------------------------

fn failure(e: impl std::fmt::Display) -> HttpResponse {
    HttpResponse::InternalServerError().json(ErrorBody { error: format!("{e:#}") })
}

fn no_store() -> (&'static str, &'static str) {
    ("Cache-Control", "no-store")
}

/// Runs `f` on a blocking thread and answers with its result as JSON (or the error body).
async fn run_json<T, F>(st: web::Data<ScopeState>, f: F) -> HttpResponse
where
    T: Serialize + Send + 'static,
    F: FnOnce(&ScopeState) -> Result<T> + Send + 'static,
{
    match web::block(move || f(&st)).await {
        Ok(Ok(v)) => HttpResponse::Ok().insert_header(no_store()).json(v),
        Ok(Err(e)) => failure(e),
        Err(e) => failure(e),
    }
}

/// Runs `f` on a blocking thread and answers with the bytes it returns (a download or an image).
async fn run_bytes<F>(st: web::Data<ScopeState>, ctype: &'static str, f: F) -> HttpResponse
where
    F: FnOnce(&ScopeState) -> Result<Download> + Send + 'static,
{
    match web::block(move || f(&st)).await {
        Ok(Ok((data, headers))) => {
            let mut b = HttpResponse::Ok();
            b.content_type(ctype).insert_header(no_store());
            for (k, v) in headers {
                b.insert_header((k, v));
            }
            b.body(data)
        }
        Ok(Err(e)) => failure(e),
        Err(e) => failure(e),
    }
}

/// A JSON request body. The Content-Type is not checked (the Python tool did not either): a `curl -d` without a header works.
fn json_body<T: serde::de::DeserializeOwned>(body: &[u8]) -> Result<T> {
    serde_json::from_slice(body).map_err(|e| anyhow!("request body: {e}"))
}

fn ok_body() -> OkBody {
    OkBody { ok: true }
}

/// The scope page.
#[utoipa::path(get, path = "/scope", tag = "scope", responses((status = 200, description = "The bus scope page", content_type = "text/html", body = String)))]
pub async fn scope_page() -> HttpResponse {
    HttpResponse::Ok().content_type("text/html; charset=utf-8").insert_header(no_store()).body(SCOPE_HTML.replace("/api/", "/scope/api/"))
}

/// What the scope is connected to.
#[utoipa::path(get, path = "/scope/api/info", tag = "scope", responses((status = 200, body = ScopeInfo)))]
pub async fn scope_info(st: web::Data<ScopeState>) -> HttpResponse {
    run_json(st, |s| Ok(s.info())).await
}

/// Registers of the trace unit.
#[utoipa::path(get, path = "/scope/api/status", tag = "trace", responses((status = 200, body = TraceStatus), (status = 500, body = ErrorBody)))]
pub async fn scope_status(st: web::Data<ScopeState>) -> HttpResponse {
    run_json(st, |s| s.status()).await
}

/// The bus trace buffer, ordered and decoded.
#[utoipa::path(get, path = "/scope/api/trace", tag = "trace", params(TraceQuery), responses((status = 200, body = TraceResponse), (status = 500, body = ErrorBody)))]
pub async fn scope_trace(st: web::Data<ScopeState>, q: web::Query<TraceQuery>) -> HttpResponse {
    let nofetch = q.nofetch.is_some();
    run_json(st, move |s| s.trace(nofetch)).await
}

/// The raw trace buffer, for saving (the scope's Export).
#[utoipa::path(get, path = "/scope/api/export", tag = "trace", responses((status = 200, body = TraceRaw), (status = 500, body = ErrorBody)))]
pub async fn scope_export(st: web::Data<ScopeState>) -> HttpResponse {
    run_json(st, |s| s.export()).await
}

/// Replaces the buffer the scope looks at with a saved raw trace.
#[utoipa::path(post, path = "/scope/api/load", tag = "trace", request_body = TraceRaw, responses((status = 200, body = OkBody), (status = 500, body = ErrorBody)))]
pub async fn scope_load(st: web::Data<ScopeState>, body: web::Bytes) -> HttpResponse {
    run_json(st, move |s| {
        s.load(json_body(&body)?);
        Ok(ok_body())
    })
    .await
}

/// Arms the trace unit with a trigger.
#[utoipa::path(post, path = "/scope/api/arm", tag = "trace", request_body = TriggerCfg, responses((status = 200, body = OkBody), (status = 500, body = ErrorBody)))]
pub async fn scope_arm(st: web::Data<ScopeState>, body: web::Bytes) -> HttpResponse {
    run_json(st, move |s| {
        let cfg: TriggerCfg = if body.is_empty() { TriggerCfg::default() } else { json_body(&body)? };
        s.arm(&cfg)?;
        Ok(ok_body())
    })
    .await
}

/// Stops the trace unit (the buffer keeps what was recorded).
#[utoipa::path(post, path = "/scope/api/stop", tag = "trace", responses((status = 200, body = OkBody), (status = 500, body = ErrorBody)))]
pub async fn scope_stop(st: web::Data<ScopeState>) -> HttpResponse {
    run_json(st, |s| {
        s.stop()?;
        Ok(ok_body())
    })
    .await
}

/// Overview of the target: CPU, MMU, memory regions.
#[utoipa::path(get, path = "/scope/api/target", tag = "target", responses((status = 200, body = TargetInfo), (status = 500, body = ErrorBody)))]
pub async fn scope_target(st: web::Data<ScopeState>) -> HttpResponse {
    run_json(st, |s| s.target_info()).await
}

/// Reads memory in the CPU, physical, bus or flash address space (over PCIe only what BAR0 and the DDR3 window reach).
#[utoipa::path(get, path = "/scope/api/mem", tag = "target", params(MemQuery), responses((status = 200, body = MemResponse), (status = 500, body = ErrorBody)))]
pub async fn scope_mem_get(st: web::Data<ScopeState>, q: web::Query<MemQuery>) -> HttpResponse {
    let q = q.into_inner();
    run_json(st, move |s| s.mem(&q)).await
}

/// Writes memory (the CPU has to be halted, or `force`); not possible into the DDR3 over PCIe.
#[utoipa::path(post, path = "/scope/api/mem", tag = "target", request_body = MemWrite, responses((status = 200, body = OkBody), (status = 500, body = ErrorBody)))]
pub async fn scope_mem_post(st: web::Data<ScopeState>, body: web::Bytes) -> HttpResponse {
    run_json(st, move |s| {
        s.mem_write(&json_body(&body)?)?;
        Ok(ok_body())
    })
    .await
}

/// With `name`: the value of one CSR. Without: the list of all CSRs.
#[utoipa::path(get, path = "/scope/api/csr", tag = "target", params(CsrQuery), responses((status = 200, description = "A CsrValue with `name`, a CsrList without", body = CsrReply), (status = 500, body = ErrorBody)))]
pub async fn scope_csr_get(st: web::Data<ScopeState>, q: web::Query<CsrQuery>) -> HttpResponse {
    match q.into_inner().name {
        Some(name) => run_json(st, move |s| s.csr_value(&name)).await,
        None => run_json(st, |s| Ok(s.csr_list())).await,
    }
}

/// Writes a CSR.
#[utoipa::path(post, path = "/scope/api/csr", tag = "target", request_body = CsrWrite, responses((status = 200, body = OkBody), (status = 500, body = ErrorBody)))]
pub async fn scope_csr_post(st: web::Data<ScopeState>, body: web::Bytes) -> HttpResponse {
    run_json(st, move |s| {
        s.csr_write(&json_body(&body)?)?;
        Ok(ok_body())
    })
    .await
}

/// The GeckOS ROM module chain and the flash boot table (both need the 6502's BRAM or the flash: not reachable over PCIe).
#[utoipa::path(get, path = "/scope/api/rom", tag = "target", responses((status = 200, body = RomListing), (status = 500, body = ErrorBody)))]
pub async fn scope_rom(st: web::Data<ScopeState>) -> HttpResponse {
    run_json(st, |s| s.rom()).await
}

/// One ROM module as a download.
#[utoipa::path(get, path = "/scope/api/rom/get", tag = "target", params(RomGetQuery),
    responses((status = 200, description = "The module's bytes", content_type = "application/octet-stream", body = Vec<u8>), (status = 500, body = ErrorBody)))]
pub async fn scope_rom_get(st: web::Data<ScopeState>, q: web::Query<RomGetQuery>) -> HttpResponse {
    let name = q.into_inner().name;
    run_bytes(st, "application/octet-stream", move |s| {
        let data = s.target.rom_module_data(&mut s.lock(), &name)?;
        Ok((data, vec![("Content-Disposition", format!("attachment; filename=\"{}.bin\"", sanitize(&name)))]))
    })
    .await
}

/// Reads flash bytes (not reachable over PCIe).
#[utoipa::path(get, path = "/scope/api/flash/read", tag = "target", params(FlashQuery), responses((status = 200, body = FlashRead), (status = 500, body = ErrorBody)))]
pub async fn scope_flash_read(st: web::Data<ScopeState>, q: web::Query<FlashQuery>) -> HttpResponse {
    let q = q.into_inner();
    run_json(st, move |s| s.flash_read(&q)).await
}

/// Lists a directory of the FAT disk image (RAM by default).
#[utoipa::path(get, path = "/scope/api/fs/ls", tag = "disk", params(FsQuery), responses((status = 200, body = FsListing), (status = 500, body = ErrorBody)))]
pub async fn scope_fs_ls(st: web::Data<ScopeState>, q: web::Query<FsQuery>) -> HttpResponse {
    let q = q.into_inner();
    run_json(st, move |s| s.fs_ls(&q)).await
}

/// Downloads a file of the FAT disk image.
#[utoipa::path(get, path = "/scope/api/fs/get", tag = "disk", params(FsQuery),
    responses((status = 200, description = "The file's bytes", content_type = "application/octet-stream", body = Vec<u8>), (status = 500, body = ErrorBody)))]
pub async fn scope_fs_get(st: web::Data<ScopeState>, q: web::Query<FsQuery>) -> HttpResponse {
    let q = q.into_inner();
    run_bytes(st, "application/octet-stream", move |s| {
        let (name, data) = s.fs_get(&q)?;
        Ok((data, vec![("Content-Disposition", format!("attachment; filename=\"{name}\""))]))
    })
    .await
}

/// Copies the request body onto the disk at `path` (needs mtools, a halted CPU and writes into the DDR3: not possible over PCIe).
#[utoipa::path(post, path = "/scope/api/fs/put", tag = "disk", params(FsQuery), request_body(content = Vec<u8>, content_type = "application/octet-stream"),
    responses((status = 200, body = FsChange), (status = 500, body = ErrorBody)))]
pub async fn scope_fs_put(st: web::Data<ScopeState>, q: web::Query<FsQuery>, body: web::Bytes) -> HttpResponse {
    let q = q.into_inner();
    run_json(st, move |s| s.fs_put(&q, &body)).await
}

/// Deletes a file from the disk (same conditions as `fs/put`).
#[utoipa::path(post, path = "/scope/api/fs/rm", tag = "disk", params(FsQuery), request_body = PathBody, responses((status = 200, body = FsChange), (status = 500, body = ErrorBody)))]
pub async fn scope_fs_rm(st: web::Data<ScopeState>, q: web::Query<FsQuery>, body: web::Bytes) -> HttpResponse {
    let q = q.into_inner();
    run_json(st, move |s| s.fs_rm(&q, &json_body(&body)?)).await
}

/// Makes a directory on the disk (same conditions as `fs/put`).
#[utoipa::path(post, path = "/scope/api/fs/mkdir", tag = "disk", params(FsQuery), request_body = PathBody, responses((status = 200, body = FsChange), (status = 500, body = ErrorBody)))]
pub async fn scope_fs_mkdir(st: web::Data<ScopeState>, q: web::Query<FsQuery>, body: web::Bytes) -> HttpResponse {
    let q = q.into_inner();
    run_json(st, move |s| s.fs_mkdir(&q, &json_body(&body)?)).await
}

/// CPU state with the MMU and the trace unit.
#[utoipa::path(get, path = "/scope/api/cpu", tag = "cpu", responses((status = 200, body = CpuState), (status = 500, body = ErrorBody)))]
pub async fn scope_cpu_get(st: web::Data<ScopeState>) -> HttpResponse {
    run_json(st, |s| s.cpu_state()).await
}

/// Halts, resumes, resets or releases the CPU, single-steps bus cycles, sets a hardware breakpoint, or lists the last instructions.
#[utoipa::path(post, path = "/scope/api/cpu", tag = "cpu", request_body = CpuAction, responses((status = 200, body = CpuActionResult), (status = 500, body = ErrorBody)))]
pub async fn scope_cpu_post(st: web::Data<ScopeState>, body: web::Bytes) -> HttpResponse {
    run_json(st, move |s| s.cpu_action(&json_body(&body)?)).await
}

/// Console output since the last request, and the recent text.
#[utoipa::path(get, path = "/scope/api/console", tag = "console", responses((status = 200, body = ConsoleText), (status = 500, body = ErrorBody)))]
pub async fn scope_console_get(st: web::Data<ScopeState>) -> HttpResponse {
    run_json(st, |s| s.console()).await
}

/// Types text at the console.
#[utoipa::path(post, path = "/scope/api/console", tag = "console", request_body = ConsoleInput, responses((status = 200, body = OkBody), (status = 500, body = ErrorBody)))]
pub async fn scope_console_post(st: web::Data<ScopeState>, body: web::Bytes) -> HttpResponse {
    run_json(st, move |s| {
        s.console_send(&json_body::<ConsoleInput>(&body)?.text)?;
        Ok(ok_body())
    })
    .await
}

/// Label search (case-insensitive substring, at most 50).
#[utoipa::path(get, path = "/scope/api/symbols", tag = "target", params(SymbolQuery),
    responses((status = 200, description = "`{\"symbols\": [{\"addr\": N, \"name\": \"...\"}]}`", body = Object), (status = 500, body = ErrorBody)))]
pub async fn scope_symbols(st: web::Data<ScopeState>, q: web::Query<SymbolQuery>) -> HttpResponse {
    let q = q.into_inner().q.unwrap_or_default();
    run_json(st, move |s| Ok(json!({"symbols": s.symbols(&q).iter().map(|(a, n)| json!({"addr": a, "name": n})).collect::<Vec<_>>()}))).await
}

/// State of the Xosera scanout capture.
#[utoipa::path(get, path = "/scope/api/screen", tag = "screen", responses((status = 200, body = ScreenStatus), (status = 500, body = ErrorBody)))]
pub async fn scope_screen_get(st: web::Data<ScopeState>) -> HttpResponse {
    run_json(st, |s| s.screen_status()).await
}

/// Grabs a frame or clears the capture.
#[utoipa::path(post, path = "/scope/api/screen", tag = "screen", request_body = ScreenAction, responses((status = 200, body = ScreenStatus), (status = 500, body = ErrorBody)))]
pub async fn scope_screen_post(st: web::Data<ScopeState>, body: web::Bytes) -> HttpResponse {
    run_json(st, move |s| {
        let a: ScreenAction = if body.is_empty() { ScreenAction { action: None } } else { json_body(&body)? };
        s.screen_action(&a)
    })
    .await
}

/// The screen as a PNG, with the frame number and size in `X-Frame`, `X-Bad`, `X-Width` and `X-Height` headers.
#[utoipa::path(get, path = "/scope/api/screen/frame", tag = "screen",
    responses((status = 200, description = "The frame", content_type = "image/png", body = Vec<u8>), (status = 500, body = ErrorBody)))]
pub async fn scope_screen_frame(st: web::Data<ScopeState>) -> HttpResponse {
    run_bytes(st, "image/png", |s| s.screen_frame()).await
}

/// Registers the scope's page and routes.
pub fn configure(cfg: &mut web::ServiceConfig) {
    cfg.route("/scope", web::get().to(scope_page))
        .route("/scope/", web::get().to(scope_page))
        .route("/scope/api/info", web::get().to(scope_info))
        .route("/scope/api/status", web::get().to(scope_status))
        .route("/scope/api/trace", web::get().to(scope_trace))
        .route("/scope/api/export", web::get().to(scope_export))
        .route("/scope/api/load", web::post().to(scope_load))
        .route("/scope/api/arm", web::post().to(scope_arm))
        .route("/scope/api/stop", web::post().to(scope_stop))
        .route("/scope/api/target", web::get().to(scope_target))
        .route("/scope/api/mem", web::get().to(scope_mem_get))
        .route("/scope/api/mem", web::post().to(scope_mem_post))
        .route("/scope/api/csr", web::get().to(scope_csr_get))
        .route("/scope/api/csr", web::post().to(scope_csr_post))
        .route("/scope/api/rom", web::get().to(scope_rom))
        .route("/scope/api/rom/get", web::get().to(scope_rom_get))
        .route("/scope/api/flash/read", web::get().to(scope_flash_read))
        .route("/scope/api/fs/ls", web::get().to(scope_fs_ls))
        .route("/scope/api/fs/get", web::get().to(scope_fs_get))
        .route("/scope/api/fs/put", web::post().to(scope_fs_put))
        .route("/scope/api/fs/rm", web::post().to(scope_fs_rm))
        .route("/scope/api/fs/mkdir", web::post().to(scope_fs_mkdir))
        .route("/scope/api/cpu", web::get().to(scope_cpu_get))
        .route("/scope/api/cpu", web::post().to(scope_cpu_post))
        .route("/scope/api/console", web::get().to(scope_console_get))
        .route("/scope/api/console", web::post().to(scope_console_post))
        .route("/scope/api/symbols", web::get().to(scope_symbols))
        .route("/scope/api/screen", web::get().to(scope_screen_get))
        .route("/scope/api/screen", web::post().to(scope_screen_post))
        .route("/scope/api/screen/frame", web::get().to(scope_screen_frame))
        .app_data(web::PayloadConfig::new(16 * 1024 * 1024));
}
