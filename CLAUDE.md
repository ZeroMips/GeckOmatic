# Project: GeckOS on a 6502 (soft core first, W65C02S later) in a LiteX SoC on the ECP5 Versa

Design and decisions: `docs/DESIGN.md` (the handoff). Approved first-port plan:
`docs/PLAN.md`.

## Scope of the first port
Soft 6502 behind the Wishbone bridge, CS/A65-compatible MMU, DDR3 (LiteDRAM) and SPI flash (LiteSPI) from the start,
LitePCIe with `ndmas=0` (no DMA), crossover UART + UARTBone, GeckOS with LiteX drivers. DDR3 is initialized by the
host script first, later by 6502 firmware built with llvm-mos.

## Dependencies
- Clone with `git clone --recurse-submodules` (or `git submodule update --init --recursive`): `third_party/` holds submodules (ecp5-pcie-core, GeckOS-V2, xa65, verilog-6502, xosera, usb_hid_host), each pinned to a commit.
- `third_party/ecp5-pcie-core` (submodule, pinned at 4044c8c): runbook, tools, `setup/versions.lock` pinning litex,
  litepcie (eibach fork, branch ecp5-soft-phy), liteiclink, litex-boards, litescope, migen. Its `setup/` scripts
  create `toolchain/` (here symlinked to the OSS CAD Suite 2026-10-30 of `lattice-pcie`), `.venv/` and `deps/`.
- `setup/versions.lock` (ours): `litedram`, `litespi`. `setup/setup.sh` clones them into `deps/`.
- `source env.sh` puts everything on PATH.

## Rules (from the ecp5-pcie-core runbook)
- Never flash the SPI flash or reconfigure the FPGA unless the user asks. The user runs all hardware steps.
- Never reconfigure the FPGA while the host runs with the card enumerated (it froze the host); halt the host first.
- The bitstream must be in the SPI flash and the host cold-booted (the BIOS hides the root port otherwise);
  jumper J4 on pins 3 and 5.
- Items marked [VERIFY] in the design are unverified; check against source or datasheet before relying on them.
- Write a simulation test for every layer before hardware.

## Commands
```sh
source env.sh
python3 -m pytest -q tests                                  # unit tests (Migen simulation, seconds)
RUN_SIM=1 python3 -m pytest -q tests                        # + Verilator simulations of the 6502 SoC (~20 s)
python3 gateware/geckos_versa.py --ltssm-autostart          # elaborate the Versa SoC (Verilog only)
python3 gateware/geckos_versa.py --ltssm-autostart --flash-freq 62.0 --with-6502 --firmware hello --build   # ~25 min
```
Local checkouts instead of the network: `GECKOS_LOCAL_SRC=<path to a local checkout of the sources> ./setup/setup.sh`.
Never `pkill -f`/`pgrep -f` with a pattern that also matches your own shell command line; kill by exact PID.

## Layout
- `gateware/`: `mmu.py`, `csr_window.py` (slot mapper + 32-bit latch), `cpu_bridge.py` (CPU-agnostic req/done bridge; BRAM fast path through a second BRAM port: 2-3 clocks per 6502 cycle instead of 7),
  `soft6502.py` (Arlet core adapter), `cpu_ctrl.py`, `irq_ctrl.py`, `local_regs.py`, `geckos6502.py` (subsystem + pinned CSR
  pages), `geckos_versa.py` (SoC target), `crg.py`.
