// SPDX-License-Identifier: BSD-2-Clause
// Copyright (c) 2026 Dirk Eibach

//! Host service for the GeckOS SoC on the ECP5 Versa: access to the card through PCIe BAR0, the live view of the Xosera screen, the console, a TFTP server for
//! the boot firmware and the bus scope (6502 bus trace and debugger views). The binaries are `geckos-view` (the service), `geckos-tftpd` and `geckos-console`.
//!
//! Without a card in the PCIe slot (the Colorlight i9) the screen comes from the FPGA's UDP video stream: [`udpvideo`].
//!
//! The service is plain actix-web; its HTTP API is described for OpenAPI in [`api`] (`/api/openapi.json`, Swagger UI at `/api/docs/`).

#![warn(missing_docs)]

pub mod api;
pub mod bar;
pub mod busdecode;
pub mod console;
pub mod dma;
pub mod fat;
pub mod frame;
pub mod hub;
pub mod layout;
pub mod pipeline;
pub mod regs;
pub mod scope;
pub mod server;
pub mod sim;
pub mod symbols;
pub mod target;
pub mod tcterm;
pub mod tftp;
pub mod udpvideo;
pub mod window;
