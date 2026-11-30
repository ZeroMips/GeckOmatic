# Plan: first port, soft 6502 + GeckOS on the ECP5 Versa (LiteX, PCIe core pinned)

## Context
`w65c02-litex-versa-HANDOFF.md` describes a W65C02S on the Versa headers as a Wishbone master of a LiteX SoC,
with the Versa in a PCIe slot (open `ecp5-pcie-core`) and GeckOS V2 ported on top. This plan covers the **first
port**: everything except the real CPU. A **soft 6502** runs in the FPGA behind the same bridge the W65C02S will
use later and runs **GeckOS** (CS/A65 MMU model) with a LiteX UART console. **MMU, DDR3 (LiteDRAM) and SPI flash
(LiteSPI) are part of the first gateware**, not later additions. The soft core is only the stand-in for the CPU.
Dependencies are the versions pinned in `ecp5-pcie-core/setup/versions.lock` (litepcie `5883950` branch
`ecp5-soft-phy`, liteiclink `a2329ef`, litex `0f008ae`, litex-boards `1ed2595`, litescope `d45c238`, migen `4c2ae8d`).
The lock does **not** pin `litedram` and `litespi`, which are needed now: we add our own `versions.lock` entries,
taking the commits that are checked out in `lattice-pcie/dev` (litedram `4232944`, litespi `439b34a`; both clean
`master`) unless the build shows a problem. `lattice-pcie/dev`'s uncommitted litepcie/liteiclink changes are not used.

## DMA: not required, drop it
- `add_pcie(ndmas=0)` is the LiteX default. The BAR0 Wishbone master (`LitePCIeWishboneMaster`, a `bus.add_master`)
  and MSI exist **independently of the DMAs** (`dev/litex/litex/soc/integration/soc.py:3426`);
  `bench/soft/versa.py` only sets `ndmas=1, with_dma_loopback=True`.
- Size. Full bring-up build (1 DMA + loopback, 1024-deep buffers, LiteScope 1024, LTSSM tracer, 128K BAR0;
  `lattice-pcie/build/versa_wizard_f62_s4/litex.log`): **24,446 LUT4 (55%), 10,780 FF, 56 DP16KD (51%)**. Stub
  without DMA/analyzer/DCU (`docs/timing-check.md`): 9,397 LUT4 (21%), 4,495 FF, 7 DP16KD. The ~15k LUT / ~49 BRAM
  difference is DMA + loopback + analyzer + real DCU wrapper; the DMA share alone has never been measured. **Step 1
  measures it.** DDR3 + LiteSPI need roughly 4-5k LUT, so the budget works.
- Nothing needs DMA: host to 6502 traffic is CSRs, a console byte stream and loading images (<=64 KB over UARTBone
  in about 0.5 s at 3 Mbaud). Later bulk transfers can use a DDR3 mailbox + MSI doorbell.
- Linux: `litex_server --pcie` maps BAR0 through sysfs, no kernel driver needed. The `litepcie` driver with
  `DMA_CHANNELS=0` creates no `/dev/litepcie*` but still registers the `liteuart` tty for the crossover UART
  (`software/kernel/main.c:1176,1384`). **[VERIFY]** probe succeeds with zero channels; fallback: don't load the
  driver, or `ndmas=1` with small buffers for driver tests only.
- Caveat: `add_pcie` maps BAR0 (128K) to `csr_origin`, so over PCIe the host sees only CSRs, not RAM. Images are
  loaded via UARTBone first; a PCIe memory window is a later add-on.

## MMU from the beginning: yes
- GeckOS csa65 cannot run without it: `kinit.a65` writes the MMU registers, `kenv.a65` switches environments with
  `MMU+1..+11` (`setmmu12`, `memtask`/`memsys` borrow page 3), `inirom.a65` reads them back. A no-MMU GeckOS is a
  different port (stack copy/split, shared `$02xx` SEND buffer; `doc/nommu.7.adoc`) that would be thrown away.
- Cost ~130 FF and <200 LUT; the mapped address sits in front of a Wishbone cycle that is stalled anyway.
- Identity reset (also on CPU reset) makes it invisible to hello-world; unit-testable on its own.
- Physical map (1 MB): blocks `$00-$0F` BRAM 64 KB (kernel/lib, SYSPAGE, hot pages), `$10-$EF` DDR3 task pool
  (up to 896 KB), `$F0-$FF` 64 KB SPI flash window (read-only, base set by a CSR).

