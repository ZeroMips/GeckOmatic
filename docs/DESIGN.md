# W65C02S + LiteX on ECP5 Versa — Design Handoff

Handoff from a design discussion (2026-11-13) for continuing in Claude Code.
Owner: Dirk Eibach. Drop this file into the new project repo (e.g. as `docs/DESIGN.md`,
and reference it from `CLAUDE.md`).

Items marked **[VERIFY]** were stated from memory or inferred and must be checked
against source/datasheets before relying on them.

---

## 1. Goal

A real WDC W65C02S CPU (breadboard) connected to the expansion headers of a Lattice
ECP5 Versa board (LFE5UM-45F, non-5G), integrated into a LiteX SoC as a Wishbone bus
master. The Versa sits in a PCIe slot of a Linux host; the host talks to the SoC through
the owner's open-source LitePCIe soft-PHY core. End goal: port GeckOS V2 (André
Fachat's multitasking 6502 OS) to this machine, with LiteX peripherals and LiteX host
tooling.

## 2. Existing assets

- **ecp5-pcie-core** — https://github.com/eibach/ecp5-pcie-core
  - Open PCIe endpoint for ECP5: LitePCIe with a soft PHY on the ECP5 SERDES
    (LiteICLink transceiver wrappers). Gen1 x1.
  - BAR0 (128K region), MSI, scatter-gather DMA. Works with the **unmodified LitePCIe
    Linux driver**.
  - Measured: DMA loopback 1.66 Gbit/s; BAR0 read latency ~1.66 µs.
  - Toolchain: yosys, nextpnr-ecp5, Project Trellis, openFPGALoader.
  - Runbook caveats: the bitstream must be in SPI flash and the host cold-booted (the BIOS
    hides the root port unless the card links during POST); J4 jumper on pins 3–5;
    **reconfiguring the FPGA while the card is enumerated froze the host.**
  - Test host: Fujitsu FUTRO S920, Arch Linux.
