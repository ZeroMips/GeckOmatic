# First hardware session: checklist

Everything here is untested on hardware. The order goes from the lowest risk to the highest, and every level has an expected result.
The procedure for the board, the host and the flash is in `third_party/ecp5-pcie-core/docs/runbook.md` (sections 1, 4, 5 and the failure
map in 7): read it first, it is what makes the host enumerate the card.

**Rules (from the runbook, they cost days):** never reconfigure the FPGA (JTAG load, flash tool, PROGRAMN) while Linux has the card
enumerated: halt the host first (`systemctl halt`, not `poweroff`: the board is powered from the slot). Jumper J4 on pins 3 and 5 only. The
bitstream has to be in the SPI flash for the PCIe level, and the host cold-booted afterwards.

## What exists

| Artifact | Where | Notes |
|---|---|---|
| Bitstream: PCIe (no DMA) + DDR3 + SPI flash + crossover UART/UARTBone + 6502 subsystem | `build/geckos_step2/gateware/lattice_versa_ecp5.bit`, `csr.csv` next to it | built 2026-11-13 with `--ltssm-autostart --flash-freq 62.0 --with-6502 --firmware hello`, timing met (sys 80.7 MHz for 75) |
| Bitstream with board I/O (DIP switches, display), no Ethernet: the one for the Board I/O checks | `build/geckos_step5/gateware/lattice_versa_ecp5.bit`, `csr.csv` next to it | built 2026-11-14, same options and `hello` BRAM image as step 2; all clocks pass but `sys` only 75.54 MHz (step 2: 80.7), so use step 2 first if a level misbehaves. Display decimal point pin at 3.3 V [VERIFY] |
| BRAM initialization of that bitstream | the `hello` program (`firmware/hello.py`) | prints "Hello from the 6502\r\n" on the crossover UART when released |
| GeckOS, BRAM only, monitor | `build/os_hw_mon/gecko.load` (+ `lxrom.bin`, `lxlib.bin`, `lxkernel.bin`) | `make -C os OUT=../build/os_hw_mon LX_SHELL=mon LX_MAIN_RAM_BLOCKS=0` |
| GeckOS with `lsh` and the FAT disk | `make -C os OUT=../build/os_hw` | **needs DDR3 initialized** (task memory and the disk are in main RAM) |
| Smoke test | `tools/hw_smoke.py` | PASS/FAIL per step; `--csr-only` over PCIe |
| Loader | `tools/load6502.py` | holds the 6502 in reset, loads `file@physical`, releases |

Tested against the Verilator simulation only (`tests/test_hostflow.py`: `litex_server` over a socket to the simulated UARTBone, the same scripts).

## Level 0: bitstream in SRAM, UARTBone only (no PCIe)

Purpose: the bus, the clock, the 6502 subsystem, the UART, without touching the flash.

1. Host powered (it supplies the slot power) but **halted or still at the BIOS**, nothing enumerated. `openFPGALoader -b ecp5_evn --detect` (idcode `0x01112043`).
2. `openFPGALoader -b ecp5_evn build/geckos_step2/gateware/lattice_versa_ecp5.bit` (volatile).
3. `litex_server --uart --uart-port /dev/serial/by-id/*if01-port0 --uart-baudrate 1000000` (UARTBone is at 1 Mbaud; on the first failure try 115200
   to separate a baud problem from a bus problem: that needs a rebuild with `geckos_versa.py --uart-baudrate 115200`, the default is 1 Mbaud).
4. `tools/hw_smoke.py --csr-csv build/geckos_step2/csr.csv`. Expect:
   - `CSR bus: scratch write/read` PASS (reset value `0x12345678`), `6502 held in reset` PASS, `timer0 counts down` PASS, `BRAM write/read` PASS.
   - If the first one fails nothing else is worth trying: check the FT2232H interface (`if01` is UARTBone, `if00` is JTAG), the baud rate and that `litex_server` shows `[CommUART]`.

## Level 1: the 6502 in BRAM (no DDR3, no PCIe)

