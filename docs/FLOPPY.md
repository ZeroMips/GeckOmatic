# Floppy drive support

Goal: GeckOS reads FAT12 PC floppy disks (720 KB DD and 1.44 MB HD) from a real drive on the Versa (Pmod port C of `ecp5-versa-pmod`) and the Colorlight i9 (a Pmod of the extension board), through the existing FAT
file system task: only the block driver changes (`os/arch/litex/devices/drv_litex.a65` reads a sector of the disk image in RAM; a floppy driver reads it from the drive). Read only first, writing later.

## Material (ZeroMips repositories, the author's own)
- `ZeroMips/pmod-floppy`: Pmod board for a PC 34-pin floppy connector. Signals in the schematic: Drive Select, Motor on, Step, Direction Select, Side Select, Index, Read Data, Write Data, Write Gate (4k7 pull-ups).
  Track 0 and Write Protect are not among the schematic's labels: check the pin mapping before the gateware.
- `ZeroMips/floppy-fun`: Verilog MFM decoder (`mfm_quantize` -> `mfm_sync` -> `mfm_bit_fifo` -> `sector_header` + `sector_data` with CRC-16, top `floppy.v`), written against a real track capture (`WFM01.BIN`,
  62.5 Msample/s, bit 0 = index, bit 1 = read data), Python reference `mfm.py`, Verilator testbench. The quantizer thresholds are fixed for HD (2/3/4 us); DD needs double times. No PLL, no write path.

## Plan (the original plan: all steps but 5 are done, see Status)
1. `gateware/floppy.py`: the decoder in Migen (so that it can be tested in Python), thresholds for DD and HD from the sys clock, drive signals as CSRs (motor, select, side, step/direction, index, track 0, write protect),
   a "read sector (track, side, sector)" command into a 512 byte buffer with header and data CRC status.
2. Tests without a drive: `tools/mkfloppy.py` makes FAT12 images; a Python MFM track generator (IBM format: gaps, IDAM `A1 A1 A1 FE`, DAM `A1 A1 A1 FB`, CRC-16) and a drive model (step, side, index, rotation) feed the decoder; the capture
   `WFM01.BIN` of floppy-fun is a second, real-world test.
3. GeckOS: a `drv_floppy.a65` block driver (LBA to track, side, sector; seek; read) selected by a build option next to the RAM disk; boot from it.
4. Hardware: the Pmod on Versa port C and on the i9 extension board.
5. Later: writing (MFM encoder, write gate timing, precompensation), PLL for worn disks.

## Pmod pins (checked in `pmod-floppy.kicad_pcb`)
One 12 pin Pmod, 8 signals: IOA0 Index, IOA1 Motor on, IOA2 Direction, IOA3 Step, IOB0 Write Data, IOB1 Write Gate, IOB2 Read Data, IOB3 Side Select (Pmod pins 1-4 and 7-10). Index and Read Data have 4k7 pull-ups to 3.3 V.
**Drive select 1 (connector pin 12) is tied to GND** (the drive is always selected: jumper the drive as DS1 / "B"; motor on is connector pin 16 = MOTEB), density select, track 0, write protect and disk change/ready are **not
connected**. Consequences: `recal` steps outwards blindly (85 steps against the stop), a disk shows only as index pulses, the data rate is set in the controller only (HD media is recognized by the drive's own sensor), write protect
cannot be read (writing later needs a different check). The outputs are push-pull 3.3 V as on the tested board; the drive needs its own 5 V supply (and 12 V for older drives).

## Wiring on the Colorlight extension board (Pmod G = header P4)
The extension board (v1.2, the board with the HDMI connector and the SODIMM socket) has five 2x15 headers P2-P6; each carries two Pmod ports. **Pmod G is the top six rows of header P4**, the header on the left edge when the HDMI connector
is at the top and the USB-C connector at the bottom (header P3 is on the same corner). Rows counted from the top of P4 (outer column = the one at the board edge, inner = next to the SODIMM; FPGA ball names):

| P4 row | outer | inner | Pmod pin (outer / inner) |
|---|---|---|---|
| 1 | 3V3 | 3V3 | 12 VCC / 6 VCC |
| 2 | GND | GND | 11 GND / 5 GND |
| 3 | E1 = **Side select** | F2 = **Step** | 10 / 4 |
| 4 | E4 = **Read data** | F1 = **Direction** | 9 / 3 |
| 5 | F3 = **Write gate** | G3 = **Motor on** | 8 / 2 |
| 6 | H3 = **Write data** | H4 = **Index** | 7 / 1 |

So the Pmod plugs with its VCC/GND pins in rows 1-2 and pin 1 (Index) at row 6 of the inner column; the 12 pin Pmod then covers rows 1-6 and nothing else of P4 is touched. (The header may be unpopulated on your board: the Pmod needs female
contacts at those 12 holes, or wires. Check with a meter that row 1 is 3.3 V and row 2 is ground before connecting anything; Pmod H shares header P4 below, rows 11-15, and has missing pins.) Pins come from
`litex_boards` (`pmodg` = `H4 G3 F1 F2 H3 F3 E4 E1`) and agree with the extension board's pinout picture (`doc/i5-extboard-pinout.png` of github.com/wuxx/Colorlight-FPGA-Projects). The drive itself needs its own 5 V supply (and ground
common with the board); the Pmod provides only the signals.