- **Prior 6502 work**: a WD 6502 connected to an iCE40 (Xosera,
  https://zeromips.org/posts/2022-03-20-xosera/). Bus timing debugged there with a logic
  analyzer.
- **GeckOS V2** — https://github.com/fachat/GeckOS-V2 (GPL-2.0, xa assembler).

## 3. Key decisions

| Topic | Decision |
|---|---|
| CPU voltage | W65C02S at **3.3 V**, wired directly; no level shifters (the header banks are 3.3 V, see §4) |
| Clocking | The **FPGA generates PHI2** and stretches the clock (the W65C02S is fully static) to absorb Wishbone latency. RDY is not used for wait states at first. |
| SoC | LiteX, `cpu_type=None`. The 6502 bridge is a Wishbone **bus master** (`soc.bus.add_master`), next to LitePCIe's Wishbone bridge (BAR0) and DMA. |
| CSR width | Keep **`csr_data_width=32`** (needed by the LitePCIe driver and the LiteX host tools). The bridge adapts for the 6502. |
| Console | `uart_name="crossover+uartbone"`: the 6502 uses the crossover UART; the host reaches it via `litex_server --pcie …` **or** `litex_server --uart …` (USB-UART), then `litex_term crossover`. |
| 6502 drivers | GeckOS drivers for **LiteX** peripherals (UART, Timer, SPI flash, later LiteEth), not emulated legacy chips. |
| MMU | **Register-compatible with the CS/A65 MMU** so GeckOS's CS/A memory management runs unchanged (§7). |
| Partial reconfiguration | Not pursued. Instead, try PCI remove → reprogram → rescan (§10). |

## 4. Hardware: Versa expansion headers

Source: ECP5 Versa Development Board User Guide FPGA-EB-02021 **v2.4**. Fig. A.1 (Board
Block Design, p. 23) shows both expansion ports at **3.3 V on Bank 0 and Bank 1**. Pin
table: Table 12 "Expansion Connections". The header connectors are named **X3** and **X4**
(2×20).

Header power pins: X3 pins 25/27/35/37/39 = 3.3 V; X3 pins 3/23 = **2.5 V (do not use
for VDD)**; X3 pin 21 = 5 V input. GND: X3 1,22,24,26,28,30,32,34,36,38,40; X4
2,19,22,24,26,30,34,40.
Avoid X4 pin 1 (RESOUT#, A8) and X4 pin 38 (CARDSEL#, A7).

### Pin mapping (W65C02S DIP-40 pinout **[VERIFY against WDC datasheet]**)

X4 — address/data:

| Signal | 6502 pin | X4 pin | FPGA ball |
|---|---|---|---|
| A0..A5 | 9..14 | 3,4,5,6,7,8 | A12,A13,B13,C13,D13,E13 |
| A6..A11 | 15..20 | 9,10,11,12,13,14 | A14,C14,D14,E14,D11,C10 |
| A12..A15 | 22..25 | 15,16,17,18 | A9,B10,D12,E12 |
| D0..D3 | 33,32,31,30 | 21,23,25,27 | B15,C15,D15,E15 |
| D4..D7 | 29,28,27,26 | 28,29,31,32 | A16,B16,C16,D16 |
| RWB | 34 | 33 | B17 |
| SYNC | 7 | 35 | C17 |
| VPB (opt) | 1 | 36 | A17 |
| MLB (opt) | 5 | 37 | B18 |
| spare | – | 39 | A18 |

X3 — clock/control:

| Signal | 6502 pin | X3 pin | FPGA ball | Notes |
|---|---|---|---|---|
| PHI2 | 37 | 4 | B19 | FPGA output; 33–68 Ω series resistor |
| RESB | 40 | 5 | B12 | 10k pull-up |
| RDY | 2 | 6 | B9 | **Bidirectional on WDC (WAI drives it low)**: 3.3k pull-up; FPGA drives it open-drain only |
| IRQB | 4 | 7 | E6 | 10k pull-up |
| NMIB | 6 | 8 | D6 | 10k pull-up |
| BE | 36 | 9 | E7 | 10k pull-up |
| VDD | 8 | 25 or 27 | – | 3.3 V |
| GND | 21 | several | – | use 4–5 ground wires |

X3 pins 10–20 (IO35–IO45) are free. On the 6502: SOB (38) tied to VDD; PHI1O (3) and
PHI2O (39) unconnected; pin 35 NC; 100 nF across pins 8/21 plus about 10 µF on the rail.

Bring-up: first a bitstream that drives one header pin high, measure 3.3 V. Start PHI2
around 1 MHz on the breadboard; 2–4 MHz is a realistic target. The W65C02S max clock at
3.3 V is lower than at 5 V **[VERIFY datasheet]**.

LiteX IO extension:

```python
_cpu6502_io = [
    ("cpu6502", 0,
        Subsignal("a",    Pins("A12 A13 B13 C13 D13 E13 A14 C14 D14 E14 D11 C10 A9 B10 D12 E12")),
        Subsignal("d",    Pins("B15 C15 D15 E15 A16 B16 C16 D16")),
        Subsignal("rwb",  Pins("B17")),
        Subsignal("sync", Pins("C17")),
        Subsignal("vpb",  Pins("A17")),
        Subsignal("mlb",  Pins("B18")),
        Subsignal("phi2", Pins("B19")),
        Subsignal("resb", Pins("B12")),
        Subsignal("rdy",  Pins("B9"), Misc("PULLMODE=UP")),
        Subsignal("irqb", Pins("E6")),
        Subsignal("nmib", Pins("D6")),
        Subsignal("be",   Pins("E7")),
        IOStandard("LVCMOS33"),
    ),
]
```

### Other Versa resources

- **USB UART**: FT2232H. Channel A = JTAG, channel B = UART on balls A11 (net RXD_UART) and
  C11 (net TXD_UART), bank 0. LiteX Versa platform: rx=C11, tx=A11 **[VERIFY]**. Usually
  `/dev/ttyUSB1`; add a udev rule.
- **SPI flash**: Micron N25Q128A, 128 Mbit (16 MB), quad-capable (DQ2/DQ3 wired). The clock
  is the dedicated CCLK pin (U3), so it must be driven via the `USRMCLK` primitive (LiteSPI
  ECP5 support). The bitstream uses about 1.2 MB **[VERIFY with .bit size]**.
- **DDR3**: on board, supported by LiteDRAM in litex-boards `lattice_versa_ecp5`.

## 5. Architecture

```
Host ─PCIe─ LitePCIe endpoint ──► LitePCIeWishboneBridge (BAR0) ──┐
                 ├── DMA ──► Wishbone DMA reader/writer ───────────┤  LiteX SoC bus
                 └── MSI ◄── IRQs                                   │  (arbiter)
USB-UART ── UARTBone ──────────────────────────────────────────────┤
6502 ─header─ PHI2 bridge ──► Wishbone master ─────────────────────┘
                     │
        BRAM / DDR3 (LiteDRAM) / CSRs (crossover UART, Timer, LiteSPI, IRQ ctrl, CPU ctrl)
```

### 6502 bridge (to implement)

- **PHI2 generator / state machine**:
  1. PHI2 low phase: the address is valid; start the Wishbone cycle.
  2. Hold the phase until `ack`.
  3. On a read, drive D0–D7 **only while RWB=1 and PHI2 high**, release at the PHI2 fall.
  4. Writes: latch the data at the end of the PHI2-high phase.
- **One read/write strobe per 6502 cycle** (not per FPGA clock): this is essential for
  registers with read side effects.
- **Byte lanes**: `adr = byte_addr >> 2`, `sel = 1 << byte_addr[1:0]`,
  `dat_w = Replicate(d, 4)`; reads pick the lane.
- **32-bit CSR shadow latch**:
  - Reading byte 0 latches the full word; bytes 1–3 come from the latch.
  - Writes to bytes 0–2 go into the latch; writing byte 3 commits the full word.
  - 6502 rule: read the low byte first, write the high byte last.
  - Reason: the Wishbone→CSR bridge likely ignores `sel` **[VERIFY in LiteX source]**.
- **CPU control CSRs** (host-accessible): RESB hold, run/stop, single-cycle step (one PHI2
  pulse), single-instruction step (run until next SYNC), breakpoint address comparator on
  SYNC cycles, optional cycle trace buffer (read via DMA). Make all 6502 iteration
  possible without a bitstream reload.
- **IRQ controller** (no CPU IRQ controller with `cpu_type=None`): `irq_pending`,
  `irq_mask`, `IRQB = |(pending & mask)`. Sources numbered like `soc.irq` (uart, timer0,
  …). Drivers ack via their own `ev_pending`.
- **Debug**: LiteScope probes on the bridge (address, data, RWB, SYNC, PHI2, wait-state
  counter), usable via `litex_server`.
- **Bring-up path**:
  1. Soft 6502 core (Arlet Ottens' verilog-6502) behind the same bridge interface, in
     litex_sim/Verilator, then on hardware.
  2. Swap in the real W65C02S.

## 6. CPU address map

```
$0000–$E7FF  MMU-translated (see §7)
$E800–$EFFF  fixed I/O window, decoded on the CPU address BEFORE the MMU:
   $E800–$EF7F  15 × 128-byte LiteX CSR slots:
                $E800 + n*$80 + off  ->  CSR_BASE + n*$800 + off   (n = 0..14)
   $EF80–$EFEF  local bridge regs (IRQ controller, CPU/bridge status, flash window base…)
   $EFF0–$EFFF  MMU registers (read/write)
$F000–$FFFF  MMU-translated (kernel, vectors)
```

Rationale for CSR slots: LiteX gives each peripheral a 2 KB CSR page; the 6502-facing
peripherals use far less (the UART has 8 CSRs = 32 bytes). Peripherals with more than 32
CSRs (LiteDRAM PHY, LiteScope) are host-only.

**Generated include**: write a script `csr.csv`/`csr.json` → xa include with 6502
addresses (`IO_BASE + slot*$80 + offset`). Regenerate on every gateware build.

## 7. MMU (CS/A65-compatible)

Facts from the GeckOS source (checked in the repo):
- `doc/csa65.p.adoc`: 16 × 4 KB CPU blocks, each mapped to any of 256 blocks in a 1 MB
  bus address space.
- `arch/csa65/csa65.i65`: `MMU = $eff0`, `BLKSIZ = $1000`, `SYSPAGE = 0`.
- `arch/csa65/boot/inirom.a65` reads the MMU registers back (`lda $eff2,x`), so they **must
  be readable**.
- `arch/csa65/kernel/kinit.a65` writes an identity map at init. `startmem` RAM-tests and
  enables only up to 32 KB ("TODO: currently maximum 32k").
- `arch/csa65/kernel/kenv.a65`: environments remap only CPU pages 0–11
  (`TE_MMU_LEN = 12`, `$0000–$BFFF`); pages 12–15 are shared (lib6502, kernel, I/O).
  `memtask`/`memsys` swap mappings and borrow page 3 (`mempage = 3`) for kernel access.
  Each task has its own zero page, stack and PCBUF in its page 0.
- `doc/mmu.7.adoc`: memory registered via `ENMEM`, remapped via `SETBLK`, resized via
  `SBRK`.
- CS/A65 memory map: lib6502 `$C800–$E3FF`, kernel `$E400–$E7FF` and `$F000–$FFFF`, I/O
  `$E800–$EFFF`.

Hardware:
- 16 × 8-bit registers, reset to identity (`MMU[i] = i`) on system reset **and** on 6502
  reset (ResetInserter driven by the CPU-reset CSR).
- `phys[19:0] = { MMU[A15:12], A11:0 }`.
- Sketch:

```python
class MMU6502(Module):
    def __init__(self):
        self.cpu_adr  = Signal(16)
        self.phys_adr = Signal(20)
        self.is_io    = Signal()          # $E800-$EFFF, bypasses MMU
        self.is_mmu   = Signal()          # $EFF0-$EFFF
        self.we       = Signal()          # one strobe per 6502 write cycle
        self.din      = Signal(8)
        self.dout     = Signal(8)
        regs = Array(Signal(8, reset=i, name=f"mmu{i}") for i in range(16))
        self.comb += [
            self.is_io.eq(self.cpu_adr[11:16] == 0b11101),
            self.is_mmu.eq(self.cpu_adr[4:16] == 0xEFF),
            self.phys_adr.eq(Cat(self.cpu_adr[:12], regs[self.cpu_adr[12:16]])),
            self.dout.eq(regs[self.cpu_adr[:4]]),
        ]
        self.sync += If(self.we & self.is_mmu, regs[self.cpu_adr[:4]].eq(self.din))
```

Physical 1 MB → LiteX bus:

| Blocks | Target | Notes |
|---|---|---|
| `$00`–`$0F` (min.) | Block RAM | Boot image, SYSPAGE, lib6502 + kernel (CPU pages 12–15 after identity map), fast task page-0 blocks. **Aim for 96–128 KB (24–32 blocks)** if utilization allows (check LitePCIe/LiteScope BRAM use). |
| rest up to `$EF` | DDR3 (LiteDRAM `main_ram` + offset) | Task code/data; PHI2 stretching hides latency |
| `$F0`–`$FF` | 64 KB SPI flash window | Base set by a CSR; read-only; erase/program via LiteSPI master CSRs |

Optional, backward-compatible extras: high-bits register set for >1 MB; per-page
write-protect that drops writes and raises NMI (the 65C02 cannot abort; the 65C816's
ABORTB could); read-only CSR mirror of the MMU registers for host debugging.

## 8. Console / UART details

- Crossover UART: `uart_*` CSRs for the 6502, `uart_xover_*` for the host.
- Host:
  ```sh
  litex_server --pcie --pcie-bar 0000:01:00.0     # [VERIFY flags with --help]
  litex_server --uart --uart-port /dev/ttyUSB1
  litex_term crossover
  ```
- Possibly the LitePCIe kernel driver exposes the crossover UART as `/dev/ttyLXU*` with MSI
  **[VERIFY in litepcie/software/kernel]**.
- LiteX UART semantics for the 6502 driver: TX: wait while `UART_TXFULL != 0`, write
  `UART_RXTX`. RX: if `UART_RXEMPTY == 0`, read `UART_RXTX`, then **write `UART_EV_RX` (2)
  to `UART_EV_PENDING` to pop the FIFO** (reading rxtx alone does not pop).
  CSR order: rxtx, txfull, rxempty, ev_status, ev_pending, ev_enable, txempty, rxfull
  **[VERIFY from generated csr.csv]**.

```
uart_putc:              ; A = char
        pha
putc_wait:
        lda UART_TXFULL
        bne putc_wait
        pla
        sta UART_RXTX
        rts

uart_getc:              ; returns C=1 and A=char, or C=0 if empty
        lda UART_RXEMPTY
        bne getc_none
        lda UART_RXTX
        pha
        lda #UART_EV_RX
        sta UART_EV_PENDING
        pla
        sec
        rts
getc_none:
        clc
        rts
```

- UARTBone on the FT2232H can run at 1–3 Mbaud (pick a rate dividing cleanly from
  sys_clk).

## 9. GeckOS port plan

1. Copy `arch/csa65` (or `arch/proto`) to a new `arch/litex` (name TBD).
2. Keep `MMU = $eff0`, `BLKSIZ = $1000`, `kenv.a65` essentially unchanged.
3. Replace `startmem` in `kinit.a65`: fixed `ENMEM` loop over the available physical blocks
   (skip SYSPAGE); BRAM blocks first. Check that `MBLOCKS` covers 256 blocks.
4. Replace the PET/CS/A devices (VIA, ACIA, video) with LiteX drivers: UART console, Timer
   as the system tick through the IRQ controller at `$EF80`.
5. Later: a page-0-from-BRAM pool tweak in `getenv`/`getmem` so every task's zero page and
   stack are fast; a LiteSPI flash block driver; a host-filesystem server over a PCIe
   mailbox (MSI doorbells); networking (SLIP over PCIe or LiteEth on a Versa RJ45 port).
6. Check for NMOS-only assumptions (illegal opcodes, decimal-mode flags); the build has a
   `CMOSCPU` define.
7. Boot: the host writes `kern.bin`/`lib.bin`/`rom.bin` into physical memory via
   BAR0/DMA, then releases RESB. Later: standalone boot from flash (a hardware loader
   copies the image to BRAM before releasing reset, or XIP through the flash window).

## 10. Flash layout and workflow

| Region | Use |
|---|---|
| 0–2 MB | bitstream (protect: driver guard and/or flash block-protect bits) |
| 2–2.25 MB | GeckOS boot image |
| 2.25–16 MB | read-mostly filesystem image (built on the host, written over PCIe) |

- 4 KB subsector / 64 KB sector erase; about 100k erase cycles. Don't put frequently
  written files there.
- Bitstream updates can be written over PCIe via LiteSPI, followed by a host cold boot (no
  JTAG needed).
- Gateware iteration without freezing the host (to try):
  ```sh
  echo 1 > /sys/bus/pci/devices/0000:01:00.0/remove
  # load bitstream into SRAM via JTAG
  echo 1 > /sys/bus/pci/rescan
  ```
  If it still freezes: mask Surprise Down / AER on the root port with `setpci`. BAR sizes
  must not change.
- ECP5 partial reconfiguration: possible in principle (Project Trellis: `LSC_WRITE_ADDRESS`
  partial bitstreams), but there's no tool flow; not pursued.

## 11. Suggested next steps (in order)

1. Repo skeleton: LiteX target for the Versa reusing ecp5-pcie-core (LitePCIe soft PHY +
   Wishbone bridge + DMA + MSI), `cpu_type=None`, `uart_name="crossover+uartbone"`,
   `csr_data_width=32`, BRAM region.
2. Verify on the host: `litex_server --pcie`, `litex_cli --regs`, `litex_term crossover`
   (loopback test).
3. Bridge module + MMU + I/O window + CSR slot mapper + 32-bit latch + IRQ controller + CPU
   control CSRs, with a soft 6502 core; simulation tests (litex_sim/Verilator).
4. `csr.csv` → xa include generator.
5. Hello-world 6502 program over the crossover UART on the soft core, loaded via PCIe.
6. Header-pin voltage check, then the real W65C02S on the breadboard at about 1 MHz;
   LiteScope on the bridge.
7. GeckOS port (§9).

## 12. Sources

- ECP5 Versa Development Board User Guide FPGA-EB-02021 v2.4 (owner's copy; Fig. A.1 p. 23,
  Table 12). v2.3: https://ftp.libre-soc.org/FPGA-EB-02021-2-3-ECP5-Versa-Development-Board.pdf
- https://github.com/eibach/ecp5-pcie-core
- https://github.com/fachat/GeckOS-V2
- https://zeromips.org/posts/2022-03-20-xosera/
- Project Trellis bitstream format: https://prjtrellis.readthedocs.io/en/latest/architecture/bitstream_format.html
- LiteX / LitePCIe / LiteSPI / LiteDRAM / LiteScope (enjoy-digital, litex-hub)