## DDR3 initialization: can the 6502 do it (llvm-mos)? Yes, with a scoped approach
Problem: the ECP5 DDR PHY needs software write/read leveling (LiteX BIOS `liblitedram/sdram.c`, 2,983 lines) and the
design has no CPU. Options considered: a tiny RISC-V running the unmodified BIOS (costs BRAM and abandons
`cpu_type=None`), a Python port of `sdram.c` (large and risky), or the 6502 itself.
- **llvm-mos is usable**: prebuilt SDK `llvm-mos-sdk` v23.4.0 (`llvm-mos-linux.tar.xz`), 65C02 target
  (`-mcpu=mosw65c02`); not installed here, so install it user-space and pin it. A bare-metal "mos-sim"-style target
  with our own linker script and startup is enough.
- **Do not compile the unmodified `sdram.c`.** It targets DDR3/DDR4, all PHYs, SPD and memtests, and 32-bit math is
  expensive on a 6502; a 64 KB address space is probably not enough for it (**[VERIFY]** by compiling; I have not).
  Write a compact ECP5-DDR3-only routine in C instead: it takes the DFII init sequence and the leveling logic from
  `sdram.c`, with a small scan limited to this board (single 16-bit MT41K64M16, 1:2 rate, 75 MHz).
- **Staging, lowest risk first:**
  1. *Reference.* One calibration run with the stock LiteX Versa target (`litex_boards/targets/lattice_versa_ecp5.py`,
     `--cpu-type serv`, same 75 MHz / 1:2 clocks) records the BIOS output and the leveling values it ends up with.
  2. *Host replay.* A Python tool (`tools/ddr3_init.py`, `RemoteClient` over UARTBone or BAR0) performs the init
     sequence plus the leveling on **our** SoC. This proves DDR3, our clock tree and the CSR access before any 6502 code.
  3. *6502 boot firmware* (`firmware/boot`, C via llvm-mos): the same sequence, then a DDR3 memtest and a flash
     copy or "wait for host". It is baked into the BRAM init contents at the reset vector, so reset always starts it.
     Static leveling constants from step 1 are acceptable for v1; dynamic leveling is a follow-up.
- Requirement on the CSR map: the 6502 must see the `ddrphy` and `sdram` (DFII) CSRs. Each 6502 slot is 128 bytes
  (32 32-bit CSRs). **[VERIFY]** from `csr.csv` that `ddrphy` and `sdram` fit one or two slots each; if not, use two
  slots for them.
- Both DDR3 timing and clocks are validated by the host script first, so the 6502 firmware is the third attempt, not
  the first.

## Clocking
- `pcie_link` stays 75 MHz (the DLL does not close at 125 MHz). `sys` becomes **75 MHz**, the LiteX Versa
  default, derived from the 150 MHz `sys2x` DDR edge clock (`ECLKSYNCB` + `CLKDIVF`) instead of the 62.5 MHz PLL output
  in `bench/soft/versa.py`. That was lowered to 62.5 MHz only because the DMA logic did not close; without DMA the
  stub measured 94 MHz Fmax for `sys` at 75 MHz (`docs/timing-check.md`). `pcie_phy.add_timing_constraints(cd_sys.clk)`
  stays. **[VERIFY]** PLL count (ECP5 has 4) with the PCIe clocking, DDR bank 6 / 3.3 V header banks, timing at 75 MHz.
- PHI2 for the 6502 is a clock enable from `sys`; the bridge stalls it until `ack` (DDR3 latency ~20-40 `sys` clocks
  is invisible at 1-2 MHz).

## Steps

### 0. Repo and dependencies
- `git init` in the project directory; move the handoff to `docs/DESIGN.md`; `CLAUDE.md` pointing to it
  (rules from the runbook: never flash the SPI flash or reconfigure the FPGA unless asked; host must be halted).
- Reuse the pinned flow: `ecp5-pcie-core/setup/{install-toolchain,setup}.sh` + `versions.lock` as the pinned
  dependency (git submodule `third_party/ecp5-pcie-core`, or run it in the existing checkout; the 2026-10-30 OSS CAD
  Suite is already at `lattice-pcie/toolchain/alt/20261030` and can be reused). Our `setup/versions.lock` adds
  `litedram`, `litespi`, GeckOS-V2, `xa65` (+ `file65`/`reloc65`) and llvm-mos-sdk.
- Our `env.sh` sources that environment.

