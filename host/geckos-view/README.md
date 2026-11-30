# geckos-view

Host service for the GeckOS SoC on the ECP5 Versa, in Rust (actix-web). One release binary for the Futro (no Python, no `litex_server`).

```sh
cargo build --release                       # target/release/{geckos-view,geckos-tftpd,geckos-console}
cargo test                                  # unit and integration tests, no hardware (a simulated card and a fake BAR0)
sudo target/release/geckos-view --csr-csv build/geckos_db_s13/csr.csv      # on the Futro; --sim runs without a card
```

## API documentation

The HTTP API is described in OpenAPI (utoipa): every route carries a `#[utoipa::path]` attribute with its parameters, bodies and responses, and the request and response types are
`ToSchema` structs, so the document cannot drift from the code. `GET /api/openapi.json` is the document, `/api/docs/` a Swagger UI that is bundled into the binary (works without internet
access; it adds about 14 MB, build with `--no-default-features` to leave it out; the JSON stays). `tests/api.rs` checks that every documented route exists and that every route registered in
`server.rs` and `scope.rs` is documented. A new route needs a `#[utoipa::path]`, an entry in `api::ApiDoc` and its route registration, or that test fails.

Code documentation: `cargo doc --open` (the crate has `#![warn(missing_docs)]`); formatting is `cargo fmt` with the `rustfmt.toml` of this directory (160 columns), and `cargo clippy --all-targets` is clean.

## What is in it

| | Python (development PC, through `litex_server`) | Rust (this crate, BAR0 on the Futro) |
|---|---|---|
| live screen, frame DMA, CSR/DDR3 JSON API, web console | `tools/busscope.py` (screen tab), `tools/dma_frames.py` | `geckos-view` at `/` |
| console hub (TCP, log file) | `tools/consolehub.py serve`, `send`, `attach` | `geckos-view --hub-listen 127.0.0.1:2323 --hub-log FILE`, client `geckos-console send/attach` |
| TFTP server for the boot firmware (`tftp`, `netboot`) | `tools/tftpd.py` | `geckos-tftpd --dir build --port 6969 [--alias gkfl.bin=gkfl_s9.bin]`, or `geckos-view --tftp-dir ...` |
| bus scope: trace, decoder, memory spaces + MMU, CPU control, ROM, FAT, symbols | `tools/busscope.py` + `geckos_target.py` + `busdecode.py` | `geckos-view` at `/scope` (API `/scope/api/...`), modules `scope`, `target`, `busdecode`, `fat`, `symbols` |

The Python tools stay for work from a PC through `litex_server` (UARTBone reaches the 6502 BRAM and the flash window; see below), and as the reference: the Rust decoder is
compared with the Python decoder's output in `tests/busdecode_golden.rs` (`tests/golden/busdecode.json` is made by `tests/gen_busdecode_golden.py`).

## What BAR0 can and cannot do (the bus scope on the Futro)

Over PCIe the host sees BAR0 only: bus addresses `$0-$1FFFF` (CSRs, the trace buffer) and, **read only**, the DDR3 through the 32 KB window (`barwin_page`). Not reachable:
the 6502's BRAM (`$01000000`), the SPI flash window, the Ethernet packet buffers. In the scope that means:

* works: CSR list/read/write, CPU halt/resume/reset/step/breakpoints, trace arm/stop/fetch/decode/export/load, memory reads of the DDR3 (phys `$10000` and up, and every CPU page
  the MMU maps there), the FAT disk in RAM (`--disk-block`, default `$50`: it is in the DDR3), file download, symbols (`--labels FILE.lab`), the console, the screen tab;
* error "not reachable over PCIe": ROM modules (BRAM), the flash and its boot table, memory writes (also `fs/put`, `fs/rm`, `fs/mkdir`: they need writes into the DDR3), the 6502's low pages
  (the CPU space shows `$FF` for them, as the Python tool does).

All hardware access goes through one lock (`Hw`), so the scope, the screen pipeline and the API never fight over the window page register.

## UDP video (no card in a PCIe slot)

`--udp-video ADDR` (e.g. `0.0.0.0:5004`) makes the FPGA's UDP video stream (gateware/udp_video.py, `--with-udp-video` on the Colorlight i9; packet format in `tools/udpvideo.py`) the source of the live view:
the receiver thread reassembles the lines (`udpvideo::Reassembler`, the same behaviour as the Python reference, compared packet by packet in `tests/udpvideo_golden.rs`) and a publisher thread sends the
newest picture to the page at up to 60 frames per second while a client watches, in the same `z16`/`rle16` WebSocket format as the PCIe frames (the page shows `udp` as the source). Without `--csr-csv`
and `--sim` the service runs without a card: the card routes (`/api/csr`, `/api/mem`, the bus scope) answer with errors, the live view, `/api/screen/frame.png` and the TFTP server and console hub options
that do not need the card work. `GET /api/udp` has the counters: where the stream comes from, bytes, lines, frames, bad/late packets, the lines lost per frame in full mode, the announce packet.

```sh
./target/release/geckos-view --udp-video 0.0.0.0:5004        # then http://127.0.0.1:8780/ , Live
tools/udpvid.py --csr-csv build/i9z_s1/csr.csv --dst <this machine> --mode full      # start the stream (from the repository root)
```

`--udp-video` replaces the card's screen pipeline (`--csr-csv` or `--sim` together with it still give the other routes). Tests: `tests/udpvideo.rs` (datagrams over a socket to the published frame, the counters, no card),
`tests/udpvideo_golden.rs` (`tests/golden/udpvideo.json` is made by `tests/gen_udpvideo_golden.py`).

## Console hub and TFTP

`--hub-listen ADDR` opens a TCP port that every client can read and type on (`telnet`, `nc`, `geckos-console attach`): output is newline-normalised and GeckOS terminal codes ($80-$9F) become
ANSI (`tcterm.rs`, port of `tools/tcterm.py`), input has LF/CRLF turned into CR and DEL into BS. A client that connects later gets what is printed from then on; `--hub-log` has the rest.
No authentication: keep it on localhost.

`geckos-tftpd` serves one directory read only (RFC 1350, octet, 512 byte blocks; 1 s retransmission, 10 retries; names that leave the directory are refused, symlinks included).
The firmware talks to it with `server <ip> <port>` and `netboot <file>`; port 69 needs root.

## Layout

`udpvideo` (UDP video receiver), `bar` (BAR0 mapping), `layout` (csr.csv), `regs` (CSRs by name), `window` (DDR3 window), `dma`, `frame`, `pipeline` (screen), `console`, `hub`, `tcterm`, `tftp`, `busdecode`
(trace decoder and 6502 disassembler), `fat`, `symbols`, `target` (address spaces, CPU, trace), `scope` (routes of the bus scope), `server`, `sim` (simulated card).
