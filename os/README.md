# GeckOS for the LiteX 6502 SoC

`arch/litex` is a port of `third_party/GeckOS-V2/arch/csa65` (CS/A65, MMU `$eff0`, 4 KB blocks) to the LiteX SoC of this
repository. Unmodified files are copies of csa65 (GPL-2.0, Andre Fachat); the port is in these files:

| File | What |
|---|---|
| `litex.i65` | replaces `csa65.i65`: MMU, `BLKSIZ`, memory map, tick rate, `WRITE8`/`WRITE32` CSR macros, includes the generated `csr.i65` |
| `kernel/kinit.a65` | stack, identity MMU, Timer0 tick, IRQ controller mask, `startmem` (BRAM below `$8000` + main RAM blocks `$10-$EF`), `CHECKTIMER`, `H_ERROR` |
| `devices/ser_litex.a65` | LiteX UART driver (rx interrupt, tx started from the timer tick) |
| `devices/lxdev.a65` | device block: `ser1` (device 0, the console), `nuldev`, `eth0` (only with the Ethernet MAC), `board0` |
| `devices/eth_litex.a65` | LiteEth MAC as a SLIP line for `slipd`/`slipmind` with ARP (`a:eth0`, see `docs/NETWORKING.md`) |
| `devices/board_litex.a65` | Versa board I/O: write to `a:board0` shows characters on the 14 segment display, reading it gives the DIP switches as hex lines (font `tools/seg14.py`) |
| `devices/drv_litex.a65` | block driver for the FAT daemon `fsfat`: the disk image lives in physical memory, a sector is read by mapping its 4 KB block into CPU page 7 with `SETBLK` |
| `lx_fsfat.a65`, `lx_mon.a65` | ROM modules: the FAT file system task; the ROM-resident monitor (`LX_SHELL=mon`) |
| `lx_*.a65`, `lxkernel.a65`, `lxlib.a65` | ROM modules and kernel/lib wrappers (devices, init, fsdev, lmon, lsh, end) |
| `config.i65`, `env.i65`, `kernel/kenv.a65` | csa65 copies (only the architecture name and the include of `litex.i65` changed) |

`SYSPORT` ($efe0) of csa65 is not used: every user of it (`kinit.a65`, the boot ROM, the console) is replaced, so the
bridge needs no SYSPORT shim. The video console, keyboard, VIA/IEC and the csa65 floppy drivers are not part of this port (the PC floppy drive is: drive `d:`, docs/FLOPPY.md).

## Build (needs the xa65 tools and mtools)

```sh
make -C third_party/xa65/xa            # once: xa, file65, reloc65 (needs gcc and make; env.sh puts them on PATH)
source env.sh
# CSR addresses come from the gateware build: simulation SoC or the Versa SoC
python3 sim/sim_geckos.py --generate-only                                   # writes build/sim_geckos/csr.csv
make -C os OUT=../build/os_sim CSR_CSV=../build/sim_geckos/csr.csv          # lsh from a FAT disk (default LX_SHELL=lsh)
make -C os OUT=../build/os_sim_mon CSR_CSV=../build/sim_geckos/csr.csv LX_SHELL=mon   # ROM monitor, no disk
RUN_SIM=1 python3 -m pytest -q tests/test_sim.py                            # boots both in Verilator and types commands
# or by hand: python3 sim/sim_geckos.py $(cat build/os_sim/gecko.load)
```

