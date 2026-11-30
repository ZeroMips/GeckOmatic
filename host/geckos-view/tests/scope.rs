// SPDX-License-Identifier: BSD-2-Clause
// Copyright (c) 2026 Dirk Eibach
//
// The bus scope's HTTP routes (/scope, /scope/api/...) on a fake card: JSON shapes the page relies on, downloads, errors as {"error": ...}.

mod common;

use actix_web::{test, web, App};
use common::*;
use geckos_view::busdecode::pack;
use geckos_view::scope::{self, ScopeState};
use serde_json::{json, Value};
use std::sync::{Arc, Mutex};

fn state() -> (web::Data<ScopeState>, Arc<Mutex<State>>) {
    let (hw, target, st) = setup();
    (web::Data::new(ScopeState::new(Arc::new(Mutex::new(hw)), target, None, false)), st)
}

macro_rules! app {
    ($data:expr) => {
        test::init_service(App::new().app_data($data.clone()).configure(scope::configure)).await
    };
}

macro_rules! get_json {
    ($app:expr, $uri:expr) => {{
        let r = test::call_service(&$app, test::TestRequest::get().uri($uri).to_request()).await;
        let code = r.status().as_u16();
        let body = test::read_body(r).await;
        (code, serde_json::from_slice::<Value>(&body).unwrap_or(Value::Null))
    }};
}

macro_rules! post_json {
    ($app:expr, $uri:expr, $body:expr) => {{
        let r = test::call_service(&$app, test::TestRequest::post().uri($uri).set_payload($body.to_string()).to_request()).await;
        let code = r.status().as_u16();
        let body = test::read_body(r).await;
        (code, serde_json::from_slice::<Value>(&body).unwrap_or(Value::Null))
    }};
}

#[actix_web::test]
async fn the_page_is_served_with_its_api_paths_moved_below_scope() {
    let (data, _) = state();
    let app = app!(data);
    let r = test::call_service(&app, test::TestRequest::get().uri("/scope").to_request()).await;
    assert_eq!(r.status(), 200);
    let html = String::from_utf8(test::read_body(r).await.to_vec()).unwrap();
    assert!(html.contains("/scope/api/trace") && html.contains("/scope/api/cpu"));
    assert!(!html.contains("\"/api/"), "every absolute API path was moved");
}

#[actix_web::test]
async fn info_target_cpu_and_csr_listing() {
    let (data, st) = state();
    set(&st, 0x1004, 2); // halted
    let app = app!(data);
    let (c, v) = get_json!(app, "/scope/api/info");
    assert_eq!((c, v["live"].as_bool(), v["labels"].as_u64()), (200, Some(true), Some(2)));
    let (c, v) = get_json!(app, "/scope/api/target");
    assert_eq!(c, 200);
    assert_eq!(v["rom_base"], 0x8000);
    assert_eq!(v["cpu"]["halt"], true);
    assert_eq!(v["mmu"].as_array().unwrap().len(), 16);
    assert_eq!(v["regions"]["main_ram"], json!([0x4000_0000u64, 1 << 20]));
    let (_, v) = get_json!(app, "/scope/api/csr");
    let csrs = v["csrs"].as_array().unwrap();
    assert!(csrs.windows(2).all(|w| w[0]["addr"].as_u64() <= w[1]["addr"].as_u64()), "sorted by address");
    assert!(csrs.iter().any(|c| c["name"] == "cpu_ctrl_control" && c["mode"] == "rw"));
    assert!(csrs.iter().any(|c| c["name"] == "cpu_ctrl_status" && c["mode"] == "ro"));
    set(&st, 0x1000, 0x42);
    let (_, v) = get_json!(app, "/scope/api/csr?name=cpu_ctrl_control");
    assert_eq!(v["value"], 0x42);
    let (c, v) = post_json!(app, "/scope/api/csr", json!({"name": "cpu_ctrl_control", "value": "0x5"}));
    assert_eq!((c, v["ok"].as_bool()), (200, Some(true)));
    assert_eq!(st.lock().unwrap().words[&0x1000], 5);
    let (c, v) = get_json!(app, "/scope/api/csr?name=nope");
    assert_eq!(c, 500);
    assert!(v["error"].as_str().unwrap().contains("no CSR named"));
    let (c, v) = post_json!(app, "/scope/api/csr", json!({"name": "cpu_ctrl_status", "value": 1}));
    assert_eq!(c, 500);
    assert!(v["error"].as_str().unwrap().contains("read only"));
}

#[actix_web::test]
async fn memory_reads_resolve_symbols_and_label_the_cpu_space() {
    let (data, st) = state();
    {
        let mut s = st.lock().unwrap();
        for (i, b) in s.ram.iter_mut().enumerate() {
            *b = i as u8;
        }
    }
    // identity-ish map: CPU page 8 ($8000) -> block $10 (RAM offset 0)
    set(&st, 0x1014, 0x0000_0010); // map2: bytes 8..11 -> [0]=$10 (page 8)
    let app = app!(data);
    let (c, v) = get_json!(app, "/scope/api/mem?space=cpu&addr=start&len=32");
    assert_eq!(c, 200);
    assert_eq!(v["addr"], 0x8000);
    assert_eq!(&v["hex"].as_str().unwrap()[..8], "00010203");
    assert_eq!(v["labels"]["32768"], "start");
    assert_eq!(v["labels"]["32784"], "loop");
    let (c, v) = get_json!(app, "/scope/api/mem?space=phys&addr=0x10000&len=4");
    assert_eq!((c, v["hex"].as_str()), (200, Some("00010203")));
    assert!(v["labels"].as_object().unwrap().is_empty());
    for bad in ["/scope/api/mem?len=0", "/scope/api/mem?len=70000", "/scope/api/mem?space=flash&addr=0&len=4", "/scope/api/mem?space=zzz"] {
        let (c, v) = get_json!(app, bad);
        assert_eq!(c, 500, "{bad}");
        assert!(v["error"].is_string(), "{bad}");
    }
    // writes: running CPU refused, force allowed into a CSR word
    set(&st, 0x1004, 0);
    let (c, v) = post_json!(app, "/scope/api/mem", json!({"space": "bus", "addr": "0x2024", "hex": "ab"}));
    assert_eq!(c, 500);
    assert!(v["error"].as_str().unwrap().contains("halt"));
    let (c, _) = post_json!(app, "/scope/api/mem", json!({"space": "bus", "addr": "0x2024", "hex": "ab", "force": true}));
    assert_eq!(c, 200);
    assert_eq!(st.lock().unwrap().words[&0x2024] & 0xff, 0xab);
}

