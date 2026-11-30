# What of the LiteX BIOS can the 6502 do?

The LiteX BIOS (`litex/soc/software/bios`, `libbase`, `liblitedram`: about 10,400 lines of C) assumes a 32-bit CPU with a flat 32-bit address space, 32-bit
`int`s, a full `printf` and some hundred KB of ROM/RAM. Our CPU sees 64 KB, reaches CSRs through 128-byte slots of 32-bit registers (read byte 0 first, write byte 3
last, only the pinned pages 0-14), and reaches main RAM only through 4 KB MMU windows. So the BIOS is not ported; its **functions** are re-implemented in a small boot
firmware plus the GeckOS monitor. Status 2026-11-15; the host-side reference for the DDR3 part exists and is verified on the Versa (`tools/ddr3_init.py`).

## What the BIOS does at boot (`bios/main.c`) and what we need

| BIOS function | Needed here? | On the 6502 | How / size |
|---|---|---|---|
| UART init, banner, SoC info print | partly | yes | `ident` string and CSR constants; a few hundred bytes |
| **SDRAM init** (`init_sequence`, JEDEC MRS, ZQ) | yes, blocks GeckOS | yes | fixed command table, about 100 bytes of data + loop |
| **Read leveling** (`sdram_read_leveling`, ECP5 has no write leveling, no MPR) | yes | yes | 2 modules x 4 bitslips x 8 delays; needs a 32-bit LFSR and `popcount`; about 1.5-2 KB. Static result for v1 (bitslip 0, delay 2 on both modules as measured), scan as fallback |
| **Memory test** (`memtest`, `memspeed`) | yes | yes | LFSR/walk through the MMU windows; about 0.5 KB; no `memspeed` |
| **Boot from flash** (`romboot`/`flashboot`) | yes | yes | copy images from the LiteSPI memory window (physical blocks `$F0-$FF`, window base in `$EF80`) to BRAM/DDR3; trivial copy plus a small header/table in the flash |
| **Serial boot** (`serialboot`, SFL frames `LOAD`/`JUMP`, CRC16) | useful | yes | lets `litex_term --kernel` and `lxterm` upload over the crossover UART; about 1.5 KB; today `tools/load6502.py` does it over UARTBone |
| Net boot (`netboot`, TFTP, DHCP, ARP) | later | possible | MAC and the ARP/IP code of `eth0` exist; a TFTP client on top is about 2-3 KB; low priority |
| Monitor commands (`mem_read/write/copy/list/test/load`, `crc`, `ident`, `uptime`, `reboot`, `leds`, `buttons`) | yes | mostly exist | GeckOS `mon` already reads/writes memory; add CSR-aware helpers (`$E800+` slots), `reboot` = `ctrl_reset`, `crc`, `ident`, DIP/display via `a:board0` |
| Flash commands (`flash_read/erase/write` of LiteSPI) | yes, for installing images | yes | LiteSPI master CSRs; the host tool `tools/spiflash.py` does not exist yet either |
| `sdram_init/test/cal/force_*/mr_write` debug commands | nice to have | yes | thin wrappers on the same routines |
| `sdram_bist`, `sdram_hw_test` | no | no | needs the LiteDRAM BIST module (not in this SoC) |
| DDR4/other PHYs, SPD, write leveling/latency calibration, MPR, CK-phase | no | no | not used by the ECP5 DDR3 PHY here |
| I2C, SATA, SD card, MDIO/SFP, cache flush, `trace`/`mark` | no | no | no such hardware / no cache |

Not portable as is: anything that dereferences 32-bit pointers (`memtest`, `boot()` jumping to a 32-bit address), `printf("%08x")`-style code, the JSON boot images
(`boot.json` with jsmn), the readline/completion machinery. The 6502 firmware needs far-pointer helpers (map a 4 KB block into a CPU page, then index).

## Splash and boot messages (LiteX look)

The boot firmware prints the same splash and section layout as the LiteX BIOS (`bios/main.c`, `bios/helpers.c`: `bios_print_section` centres the title in `--====...====--`
lines of `BIOS_SECTION_WIDTH`; the art and titles are in ANSI bold). The text of the banner is kept verbatim, including the LiteX and M-Labs copyright lines (LiteX is BSD-2);
our own line says what this is. Lines that need hardware data are filled from the SoC (`csr.csv` constants, the identifier memory, the CSR registers):