**Command line editing and history in `lsh`** (2026-12-06): `lsh`'s `readline` is replaced at build time by `arch/litex/apps/lsh-history.patch` (a patch for the pinned `third_party/GeckOS-V2/apps/lsh/lsh.a65`; the submodule stays unmodified, the Makefile builds `$(OUT)/lsh_hist.a65`). Up/Down (`^P`/`^N`) browse the last 8 lines, Left/Right, Home/End (`^B ^F ^A ^E`), Delete and Backspace edit inside the line, `^K` kills to the end, `^U` the line; lines of 64 or more characters are edited but not stored, a line equal to the newest is stored once. The terminal needs only BS and printable characters (arrows are `ESC [ A..D` or `ESC O A..D`). Costs 1 KB of disk and 0.5 KB of RAM. Test: `RUN_SIM=1 tests/test_lsh_history.py`. After a new GeckOS release the patch may need a new diff (`patch` reports it). The same patch makes the builtin `reset` a hardware reset (2026-12-17): it writes a byte to `a:reboot`, as `echo x >a:reboot` does. Upstream jumps through `($fffc)`, which restarted the kernel with Xosera, the timers and the interrupt sources still running: the system came back, but the video consoles printed nothing (video1 kept the splash). The old jump remains the fallback when there is no reboot device. Telnet's CR LF: the line editor keeps its last character across reads, so the LF that arrives with the next read does not end an empty line.

**The disk is GeckOS' own distribution** (`third_party/GeckOS-V2/dist/Makefile`, "osabase"): `lsh`; `ls mkdir rmdir rm mv chkdsk format`; `cat more hexdump wc`; `ps kill lsmem ontty`;
`lmon` (monitor), `basic` (Commodore BASIC V2, 21 KB), `testcon`, `sample.bat`; with the Ethernet MAC also `slipd slipmind httpd telnet tlogin`. Verified on the Versa (2026-11-15):
`ls` lists them, `basic` runs `10 PRINT ...` / `RUN`, `lmon` shows `MON V1.4` and dumps memory; `testcon` prints console test patterns (control characters). The network
programs build but are untested. The stock `dist` also has `mkdisk` and `place4loader` for Commodore disk images; we use a FAT image made with mtools instead.

`make` produces in `$(OUT)`: `lxrom.bin`, `lxlib.bin`, `lxkernel.bin`, `bin/*` (the programs), `disk.img` (FAT12 floppy image made with
mtools, `DISK_FORMAT` = 360 KB) and `gecko.load` (the `--load file@physical-address` list for `tools/load6502.py` and `sim_geckos.py`).

## Physical memory and the disk

| Physical | Use |
|---|---|
| `$00000-$0FFFF` | BRAM: kernel, lib6502, ROM modules at their CPU addresses; blocks 1-7 are task memory |
| `$10000-$4FFFF` | main RAM (DDR3), task memory: `LX_MAIN_RAM_BLOCKS` = 64 blocks, handed to the kernel with `ENMEM` |
| `$50000-$A9FFF` | the FAT disk image (`LX_DISK_BLOCK` = `$50`, 360 KB = 90 blocks), not known to the kernel's memory manager (litex.i65 checks the overlap) |
| `$AA000-$EDFFF` | second main RAM range for the kernel (68 blocks, `LX_RAM2_FIRST`/`LX_RAM2_BLOCKS`, computed by os/Makefile from the disk size; `$EE-$EF` stay free for the Ethernet MAC SRAM) |

The kernel manages 139 blocks = 556 KB of task memory (BRAM blocks 1-7, `$10-$4F`, `$AA-$ED`; verified on the Versa by reading the kernel's `MEMVAL` bitmap, and the new range
by a pattern test), a task still sees 64 KB. Without a disk build or with `LX_MAIN_RAM_BLOCKS=0` the second range is empty.

`drv_litex.a65` maps the block with the sector into the page `LX_DISK_PAGE` (7) of the `fsfat` task with `SETBLK` and copies 512 bytes. With
`-DLX_DISK_FLASH` (`XAFLAGS=`) it reads the image through the SPI flash window instead (read only, window position = local register `$EF80`):
**untested**, and there is no tool yet that writes the image to the flash.

Hardware (the 6502 stays in reset until the loader releases it). **DDR3 must be initialized first** because task memory and the disk are in it
(on the Versa by `tools/ddr3_init.py`, on the i9 by the boot firmware). For BRAM only use the monitor build with `LX_MAIN_RAM_BLOCKS=0`:

```sh
make -C os OUT=../build/os_hw_mon LX_SHELL=mon LX_MAIN_RAM_BLOCKS=0     # uses build/geckos_step2/csr.csv (75 MHz: 1,500,000 cycles per 50 Hz tick)
litex_server --uart --uart-port /dev/ttyUSB1 --uart-baudrate 1000000
tools/load6502.py --csr-csv build/geckos_step2/csr.csv $(cat build/os_hw_mon/gecko.load) --verify
litex_term crossover
```

## Status (2026-11-30)

GeckOS with `lsh` runs on the Versa (loaded from the host after the DDR3 init) and on the Colorlight i9: loaded from the host, by `netboot` (TFTP), from the SPI flash (boot table) and from a floppy (`GKFL.BIN`); the boot firmware starts after every reset through the boot ROM (docs/BOOTROM.md). Drivers of this port:
UART, Timer0 tick (50 Hz; `LX_TICK_HZ`), IRQ controller, the block drivers (`c:` the FAT image in RAM, `d:` the PC floppy with a track cache, docs/FLOPPY.md), `a:eth0` (SLIP for slipd/slipmind, docs/NETWORKING.md) and `a:reboot` (`echo x >a:reboot` resets the 6502 back into the BIOS). `os/Makefile` finds the optional hardware in `csr.csv` (`LX_ETH`, `LX_FLOPPY`, the reboot CSR).
**Speed:** a file read runs at about 3 KB/s from `c:` and from `d:` alike (`examples/rdtest.c`, 100 KB in 33 s; changing the tick to 200 Hz does not help). The time goes into the kernel's per-byte stream calls (about 56% of the bus cycles in the kernel, 33% in the program, 10% in `fsfat`): `fsfat` puts each byte into a 64 byte stream with `PUTC` and the program takes it out with `GETC`; the soft 6502 needed about 7 clocks per BRAM bus cycle and 14 per SDRAM cycle. **Since the BRAM fast path (2026-12-01, `gateware/cpu_bridge.py`) a BRAM cycle takes 3 clocks (writes 2) and the same read runs at 4.5 KB/s** (28 KB in 6.0 s instead of 11.5 s; `ged` starts in 4.6 s instead of 8.7 s); what is left is the SDRAM: 15 clocks per cycle and 60% of all clocks during a file read (docs/measurements.md, docs/GECKOS-SDK.md section 9).

## Status of the bring-up (2026-11-13)

**Verified in the Verilator simulation** (`tests/test_sim.py`, 50 MHz sim clock, plain RAM/ROM instead of DDR3/flash):

- the kernel boots, the scheduler runs from the timer interrupt, the UART driver sends and receives;
- `LX_SHELL=mon`: init starts `fsdev` and the ROM-resident monitor, which echoes typed input (`m 8000` dumps the ROM);
- `LX_SHELL=lsh`: init starts `fsdev` and `fsfat`, `fsfat` reads the FAT image through the block driver, init loads `c:lsh` from it with lib6502
  (relocation of the o65 file) and `lsh` starts. Typing `ls` makes `lsh` load the `ls` program from the disk, which lists it:

```
Init V1.0 booting
Start "fsdev": ok!
Start "fsfat": ok!
AILStart "c:lsh -v -d c:":
sh v0.2 Mar2020 (c) A. Fachat
# ok!
Prepared restart!
ls

GECKOS  .
LSH     .   LS      .   MKDIR   .   RMDIR   .   RM      .   MV      .   CHKDSK  .   CAT     .
MORE    .   HEXDUMP .   WC      .   PS      .   KILL    .   LSMEM   .   ONTTY   .
   325632 Bytes free.
#
```

