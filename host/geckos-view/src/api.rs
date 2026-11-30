// SPDX-License-Identifier: BSD-2-Clause
// Copyright (c) 2026 Dirk Eibach
//
//! The OpenAPI description of the HTTP API (utoipa) and the Swagger UI.
//!
//! Every route of `server.rs` and `scope.rs` carries a `#[utoipa::path]` attribute; [`ApiDoc`] collects them. The document is served as JSON at
//! `/api/openapi.json` and browsable at `/api/docs/` (Swagger UI, bundled into the binary so it works without internet access; the `swagger-ui` feature, on by default,
//! adds about 14 MB to the binary). The WebSocket routes are listed
//! with their query parameters; the messages they carry are described in the route documentation.

use crate::{scope, server};
use serde::Serialize;
use utoipa::{OpenApi, ToSchema};

/// Error body of a failed request (status 400, 500 or 502).
#[derive(Serialize, ToSchema)]
pub struct ErrorBody {
    /// What went wrong.
    pub error: String,
}

/// `{"ok": true}`.
#[derive(Serialize, ToSchema)]
pub struct OkBody {
    /// Always true.
    pub ok: bool,
}

/// The whole API.
#[derive(OpenApi)]
#[openapi(
    info(
        title = "geckos-view",
        description = "Host service for the GeckOS SoC on the ECP5 Versa: BAR0 access, DDR3 window, frame DMA, live view, console, and the bus scope (6502 bus trace, \
                       memory spaces, CPU control, FAT disk). There is no authentication: keep the service on localhost and reach it through an SSH tunnel.",
        license(name = "BSD-2-Clause"),
    ),
    paths(
        server::index, server::info, server::udp_stats, server::csr_get, server::csr_post, server::mem_get, server::source_post, server::frame_png, server::screen_verify,
        server::console_info, server::ws_console, server::ws_screen, server::client_stats_post, server::client_stats_get,
        scope::scope_page, scope::scope_info, scope::scope_status, scope::scope_trace, scope::scope_export, scope::scope_load, scope::scope_arm, scope::scope_stop,
        scope::scope_target, scope::scope_mem_get, scope::scope_mem_post, scope::scope_csr_get, scope::scope_csr_post, scope::scope_rom, scope::scope_rom_get,
        scope::scope_flash_read, scope::scope_fs_ls, scope::scope_fs_get, scope::scope_fs_put, scope::scope_fs_rm, scope::scope_fs_mkdir, scope::scope_cpu_get,
        scope::scope_cpu_post, scope::scope_console_get, scope::scope_console_post, scope::scope_symbols, scope::scope_screen_get, scope::scope_screen_post,
        scope::scope_screen_frame,
    ),
    tags(
        (name = "view", description = "Live view of the Xosera screen (frame DMA or the BAR0 window)"),
        (name = "api", description = "Plain access to the card: CSRs and DDR3"),
        (name = "console", description = "The 6502's console on the crossover UART"),
        (name = "scope", description = "The bus scope page"),
        (name = "trace", description = "Bus trace unit: arm, stop, fetch, decode"),
        (name = "target", description = "Memory spaces, CSRs, ROM, flash, symbols"),
        (name = "cpu", description = "CPU control"),
        (name = "disk", description = "The FAT disk of GeckOS"),
        (name = "screen", description = "Scanout capture (bus scope)"),
    )
)]
pub struct ApiDoc;

/// Registers `/api/openapi.json` and, with the `swagger-ui` feature (the default), the Swagger UI at `/api/docs/`.
#[cfg(feature = "swagger-ui")]
pub fn configure(cfg: &mut actix_web::web::ServiceConfig) {
    cfg.service(utoipa_swagger_ui::SwaggerUi::new("/api/docs/{_:.*}").url("/api/openapi.json", ApiDoc::openapi()));
}

/// Registers `/api/openapi.json` (built without the `swagger-ui` feature: no UI).
#[cfg(not(feature = "swagger-ui"))]
pub fn configure(cfg: &mut actix_web::web::ServiceConfig) {
    cfg.route("/api/openapi.json", actix_web::web::get().to(|| async { actix_web::HttpResponse::Ok().json(ApiDoc::openapi()) }));
}