```
        __   _ __      _  __
       / /  (_) /____ | |/_/
      / /__/ / __/ -_)>  <
     /____/_/\__/\__/_/|_|
   Build your hardware, easily!

 (c) Copyright 2012-2026 Enjoy-Digital
 (c) Copyright 2007-2015 M-Labs
 GeckOS boot firmware for the 6502 (this repository)

 BIOS built on <date> <time>          <- build time, written into the image by the Makefile
 BIOS CRC passed (<crc32>)            <- CRC32 of the boot image (libbase/crc32.c is 100 lines, table-less version fits)

 LiteX git sha1: <sha>                <- from the SoC constants / identifier memory

--=============== SoC ==================--
CPU:            MOS 6502 (verilog-6502) @ 75MHz sys, PHI2 ~10MHz     <- later "W65C02S" when the real CPU is attached
BUS:            wishbone 32-bit @ 4GiB (CPU: 8-bit data, 16-bit address, 1 MiB physical via MMU)
CSR:            32-bit data
ROM:            0KiB              <- the boot image lives in the BRAM
SRAM:           64KiB             <- BRAM, physical blocks $00-$0F
FLASH:          16MiB
SDRAM:          128MiB 16-bit @ 150MT/s (CL-6 CWL-5)
MAIN-RAM:       128MiB

--========== Initialization ============--
Initializing SDRAM @0x40000000...
Switching SDRAM to software control.
Read leveling:
  m0, b00: |10001xxx| delays: 02+-01
  ...
Switching SDRAM to hardware control.
Memtest at 0x40000000 (<n>KiB)...
Memtest OK

--============== Boot ==================--
Booting from flash... / Booting from serial...
```

`tools/ddr3_init.py` already prints the leveling lines in this format (taken from `sdram.c`). The first firmware milestone is exactly this output on the crossover UART
(the SoC section values from the CSR constants), before any GeckOS code runs.

## Proposed structure

1. **Boot firmware** (`firmware/boot`, in the BRAM init image, reset vector in the top BRAM page; it runs from a low block that the GeckOS images do not overwrite):
   UART banner; DDR3 init + static leveling + memtest (fall back to the scan on failure); then boot from flash (if the header is valid), else serial boot, else a
   small monitor. Then jump to the GeckOS reset vector. It replaces `tools/ddr3_init.py` + `tools/load6502.py` for a standalone power-up.
2. **GeckOS monitor additions** (the `mon` module): CSR access by name, flash read/erase/write, `sdram_init`/`sdram_test`, `reboot`.
3. **Host tools** to match: `tools/spiflash.py` (LiteSPI master over `litex_server`), image header/table writer.

Language: C with llvm-mos (not installed here; plan: `llvm-mos-sdk` v23.4.0, 65C02 target) for the leveling, assembler (`xa`) for the stub and the flash/serial copy
loops. 32-bit arithmetic is only the LFSR and counters; at about 10 MHz that is far fast enough. DDR3 command timing needs no care (every CSR access takes the 6502
several system clocks) except the power-up waits (a software delay loop of about 0.5 ms after reset release).

## Status

- **Stage 1 (2026-11-15, running on the Versa):** `firmware/boot` (C, llvm-mos v23.4.0, `mos6502`): linker script (`$0200-$7EFF`, soft stack `$8000`, vectors `$FFF8`),
  CSR access with the 32-bit latch protocol (`hw.h`, `csr.h` generated by `tools/csr2inc.py --format c`), console, splash and section layout. About 2.5 KB. It prints the LiteX
  splash, the SoC information (CPU, bus, SRAM, flash, main RAM; only what the SoC has) and `No boot medium found`, on the board (loaded with `tools/load6502.py`) and in the
  Verilator simulation (`tests/test_sim.py::TestBootFirmware`).
- **Stage 2 (2026-11-15, running on the Versa):** `firmware/boot/ddr3.c`: JEDEC init sequence, read leveling (2 modules x 4 bitslips x 8 delays, the scan and centering of
  `tools/ddr3_init.py`, printed in the BIOS format), a LFSR memory test of 256 KiB through an MMU window (CPU page 9 -> physical blocks `$10...`), "Memory initialization failed"
  stops the boot. The time base is LiteX timer0 (75 MHz). The 6502 result equals the host result: `m0 b00 delays 02+-01`, `m1 b00 delays 02+-01`, memtest OK; 6.5 s from
  release to the `Boot` section (splash, init with 8 scans of 3 seeds, memtest). Tested with the DRAM put back into reset from the host before every run (3 of 3, same
  result) and not yet from a real power-up. The simulated SoC has no DDR3 PHY, so there only the memtest runs.
  Code size: 8.4 KB of the 31 KB available at `$0200-$7EFF` (`MEMTEST_BLOCKS` = 64 on the Versa, 2 in the simulation where the 6502 runs about 1000 times slower than real time).
