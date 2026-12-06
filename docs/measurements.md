# Measurements

## Step 1: PCIe (no DMA) + DDR3 + SPI flash + crossover UART/UARTBone, no CPU (2026-11-13)

`gateware/geckos_versa.py --ltssm-autostart --flash-freq 62.0 --build` (nextpnr-ecp5 seed 1, OSS CAD Suite 2026-10-30,
sys 75 MHz, pcie_link 75 MHz). Log: `build/logs/step1.log` (not committed).

| Design | LUT4 (TRELLIS_COMB) | FF | DP16KD | PLL | DCUA |
|---|---|---|---|---|---|
| Baseline bring-up (1 DMA + loopback, LiteScope 1024, tracer, sys 62.5 MHz) | 24,446 (55%) | 10,780 | 56 (51%) | | |
| Stub (soft PHY + 4 KB BAR0, no DMA, no DCU) | 9,397 (21%) | 4,495 | 7 | | |
| **Step 1 (no DMA, DDR3 + SPI flash, no LiteScope)** | **15,849 (36%)** | **8,449 (19%)** | **7 (6%)** | 2/4 | 1/2 |

Post-route Fmax (final): sys 84.08 MHz (target 75), pcie_clk 89.46 (75), pcie_pipe 89.69 (62.5), pcie_rx0 95.48 (62.5): **all pass**.
The pre-route estimate of sys was 74.26 MHz (fail); routing closed it.

Result: dropping DMA, adding DDR3 (LiteDRAM + ECP5DDRPHY, no L2) and the LiteSPI quad flash leaves 64% of the LUTs and
101 of 108 DP16KD for the 6502 side. The DMA share alone was not isolated (no DMA-only build was made).

CSR map of this SoC (csr region at 0x00000000, 2 KB pages; from `csr.csv`): ctrl 12 B, ddrphy 28 B, pcie_msi 12 B,
pcie_phy 136 B (host only), sdram 68 B, serdes 44 B, spiflash 36 B, timer0 32 B, uart 64 B: every peripheral the 6502
needs fits one 128-byte slot. Memory regions: main_ram 0x40000000 (128 MB), spiflash 0x10000000 (16 MB).

## Step 2: step 1 + 6502 subsystem (soft core, bridge, MMU, CSR window, 64 KB BRAM, IRQ/CPU control) (2026-11-13)

`gateware/geckos_versa.py --ltssm-autostart --flash-freq 62.0 --with-6502 --firmware hello --build` (seed 1).
Log: `build/logs/step2.log`; bitstream `build/geckos_step2/gateware/lattice_versa_ecp5.bit` (not flashed).

| Design | LUT4 | FF | DP16KD | PLL |
|---|---|---|---|---|
| Step 1 | 15,849 (36%) | 8,449 (19%) | 7 (6%) | 2/4 |
| **Step 2 (with 6502)** | **17,348 (39%)** | **8,928 (20%)** | **39 (36%)** | 2/4 |

The 6502 side costs about 1,500 LUT4, 480 FF and 32 DP16KD (the 64 KB BRAM). Post-route Fmax: sys 80.74 MHz (target 75),
pcie_clk 88.71 (75), pcie_pipe 82.10 (62.5), pcie_rx0 94.33 (62.5): all pass.

## Steps 3 and 4 (bus trace, debug features, Ethernet)

| Design | LUT4 (TRELLIS_COMB) | FF | DP16KD | Timing |
|---|---|---|---|---|
| Step 3 (+ bus trace, 1024 deep) | 18,067 (41%) | - | 47 (43%) | sys 77.98 MHz: pass |
| Step 3 + Ethernet (MAC + Etherbone, RGMII PHY) | 25,912 (59%) | - | 62 (57%) | eth_rx 95.77 MHz **FAIL** (125), sys 70.23 MHz **FAIL** (75) |
| **Step 4** (+ halt-on-done, history ring, MMU mirror CSRs) | **18,312 (41%)** | 9,488 (21%) | 47 (43%) | sys 84.23 MHz: pass; all other clocks pass |
| **Step 4 + MAC only** (no Etherbone) | **20,124 (45%)** | 10,347 (23%) | 53 (49%) | sys 78.54 MHz pass; **eth_rx 124.97 MHz FAIL by 0.03 MHz** (125) |
| **Step 5** (step 4 + board I/O: DIP switches, 14-segment display; no Ethernet; seed 1) | **18,528 (42%)** | 9,555 (21%) | 47 (43%) | sys 75.54 MHz pass (target 75, thin margin); all other clocks pass |

Findings:
- Etherbone costs about 5,800 LUT4 and 9 DP16KD on top of the MAC and is what broke timing in step 3; the MAC alone (what the GeckOS
  driver needs) costs about 1,800 LUT4 and 6 DP16KD over step 4.
