// SPDX-License-Identifier: BSD-2-Clause
// Copyright (c) 2026 Dirk Eibach
//
// The Rust receiver against the Python reference (tools/udpvideo.py): tests/golden/udpvideo.json (made by tests/gen_udpvideo_golden.py) holds a scripted stream and the picture and
// counters the reference had after every packet.

use geckos_view::udpvideo::Reassembler;

fn unhex(s: &str) -> Vec<u8> {
    (0..s.len() / 2).map(|i| u8::from_str_radix(&s[2 * i..2 * i + 2], 16).unwrap()).collect()
}

#[test]
fn matches_the_python_reference_after_every_packet() {
    let g: serde_json::Value = serde_json::from_str(include_str!("golden/udpvideo.json")).unwrap();
    let (w, h) = (g["width"].as_u64().unwrap() as usize, g["height"].as_u64().unwrap() as usize);
    let mut rep = Reassembler::new(w, h);
    let mut raw = Vec::new();
    let steps = g["steps"].as_array().unwrap();
    assert!(steps.len() > 20);
    for (n, s) in steps.iter().enumerate() {
        rep.feed(&unhex(s["packet"].as_str().unwrap()));
        rep.words(&mut raw);
        assert_eq!(raw, unhex(s["words"].as_str().unwrap()), "step {n} ({}): picture", s["note"]);
        let st = &s["stats"];
        let get = |k: &str| st[k].as_u64().unwrap();
        assert_eq!(rep.stats.packets, get("packets"), "step {n}: packets");
        assert_eq!(rep.stats.bad, get("bad"), "step {n}: bad");
        assert_eq!(rep.stats.late, get("late"), "step {n}: late");
        assert_eq!(rep.stats.lines, get("lines"), "step {n}: lines");
        assert_eq!(rep.stats.refresh_lines, get("refresh_lines"), "step {n}: refresh");
        assert_eq!(rep.stats.frames, get("frames"), "step {n}: frames");
        assert_eq!(rep.stats.announces, get("announces"), "step {n}: announces");
        assert_eq!(rep.stats.missing_lines, get("missing_lines"), "step {n}: missing lines");
    }
}