- Xosera video (`--with-xosera`, needs `--with-6502`): `xosera.py` (module), `xosera_rtl.py` (copies and patches `third_party/xosera`, pinned at bbae403: the revision whose register
  layout the xoboing demo of `ZeroMips/zeromips-playground` uses), `xosera_host.py` (device port `$EFA0-$EFBF` of the bridge to Xosera's host bus, polls `mem_wait`), output to the 12-bit DVI Pmod on
  ports A and B of our `eibach/ecp5-versa-pmod` adapter; `scanout_capture.py` (one frame of the final pixel stream into a DDR3 frame buffer, CSRs `scanout_*`, page 16). `--with-bar-window` (`bar_window.py` + `dram_port_mux.py`: read only 32 KB window onto DDR3 at BAR0 offset 0x18000, page register CSR `barwin_page`, page 17, shares the capture's DRAM port) needs `--pcie-regstage` (`wb_regstage.py`: registered stage between the PCIe master and the bus) to meet 75 MHz `sys`; both are off by default and not hardware tested, see docs/measurements.md. `tools/bar0.py` reads the window from the host. `--with-frame-dma` (`frame_dma.py`: DDR3 frame buffer into a LitePCIe DMA writer) is the PCIe frame path to the host: the kernel driver `driver/geckos-dma` (`geckos_dma.ko`, cross-built against the Futro's kernel headers in `deps/kernel-headers/`, see its README; `/dev/geckos0`: coherent 32-bit buffer, table programming, quiet unless open) and `host/geckos-view`, the Rust/actix host service for the Futro (`cargo build --release` there; `--sim` for a simulated card; `cargo test`; live view 60 fps with the continuous double-buffered capture (`scanout_mode`, `scanout_last_addr`; the one-shot capture gave 30), a web console on the crossover UART beside the screen, `/api/screen/verify` compares DMA and window frames), meant to replace the Python tools on the host. No userspace-pinned DMA buffers: a free-running DMA engine into memory the kernel does not know about writes into freed memory when the process dies. Simulation:
  `sim/sim_geckos.py --with-xosera --firmware xoseratest`; unit tests `tests/test_xosera_host.py`, `tests/test_scanout_capture.py`; sizes and findings in `docs/measurements.md`.
  `env.sh` puts `deps/bin/nextpnr-ecp5` (PR #1822, `setup/build_nextpnr_pr1822.sh`) first on the PATH if it exists; `tools/check_globals.py` guards the global clock lines.
  Ethernet timing: `gateware/eth_pipe.py` (`--eth-tx-buffer` in `geckos_versa.py` and `sim/sim_geckos.py`): registered stages in the MAC (ready cut in front of the PHY, behind the TX CDC FIFO, behind the RX padding checker) for the 125 MHz `eth` clock, test `tests/test_eth_pipe.py`, results in docs/NETWORKING.md.
  UDP video from the FPGA (i9, `--with-udp-video`, `gateware/udp_video.py`, plan and board results in docs/PLAN-udp-video.md): `tools/udpvideo.py` is the packet reference, `tools/udpview_sdl.py` the SDL viewer with a statistics overlay, `tools/udpview.py` a web viewer, `tools/udpvid.py` sets the `udpvid_*` CSRs; `geckos-view --udp-video ADDR` shows the stream in its live view (no card needed).
  GeckOS programs in C or assembly (docs/GECKOS-DEV.md how-to, docs/GECKOS-SDK.md manual): `tools/gkcc.py` builds o65 files (llvm-mos + `sdk/` runtime + `tools/elf2o65.py`, or xa65), `tools/gkrun.py` runs them in the Verilator simulation (compiled once, memory images rewritten per run, boot about a minute, loading about 5 s per KB), `examples/`, tests `tests/test_elf2o65.py` and `tests/test_gkdev.py` (`RUN_SIM=1` boots them). Memory layout of a task (12 blocks `$0000-$BFFF`, first block with zero page / stack / PCBUF / lib data, heap, program at `$05CE`, 47666 byte limit): docs/GECKOS-MEMORY.md. Floppy test images: `tools/mkfloppy.py`.
  Boot ROM (`--with-bootrom` on the i9; docs/BOOTROM.md): 256 bytes overlaid on `$FF00-$FFFF` after every 6502 reset that load the BIOS record from the flash (`tools/flash_image.py --bios`) and start it; `cpu_ctrl_reboot` / `echo x >a:reboot` / `gk.py cpu reboot` reset the 6502; `load6502.py` switches the ROM off unless `--bootrom`. Verified on the i9 (2026-11-30). The BIOS boots from a FAT12 floppy too (`firmware/boot/floppy.c`, `fboot`, file `GKFL.BIN`, docs/FLOPPY.md); `tools/mdio.py` reads the Ethernet PHY link state. A new i9 flash is block protected: `tools/spiflash.py protect` once, then write with `tools/fwflash.py` (not `spiflash.py write`, 78 B/s). A new bitstream: `spiflash.py unprotect`, `openFPGALoader -c cmsisdap -f --verify <bit>`, `spiflash.py protect` (openFPGALoader's own `--unprotect-flash` fails on the i9; if a `spiflash.py` connection broke, `spiflash_master_cs` may be stuck at 1: write 0).
  `host/geckos-view` also replaces the Python host servers (README there): console hub (`--hub-listen`, client `geckos-console`), TFTP server (`geckos-tftpd`, `--tftp-dir`), and the bus scope at `/scope` (trace decoder `busdecode.rs`, compared with `tools/busdecode.py` by `tests/busdecode_golden.rs`; golden file made by `tests/gen_busdecode_golden.py`); over BAR0 the scope cannot reach the BRAM, the flash or write the DDR3 (README). The HTTP API is documented with utoipa (`/api/openapi.json`, Swagger UI at `/api/docs/`; `tests/api.rs` keeps routes and document in step); the crate is `#![warn(missing_docs)]`, clippy-clean and `cargo fmt`-formatted (`rustfmt.toml`).
  USB keyboard for a GeckOS console on Xosera (plan and status: docs/PLAN-xosera-console.md): `third_party/usb_hid_host` (submodule, nand2mario/usb_hid_host at 678b013, Apache-2.0, low-speed HID host), copied and patched by `gateware/usb_hid_rtl.py` (split D+/D-, `report_len`, `INTERVAL`, and a microcode fix: `start` right after `hiz`, so devices that answer within 2-3.5 bit times work), `gateware/usb_hid.py` (`UsbHidHost`: 12 MHz `usb` domain, reports to `sys`, `HidKeyEvents`: key press/release/repeat events in a FIFO, CSRs `event`/`next`/`status`/`report`); tests `tests/test_usb_hid.py` with the low-speed keyboard model `tests/usb/usb_kbd_tb.v` (iverilog). On the i9 the PMOD-USBHOST goes on Pmod F (`--with-usb-hid`, D+ `pmodf:1`, checked on the board); `tools/usbkbd.py` checks it from the host (`--watch` takes the events: not while GeckOS runs). GeckOS console: `os/arch/litex/devices/con_xosera.a65` (video1..video4, VT100/ANSI subset, blitter scrolling) and `kbd_usbhid.a65` (German layout), built in when `csr.csv` has `xosera_base`; a second `lsh` on video1; a "GeckOmatic" splash on video1 until its first output; `a:display` (`disp_xosera.a65`): a program that opens it owns Xosera until it closes it (`demos/xoboing` `make gk`: Xoboing as a GeckOS program); test `tests/test_con_xosera.py` (`RUN_SIM=1`, `tools/gkrun.py --xosera` dumps the VRAM); works on the i9 with `--with-hdmi` (board's HDMI socket). Xosera's vertical blank interrupt is IRQ source 3 (`XOSERA_IRQ`); `a:display` sends SIG_USR1 to the program every frame after `gk_frame_start(fd)` (SDK `gk_wait_frames`, `examples/frames.c`; xoboing `-p` polls instead). The device data of `lx_devices` must end below `$0800`.
- `mini_display.py` (standalone display/DIP/LED test design, no SoC: `python3 gateware/mini_display.py --build`, bitstream `build/mini_display/mini_display.bit`, test `tests/test_mini_display.py`), - `board_io.py` (Versa DIP switches + 14 segment display: local registers `$EF81-$EF84` and CSRs `board_*`), `netport.py` (simulation-only frame port for the MAC).
- Write trap (debugging): `cpu_ctrl_wprot` (enable bit 0, physical block bits 8-15) drops and counts the 6502's writes into one BRAM block (`cpu_ctrl_wprot_count`, `_first`); the bus trace triggers on physical addresses too (`bustrace_phys_*`, `trace_arm(phys=, phys_mask=)`); docs/GECKOS-MEMORY.md.
- `tests/` unit tests and `test_sim.py`; `sim/sim_geckos.py` Verilator SoC; `firmware/` hello + selftest and `firmware/boot` (the C boot firmware, llvm-mos from `deps/llvm-mos-sdk` via `setup/setup.sh`; `make -C firmware/boot CSR_CSV=../../build/<soc>/csr.csv OUT=../../build/boot`, load with `tools/load6502.py $(cat build/boot/boot.load)`; stage 1 prints the LiteX splash, see docs/BIOS-on-6502.md); `tools/asm6502.py`.
- `third_party/verilog-6502` (submodule, `arlet/verilog-6502` at e930327): Arlet Ottens' core, unmodified (header grants free use if the notice is kept).
- `docs/measurements.md`: area/timing results. `docs/NETWORKING.md`: Ethernet hardware, LiteEth, the GeckOS driver (`a:eth0`, SLIP for slipd), simulation.
- `tools/check_globals.py` (guard, run by `geckos_versa.py --build`): fails if nextpnr-ecp5 promotes a clock net but routes it on no global line (silent, the clock is dead; stock nextpnr uses only globals 0..7 for most nets, so 8 clock nets max; PR YosysHQ/nextpnr#1822 lifts that, see docs/NETWORKING.md).
- Native assembler and linker (`native/`, plan and findings in docs/PLAN-native-asm.md): `gkpp` (`#include`/`#define`/`#if`/`.macro`), `gkasm` (xa65 syntax to o65, `-c` for objects) and `gkld` (links o65 objects) are three programs, each a GeckOS program (`make -C native gk`, `native/size.sh`) and a host tool (`make -C native host`) that `tests/test_native_asm.py` / `tests/test_native_ld.py` compare byte for byte with `xa` and (normalized) with `ldo65`; `RUN_SIM=1 tests/test_native_sim.py` runs them on the simulated 6502 (26 minutes). One GeckOS program can have only 4 files open (the fifth `gk_open` gives -36).
- Tools: `tools/gk.py` (CLI for RAM/ROM/FS/CPU debugging), `tools/busscope.py` (web UI for the same plus the bus trace and a Screen tab: grab/live view of the Xosera scanout capture as PNG; runs wherever `litex_server` is reachable, binds to localhost: from another machine use an SSH tunnel, it has no authentication and can write memory and control the CPU), `tools/flash_jtag.py`, `tools/versa_board.py`, `tools/nettest.py`, `tools/ddr3_init.py` (host DDR3 init + read leveling + memtest), `tools/consolehub.py` (console hub: log file + TCP clients), `tools/gkterm.py` (interactive GeckOS console, Enter = CR; `litex_term` sends LF), `tools/bootlog.sh` (the console from power-on for a recording: waits for the board, own litex_server on port 1235, clears the screen when the board goes away).

## GeckOS port
- `os/` holds the port (`os/arch/litex`, a copy of csa65 plus LiteX specific files), the Makefile and `os/README.md` (build/run
  steps, status, findings). **In the Verilator simulation it boots to the `lsh` shell loaded from a FAT disk image (fsfat + block
  driver `devices/drv_litex.a65`) and runs `ls` from the disk; `LX_SHELL=mon` builds the ROM-resident monitor instead.** It runs on the Versa (after the host DDR3 init) and on the Colorlight i9 (netboot, flash, floppy; file reads about 3 KB/s,
  see `os/README.md`). The floppy block driver `devices/drv_floppy.a65` (drive `d:`, track cache) is built in when the gateware has the floppy reader.
- `third_party/xa65` (submodule, `fachat/xa65` at 3be0929; built with `make -C third_party/xa65/xa`, binaries on PATH via `env.sh`).
  Beware: xa does 24-bit arithmetic only.
- `third_party/GeckOS-V2` (submodule, `fachat/GeckOS-V2` at d76109c, GPL-2.0, unmodified): never edit it, the port overrides files through the
  include order (xa runs in `os/arch/litex`). csa65 is built NMOS (`#undef CMOSCPU`). SYSPORT is not used by the port.
- Test flow: `make -C os OUT=../build/os_sim CSR_CSV=../build/sim_geckos/csr.csv` (lsh) and the same with
  `OUT=../build/os_sim_mon LX_SHELL=mon`, then `RUN_SIM=1 python3 -m pytest -q tests/test_sim.py`. Needs `mformat`/`mcopy` (mtools). Debug a boot with `sim/sim_geckos.py --trace [--trace-all N]` and
  `tools/symtrace.py` (maps the access trace to routines using the xa `.lab` files).
- Do not kill processes with `pkill -f`/`pgrep -f` patterns that match your own command line; use exact PIDs.
- Network at boot: init starts `slipd` on `a:eth0` (`LX_SLIPD`, address `LX_ETH_IP`); telnet works (login c64/guest). Port fixes still local (docs/NETWORKING.md): thread stacks (`kernel/kenv.a65`, upstream PR #118 open), X/Y swap in `sigirq` (`kernel/tasks.a65`, PR #123 open, docs/GECKOS-MEMORY.md), unowned task pages to a scratch block (`LX_SCRATCH_BLOCK`, `kernel/kenv.a65`), tlogin's shell and echo (`apps/tlogin-shell.patch`), under `os/arch/litex`; the `Exec`, null device and slipd forkto fixes are upstream (#119-#121).
- `lsh` has line editing and a command line history (Up/Down, Left/Right, Home/End, Delete): `os/arch/litex/apps/lsh-history.patch` replaces its `readline` when the Makefile builds the disk program (os/README.md); test `RUN_SIM=1 tests/test_lsh_history.py`.

## Hardware
- `docs/HARDWARE.md` is the checklist for the first hardware session (levels: UARTBone only, 6502 in BRAM, PCIe), with the expected result of
  every step. `tools/hw_smoke.py` runs the checks through `litex_server`; `tests/test_hostflow.py` runs the same scripts against the simulation
  (`sim/sim_geckos.py --host-bridge`, `litex_server --uart --uart-port socket://127.0.0.1:PORT`). Do not probe the simulation's TCP port by
  connecting (serial2tcp serves one client): check for a listening socket in `/proc/net/tcp`.
- DDR3 is initialized from the host by `tools/ddr3_init.py` after every FPGA configuration (read leveling, verified on the Versa); anything using main RAM (the `lsh` build, `hw_smoke.py --ram`) needs it run first. The 6502 boot firmware replacement is not written.