- With the MAC only, the RGMII receive clock misses 125 MHz by 0.03 MHz. A different seed (`--seed`) or a placement constraint on the
  RGMII input registers should close it; 10/100 Mbit operation is not affected (25/2.5 MHz).
- Adding the bus trace and the debug features costs about 250 LUT4 over step 3, sys Fmax moves with placement (78-84 MHz).
- Step 5 first failed in nextpnr with `incompatible IO voltages 3V3 and 2V5 on bank 8`: the platform file puts the display's decimal point pin
  `U1` at LVCMOS25, but bank 8 (SPI flash, resets) is 3.3 V. `geckos_versa.py` now declares its own `geckos_alnum` resource with `U1` at LVCMOS33
  [VERIFY the LED driver accepts 3.3 V]. With Ethernet (seeds 1 and 2, before the fix) `eth_rx` reached only 107-115 MHz.
- Step 5 + MAC (seed 1, after the pin fix): bitstream written but timing **fails**: `sys` 73.34 MHz (75), `eth_rx` 115.54 MHz (125). Do not use for commissioning; needs a seed or constraint change.

## Xosera on ECP5: `xosera_main` (2026-11-16, yosys 0.70 `synth_ecp5` + nextpnr-ecp5, standalone, no SoC)

**Which Xosera.** The xoboing demo of `ZeroMips/zeromips-playground` uses the register layout of Xosera 2022-02 to 2022-03 (`XM_XR_ADDR`/`XM_XR_DATA`, XR_SCANLINE = XR $08, old copper); its
`xosera_m68k_defs.h` is byte-identical to that of commits 502393a (2022-02-01) up to the audio work of 2022-03-24. The pin is **bbae403** (2022-03-17, the golden bitstream): 502393a lacks 50d152c, which stops a CPU read of an XR register from
interfering with a copper write; the demo polls XR_SCANLINE all the time and with 502393a the self-patching copper program lost its writes (found in the simulation: the ball blit went to VRAM 0). The current upstream (and `pythondata-misc-xosera`, 51967d8, v0.40) has a different host register map and XR numbering, so the demo needs the old RTL:
`third_party/xosera` is pinned at bbae403, patched at build time by `gateware/xosera_rtl.py` (copy in `<gateware>/xosera_rtl`, the submodule stays untouched).

Patches: no VRAM test pattern (`NO_TESTPATTERN`); `vram.sv` always the generic inferred memory (upstream: four iCE40 `SB_SPRAM256KA`), **32K words (`vram_bits` 15)** instead of 64K, addresses above it alias;
`copper.sv` port declaration order (yosys rejects the upstream order). `VRAM_W` must stay 16: `addr_t` is also the type of the XR addresses (`$8000` colour, `$A000` tile, `$C000` copper), a 15-bit type lost bit 15 of
them (the XR test of the simulation caught that; an earlier measurement with `VRAM_W` 15 was of such a broken variant and is dropped).

| Variant (old RTL, features: playfield B, blending, blitter, copper) | DP16KD | LUT4 | FF | Fmax at 25 MHz target |
|---|---|---|---|---|
| Full: 64K words VRAM (128 KB) | 73 | 3,664 | 2,032 | not run |
| **Used: 32K words VRAM (64 KB)** | **41** | **3,609** | **2,029** | **95.3 MHz** (4,155 TRELLIS_COMB, 9% of the chip) |

DP16KD of the used variant: VRAM 32, tile memory 4 + 1 (5K words), colour memory A and B 2, copper memory 2. The tile memory stays at its full size because the 8x16 font is preloaded only at that size.
On top of the 53 DP16KD of the current SoC with the MAC that is about **94 of 108**, and about 24K of 43.8K LUT4. The synthesis excludes the host-bus adapter (a few FFs) and any scanout capture FIFOs.
The pointer sprite and audio of the upstream v0.40 do not exist in this revision. The demo's data (PF A bitmap 9,600 words, PF B map 4,800, ball map and blank row about 1,056, ball tiles 16,384 = about 31.8K
words) fits 32K words only with a compact layout; it currently spreads up to `$FFFF` (`vram_base_*` in `generate.c` and `xoboing.s`).

Simulation (Verilator, `RUN_SIM=1 pytest tests/test_sim.py`, firmware `firmware/xoseratest.py`, `sim/sim_geckos.py --with-xosera`): the 6502 writes and reads VRAM and colour memory through the device port at `$EFA0`
and sees the vertical blank flag toggle (T0-T3 pass). Findings: Xosera needs a reset pulse (the VRAM write mask is set by reset); it drops an access that arrives while its `mem_wait` flag is set (an XR write right after
setting `XM_XR_ADDR` was lost), so `gateware/xosera_host.py` polls `XM_SYS_CTRL` after every access before it acknowledges the 6502; one access takes about 20 pixel clocks (~0.8 us at 25 MHz).

