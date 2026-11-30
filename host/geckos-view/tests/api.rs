// SPDX-License-Identifier: BSD-2-Clause
// Copyright (c) 2026 Dirk Eibach
//
// The OpenAPI document: served, well formed, in step with the routes. Every documented route must exist in the application (not 404) and every route registered
// in `server.rs` and `scope.rs` must be documented, so a new route cannot be forgotten.

use actix_web::{test, App};
use geckos_view::api::{self, ApiDoc};
use geckos_view::{scope, server};
use serde_json::Value;
use std::collections::BTreeSet;
use utoipa::OpenApi;

fn documented() -> BTreeSet<(String, String)> {
    let doc = serde_json::to_value(ApiDoc::openapi()).unwrap();
    let mut out = BTreeSet::new();
    for (path, item) in doc["paths"].as_object().unwrap() {
        for method in item.as_object().unwrap().keys() {
            out.insert((method.to_uppercase(), path.clone()));
        }
    }
    out
}

/// `(METHOD, path)` of every `.route("path", web::method().to(...))` in a source file.
fn registered(source: &str) -> BTreeSet<(String, String)> {
    let mut out = BTreeSet::new();
    for line in source.lines() {
        let Some(i) = line.find(".route(\"") else { continue };
        let rest = &line[i + 8..];
        let path = &rest[..rest.find('"').unwrap()];
        let method = ["get", "post", "put", "delete"].iter().find(|m| rest.contains(&format!("web::{m}()"))).expect("a method");
        out.insert((method.to_uppercase(), path.to_string()));
    }
    out
}

#[actix_web::test]
async fn the_document_is_served_and_describes_the_api() {
    let app = test::init_service(App::new().configure(api::configure)).await;
    let r = test::call_service(&app, test::TestRequest::get().uri("/api/openapi.json").to_request()).await;
    assert_eq!(r.status(), 200);
    let doc: Value = serde_json::from_slice(&test::read_body(r).await).unwrap();
    assert!(doc["openapi"].as_str().unwrap().starts_with("3."));
    assert_eq!(doc["info"]["title"], "geckos-view");
    assert!(doc["paths"].as_object().unwrap().len() > 30);
    for schema in ["Info", "TraceResponse", "TriggerCfg", "CpuState", "Rec", "DirEntry", "ErrorBody", "CsrEvent"] {
        assert!(doc["components"]["schemas"].get(schema).is_some(), "schema {schema} is in the document");
    }
    // the Swagger UI page comes with the binary
    #[cfg(feature = "swagger-ui")]
    {
        let r = test::call_service(&app, test::TestRequest::get().uri("/api/docs/").to_request()).await;
        assert_eq!(r.status(), 200);
        assert!(String::from_utf8_lossy(&test::read_body(r).await).to_lowercase().contains("swagger"));
    }
}

#[actix_web::test]
async fn every_documented_route_exists_in_the_application() {
    let app = test::init_service(App::new().configure(server::configure).configure(scope::configure)).await;
    for (method, path) in documented() {
        let req = match method.as_str() {
            "GET" => test::TestRequest::get(),
            "POST" => test::TestRequest::post(),
            m => panic!("unexpected method {m}"),
        }
        .uri(&path)
        .to_request();
        let r = test::call_service(&app, req).await;
        assert_ne!(r.status(), 404, "{method} {path} is documented but not routed");
        assert_ne!(r.status(), 405, "{method} {path} is documented but not routed for this method");
    }
}

#[actix_web::test]
async fn every_route_of_the_application_is_documented() {
    let dir = std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("src");
    let mut routes = registered(&std::fs::read_to_string(dir.join("server.rs")).unwrap());
    routes.extend(registered(&std::fs::read_to_string(dir.join("scope.rs")).unwrap()));
    // `/scope/` is the same page as `/scope`; the static assets are not part of the API
    routes.retain(|(_, p)| p != "/scope/" && !p.starts_with("/static/"));
    let doc = documented();
    let missing: Vec<_> = routes.difference(&doc).collect();
    assert!(missing.is_empty(), "routes without an OpenAPI description: {missing:?}");
    let stale: Vec<_> = doc.difference(&routes).collect();
    assert!(stale.is_empty(), "documented routes that are not registered: {stale:?}");
}
