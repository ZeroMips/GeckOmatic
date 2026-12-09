# Boot ROM: reset into the BIOS

Problem: the BIOS (the boot firmware, `firmware/boot`, about 25 KB) lives in the 64 KB BRAM, which is RAM: the host loads it, GeckOS's kernel overlays the vector page and its memory manager hands the BRAM out. A reset from GeckOS therefore could not
return to the BIOS. The boot ROM fixes that: a few hundred bytes of gateware ROM that run first after **every** 6502 reset and bring the BIOS back from the SPI flash.

## How it works
- **Overlay:** `gateware/cpu_bridge.py` shows 256 bytes (`firmware/bootrom/bootrom.a65`, built by `gateware/bootrom.py`) as the CPU addresses `$FF00-$FFFF` while `rom_active` is set (reads only; writes go to the BRAM). `rom_active` becomes 1 with every 6502 reset
  (if `cpu_ctrl_bootrom` = 1, the reset value) and is cleared by writing 0 to the local register `ROMCTL` (`$EF85`, `gateware/local_regs.py`). Costs a 256x8 distributed RAM and a few gates.
- **BIOS record in the flash:** at flash offset `0x220000` (64 KB window `0x22`, inside the boot area, outside the `GKFL` table): `"GKBI"`, u16 length, u16 sum of the body, 8 bytes of vector page (`$FFF8-$FFFF`), then the body that is loaded to `$0200` and up.
  `tools/flash_image.py --bios build/boot_*/boot.load` puts the firmware of a `firmware/boot` build there; it is part of `flash_data.bin` (written to flash offset `0x200000` as before, `tools/flash_jtag.py`).
- **The ROM code:** map the flash window, check the magic, copy body and sum, compare the sum, store the vectors at `$FFF8`, write `jmp ($fffc)` to the BRAM at `$FFE0`, write 0 to `ROMCTL` (the next fetch, at `$FFE0`, now comes from the BRAM) and the BIOS runs.
  **No record in the flash:** nothing is touched and the 6502 starts through whatever vector the BRAM holds, so the host-loaded flow (`tools/load6502.py`) works as before. **A damaged record** hangs in the ROM (the host can reload).
- **Reset from the 6502:** CSR `cpu_ctrl_reboot` (write 1) resets the 6502 for a few clocks, then it runs again by itself; from GeckOS: `echo x >a:reboot` (the device `reboot`, `os/arch/litex/devices/reboot_litex.a65`). From the host: `tools/gk.py cpu reboot [--no-bootrom]`.
- **Host-loaded firmware wins:** `tools/load6502.py` writes `cpu_ctrl_bootrom = 0` before it loads, so the firmware you just loaded runs (`--bootrom` leaves the ROM on). A later `gk.py cpu reboot` (without `--no-bootrom`) sets it to 1 again.

## Using it (Colorlight i9; the user runs the hardware steps)
```sh
python3 gateware/geckos_colorlight.py --with-6502 --firmware hello --with-ethernet --with-floppy --with-bootrom --seed 1 --build --output-dir build/i9br_s1
make -C firmware/boot CSR_CSV=../../build/i9br_s1/csr.csv OUT=../../build/boot_i9br FLASH_SIZE=0x800000
python3 tools/flash_image.py --images build/os_i9/gecko.load --fat build/os_i9/disk.img --fat-phys 0x50000 --bios build/boot_i9br/boot.load -o build/flash_data_i9.bin
# write the data image to the flash at 0x200000 (tools/flash_jtag.py, or the flash tools of the boot firmware); the bitstream with the boot ROM goes to flash offset 0 as usual
```
After the next power-up or `cpu_ctrl_reboot` the 6502 runs the ROM (since 2026-12-09: until then the i9 SoC held the 6502 in reset after power-up
until the host released it; with `--with-bootrom` `cpu_ctrl.control.reset` now comes up 0, test `tests/test_colorlight.py`), which loads the BIOS; the BIOS then boots GeckOS from the flash table (or `netboot`).

## Tests
`tests/test_cpu_bridge.py` (overlay, reset and `rom_enable`), `tests/test_bootrom.py` (ROM image, record format; with `RUN_SIM=1` the Verilator simulation: record present and started across 4 KB flash blocks, no record falls through to the BRAM vector, damaged record hangs, the reboot CSR
restarts the 6502), `tests/test_flash_image.py` (record position), `tests/test_gkdev.py` with `RUN_SIM=1` (`echo x >a:reboot` restarts GeckOS in the simulation).

## Not done
**On the board (2026-11-30, Colorlight i9, bitstream `i9br_s2` = `--with-floppy --with-bootrom --seed 2`, sys 59 MHz, eth_rx 131 MHz):** cold start with nothing loaded from the host: `gk.py cpu release` runs the ROM, which loads the BIOS record from the flash; the BIOS initializes the SDRAM (memtest OK), autoboots GeckOS from the flash table (`lxrom`, `lxlib`, `lxkernel`, FAT image) and `lsh` comes up. `echo x >a:reboot` in `lsh` goes back through the ROM, the BIOS and a second boot of GeckOS. The Versa target (`geckos_versa.py`) does not have `--with-bootrom` yet (same one-line change; its PCIe flow loads the BIOS from the host).

Writing the flash image on the i9 (found on the board):
- A new i9's W25Q64 comes with **all blocks protected** (status register `0x1c`, BP2:0 = 111): erase and program commands are silently ignored (`flash_write FAILED`, flash still 0xFF). `tools/spiflash.py protect` sets TB=1, BP=101 (status `0x34`): the lower 2 MB (the bitstream area) stay protected, the data area from `0x200000` is writable. Once per board (non-volatile).
- **Do not use `spiflash.py write` for bulk data:** every 32-bit word of a page is several CSR transactions over UARTBone, 78 B/s (two hours for 630 KB). Use `tools/fwflash.py --csr-csv CSV build/flash_data_i9br.bin` (hub stopped, 6502 held in reset with the boot firmware loaded by `load6502.py --no-release`): upload to RAM in 255 word bursts (4 s for 630 KB), the 6502 firmware's `flash_write` programs and verifies, then the host reads it back (about 1 min in all).
- Stop `consolehub.py` before `fwflash.py` (one `litex_server` client at a time), and start it again afterwards.
The BIOS knows the floppy: if the flash has no boot table (or the boot from the flash fails) it tries `GKFL.BIN` on a FAT12 floppy, and `fboot` does that by hand (docs/FLOPPY.md, "Boot from a floppy"). The BIOS record in the flash of the i9 is that floppy-aware BIOS (30.6 KB; the host-side limit `BIOS_MAX` is 32,256 bytes: the body must end below `$8000`), verified on the board 2026-11-30: cold start, BIOS from the flash, GeckOS booted from the flash in 13 s.