SoC build (`geckos_versa.py --no-por --ltssm-autostart --flash-freq 62.0 --with-6502 --firmware hello --with-xosera --with-ethernet --eth-phy 1 --seed 13 --build`, nextpnr with PR #1822,
`build/geckos_xosera_s13`; Xosera on the 25 MHz `init` clock, output to the 12-bit DVI Pmod on ports A and B of our ecp5-versa-pmod adapter): **24,002 LUT4 (54%), 94 of 108 DP16KD (87%)**, 8 global clock
nets (Xosera adds none), guard OK. Post-route Fmax: sys 81.99 MHz (75), pcie_clk 88.84 (75), pcie_pipe 85.26 (62.5), pcie_rx0 104.11 (62.5), init 88.42 (25): **pass**; `eth_rx` 103.11 MHz **fails** its 125 MHz
(irrelevant at 100 Mbit, as in the step 9 build). Not loaded on the board yet.
- Not done yet: the scanout capture, hardware (DVI Pmod, adapter), the Xosera test on the board.

Scanout capture added (`build/geckos_xosera2_s13`, same options + `gateware/scanout_capture.py`: CSRs `scanout_*` at page 16, a 64-bit DDR3 write port, 512-deep async FIFO): **25,340 LUT4 (57%), 13,027 FF, 95 of 108 DP16KD (88%)**,
8 global clock nets, guard OK. Post-route Fmax: sys 76.02 MHz (75, **thin**), pcie_clk 89.81 (75), pcie_pipe 85.01 (62.5), pcie_rx0 99.82 (62.5), init 84.39 (25), eth_rx 126.28 (125): all pass on this seed. The
capture costs about 1,300 LUT4 and 1 DP16KD over the Xosera build. Not loaded on the board.

BAR0 window onto DDR3 (`--with-bar-window`, `gateware/bar_window.py`: read only, 32 KB pages at BAR0 offset 0x18000, page register CSR `barwin_page`, page 17) and the timing work it needed. Build options as the capture
build above plus `--with-bar-window --pcie-regstage`.
- **Result: `build/geckos_rs_s13` (seed 13): 25,543 LUT4 (58%), 13,219 FF, 95 of 108 DP16KD (87%), 8 global clock nets, guard OK. Post-route Fmax: sys 80.63 MHz (75), pcie_clk 90.93 (75), pcie_pipe 89.66 (62.5), pcie_rx0 111.09 (62.5),
  init 85.55 (25), eth_rx 132.03 (125): all pass.** Seed 3: sys 76.63 pass, eth_rx 110.47 fail. Not loaded on the board.
- Path to it (`sys` Fmax over seeds, 75 needed): window as a generic LiteDRAM Wishbone bridge on its own read/write port 62.08 (seed 13); small FSM on its own read port, combinational write ack 59.9-68.7 (seeds 13-17),
  registered ack 64.8-73.5 (13-15), plus `cmd_buffer_buffered` 64.8-71.7 (13-16, no gain); window sharing the capture's DRAM port (`gateware/dram_port_mux.py`: a third crossbar master costs timing) 65.2-73.1 (seeds 1-6, 13-16).
- **The window was not the real problem.** The same SoC without the window (capture only) is 76.02 on seed 13 and 64.3-66.3 on seeds 14-16: the base design sat at about 65 MHz and seed 13 was lucky. The critical path (12 of 14 ns routing)
  ran from the PCIe master's FSM through the bus ack: `LitePCIeWishboneMaster` raises `port.sink.ready` and counts `dwords_remaining` from `bus.ack`, which is a combinational result of the bus arbiter, the decoder and the slave, and
  `sink.ready` goes back through the depacketizer into the RX datapath FIFO.
- **Fix: `gateware/wb_regstage.py` (`--pcie-regstage`)**, a registered Wishbone stage between the PCIe master and the bus (request latched, ack from a state register, two cycles per host access): sys 80.63 / 76.63 on seeds 13 / 3.
  Not hardware tested: PCIe accesses through it are only unit tested (`tests/test_wb_regstage.py`), the Verilator SoC has no PCIe. Off by default, so the validated bitstreams do not change; the plain SoC has the ~65 MHz seed lottery.
- nextpnr placer options did not help: `--placer-heap-timingweight 50 --placer-heap-critexp 4` 72.83 (seed 3) and 67.66 (seed 13), against 71.82 and 73.05 with the defaults; `--router router2 --tmg-ripup` ran far longer and was stopped.
  `--pnr-opts` passes such options through.
