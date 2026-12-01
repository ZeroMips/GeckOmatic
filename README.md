# GeckOmatic: GeckOS on a 6502 inside a LiteX SoC (Lattice ECP5)

A soft 6502 ([Arlet Ottens' verilog-6502](https://github.com/Arlet/verilog-6502); a real W65C02S can take its place later) behind a Wishbone bridge with a CS/A65 style MMU, in a [LiteX](https://github.com/enjoy-digital/litex)
SoC with SDRAM, SPI flash, Ethernet and [Xosera](https://github.com/XarkLabs/Xosera) video, running [GeckOS V2](https://github.com/fachat/GeckOS-V2) (André Fachat's multitasking 6502 OS, OS/A65) with LiteX drivers.
Boards: the **Lattice ECP5 Versa** (DDR3, PCIe host link through the open [ecp5-pcie-core](https://github.com/eibach/ecp5-pcie-core), sits in a PC) and the **Colorlight i9** (SDR SDRAM, two gigabit PHYs, HDMI; a 5A-75B also elaborates).

```
 6502 (soft core) --- bridge + MMU (4 KB blocks, 1 MB physical) --- Wishbone --- SDRAM / BRAM / SPI flash
        |                  |                                            |--- LiteEth MAC (GeckOS IP stack, slipd)
   IRQ, timer, UART     CSR window ($E800), device port ($EFA0)           |--- Xosera video (DVI Pmod, HDMI) --- UDP video stream
                                                                         `--- PC floppy reader (boots GeckOS from a floppy)
```

## Status

| | |
|---|---|
| Simulation (Verilator) | GeckOS boots to the `lsh` shell from a FAT disk, runs `ls`, C and assembly programs |
| Colorlight i9 on the board | UARTBone, SDRAM, flash, boot firmware, GeckOS netboot (`lsh`), slipd/slipmind over 100 Mbit and 1 Gbit, Xosera on the DVI Pmod, **UDP video stream of the screen**, **boot ROM**: a reset runs the BIOS from the flash and boots GeckOS from it ([docs/BOOTROM.md](docs/BOOTROM.md)) |
| Versa on the board | PCIe link and host tools, DDR3 initialized from the host, Ethernet MAC (results in [docs/HARDWARE.md](docs/HARDWARE.md), [docs/NETWORKING.md](docs/NETWORKING.md)); GeckOS on this board: see [os/README.md](os/README.md) |
| Floppy drive (PC 3.5", HD and DD) | MFM decoder, stepper and track reader in gateware; **on a real drive:** disk dump byte-identical, GeckOS drive `d:` reads files, the BIOS loads a flash-layout image from a FAT12 floppy and boots GeckOS from it (simulation and real disk) ([docs/FLOPPY.md](docs/FLOPPY.md)) |

## How this was made

GeckOmatic is a personal project, developed with [Claude Code](https://claude.com/claude-code) (an AI coding assistant): the AI wrote most of the code, tests and documentation; the author decided what to build, ran every hardware step on the boards (flashing, cabling, the floppy drive) and checked the results.
Everything in the status table above was run on the hardware or in the simulation named there; unverified items are marked **[VERIFY]**. `CLAUDE.md` is the working-rules file the assistant reads. Commits made with the assistant say so in their `Co-Authored-By` line.

Nothing is released or stable: this is a development tree. Items marked **[VERIFY]** in the docs are unverified.

## Get started

```sh
git clone --recurse-submodules https://github.com/ZeroMips/GeckOmatic.git     # third_party/ holds pinned submodules (GeckOS-V2, xa65, verilog-6502, xosera, ecp5-pcie-core)
cd GeckOmatic
./setup/setup.sh                          # LiteX and friends into deps/, the toolchain symlinks (see third_party/ecp5-pcie-core/setup), llvm-mos SDK
make -C third_party/xa65/xa               # the 6502 assembler and o65 tools
source env.sh                             # OSS CAD Suite, the Python venv, xa65 and nextpnr on the PATH (run it in every new shell)
python3 -m pytest -q tests                # unit tests (Migen simulation, seconds to minutes)
RUN_SIM=1 python3 -m pytest -q tests      # + Verilator simulations of the whole SoC
```

Run GeckOS and your own programs in the simulation (about a minute to boot):

```sh
tools/gkrun.py examples/hello.c --cmd "hello a b"       # C program (llvm-mos), argument passing, printf
tools/gkrun.py examples/hellos.a65 --cmd hellos         # assembly (xa65)
tools/gkrun.py examples/hello.c --shell                 # interactive console
make -C examples                                        # your own projects: a Makefile that includes sdk/gk.mk (docs/GECKOS-SDK.md)
```

Build a bitstream (the user runs all hardware steps; **never reconfigure the FPGA without meaning to**, see the runbook rules in [CLAUDE.md](CLAUDE.md)):

```sh
# Colorlight i9 (~20 min): 6502, Ethernet, Xosera, UDP video, floppy reader
python3 gateware/geckos_colorlight.py --with-6502 --firmware hello --with-ethernet --with-xosera --with-udp-video --with-floppy --seed 1 --build --output-dir build/i9_s1
# Versa (~25 min): PCIe, 6502, Xosera
python3 gateware/geckos_versa.py --ltssm-autostart --flash-freq 62.0 --with-6502 --firmware hello --build
```

The boards, the host tools and the bring-up order are in [docs/HARDWARE.md](docs/HARDWARE.md) (Versa) and [docs/COLORLIGHT-I9.md](docs/COLORLIGHT-I9.md) (i9).

## What is where

| Path | Contents |
|---|---|
| `gateware/` | Migen/LiteX modules: 6502 bridge, MMU, CSR window, IRQ and CPU control, Xosera glue, Ethernet stages, UDP video streamer (`udp_video.py`), floppy reader (`floppy.py`); targets `geckos_versa.py`, `geckos_colorlight.py` |
| `os/` | the GeckOS port (`os/arch/litex`: kernel init, UART, Ethernet and block drivers), build and disk image ([os/README.md](os/README.md)) |
| `firmware/` | 6502 boot firmware in C (llvm-mos): SDRAM init, memtest, boot from the flash, a floppy or the network (TFTP), a LiteX style prompt; `bootrom/` the 256 byte boot ROM source |
| `sdk/`, `examples/` | C and assembly programs for GeckOS: runtime, linker script, examples ([docs/GECKOS-DEV.md](docs/GECKOS-DEV.md), [docs/GECKOS-SDK.md](docs/GECKOS-SDK.md)) |
| `tools/` | host tools: `gk.py` (memory, CSRs, CPU, disk), `busscope.py` (bus trace and screen web UI), `gkcc.py` / `gkrun.py` (build and run programs), UDP video viewers, floppy tools (`floppyctl.py`, `mkfloppy.py`), flash tools (`fwflash.py`, `spiflash.py`, `flash_image.py`) and network utilities (`nettest.py`, `mdio.py`) |
| `host/geckos-view/` | Rust service for the host: live screen (PCIe DMA or the FPGA's UDP stream), web console, TFTP server, bus scope |
| `driver/` | Linux kernel driver for the frame DMA (Versa) |
| `sim/`, `tests/` | Verilator SoC simulation, unit and system tests |
| `docs/` | design, plans, measurements, board results (index below) |
| `third_party/` | pinned submodules; **do not edit them** (the port overrides files through the include order) |

## Documentation

| | |
|---|---|
| [docs/DESIGN.md](docs/DESIGN.md), [docs/PLAN.md](docs/PLAN.md) | the design decisions and the first port plan |
| [docs/HARDWARE.md](docs/HARDWARE.md), [docs/COLORLIGHT-I9.md](docs/COLORLIGHT-I9.md) | bring-up checklists and results for the Versa and the i9 |
| [docs/GECKOS-DEV.md](docs/GECKOS-DEV.md), [docs/GECKOS-SDK.md](docs/GECKOS-SDK.md) | writing and running GeckOS programs; the SDK manual |
| [docs/GECKOS-MEMORY.md](docs/GECKOS-MEMORY.md) | the memory layout of a GeckOS task: physical map, block allocator, address map, first block, heap, program size limit (checked on the board) |
| [docs/NETWORKING.md](docs/NETWORKING.md), [docs/PLAN-udp-video.md](docs/PLAN-udp-video.md) | Ethernet, the GeckOS IP stack, the UDP video stream and its packet format |
| [docs/FLOPPY.md](docs/FLOPPY.md) | the floppy drive: Pmod pins, decoder, host tool, test disk, status |
| [docs/BIOS-on-6502.md](docs/BIOS-on-6502.md), [docs/measurements.md](docs/measurements.md) | boot firmware, area and timing numbers |
| [CLAUDE.md](CLAUDE.md) | working rules, commands and the layout notes the AI assistant uses |

## Licenses

Our own sources carry `SPDX-License-Identifier: BSD-2-Clause` headers. The third-party parts keep their licenses: GeckOS V2 and the files of `os/arch/litex` derived from it are GPL-2.0, xa65 GPL-2.0, Xosera MIT, verilog-6502 permissive
(keep the notice), the other submodules as in their repositories. The top-level `LICENSE` (BSD-2-Clause) covers our own sources; `os/COPYING` is the GPL-2.0 text for the GeckOS derived files in `os/`. `demos/xoboing` is MIT (0xTJ's Xoboing via Xosera; `demos/xoboing/LICENSE`).

## Credits

GeckOmatic stands on the work of others: [André Fachat](https://github.com/fachat) (GeckOS V2 / OS/A65, xa65), [Arlet Ottens](https://github.com/Arlet/verilog-6502) (the soft 6502), [Xark](https://github.com/XarkLabs/Xosera) (Xosera video),
[Enjoy-Digital](https://github.com/enjoy-digital/litex) (LiteX, LiteDRAM, LiteEth and friends), the [llvm-mos](https://llvm-mos.org/) project (C for the 6502) and the open FPGA toolchain (Yosys, nextpnr, Project Trellis, OSS CAD Suite).
The floppy pieces build on the author's `ZeroMips/pmod-floppy` and `ZeroMips/floppy-fun`; the Boing demo is a port of the Xosera demo in `ZeroMips/zeromips-playground`.