5. `tools/hw_smoke.py --csr-csv build/geckos_step2/csr.csv --release --expect "Hello from the 6502"`: the bitstream's own BRAM image runs. Expect the text.
   Failure analysis: `cpu_ctrl_status` (bit 0 = held in reset, bit 2 = a cycle in progress): busy stuck at 1 means the bridge waits for a bus
   acknowledge that never comes; the simulation never showed that.
6. GeckOS monitor:
   ```sh
   tools/hw_smoke.py --csr-csv build/geckos_step2/csr.csv $(cat build/os_hw_mon/gecko.load) --verify \
       --expect "MON V1.4" --send 'm 8000\r' --expect2 ",8000 "
   ```
   Expect `Init V1.0 booting`, `Start "fsdev": ok!`, `Start "mon": ok!`, the monitor prompt, and the dump of `$8000`. By hand: the same `tools/load6502.py ... $(cat ...gecko.load)`
   and `litex_term crossover`. The kernel runs a RAM test first, so the banner is not immediate; the tick is 50 Hz.
7. If the kernel restarts in a loop (a `!` on the console, then the banner again), something in the memory map differs from the simulation.
   `tools/hw_smoke.py` can then be repeated with `--release` only after rewriting BRAM; LiteScope is not in this bitstream (build with `--with-analyzer`).

## Level 2: PCIe (flash, cold boot)

**Result of the first PCIe session (2026-11-14, step 5 bitstream in the SPI flash, Futro S920 host, Arch 6.12.10):** the vendor flash backups of 2026-11-11 (A and B, identical)
were reused; `openFPGALoader -b ecp5_evn -f --verify build/geckos_step5/gateware/lattice_versa_ecp5.bit` wrote and verified the flash, the host was cold booted.
`lspci`: `01:00.0 Memory controller: Lattice [1204:ec11]` behind root port `00:02.1`, Region 0 128K at `fea00000`, LnkSta 2.5GT/s x1, BusMaster+, MSI present (not enabled, no driver).
`pcimem32 resource0 0x3804` (statically built, copied to the host) read `ctrl_scratch` = `0x12345678`; a write over PCIe was seen over UARTBone and the other way round (the same CSR bus).
The card's USB (FT2232H) re-enumerates when the host power-cycles the slot: restart `litex_server` on the new `/dev/serial/by-id/*if01-port0` (the 6502 is held in reset and
DDR3 is uninitialized after every power cycle: `tools/ddr3_init.py`, then `load6502.py`). Not tried yet: MSI, `litex_server --pcie` on the host (needs python/litex there), stress/link-cycle tests.

Only when levels 0 and 1 pass. Follow runbook section 4 to the letter: halt the host, **back up the vendor flash twice and compare**,
`openFPGALoader -b ecp5_evn -f --verify build/geckos_step2/gateware/lattice_versa_ecp5.bit`, cold boot, then runbook section 5: `lspci` shows
`1204:ec11` with Region 0 128K. Differences of this SoC to the one in the runbook:

- **No DMA** (`ndmas=0`): `litepcie_util dma_test` does not apply. The kernel driver may or may not probe without DMA channels (unverified); use
  the sysfs BAR instead: `litex_server --pcie --pcie-bar 0000:01:00.0` (needs the card not claimed by the driver).
- **BAR0 reaches the CSR region only** (128 KB window at CSR origin 0), not the BRAM or the DDR3: over PCIe use `tools/hw_smoke.py --csr-only`, load images
  over UARTBone. The CSR addresses differ from the runbook (`ctrl_scratch` is at BAR0 offset `0x3804`, not `0x804`; check `csr.csv`).
- The console is the same crossover UART: `litex_term crossover` over either bridge.
- `scripts/versa_monitor.py` expects the LitePCIe bench CSR names; the `pcie_phy`/`serdes` banks are present, but expect to adapt it.