- **A third LiteDRAM master still fits** (`--third-dram-port`, a test option: a second read window onto DDR3 with its own crossbar port at bus address 0x02000000, page register CSR `barwin2_page`, page 18; options as the working
  build plus this flag; masters: main bus, capture/window mux, this one). 25,809 LUT4 (58%), 95 of 108 DP16KD (no block RAM for the window), guard OK. Post-route `sys` 77.86 (seed 13), 78.83 (seed 1), 75.83 (seed 6), 79.17 (seed 3): all pass; all
  other clocks pass except `eth_rx` on seed 13 (124.02 MHz). With the registered PCIe stage the crossbar's third master no longer decides `sys`, the PCIe master loop did. Not loaded on the board.

**Hardware test of the working build (2026-11-17, `build/geckos_rs_s13`, loaded into SRAM over JTAG with the host halted, UARTBone, no PCIe link, flash untouched).** `hw_smoke.py` all pass, `ddr3_init.py` PASS (read leveling
window `02+-01` as before, memtests ok). BAR0 window (reached over the bus at $18000 through UARTBone, i.e. everything except the PCIe path): 64 random words on each of 5 pages equal the RAM read through the bus, both 32-bit lanes and
neighbouring words right, a write to the window changes nothing, 300 random reads over 1,024 pages equal RAM. xoboing (`build/xoboing`, 6502 in BRAM, Xosera on the 25 MHz pixel clock): the capture grabs 640x480 (307,200 pixels, not
bad) and the frame shows the Boing ball, shadow and grid; two grabs 0.5 s apart differ (it animates); lines read through the window equal lines read through the bus; 5 grabs with the window reading a pattern page the whole time:
no wrong word, every grab finishes (the shared DRAM port mux works with both sides active). **Not tested: the PCIe path** (`--pcie-regstage` and BAR0 loads from the host), which needs the bitstream in the flash and a cold boot.

**Flash (2026-11-17):** `build/geckos_rs_s13` (window + `--pcie-regstage` + Xosera + Ethernet PHY 1, seed 13) written to the SPI flash at offset 0 with `tools/flash_jtag.py write-bitstream ... --host-halted --execute` (`openFPGALoader -f --verify`, verified; vendor backup
`lattice-pcie/refs/lattice-versa-flash/flash_full_16M_A.bin` == `_B.bin`, linked as `build/flash_backup/flash_A.bin`/`flash_B.bin`). The data area at 0x200000 (GeckOS distro) was not touched: its first 4 KB were read back and equal `build/flash_data_distro.bin`.
This replaces the Ethernet seed 13 design the flash held before (docs/HARDWARE.md, session 2026-11-15). The host still has to be cold booted for the PCIe tests.

**PCIe test (2026-11-17, bitstream from the flash, Futro S920 cold booted, Arch 6.12.10):** the card enumerates (`1204:ec11` at 01:00.0, BAR0 128 KB, link x1 2.5 GT/s). A single 32-bit load at BAR0 + 0x3804 returns `ctrl_scratch` = 0x12345678
through the registered PCIe stage. BAR0 maps only bus addresses 0-0x1FFFF: `hw_smoke.py` over `litex_server --pcie` fails at its BRAM test (0x01000000, "buffer size too small"), as does `ddr3_init.py`'s memtest, so DDR3 is initialized and
the 6502 program loaded over UARTBone from the workstation (`ddr3_init.py` PASS, xoboing running) and the Futro reads. Over PCIe through `tools/bar0.py` (single 32-bit loads from the window): 5 pages x 64 pattern words written by UARTBone read back
right, 60 lines of a captured frame equal the UARTBone read of the same frame, the full 640x480 frame (614 KB) reads in 0.31 s = **1.98 MB/s** (litex_server --pcie: about 50 KB/s) and twice identically. busscope on the Futro
(`sh run.sh`: `litex_server --pcie` plus `--bar0`) grabs (CSR writes over PCIe) and serves full-height frames through an SSH tunnel; the ball moves between grabs. The window is reachable only from the host side through BAR0
(read only): DDR3 is written by the 6502, UARTBone or the capture DMA.

Frame rate in the busscope Screen tab over PCIe (Futro, AMD GX-222GC, 2 cores): about 1 frame/s at first (1.04-1.2 s per request). Profile of one request: the per-pixel Python RGB conversion 0.3-0.6 s, the BAR0 reads 0.42 s for a full
frame (0.19 s every 2nd line; floor 0.31 s: 153,600 single-dword PCIe reads at about 2 us), the grab 0.03-0.08 s, the PNG 0.02 s. After converting with byte translation (3.7 ms per frame) and only for the lines read: **0.44 s per full frame
(2.3 fps), 0.28 s with every 2nd line (3.5 fps).** Left is the single-dword read floor; real time (60 fps) needs the LitePCIe DMA (`ndmas=0` now) writing the frame into host memory.