### 1. SoC target `gateware/geckos_versa.py` and the measurements
- Derived from `deps/litepcie/bench/soft/versa.py` (copy of ~100 lines; `SoftPHYSoC` hardcodes `ndmas=1`) with:
  - CRG from `litex_boards/targets/lattice_versa_ecp5.py` (`init`, `sys2x`, `sys` at 75 MHz) plus the PCIe clocks;
  - `add_pcie(ndmas=0, address_width=32)`, `SoftPCIEPHY` with `bar0_size=0x20000`, refclk enable, LEDs;
  - `add_uart("crossover+uartbone")` (crossover for the 6502/host console; UARTBone is the always-on debug path);
  - DDR3: `ECP5DDRPHY` + `MT41K64M16(sys_clk_freq, "1:2")` via `add_sdram`, **no L2 cache** (no CPU cache lines);
  - SPI flash: `add_spi_flash(mode="4x", module=N25Q128A13, clk_freq=...)` (platform has `spiflash4x` pins and
    LiteSPI has the `USRMCLK` path in `litespi/phy/lattice.py`): memory-mapped region plus `spiflash_master` CSRs,
    the clock via `USRMCLK`; LiteScope off by default (flag).
  - `--analog wizard --ltssm-autostart --flash-freq 62.0 --driver` as in `setup/build.sh`.
- First build with no CPU and no 6502 BRAM: record LUT/FF/DP16KD and Fmax next to the baseline (24,446 / 55%) and the
  stub (9,397 / 21%). This answers "how much does DMA cost" in numbers, shows the DDR3+SPI cost and is the regression
  check that enumeration still works (hardware part run by the user).

### 2. Bridge and 6502 side (gateware, Migen) in `gateware/`
- `bus6502.py`: pin-level CPU interface (a[16], d_in, d_out, rwb, sync, rdy, irq, nmi, rst) shared by the soft core
  and the real W65C02S. `cpu_bridge.py`: clock-enable PHI2 generator that stalls until Wishbone `ack`, one
  read/write strobe per 6502 cycle, byte lanes (`adr=byte>>2`, `sel=1<<byte[1:0]`), registered mapped address.
- `csr_window.py`: I/O window decoded before the MMU, CSR slot mapper (`$E800 + n*$80 + off` to
  `CSR_BASE + n*$800 + off`), 32-bit latch (read byte 0 latches the word, write byte 3 commits). **[VERIFY]** in
  LiteX whether the Wishbone-to-CSR bridge ignores `sel` (decides if the latch is needed). Fix the slot order with an
  explicit `csr_map` (uart, timer0, ddrphy, sdram, spiflash_master, cpu_ctrl, irq_ctrl...).
- `mmu.py`: CS/A65 MMU, 16 x 8-bit, identity reset on system and CPU reset, readable, as in handoff section 7.
  **Address-map correction:** GeckOS `csa65.i65` also has `SYSPORT = $EFE0`. Use `$EF80-$EFDF` local registers,
  `$EFE0-$EFEF` a SYSPORT shim (only the bits the kernel reads, e.g. `SYS_TIRQ`), `$EFF0-$EFFF` the MMU.
- Physical-to-bus mapper: blocks `$00-$0F` to BRAM, `$10-$EF` to `main_ram`/DDR3 plus offset, `$F0-$FF` to the SPI flash
  mmap region plus a CSR base. Flash writes/erases only through the `spiflash_master` CSRs; a host tool
  (`tools/flash_protect.py`) sets the N25Q block-protect bits over the bitstream region (0-2 MB), since WP#/HOLD# are
  DQ2/DQ3 in quad mode.
- `irq_ctrl.py`, `cpu_ctrl.py` (reset hold default, run/stop, single-cycle step, step to SYNC, breakpoint on SYNC).
  The first port needs reset hold + IRQ controller.
- BRAM: 64 KB, initialized with the boot firmware image at the reset vector; the rest is loaded by the host or from flash.
- Soft core: Arlet Ottens' `verilog-6502` behind `bus6502.py` (expects synchronous memory, `RDY` for wait states: fits
  the stalling bridge). **Resolved (2026-11-13):** GitHub shows no license for the repo, but the header of `cpu.v` grants use "in any
  project (commercial or not), as long as you keep this message, and the copyright notice": keep that header. The core is
  NMOS-only, which is enough: `arch/csa65/csa_init.a65` has `#undef CMOSCPU` (the flag is for Rockwell CMOS bit
  instructions), so csa65 is built as NMOS code. The other candidates found are not better licensed on GitHub (M65C02A:
  none; MiSTer T65: none; its header license not checked). Caveat: Arlet's core is not necessarily cycle-exact (dummy
  and read-modify-write cycles), which matters for CSRs with side effects; the real W65C02S differs from NMOS there too.
  Keep it replaceable (T65 as a cycle-accurate cross-check later).