## Board I/O: DIP switches and the alphanumeric display (any level with the 6502 subsystem)
`tools/versa_board.py` (through `litex_server`, CSRs `board_*`); the 6502 sees the same registers at `$EF81-$EF84` (device `a:board0` in GeckOS).
1. `versa_board.py --csr-csv ... dip`: flip the switches and read again; the raw pins and the value after the polarity are shown.
   **Verified on the board (2026-11-14):** switch 1 is bit 0 and ON reads raw 0 (active low, as the Versa guide says: SW3 ON = logic 0); all 8 inputs
   toggle (1-4 on the 1.5 V bank, 5-8 on the 2.5 V bank). The gateware default (`BOARD_CTRL` reset 3) inverts both, so ON reads 1 in `board_dip`.
2. `versa_board.py walk`: lights the 15 segments one by one (a b c d e f g h j k l m n p dp) and prints the name. The Versa guide says a segment lights
   when its pin is **low** (68 ohm to 2.5 V, pin map = Table 8, same as the gateware); the default polarity is active low. **Not verified: on 2026-11-14 the display
   stayed dark with all 15 pins low (and high), the cause is open** (display/supply/bank; the 8 user LEDs on the same kind of banks are the next check).
   **2026-11-15: the standalone `gateware/mini_display.py` (no SoC; walking segment in both polarities, then all pins static low/high with DIP 8/7) also leaves
   the display dark, while the user LEDs and DIP switches work in the same design. The pin map matches the user guide (Table 8) and the schematic (Figure 17: common anode
   of D23 on 2.5 V, 68 ohm networks, cathodes straight to the FPGA), so the gateware is ruled out. Open: D23 / its resistor networks / the 2.5 V at D23 pin 14 (multimeter).**
   Check the position of each segment, then `tools/seg14.py` (assumed layout; fix `GLYPHS` if h ... p differ).
3. `versa_board.py show A`, then in GeckOS: `cat file >a:board0`, `cat a:board0` (prints `XX` when a switch changes).

## DDR3: initialized from the host (verified on the board 2026-11-14)
`tools/ddr3_init.py --csr-csv build/geckos_step5/csr.csv` (through `litex_server`) ports the path of `liblitedram/sdram.c` this PHY needs: JEDEC `init_sequence`
(from `build/.../software/include/generated/sdram_phy.h`), then read leveling (2 modules x 4 bitslips x 8 delays; this PHY has no write leveling), then hardware control
and a memory test through the Wishbone bridge. Unit test with a PHY/DRAM model: `tests/test_ddr3_init.py`.
- Result on the Versa (step 5 bitstream, 75 MHz): both modules bitslip 0, delay window `02+-01` (8 taps, narrow: watch for temperature/voltage sensitivity); init repeated 3 times, identical
  result; 1 MB linear LFSR memtest and the address walk (every power-of-two offset up to 64 MB) pass.
- **UARTBone artifact:** the first read after a long write stream (>= 256 KB) returns zeros for the first 255 words, a second read is correct (writes are not acknowledged;
  the read times out behind the backlog). `ddr3_init.py`'s memtest flushes with dummy reads and only counts words wrong twice. Not a DRAM error; PCIe access does not have it.
- The init must be repeated after every FPGA configuration (DRAM state and PHY delays are not persistent). The 6502 boot firmware will do the same (docs/PLAN.md).
- `hw_smoke.py --ram` (1024 words of main RAM) is expected to PASS after `ddr3_init.py`, and to FAIL before it.

## Not to do / not yet possible

- No tool writes the FAT image or the GeckOS images to the SPI flash; the `LX_DISK_FLASH` block driver variant is untested.
- Do not use the `--ram`/`os_hw` (lsh) paths before DDR3 is initialized.
- Do not flash while the host runs with the card enumerated.

## Findings from the first hardware session (2026-11-14, step 5 bitstream)
- Level 0 and level 1 pass; GeckOS `MON V1.4` boots from BRAM and answers `m 8000` on the crossover UART (`os_hw_mon`, `tools/hw_smoke.py`).
- **`lsh` runs from DDR3 and the FAT disk (2026-11-14, after `tools/ddr3_init.py`):** `make -C os OUT=../build/os_hw CSR_CSV=../build/geckos_step5/csr.csv`, then
  `tools/load6502.py ... $(cat build/os_hw/gecko.load) --verify` (kernel/lib/rom into BRAM, the 360 KB disk to `$50000` in DDR3, 35 s): boots to `sh v0.2 ... #`,
  `ls` lists the disk (16 programs, 324,608 bytes free). Boot output is in `build/logs/console.log` when `tools/consolehub.py serve` runs.