(`AIL` is debug output hard-coded in `fsfat`'s main loop: sector reads work, `A`-`I`-`L` = init done, registered, looping.)

**Not verified / open:**
1. **Hardware (2026-11-14):** the monitor build and the `lsh` build (disk and task memory in DDR3, initialized by `tools/ddr3_init.py`) boot on the Versa; `ls`, `ps`, `lsmem`, `cat`, `hexdump`, `wc` work (20 commands in a row). A kernel stack leak (`SAVEMEM` without `RESTOREMEM` on UART interrupts) that killed tasks after a few hundred console bytes is fixed in `kernel/kinit.a65`, see docs/HARDWARE.md.
2. **Flash disk:** the `LX_DISK_FLASH` variant of the block driver and a tool to program the FAT image into the SPI flash do not exist/are untested.
3. **Writing to the disk** (`mkdir`, `rm`, `mv`, saving files) has not been tried; the disk is a RAM image, lost at reset.
4. **Other programs** (`cat`, `more`, `ps`, `lsmem`, ...) have not been run; only `lsh` and `ls`.
5. **UART transmit throughput** and long-run behaviour (preemption with several tasks) are not measured.
6. **CSR byte rules** (read byte 0 first, write byte 3 last) must be kept in every later driver.

## Overrides of upstream files
xa runs in `os/arch/litex`, so a file there with the same relative name wins over the one in `third_party/GeckOS-V2` (`kernel/kinit.a65`, `kernel/kenv.a65`, `config.i65`, ...). `lib6502/libmem.a65` is such a copy with two fixes of the upstream `malloc` (`ldy LM_FL` without `#` and a `clc` that dropped a carry): without them a program above 2610 bytes was put behind the free rest of the first block at `$1008` and could be 45 048 bytes at most; now it runs at `$05CE` and can be 47 666 (`docs/GECKOS-MEMORY.md`). The Makefile tracks `arch/litex/lib6502/*.a65` as a dependency.

More copies, for the block transfer of stream data (`GETBLK` / `PUTBLK`, `docs/measurements.md`): `kernel/streams.a65` (the two calls added at the end), `kernel/jmptbl.a65` (two more jump table entries), `kernel.i65` (their defines), `kernel/kernel.a65` (`devices.a65` moved below the ROM gap: the code behind it was full), `lib6502/libfile.a65` (`Fread` and `Fwrite` use them) and `sysapps/fs/fsfat/file.a65` (`xfread`, `xfwrite`). Every changed spot is marked `GECKOS-V2 LOCAL`. The Makefile tracks `arch/litex/sysapps/fs/fsfat/*.a65` too.

## Findings while bringing it up
- Device calls from a task (`DEVCMD`, the timer and IRQ calls of the devices) map the ROM with `mapenv` (`kernel/kenv.a65`). Upstream (csa65) maps only the 4 KB page of the device header; the rest of `$8000-$BFFF` keeps the task's map (the kernel page `$0F` for pages the task does not use). Device code that reaches into another page then runs garbage: with the video4 header at `$900C` the console code called `$8733`, the task hit a BRK, and `ls a:` and file reads hung. It depended on where the headers landed (2 bytes of padding decided it, found with the bus trace on the i9, 2026-12-17). The port's `mapenv` maps all ROM pages `$8000-$BFFF`, then the header's page as before.
- `xa` evaluates expressions in 24 bits: `50000000/50` silently gives garbage, so `os/Makefile` passes `-DLX_TIMER_RELOAD`.
- The GeckOS sources include `../../apps/common.a65` relative to a directory two levels below the root: the Makefile adds
  `-I$(GECKOS)/sysapps/init` for that.
- The simulation SoC must wire the same IRQ sources as the Versa SoC (uart = bit 0, timer0 = bit 1); without the timer there are
  no ticks, the UART driver never starts sending and init blocks writing into a full stream.
- The null device accepts only a stream to write to: a program that starts with the null device as stdin (`lmon` with `1,1`) makes init
  print "Could not set device stream!". `fsfat` is given the console (device 0, merged with init's stream) as its debug output.
- `lsh` and the other tools are **lib6502 programs loaded from a disk**: without a filesystem there is no shell. The driver of the
  filesystem is small because GeckOS already has `fsfat` with a block driver interface.
- "Received sigchld ... UNKNOWN" with code `$A0` is `fsfat`'s own `E_NOCLUS` (`E_LASTERR`): the first block driver version overwrote the
  parameter pointer, so no sector was ever read.
- Drive letters: `fsdev` registers two drives (`a:`, `b:`), so `fsfat`'s first drive is `c:`, the `BOOTDRV` of the ROM entry for `lsh`.
