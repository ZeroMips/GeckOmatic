# Xoboing for the 6502 (llvm-mos port)

The Boing ball demo for Xosera of `ZeroMips/zeromips-playground` (commit 40ce4a0, based on 0xTJ's Xoboing and its Xosera version by Xark), as a C program
for the 6502 behind the LiteX bridge. `orig/` keeps the original ca65 sources for reference; `xoboing.s` is replaced by `xoboing.c`, the physics, the
asset generator and the RLE packer are the originals with the changes listed below.

```sh
source env.sh
make -C demos/xoboing OUT=../../build/xoboing          # build/xoboing/xoboing.{bin,load}: code and data at $0200, vectors at $FFF8
# look at it in the simulation (Xosera + capture of the pixel stream as PNG):
python3 sim/sim_geckos.py --firmware empty $(cat build/xoboing/xoboing.load) --with-xosera --dump-frames 24:2 --output-dir build/sim_xoboing > log
python3 tools/simframes.py log build/xoboing_frames      # frame_24.png ... (the log has 600K lines per frame: kill the simulation afterwards)
```

The program drives Xosera through the device port of the bridge at `$EFA0` (`XOSERA_BASE`, 16 registers of 16 bit: register n at +2n high byte, +2n+1 low byte), the layout of
`third_party/xosera` (pinned at the revision whose registers the demo uses, see `docs/measurements.md`). It runs in 20 KB of the BRAM.

## What changed against the original

- **VRAM layout** (`layout.h`): the original used the whole 64K-word VRAM of a 128 KB Xosera (tile definitions at `$C000`); the Versa SoC has 32K words (docs/measurements.md). Everything is
  packed below `$8000` (tile definitions at `$0000`, bitmap A at `$4000`, tile map B at `$6580`, blank row `$78E0`, ball map `$7900`, ends at `$7D00`).
- **Background bitmap** (`generate.c`): the original padded every line with 40 unused bytes (80 per line, 19200 in all) and relied on `XR_PA_LINE_LEN` keeping its reset value 80: its
  `xosera_wr16 XR_PA_LINE_LEN, ...` wrote an XM register number ($13) that aliased onto `XM_RD_ADDR` on its bus. Now the lines are packed (9600 bytes) and `xoboing.c` sets the line length to 40.
- **Blank tile map** (`generate.c`, copper list): one row of 32 zero words instead of 1024, repeated by the blitter (`BLIT_MOD_A` = -32 around the blank blit, set at copper `$0120`, back to 0 at `$0124`).
- **Copper patch lead time** (`generate.c`): the copper fetches the next instruction while it executes the current one, so the original's `[0x40]` patching `[0x41]` came too late; two delay
  instructions in front of the patched move make the patch visible. Without it the first pass wrote into copper word 0 and the ball was blitted to VRAM $0000 (found in the simulation).
  Whether the original ran on a RTL where the patch was in time, is not known.
- **Scroll value**: written to copper word `$03` (the data of instruction 1, which the copper copies to `PB_HV_SCROLL`); the original wrote `$11`, an unused word.
- `physics.c`: `colour` is `uint16_t` (it runs through `$D000` and wraps: signed overflow is undefined in C); `layout.h` instead of the hard coded `$A000`.

**GeckOS program** (`make -C demos/xoboing gk OUT=../../build/xoboing`: `build/xoboing/gk/xoboing`, an o65 file for the disk; `-DGECKOS`): `xoboing [N] [-c] [-n]` claims Xosera through
the device `a:display` (the console of `os/arch/litex/devices/con_xosera.a65` stops touching it), saves the console's text pages, runs until a key is
pressed (or for N steps), puts the pages back and closes the device. `-c` prints VRAM checksums, `-n` does not save the pages. Tested in the simulation:
`tests/test_con_xosera.py`; docs/PLAN-xosera-console.md.

## License
The demo is MIT licensed (`LICENSE`: Copyright (c) 2022 Thomas Jager, from the original Xoboing at <https://gitlab.com/0xTJ/xoboing>, which Xosera's Boing demo (MIT, Xark) derives from). `xosera_m68k_defs.h` is Xark's (MIT, notice in the file),
`rlepack.c` is Per Olofsson's RLE toolkit (modified BSD, notice in the file). The changes of this port (`xoboing.c`, `layout.h`, `Makefile`, the linker script) are under the repository's BSD-2-Clause license.