- **Kernel stack leak: the cause of the "dead boots", `ps`/`ls` stalling and the monitor's second command (found and fixed 2026-11-14).** Symptom: about 40% of boots never answered
  (more with a slower host: 5 of 6 at 1 s polling), `ps`/`ls` stopped mid-output, the thread of the running program sat in `TS_BRK`. Cause: `kernel/init.a65`'s IRQ handler runs `SAVEMEM()`
  (our `lda MMU+1:pha:lda MMU+2:pha`, 2 pushes on the kernel stack) for every interrupt of a thread, but only the *timer* path runs `RESTOREMEM()`; a device interrupt (the UART) leaves
  through `jmp endirq` without it. `memtask2` then saves the leaked stack position in `SSP` (`$060e`), so the kernel stack base fell with every UART interrupt (measured: 76 bytes per typed
  character, `SSP` `c7` -> `7b` -> `2f` -> `07`; `ls` ran it down to `$09` in one run). Once `S` wrapped, `pirq`'s `lda $0104,x` read the pushed status byte from page 2, took the interrupt for a
  `BRK` (`pbrk`) and the running task died. The failure rate depended on how many UART interrupts a run needed (output speed, how fast the host drains the FIFO), hence the intermittency
  and the host-polling dependence. Found with: the stream table (the shell's input stream held the unread `ls\r`), the thread table (`TS_BRK`), a Verilator run with a breakpoint on `pbrk`
  (S=`$05` in `setthread`) and `SSP` sampled over time.
  **Fix** (`os/arch/litex/kernel/kinit.a65`, upstream untouched): `SAVEMEM()` and `RESTOREMEM()` are `nop`s. Nothing needs the saved `MMU+1/+2`: `memtask2` reloads all thread pages from
  `envTab` on return to a thread, and `SAVEMEM` only ran for interrupts of threads (`Syscnt == 1`). Verified on the Versa: `SSP` stays `$FF` after every typed character, 8 of 8 boots
  answered `ls` (fast and 1 s host polling), and 20 commands in a row in one boot (`ls`, `ps`, `lsmem`, `cat`, `hexdump`, `wc`) all completed. Regression test: `tests/test_sim.py`
  `test_shell_survives_several_commands` (`ls` then `ps` in the simulation). Check on any GeckOS build: `tools/gk.py mem read phys 0x060e 1` must stay `ff` while the shell is idle.
  **Console speed (fixed on the host side, 2026-11-15):** a command's output ran at about 30 bytes/s (`ls` took 8.3 s). It was not the 6502: while `ls` ran, the program's output stream
  stayed full (63 bytes) and the 6502's UART FIFO never emptied. Every UARTBone transaction costs a USB round trip of 15.9 ms (FTDI latency timer 16 ms; a 16-word burst costs the same), and
  the console readers (`tools/xover.py`) used two transactions per byte. `Console.poll` now reads the 7 status registers in one burst and drains a full FIFO with a 16-word fixed
  burst (like `litex_term`): `ls` takes 1.1 s, 20 commands in a row pass. Lower the latency timer for more: `echo 1 | sudo tee /sys/bus/usb-serial/devices/ttyUSB1/latency_timer`, persistent with a
  udev rule `ACTION=="add", SUBSYSTEM=="usb-serial", DRIVER=="ftdi_sio", ATTR{latency_timer}="1"` (needs root; not done here).
  Debug aids used: `tools/gk.py cpu break <addr> r|w` (halts a few instructions late), `cpu step`, `trace`, `mem read phys` with the label files, `tools/consolehub.py`.
- DIP switches verified (switch 1 = bit 0, ON = 0 on the pins); the 14 segment display stayed dark with all 15 pins low (cause open).
- The old `versa_monitor.py` of the lattice-pcie checkout (and its `litex_server` at 115200 baud) held the UART until it was stopped.

## Session 2026-11-15 (evening): distro in the flash, console hub flood
- The flash boot area holds the full GeckOS distro (`build/flash_data_distro.bin`, CRC-32 `c9b95c23`: lsh, ls ... format, lmon, basic, testcon, board.txt, sample.bat; 19 programs, 290,816 bytes free). It was written with `tools/fwflash.py`
  (which now presses a key in the firmware's 2 s autoboot window) and verified by the 6502 (CRC) and by the host (byte by byte).
- A reset of the 6502 alone (`gk.py cpu reset` / `release`) restarts GeckOS, not the firmware: the kernel image replaces the reset vector. A full boot with the LiteX splash needs the firmware reloaded into the BRAM:
  `gk.py cpu reset; load6502.py --no-release $(cat build/boot/boot.load); gk.py cpu release`.
- A program that prints without end (`10 print x : 20 goto 10` in BASIC) kept the crossover FIFO full and `Console.poll` never returned: the hub neither logged nor accepted keys. `poll` is bounded (`max_rounds`) now.
- UARTBone raw protocol (for probes without litex_client): command byte (1 write, 2 read), length, **word** address (byte address / 4), data words big endian. A byte address silently reads another register.
- The Ethernet SoC bitstreams (`--with-ethernet`, PHY 1) are silent on the UARTBone; see docs/NETWORKING.md. The SPI flash holds one of them (seed 13) at the moment: **a power cycle brings that dead design up** until step5 (or a working Ethernet build) is flashed again.

## The Futro as the host of the web UI (busscope over PCIe)

State checked 2026-11-16: `ssh root@192.168.108.166` works with the key of this machine (DHCP address, it can change); Arch Linux, kernel 6.12.10, the card is enumerated as `01:00.0 [1204:ec11]`, BAR0 is
128 KB (`/sys/bus/pci/devices/0000:01:00.0/resource0`). The Futro had no Python, no rsync, no gcc, no resolver entry (`/etc/resolv.conf` without a nameserver; set to the router 192.168.108.1, the original is
`/root/resolv.conf.orig`) and a dead clock (CMOS battery, replaced 2026-11-16; the clock was set from the workstation and written with `hwclock --systohc`). Its pacman databases date from 2025-01-24, so a plain
`pacman -Sy python` would be a partial upgrade. Python was installed from the Arch Linux Archive snapshot of that day (new packages only, nothing upgraded):
```sh
sed 's#^Include = /etc/pacman.d/mirrorlist#Server = https://archive.archlinux.org/repos/2025/01/24/$repo/os/$arch#' /etc/pacman.conf > /root/pacman-archive.conf
pacman --config /root/pacman-archive.conf -Sy
pacman --config /root/pacman-archive.conf -S --needed python python-pyserial python-yaml python-requests python-packaging    # python 3.13.1
```
Bundle: `tools/futro_push.sh root@<futro> build/<soc>/csr.csv` (tools, the pinned litex and migen trees, the csr.csv **of the bitstream that is running**) copies to `/root/geckos-view` with tar through ssh;
there `sh setup.sh` checks python, the litex imports and `lspci`; `sh run.sh` starts `litex_server --pcie --pcie-bar 01:00.0` (the argument has no PCI domain: litex_server adds it) and busscope on 127.0.0.1:8780;
from the workstation: `ssh -L 8780:localhost:8780 root@<futro>`, then http://localhost:8780. busscope has no authentication and can write memory and control the CPU: do not bind it to the LAN.

Verified on the hardware (step 9 bitstream, flashed): `ctrl_scratch` = 0x12345678, `pcie_phy_link_status` = 0x201, busscope reports the target through the tunnel. `litex_server --pcie` reads word by word in Python:
256 words in 19 ms (about 50 KB/s), slower than UARTBone (100 KB/s). A frame over PCIe needs a C reader with 32-bit loads (the endpoint's single-dword reads: see `scripts/pcimem32.c` of the ecp5-pcie-core
session; a wider access could hang the CPU) and the BAR0 window onto DDR3. Not tried: multi-dword reads.

## Baseboard (Colorlight i9 + 6502)

The KiCad project of the baseboard for the Colorlight i9 lives in `hardware/baseboard/` (see its README). It is not part of the first hardware session above.