## Gateware (`gateware/floppy.py`, tests `tests/test_floppy.py`, `tests/test_floppyctl.py`)
- `MFMDecoder`: quantizer (intervals against 1.5/2.5/3.5/4.5 half cells, the half cell in clocks from the CSR `cell`, doubled for DD), `LMLM` sync, byte alignment; **identical to the Python reference** `tools/mfmtrack.py` on generated tracks.
- `SectorParser`: three marks then header (C H R N CRC16) or data record (128 << N bytes, CRC16), CRC checked as residual 0.
- `Stepper`: `seek` / `recal` with step rate (default 6 ms) and settling time (15 ms), position tracking, step/direction pulses.
- `FloppyReader` (CSR page 22 `floppy`): drive (motor, side, data rate), `seek`, `recal`, `step`, `stepstatus`, `index_count`/`index_period`, `target` (track, head, sector), `dma` (physical block of the 6502 map and 512 byte slot), `timeout` (ms), `read`,
  `status` (done, data_ok, hdr_seen, data_crc, hdr_crc, timeout, overrun, deleted, aborted, bad_dma, decode_errors), `seen` (the last good header: where the head is). A read waits for the header of the wanted sector, writes the 512 bytes of the data
  record as 32 bit words into main RAM through a Wishbone master (`--with-floppy` on the i9 adds it) and reports the CRC.
- The reference decoder reads the real capture `WFM01.BIN` of floppy-fun: cylinder 0 head 0, 18 sectors, all CRCs good (`tools/mfmtrack.py WFM01.BIN`).