**Frame DMA (`--with-frame-dma`, `gateware/frame_dma.py` + a stand-alone `LitePCIeDMAWriter` without reader, loopback or extra buffering, table depth 16; options as the working build plus the flag):** 27,525 LUT4 (62%), 97 of 108 DP16KD (89%),
guard OK: **the DMA costs about 1,980 LUT4 and 2 DP16KD** over the working build (25,543 / 95), against ~15k LUT / ~49 BRAM for the old "DMA + loopback + analyzer + DCU" bring-up build. Post-route `sys`: seed 13 77.57, seed 1 78.12, seed 3 74.34 (**fail**),
seed 6 80.65 MHz; `eth_rx` 132.59 / 135.28 / 120.76 / 111.67 MHz. Seed 1 (`build/geckos_fd_s1`) passes everything, seed 13 as well. The host side is the kernel driver `driver/geckos-dma` and the Rust service `host/geckos-view`. Expected on hardware, not measured: frame transfer about 3 ms at the 1.66 Gbit/s the loopback reached, grab 17-33 ms, so about 25-30 fps with the one-shot capture.

**Rust host service (`host/geckos-view`, actix-web):** a single binary for the Futro (no Python, no `litex_server`): BAR0 through sysfs with single volatile 32-bit accesses, the csr.csv parser, the DDR3 window reader, the frame DMA host side, PNG frames
over a WebSocket, JSON API for CSRs and DDR3 reads. `--sim` runs everything on a simulated card (14 tests, `cargo test`; the WebSocket test uses a live server). Release binary 2.2 MB; one simulated frame request takes 6 ms. Not yet run on the card.

**Flash (2026-11-17, second write):** `build/geckos_fd_s1` (window + register stage + frame DMA, seed 1) written to the SPI flash at offset 0 (verified, host halted by `systemctl halt`, same vendor backup; data area intact). Replaces the `geckos_rs_s13` bitstream.

**Frame DMA on the hardware (2026-11-17, `build/geckos_fd_s1` from the flash, Futro S920, kernel 6.12.10-arch1-1):** works. First attempt, with the userspace pinned hugepage: refused by the service's own check, the kernel's hugepage was at physical 0x10c200000
(the Futro has 3.5 GB of RAM, the part above the PCI hole is remapped above 4 GB) and the SoC's descriptors are 32 bit. A userspace-pinned buffer under a free-running DMA engine is also unsafe (a killed process leaves the card writing into freed memory), so
the proper way was written: `driver/geckos-dma` (`dma_alloc_coherent` with a 32-bit mask: buffer at 0x01200000, after a reload 0x33600000; table programming with readback; the card is quiet unless `/dev/geckos0` is open). Results: **DMA frame == BAR0 window frame
of the same capture, 8 of 8 times, 614,400 bytes each**; fetch 3.0 ms by DMA against 301 ms through the window (100x); live view through the SSH tunnel **29.6 fps, no frames skipped** (grab 26 ms average, fetch 3 ms, PNG encode 4 ms, 43 KB per PNG, 1.3 MB/s);
so the one-shot capture is the limit now (a free-running double-buffered capture would be next). `kill -9` of the service in the middle of a stream: the driver's close path disabled the writer (enable bit clear, writer idle), cleared the table, the module count went to 0 and the
device could be opened again; rmmod/insmod cycle clean, free memory unchanged.

**Frame rate stability (2026-11-17):** the first DMA pipeline gave 29.6 fps on average but with ~13 stalls of 58-117 ms in 20 s (seen as a drift between 20 and 30 fps in the browser). Cause: the capture is one-shot (it starts at the next frame start), so a loop
iteration is always a whole number of 16.7 ms frames: normally 2 (30 fps), a delay of more than the ~11 ms margin makes it 3 (20 fps). The grab thread spun on the capture status (92% of one of the Futro's two cores), so anything else needing that core (the SSH tunnel's
encryption, the kernel) could cause the delay. Fixes: sleep 250 us between status polls (28% of a core), and the PNG encode on its own thread, so the next grab is armed right after the DMA fetch (margin about 15 ms). Result over 20 s: 584 of 593 frame intervals exactly 33 ms,
the other 9 at 25 or 42 ms, no stall, 28-30 fps in every second. The UI shows a 2 s sliding fps and the longest gap. 60 fps needs the capture to run into alternating frame buffers (arm the next grab before the DMA of the previous frame): gateware.