- **Stage 3 (2026-11-15, running on the Versa): boot from the SPI flash.** `spi.c` (LiteSPI master: ID, status, sector erase, page program, CRC-verified `flash_write_from_phys`,
  refuses the bitstream area), `mem.c` (physical memory through MMU windows, CRC-32), `boot.c` (reads the `GKFL` table at flash `0x200000`, copies the images to their physical
  addresses, jumps through the reset vector of the kernel image), `cmd.c` (a `litex>` prompt: `help mr mw crc flash_id flash_read flash_crc flash_erase flash_write boot`),
  `timer.c`. After the memtest the firmware finds the table, waits 2 s for a key (`Booting from flash in 2 s, press a key for the prompt...`) and boots: ROM modules, library
  and kernel go to BRAM, the 360 KiB FAT image to DDR3 `$50000`; `lsh` runs with `ls`, `ps`, `cat`. Host side: `tools/spiflash.py` (id, read, verify, erase, write over the LiteSPI
  master, `upload` into main RAM) and `tools/fwflash.py`; image: `tools/flash_image.py --images build/os_hw/gecko.load --fat build/os_hw/disk.img --fat-phys 0x50000 -o build/flash_data.bin`.
  **Installing an image** (the firmware's flash driver does the programming, the host only uploads): load the firmware with `tools/load6502.py --no-release`, release, wait for the
  `litex>` prompt (the boot memtest overwrites main RAM blocks `$10-$4F`, so upload *after* it), `spiflash.py upload build/flash_data.bin --phys 0x10000`, compare `crc 10000 9a000` with the
  host CRC, `flash_write 10000 200000 9a000` (about 80 s), verify with `spiflash.py verify build/flash_data.bin --offset 0x200000`. A boot table whose images are incomplete makes the
  firmware boot garbage: erase the table sector (`spiflash.py erase 0x200000 0x10000`) with the CPU held.
  Bugs found on the way (all fixed): the `mos-common` target of llvm-mos links **no startup initialization** (stack pointer, `.bss`, `.data`): `LDFLAGS` now has
  `-linit-stack -lzero-bss -lcopy-data -lcopy-zp-data`, before that the soft stack pointer held whatever the previous run left (once `$AB55`, inside the MMU window area); timer0 as a
  time base was one-shot (stopped after 57 s, every `delay_us` hung): now continuous; the flash status is polled 20 us after CS rises; the UART receive FIFO survives a CPU reset
  and glued stale characters onto the first command; the console hub lost its bridge connection when other tools connected (it reconnects now).
- **Stage 4 (2026-11-19 to 2026-11-30, running on the Colorlight i9):** the same firmware on the i9 (`FLASH_SIZE=0x800000`): the SDR SDRAM init and memtest (`ddr3.c` replays the SDR sequence), the network commands (`net.c`: ARP, ICMP echo, UDP and a TFTP client; `net`, `server`, `ping`, `tftp`, `netboot`), the boot ROM
  that starts the BIOS from the flash after every reset (docs/BOOTROM.md) and the floppy boot (`floppy.c`: spin-up, data rate, track reads by DMA, a read-only FAT12 reader; `fboot`; boot order flash, then floppy, then the prompt: docs/FLOPPY.md). The code is 30.6 KB of the 31.5 KB at `$0200-$7EFF` (the soft stack has about 1 KB;
  llvm-mos keeps the locals of non-recursive functions in static memory). Installing an image on the i9: `tools/fwflash.py` (the flash of a new i9 is block protected: `tools/spiflash.py protect` once; docs/BOOTROM.md).

## Open points

- Flash layout: the bitstream occupies the first 2 MB of the 16 MB flash; images go behind it (`build/flash_data.bin` is the FAT data for the flash-window disk driver, untested).
- Where the boot code lives while GeckOS is loaded over BRAM (kernel at `$E200-$FFFF`, library `$C800`, ROM modules `$8000`): a stub at the reset vector jumps to the loader in
  a task block (`$1000-$7FFF` is free before GeckOS starts); the kernel load overwrites the stub last.
- Static DDR3 delays are narrow (`02+-01` of 8 taps): keep the scan as a fallback and re-check over temperature.
- Stages 1-3 ran on the Versa, stage 4 on the Colorlight i9. Not verified on hardware: the 6502 DDR3 init from a real power-up on the Versa (stage 2) and the Versa with the boot ROM or the floppy.
- Not done: serial boot (so `litex_term --kernel` works).