## GeckOS block driver (`os/arch/litex/devices/drv_floppy.a65`, drive `d:`)
`fsfat` has two drives: `c:` is the disk image in RAM (as before), `d:` the floppy. The driver is part of `drv_litex.a65` and built in when the gateware has the floppy reader (`os/Makefile` finds `floppy_read` in `csr.csv`: `LX_FLOPPY`).
On the i9 the floppy's CSRs are in the 6502-reachable CSR slot 4 (the DDR3 PHY's slot of the Versa; page 22 would be host-only) and have a free running millisecond counter (`floppy_ms`) for the driver's timeouts.
- **Read only.** A sector is read by the gateware into the physical blocks `LX_FLOPPY_BLOCK` ($EB-$ED, three blocks taken from the top of the kernel's second RAM range) and copied by the driver into the buffer of fsfat through the page window, like a sector of the RAM disk. Writes fail with `E_FWPROT`.
- **Mounting** (`GETDPB`): motor on, wait for two index pulses (no pulses within 1.5 s: `E_FMEDIA`, no disk or no power), recalibrate, read sector 1 of track 0 at 500 kbit/s (HD) and, if that fails, at 250 kbit/s (DD); then `boot2dpb` fills the drive's DPB from the boot sector (geometry
  from the BPB: LBA to track/head/sector uses the DPB's sectors per track and per cylinder).
- **Track cache:** a sector that is not in the cache makes the driver read the whole track/head with the gateware's read-track mode (all sectors in the order they pass the head, 0.4 s on the board) into the three blocks (sector n at block + (n-1)/8, offset ((n-1) mod 8) * 512); the following sectors of that track are served from RAM. The cache holds one track/head and a mask of the sectors that arrived; it is dropped when the motor starts or stops and at every mount. Sectors the track read missed are read singly into their slot (four tries).
- **Motor** off after 3 s without access (`DLOOP`); every access to a sector tries up to four times, with a recalibration and a new seek before the third.
- **Disk change** (the drive has no change line): after every spin-up the boot sector is read again and a Fletcher sum of its first 62 bytes compared with the mounted disk's; a different disk makes that access fail once (`E_RD`), the next `DLOOP`
  invalidates the DPB and the buffers (`dchanged`) and the next command mounts the new disk. Disks with identical boot sectors are not told apart.
- **Simulation:** `tools/gkrun.py --floppy build/floppy/geckos_1440.img --cmd "ls d:"` runs GeckOS in the Verilator simulation with a model of the reader (`gateware/floppy_model.py`: same CSRs, a sector copied from an image region by a bus master;
  1.44 MB and 720 KB images, wrong track / rate / motor off time out like the real reader). `tests/test_gkdev.py` (`RUN_SIM=1`) lists and reads HD and DD images.

## Boot from a floppy (`firmware/boot/floppy.c`, test `tests/test_floppyboot_sim.py`)
The BIOS can boot GeckOS from a PC floppy. It looks for the file `GKFL.BIN` in the root directory of a FAT12 disk: the same flash-layout image that `tools/flash_image.py` makes for the flash (table `GKFL`, the GeckOS images, the FAT disk image) and `netboot` fetches by TFTP.
- **Boot order:** flash boot table (2 s countdown, any key stops it), then the floppy, then the prompt. `fboot [file]` at the prompt boots from the floppy by hand (default `gkfl.bin`).
- **How:** the BIOS spins the drive up (two index pulses within 1.5 s, else "no disk"), finds the data rate (HD, then DD), reads the boot sector and the FAT12 geometry, copies the FAT to main RAM (`$E8000`), finds the file in the root directory and reads its clusters track by track (read-track mode, staging area `$EB000-$EDFFF`, a dot per track) to `$10000`, then `boot_ram()` copies the images to their load addresses and starts the kernel, as after `netboot`.
  The file may be up to 864 KB; a disk can hold it with other files. Read-only; FAT12 only; 8.3 names; no subdirectories.
- **Make a boot disk:** `tools/flash_image.py --images build/os_x/gecko.load --fat build/os_x/disk.img --fat-phys 0x50000 -o gkfl.bin`, then `tools/mkfloppy.py --format 1440 -o boot.img --files gkfl.bin` and write `boot.img` to a disk as above.
- **Size:** the BIOS grew by 5 KB (31.3 KB of 32 KB, the soft stack has about 1 KB left; llvm-mos keeps locals of non-recursive functions in static memory).
- **Status:** works on the Colorlight i9 with a real HD disk (2026-11-30): `fboot` reads the 616 KiB `GKFL.BIN` in about 15 s (70 tracks) and GeckOS is at the `lsh` prompt 24 s after the command. Also boots in the Verilator simulation (`tests/test_floppyboot_sim.py`, about 3.5 minutes). The first `fboot` after a power-up once reported "no index pulses" (spin-up) and worked on the next try: not understood yet. DD disks untested.

## Host tool (`tools/floppyctl.py`)
`status`, `motor`, `recal`, `seek`, `read T H S` (hex dump) and `dump out.img [--compare ref.img]` (80 tracks x 2 sides x 18 sectors, 5 retries, re-calibration after repeated misses) through `litex_server`; the SDRAM must be initialized (6502 boot
firmware). `dump` reads whole tracks (read-track mode, a second try for a track with missing sectors, then single sectors): the 1.44 MB disk takes about 65 s (sector by sector it took about 10 minutes: one revolution per sector, the host's latency between two reads is longer than the gap). The SDRAM must be running (6502 boot firmware) or the DMA writes are lost: a dump then shows zero sectors with a full mask.

## Status
- Test images are made: `tools/mkfloppy.py --format 1440|720 -o build/floppy/geckos_<format>.img` (FAT12 checked with `fsck.fat`; the GeckOS programs, `README.TXT`, `BLOCKS.BIN` whose every 512 byte block starts with its number).
- **A test floppy exists** (USB drive TEAC UF000x; the first BASF disk was unreadable): `ufiformat`, `dd oflag=direct`, verified against `geckos_1440.img` with `cmp` (2026-11-29: identical). Recipe:
  `sudo ufiformat -f 1440 /dev/sda`, `sudo dd if=build/floppy/geckos_1440.img of=/dev/sda bs=18k oflag=direct conv=fsync`, `sudo dd if=/dev/sda bs=18k count=80 iflag=direct | cmp - build/floppy/geckos_1440.img`.
- Gateware and host tool: written, tested in simulation (see above). Bitstream for the i9: `python3 gateware/geckos_colorlight.py --with-6502 --firmware hello --with-ethernet --with-xosera --with-udp-video --with-floppy --seed 1 --build --output-dir build/i9fl_s1`.
- **Hardware (2026-11-29, Colorlight i9, build `i9fl_s1`, sys 50 MHz, pmod-floppy on Pmod G = header P4, USB-era TEAC-type 3.5" drive as DS1):** `floppyctl read 0 0 1` gave revolution 199.1 ms (300 rpm) and the boot sector of the test disk;
  **`floppyctl dump` read all 2880 sectors (80 tracks x 2 sides x 18) with no retry failures in about 10 minutes and the image is byte-identical to `build/floppy/geckos_1440.img`** (`cmp`). The first attempt found no index pulses until the drive was
  powered and connected (the tool says so).
- GeckOS driver (`d:`): works in the simulation with the HD image (`ls d:`, `cat d:readme.txt`) and on the board (2026-11-29/30: `ls d:`, `cat d:readme.txt`, a 360 KB file; track cache below).
- Not done: DD media on the real drive, the Versa (Port C), writing, disk change detection on the board.
- **Track cache on the board (2026-11-30, build `i9fl3_s1`, `os_i9fl3`):** `floppyctl dump` by track reads: all 2880 sectors identical to `geckos_1440.img` in 65 s; a track read takes 0.37-0.40 s with all 18 sectors. GeckOS reads `d:blocks.bin` (360 KB, 20 tracks) correctly (`examples/rdtest.c`: 368640 bytes, checksum equal to the file's). The data rate through GeckOS is about 3 KB/s from the floppy (116 s) and the same from the RAM disk (100 KB in 33 s): the limit is the file path of fsfat and the message passing, not the drive. (`wc` counts in 16 bits: it prints 40960 for 368640 bytes.)