**Console in the web UI (2026-11-17, `geckos-view`, Futro, bitstream `geckos_fd_s1`):** the crossover UART (`uart_xover_*`, BAR0 page 0) drives a terminal (xterm.js, vendored under `host/geckos-view/static/vendor`, MIT) next to the screen: a reader thread always drains the UART into a 64 KB history ring
(so the 6502 never stalls on a full FIFO and a page opened later shows the recent output), WebSocket `/ws/console`, several terminals share it. On the real card with the boot firmware (`build/boot`) the console shows the DDR3 init and memtest, then **GeckOS booting from the
flash on the 6502** (`Init V1.0 booting`, `fsdev`/`fsfat` started, `sh v0.2 (c) A. Fachat`); typing CR gives the `#` prompt and `ls` lists the distro on the FAT disk (290,816 bytes free). GeckOS on the hardware had not run before.
Continuous capture (`scanout_mode`, two buffers, DMA lock) is simulated and unit tested (gateware: tests/test_scanout_capture.py; host: 15 Rust integration tests incl. buffer alternation and the capture stopping when the last viewer leaves); the bitstream with it is building, not on the board yet.

**Double-buffered continuous capture (`build/geckos_db_*`, window + register stage + frame DMA + `scanout_mode`):** 27,707 LUT4 (63%), 97 of 108 DP16KD (the double buffer costs about 180 LUT4 and no block RAM over the frame-DMA build), guard OK. `sys`: seed 13 80.48, seed 5 78.11,
seed 6 78.83, seed 1 76.78 MHz (all pass); `eth_rx` 102-113 MHz on every seed (gigabit only: irrelevant at 100 Mbit). Seed 13 written to the flash (verified, host halted, data area intact; replaces `geckos_fd_s1`). The kernel driver is unchanged (same framedma offsets).

**60 fps on the hardware (2026-11-17, `build/geckos_db_s13` from the flash, Futro S920, kernel driver unchanged, xoboing on the 6502):** the continuous double-buffered capture works. Live view through the SSH tunnel: **59.5 fps over 45 s** (2678 frames, every second 59 or 60; intervals 2512 at 17 ms,
103 at 25 ms, 61 short catch-ups, a single one at 42 ms; no frame skipped on the way to the client). Per frame: wait for the next completed frame 13.5 ms on average, DMA fetch 3.1 ms, PNG encode 6.1 ms (own thread), 43 KB per PNG, 2.64 MB/s on the wire. The service uses about 40% of one of the Futro's
two cores. The capture status stayed clean (not bad) and the one-shot path still verifies (DMA frame == window frame). Not measured on the hardware: tearing (the lock that keeps the capture off the buffer being read is covered by the simulation tests, tests/test_scanout_capture.py); and with the 6502 running xoboing there is no console traffic.

## CPU bridge BRAM fast path (2026-12-01, Colorlight i9, `build/i9fast_s2`)

**Profile of the 6502 bus before (`i9br_s2`)**, 40 snapshots of the bus trace (1024 cycles each) while `rdtest c:ged` read a 28 KB file: 87.2% of the cycles in BRAM (kernel, library, system tasks), 9.9% SDRAM, 2.9% MMU registers; BRAM cycles 7 clocks each (78.7% of all clocks), SDRAM about 15 (19.1%), 7.74 clocks per cycle on average. One BRAM cycle was `RUN` (adapter) + `IDLE`, `DECODE`, `MEM` (2), `DONE` (bridge) + `IDLE` (adapter) = 7.