### 3. Simulation (before hardware)
- Migen unit tests in `tests/`: bridge, MMU (reset/readback/remap/I/O bypass), CSR slot mapping, latch, IRQ controller,
  physical map (BRAM/DDR3/flash windows).
- `sim/sim_geckos.py`: LiteX Verilator SoC without PCIe, with the LiteDRAM `SDRAMPHYModel` for DDR3 and a flash model:
  soft core + bridge + MMU + BRAM + DDR3 + crossover UART. The boot firmware (DDR3 init is trivial against the model),
  hello-world and then GeckOS must print to the UART.

### 4. Host tools and firmware
- `tools/csr2xa.py` and `tools/csr2h.py`: `csr.csv` to an xa include and a C header with 6502 addresses
  (`IO_BASE + slot*$80 + offset`), regenerated on every gateware build.
- `tools/load6502.py` (`RemoteClient`): hold reset, write `kern.bin`/`lib.bin`/`rom.bin` to physical memory
  (BRAM, DDR3), release reset. `tools/ddr3_init.py` (host replay) as above.
- `firmware/boot` (llvm-mos C): DDR3 init and memtest, flash copy, jump to GeckOS.
- Console: `litex_server --uart --uart-port /dev/ttyUSB1`, then `litex_term crossover`.

### 5. GeckOS port (`os/arch/litex`, a copy of `arch/csa65` in our repo; upstream tree untouched)
- Keep `MMU=$eff0`, `BLKSIZ=$1000`, `kenv.a65`. Replace `startmem` in `kinit.a65` with an `ENMEM` loop over BRAM and
  the DDR3 blocks (skip SYSPAGE); check `MBLOCKS` covers the 256 blocks.
- Replace VIA/ACIA/video devices (`csa_devices.a65`) by LiteX drivers: UART console (TX waits on `TXFULL`, RX pops with a
  write of `2` to `EV_PENDING`, code in handoff section 8), Timer as the system tick through the IRQ controller, later a
  LiteSPI block driver.
- Check NMOS/CMOS assumptions (`CMOSCPU`), the `$EFE0` SYSPORT usage and the Makefile layout (kernel at `$E200`-`$E7FF` and
  `$F000`-`$FFFF`, lib at `$CC00`; the Makefile comment says `$E400` while `OSA2KERNEL=57856`=`$E200`: read the real map).
- Milestones: (a) hello-world + DDR3 memtest over the UART in simulation and on hardware; (b) GeckOS boots to the shell
  in simulation; (c) same on hardware, then a second task and the timer tick; (d) the flash window holds a file or the boot image.

### 6. Hardware bring-up (the user runs flashing and cold boots per runbook)
1. Bitstream from step 1: host enumerates, `litex_server --pcie`, `litex_cli --regs`, DDR3 init with the host script.
2. Full image: boot firmware initializes DDR3, GeckOS is loaded via UARTBone, `litex_term crossover` shows the prompt.
3. Later (not in this plan): real W65C02S on X3/X4, LiteScope on the bridge, boot from flash, LiteEth.

## Verification
- Step 1: nextpnr utilization and Fmax table against the baseline and the stub; `lspci -nn` shows `1204:ec11`, Region 0
  128K (user-run); DDR3 init and a memtest pass (host script).
- Step 3: `pytest tests/` green; `sim_geckos.py` prints the banner/prompt on the simulated UART.
- Step 6: post-route timing met at 75 MHz `sys` and `pcie_link`; GeckOS shell reachable through `--uart` and `--pcie`.

## Open [VERIFY] items carried into implementation
Driver with zero DMA channels; Wishbone-CSR `sel` handling; whether `ddrphy`/`sdram` CSRs fit 128-byte slots; size of a
llvm-mos build of the leveling routine; ECP5 PLL count and timing at 75 MHz with PCIe + DDR3; actual Versa DDR3 part
(`MT41K64M16` from litex-boards); Arlet core license and 65C02 need; GeckOS memory map and `SYSPORT` usage; the handoff's
W65C02S pinout and UART balls (not needed until the real CPU).