#[actix_web::test]
async fn cpu_actions_and_the_trace_cycle() {
    let (data, st) = state();
    let app = app!(data);
    let (c, v) = post_json!(app, "/scope/api/cpu", json!({"action": "halt"}));
    assert_eq!(c, 200);
    assert_eq!(st.lock().unwrap().words[&0x1000] & 2, 2);
    assert_eq!(v["state"]["mmu"].as_array().unwrap().len(), 16);
    let (c, _) = post_json!(app, "/scope/api/cpu", json!({"action": "break", "addr": "loop", "kind": "w"}));
    assert_eq!(c, 200);
    assert_eq!(st.lock().unwrap().words[&0x2028], 0x8010, "symbol resolved, breakpoint address programmed");
    let (c, v) = post_json!(app, "/scope/api/cpu", json!({"action": "dance"}));
    assert_eq!(c, 500);
    assert!(v["error"].as_str().unwrap().contains("unknown cpu action"));
    // trace: 3 records in a ring of 4
    {
        let mut s = st.lock().unwrap();
        for (k, r) in
            [pack(10, 0xFFFC, 0, [0; 6], 0xFFFC, 1), pack(11, 0xFFFD, 0x80, [0; 6], 0xFFFD, 1), pack(12, 0x8000, 0xEA, [0; 6], 0x18000, 1)].iter().enumerate()
        {
            for (w, x) in r.iter().enumerate() {
                s.words.insert(0x10000 + 4 * (3 * k + w), *x);
            }
        }
    }
    for (n, v) in [(0x2000usize, 3u32), (0x2004, 3), (0x2008, 3), (0x200c, 0), (0x2010, 4)] {
        set(&st, n, v);
    }
    let (c, v) = get_json!(app, "/scope/api/status");
    assert_eq!((c, v["state_name"].as_str(), v["depth"].as_u64()), (200, Some("done"), Some(4)));
    let (c, v) = get_json!(app, "/scope/api/trace");
    assert_eq!(c, 200);
    assert_eq!(v["records"].as_array().unwrap().len(), 3);
    assert_eq!(v["meta"]["count"], 3);
    assert_eq!(v["meta"]["trigger_index"], 0);
    assert_eq!(v["instructions"][0]["text"], "NOP");
    assert_eq!(v["instructions"][0]["ncycles"], 1);
    assert!(v["records"][0].get("mmu").is_none() && v["records"][0].get("csr").is_none());
    // export -> load -> trace without fetching (the saved buffer is used)
    let (_, raw) = get_json!(app, "/scope/api/export");
    assert_eq!(raw["count"], 3);
    set(&st, 0x2004, 0); // the hardware buffer is now "empty"
    let (c, _) = post_json!(app, "/scope/api/load", raw.clone());
    assert_eq!(c, 200);
    let (_, v) = get_json!(app, "/scope/api/trace?nofetch=1");
    assert_eq!(v["records"].as_array().unwrap().len(), 3);
    let (c, _) = post_json!(app, "/scope/api/arm", json!({"adr_mask": 65535, "adr_value": 32784, "post_count": 5, "halt_on_done": true}));
    assert_eq!(c, 200);
    {
        let w = st.lock().unwrap().words.clone();
        assert_eq!((w[&0x2024], w[&0x2028], w[&0x203c], w[&0x2020], w[&0x2018]), (65535, 32784, 5, 1, 1));
    }
    let (c, _) = post_json!(app, "/scope/api/stop", json!({}));
    assert_eq!(c, 200);
    assert_eq!(st.lock().unwrap().words[&0x201c], 1);
}

#[actix_web::test]
async fn symbols_search_and_the_unreachable_things_report_errors() {
    let (data, _st) = state();
    let app = app!(data);
    let (_, v) = get_json!(app, "/scope/api/symbols?q=OO");
    assert_eq!(v["symbols"], json!([{"addr": 0x8010, "name": "loop"}]));
    for uri in ["/scope/api/rom", "/scope/api/flash/read?offset=0&len=4", "/scope/api/fs/ls", "/scope/api/rom/get?name=x", "/scope/api/console"] {
        let (c, v) = get_json!(app, uri);
        assert_eq!(c, 500, "{uri}");
        assert!(v["error"].is_string(), "{uri}");
    }
    let r = test::call_service(&app, test::TestRequest::get().uri("/scope/api/nothing").to_request()).await;
    assert_eq!(r.status(), 404, "an unknown route is a 404");
    let (c, v) = get_json!(app, "/scope/api/screen");
    assert_eq!((c, v["available"].as_bool()), (200, Some(false)));
}