**Change** (`gateware/cpu_bridge.py`, `soft6502.py`, `geckos6502.py`): a second port on the BRAM `Memory`; an access to a physical block below `$10` is decoded in the clock in which `req` rises (the MMU translation is combinatorial from the live address): a write goes to the port in that clock and `done` is asserted in it, a read presents the address and `done` follows in the next clock (byte lane selected from the port's output); the adapter starts the next cycle in the clock after `done` (`chain`). Everything else (SDRAM, flash window, CSRs, Ethernet buffers, local registers, device port, boot ROM overlay reads) keeps the old path. Tests: `tests/test_cpu_bridge.py` (`TestBramFastPath`: all byte lanes, timing, MMU remap, no bus access, the same read data as the old path over 300 random accesses), the Verilator tests (`RUN_SIM=1 tests/test_sim.py`).
Timing: `sys` 57.7 MHz (50 MHz target, 59 MHz before), `eth_rx` 126.9 MHz; the CSR map is unchanged.

**On the board** (`rdtest c:ged`, three runs each; the checksum `4cfddc46` is the same): 11.46 s (2.4 KB/s) -> **6.03 s (4.5 KB/s)**; `ged` to its first screen 8.71 s -> 4.60 s. Profile afterwards: BRAM 3.04 clocks per cycle (71.7% of the cycles, 37.1% of the clocks), **SDRAM 14.8 clocks per cycle (23.7% of the cycles, 59.7% of the clocks)**, MMU registers 4 clocks, 5.88 clocks per cycle on average. The next step is the SDRAM (a cache), then the MMU/local register cycles.

**A side effect found by the simulation:** Xosera drops a register write that arrives while it is in its power-up reset (32 pixel clocks, about 96 sys clocks). With 7-clock BRAM cycles the first access of `xoseratest` came just after the reset, with the fast path 18 clocks earlier, inside it: the readback returned 0. `XoseraHost.ready` (from `xosera.py`) now holds the request until Xosera is out of reset (`tests/test_xosera_host.py`).

## CPU bridge main RAM cache (2026-12-01, Colorlight i9, `build/i9cache_s2`)

Direct mapped cache in front of the SDRAM in the CPU bridge (`--sdram-cache-words 2048`: 2048 words of 32 bit plus a tag byte each, 8 KB of data, 5 more DP16KD: 51 of 108; physical pages `$10-$EA`, the CSR window and the I/O pages are never cached; write through, a write hit updates the line; the cache is invalidated by a write to the SDRAM CSR page, when the host resumes or steps the CPU, and on every write to `cpu_ctrl_cache_enable`). Timing met: `sys` 55.0 MHz, `eth_rx` 128 MHz, LUT4 24 %.

| `rdtest c:ged` (27911 bytes from the RAM disk) | cache off | cache on |
|---|---|---|
| time | 6.03 s (4.5 KB/s) | 5.02 s (5.4 KB/s) |
| clocks per 6502 cycle in the bus trace (13 k cycles) | 5.76 | 3.28 |
| SDRAM accesses per run | not counted | 4.56 M (hit rate 99.7 %) |

Finding: the gain is only 1.2x end to end although 99.7 % of the SDRAM accesses hit. A run is about 4.56 M SDRAM accesses; each saves about 12 clocks, 55 M clocks = 1.0 s, which is exactly the difference. So SDRAM was about 17 % of the time after the BRAM fast path, not the 60 % the (short) bus trace windows suggested. The rest is about 80 M 6502 cycles at about 3 clocks each, all in BRAM: roughly 3000 cycles per byte read, far more than a 1 MHz 6502 needs for the same file, so the time goes into the kernel/IPC path or waiting loops, not into the memory system. The next lever is therefore in the software (where those cycles go), not in the bridge.

Switching the cache off and on again while GeckOS runs hung the kernel (stale lines after uncached writes); fixed by the flush on every `cache_enable` write (test `test_cache_flushed_on_every_enable_write`, not yet in a bitstream: the loaded one still has the bug, the cache stays on by default so normal use is not affected).

## Where the 6502 cycles go: statistical profile of `rdtest` in the simulation (2026-12-05)

`tools/gkrun.py --trace-sample 18` logs 256 accesses out of every 2^18 (the simulation runs the same gateware, so the 6502 cycle sequence is the board's), `tools/gkprofile.py` maps them to routines. `rdtest c:ged` (27911 bytes, checksum equal to the board's) is about 72 M accesses, 2600 cycles per byte:

| routine (kernel, `os/arch/litex/kernel/kenv.a65`) | share of all cycles |
|---|---|
| `tm1`: the 11-entry MMU reload loop of `memtask2` (return from the kernel to a task) | 20.7 % |
| `msys`, `memtask2`, `mt2`, `memsys`, `enmem`: kernel entry and exit | 8.2 + 5.7 + 4.7 + 2.6 + 3.0 % |
| `putc`, `getc`, `ssok`, `teststd`, `setstream`: the per-byte stream calls | about 11 % |

So about 45 % of the time is the kernel entering and leaving, per byte: every `getc`/`putc` is a system call, and every return to a task reloads all 11 MMU entries from `envTab` (about 210 cycles), although a system call only changes entries 0 and 3. The memory system (BRAM fast path, SDRAM cache) is not the limit any more. Levers: skip the reload when the environment did not change (the kernel changes entries 1/2/4 itself in a few places, see `kenv.a65` lines 80, 145, 151, 292, 568, so those must be reloaded or invalidated), and fewer calls per byte (block transfers; this is what Andre's GeckOS-NG Buffers draft proposes).

### Kernel: no MMU reload when the environment did not change (2026-12-05, simulation)

`memtask2` (`os/arch/litex/kernel/kenv.a65`) reloaded MMU pages 1-11 from `envTab` on every return from the kernel to a task. It now remembers the environment whose map is loaded (`mmuEnv`) and, when the same environment continues, reloads only pages 1 and 2 (the kernel's windows `MAPSYSBUF` / `setmmu12`); pages 0 and 3 are restored as before. `mmuEnv` is invalidated wherever `envTab` or other pages change: `kgetenv` (also writes page 4), `sbrk`, `setblk` (the disk driver's window mapping), `freenv`, `inienv`; the drivers that map a window page (disk, Ethernet) restore it themselves. `rdtest c:ged` in the simulation: 277 -> 226 sample windows (-18 % cycles), same checksum; `tests/test_sim.py` and `tests/test_gkdev.py` pass except `TestRebootDevice`, which fails the same way without the change. Also invalidated in `mapenv` (found on the board: calling ROM device code maps the device's pages over the task's map, so `ged`, which uses the pages up to `$B8C3`, hung with the first version while the small `rdtest` ran). **On the i9** (`i9cache_s2`, kernel loaded with `load6502.py`, flash not touched): `rdtest c:ged` 5.02 -> 4.19 s (5.4 -> 6.5 KB/s, 4.5 KB/s before the BRAM fast path and the cache: 1.44x in total), `ged` start 3.99 -> 3.39 s, `ls c:` 3.98 -> 3.28 s; a `ged` edit/save/`cat` session gives the right file.

### Block transfer for stream I/O: `GETBLK` / `PUTBLK` (2026-12-05)

After the MMU skip the profile still showed two kernel calls per file byte: `Fread` called `GETC` per byte, and the `fsfat` daemon called `PUTC` per byte (plus its own per byte bookkeeping of the 32 bit file position). New kernel calls (`os/arch/litex/kernel/streams.a65`, jump table entries `OSA2KERNEL+$6f` / `+$72`, defined in `os/arch/litex/kernel.i65`) move up to 63 bytes (the stream ring) between a stream and the caller's `PCBUF` in one call; `Fread`/`Fwrite` (`lib6502/libfile.a65`) and the daemon's `xfread`/`xfwrite` (`sysapps/fs/fsfat/file.a65`) use them, with the bookkeeping per chunk. `devices.a65` moved below the ROM gap (`kernel/kernel.a65`), the code behind it was full.

| `rdtest c:ged` (27911 bytes) | before (MMU skip) | with block transfer |
|---|---|---|
| simulation, sample windows (cycles) | 226 | 79 (2.9x fewer) |
| i9 (`i9full_s2`, OS loaded into RAM) | 4.19 s, 6.5 KB/s | **1.72 s, 15.9 KB/s** |
| `ged` start to screen | 3.4 s | 2.1 s (loading a file into the editor: 10.4 -> 3.6 s) |
| `ls c:` | 3.3 s | 1.7 s |

Same checksum `4cfddc46` on the board and in the simulation; `wrtest` (write 3 x 1000 bytes, read back) gives equal sums on both; a `ged` edit/save/`cat` session works. `tests/test_sim.py` + `tests/test_gkdev.py`: 19 passed, 1 failed (`TestRebootDevice`, fails without the change too). In total 6.6x over the first measurement (2.4 KB/s, before the BRAM fast path and the cache).

Caveat for programs: `Fread` and `Fwrite` now use `PCBUF` (`$0200-$02FF`) as a transfer buffer, so its content does not survive a call (it never was safe to rely on: `Fopen`, `FORK`, `SEND` and `DEVCMD` use it too). A task with several threads must not use `PCBUF` in one thread while another reads or writes a file.


## Console input on the i9 (2026-12-06, measured with the hub and directly through litex_server)
- One UARTBone transaction: 1.4 ms (read), a posted write 0.04 ms. Console output (`cat kdefs.i65`): 3.1 KB/s.
- Input was about 20 characters/s: `Console.send` read `uart_xover_txfull` after every character, and the next transaction after a write waits about 40 ms while the 6502 handles the byte. The crossover's transmit FIFO has depth 1, so `txfull` is no flow control anyway. Now `tools/xover.py` writes chunks of 8 after `uart_rxempty` (the 6502's own receive FIFO, 16 deep) reads empty: 40 characters in 0.32 s instead of 1.8 s.
- A key in `ged` costs 100 ms (a plain character) to 160 ms (an arrow key: three input bytes), and a whole-screen redraw (297 bytes) takes about as long as a cursor move: the cost is the 6502, not the amount drawn (`ged` already sends only the changed columns).
- `ser_litex.a65` lost input bytes when the stream (about 64 bytes) was full (paste of 406 characters into `ged`: 65 arrived). A full stream now leaves the byte in the UART FIFO (receive event off until the next timer tick), so the host waits.
