// SPDX-License-Identifier: BSD-2-Clause
// Copyright (c) 2026 Dirk Eibach
//
// The Rust bus trace decoder against the Python decoder's outputs (tests/golden/busdecode.json, made by tests/gen_busdecode_golden.py): hand-built boot,
// mid-run, CMOS and random traces, with and without SYNC, wrapped and not wrapped rings. Every record annotation, every instruction, the console text, the CSR
// events, the MMU log and the statistics must be identical.

use geckos_view::busdecode::{order, Decoder};
use geckos_view::layout::Layout;
use geckos_view::symbols::Symbols;
use serde_json::{json, Value};
use std::path::PathBuf;

fn golden_dir() -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../../tests/golden")
}

#[test]
fn rust_decoder_matches_the_python_decoder() {
    let golden: Value = serde_json::from_slice(&std::fs::read(golden_dir().join("busdecode.json")).unwrap()).unwrap();
    let layout = Layout::parse(&std::fs::read_to_string(golden_dir().join("busdecode_csr.csv")).unwrap()).unwrap();
    let labels: Vec<(u32, String)> =
        golden["labels"].as_array().unwrap().iter().map(|l| (l[0].as_u64().unwrap() as u32, l[1].as_str().unwrap().to_string())).collect();
    let cases = golden["cases"].as_array().unwrap();
    assert!(cases.len() > 30);
    let mut insns_total = 0;
    for c in cases {
        let name = c["name"].as_str().unwrap();
        let words: Vec<u32> = c["words"].as_array().unwrap().iter().map(|w| w.as_u64().unwrap() as u32).collect();
        let recs = order(&words, c["count"].as_u64().unwrap() as u32, c["wr_ptr"].as_u64().unwrap() as u32, c["depth"].as_u64().unwrap() as u32);
        let dec = Decoder::new(Some(&layout), Symbols::from_items(labels.clone()), c["cmos"].as_bool().unwrap(), c["eth"].as_bool().unwrap());
        let out = dec.decode(&recs);
        let exp = &c["expected"];

        let exp_recs = exp["records"].as_array().unwrap();
        assert_eq!(out.records.len(), exp_recs.len(), "{name}: record count");
        for (r, e) in out.records.iter().zip(exp_recs) {
            let got = json!({"i": r.i, "t": r.t, "region": r.region, "text": r.text, "role": r.role, "insn": r.insn, "in_insn": r.in_insn});
            assert_eq!(&got, e, "{name}: record {}", r.i);
        }
        let exp_ins = exp["instructions"].as_array().unwrap();
        assert_eq!(out.instructions.len(), exp_ins.len(), "{name}: instruction count");
        for (i, e) in out.instructions.iter().zip(exp_ins) {
            let got = json!({"pc": i.pc, "bytes": i.bytes, "text": i.text, "sym": i.sym, "first": i.first, "cycles": i.cycles, "exact": i.exact});
            assert_eq!(&got, e, "{name}: instruction at {:#x}", i.pc);
        }
        insns_total += out.instructions.len();
        assert_eq!(json!(out.console), exp["console"], "{name}: console");
        assert_eq!(serde_json::to_value(&out.csr_events).unwrap(), exp["csr_events"], "{name}: csr events");
        let mmu: Vec<Value> = out.mmu_log.iter().map(|(i, n, d)| json!([i, n, d])).collect();
        assert_eq!(Value::Array(mmu), exp["mmu_log"], "{name}: mmu log");
        assert_eq!(serde_json::to_value(&out.stats).unwrap(), exp["stats"], "{name}: stats");
    }
    assert!(insns_total > 200, "the golden traces contain instructions ({insns_total})");
}
