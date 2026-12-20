# Plan: GeckOS console on Xosera with a USB keyboard

Status (2026-12-06): steps 1-4 done; **`lsh` on the HDMI screen of the Colorlight i9 with a USB keyboard works on the board**. See "Progress" at the end.

## Goal
A second GeckOS console: text on the Xosera screen (DVI Pmod), input from a USB keyboard on the user's **PMOD-USBHOST v1.0** (two USB-A jacks with bare
D+/D- lines, MuseLab-style, `U1N/U1P` and `U2N/U2P`). The serial console stays as it is; `lsh` runs on both.

## Hardware: the USB Pmod
- Bare D+/D-: the USB host is gateware. Core: `nand2mario/usb_hid_host` (Apache-2.0, submodule `third_party/usb_hid_host`, pinned at 678b013), a tiny
  microcoded low-speed host (UKP by hi631): enumerates one device without a hub, reads the interface class/subclass/protocol and then polls endpoint 1
  every ~10 ms. Keyboard (boot subclass, protocol 1), mouse (boot, protocol 2), "gamepad" (any other HID).
- Limits of the core: **low-speed (1.5 Mbit/s) devices only** (most plain keyboards are low-speed; full-speed ones and anything behind a hub will not work),
  no SET_PROTOCOL (relies on the report protocol of a boot keyboard being the boot format, which is the common case), data toggles are not checked.
- Needs 15k pull-downs on D+ and D- (on the Pmod? [VERIFY]; else the ECP5 input pull-downs) and 5 V VBUS from the Pmod.
- Clock: 12 MHz, one more PLL output and clock net on the i9 (sys, sys_ps, init 25 MHz, now usb 12 MHz; a VCO of 600 MHz gives 25 and 12 MHz exactly and
  sys = 54.5 MHz). Not together with `--with-hdmi` (all four PLL outputs taken). `tools/check_globals.py` checks the global clock lines.
- Pins: a free Pmod of the i9 extension board (F, H, I, K or L; D/E are the DVI Pmod, G the floppy, J shares the UART). On Pmod F the `U1P/U1N` row order was
  checked on the board (see Progress).
- Port 1 (top jack) is the keyboard. Port 2 can get a second core later (mouse).

## Gateware: `gateware/usb_hid.py`, `gateware/usb_hid_rtl.py`
- `usb_hid_rtl.py` copies `usb_hid_host.v` into the build and patches it (the submodule is never edited, as for Xosera): the `inout` D+/D- become
  `_i/_o/_oe` (LiteX `TSTriple`, Verilator), the ROM hex file gets an absolute path, the 1 ms interval becomes a parameter (simulation speed), and the number
  of bytes of the last report becomes an output (only full 8 byte keyboard reports are taken: the status stage of SET_ADDRESS also ends as a "report").
- `usb` clock domain -> `sys`: the core's report (8 raw bytes, type) is captured into a holding register on its `report` pulse and handed over with a
  pulse synchronizer (reports come at most every ms, the holding register is stable long before `sys` samples it); type and error through `MultiReg`.
- `HidKeyEvents` (`sys`): compares each keyboard report with the previous one and pushes **key events** into a FIFO (16 entries): release events for
  keys that went away, then press events for new keys; `ErrorRollOver` reports (key code 1) are ignored. Event = `{repeat, pressed, modifiers[8], usage[8]}`.
  Typematic repeat in gateware (the 6502 is slow and GeckOS polls): the last pressed key repeats after `repeat_delay` ms every `repeat_rate` ms while held.
- CSRs (page `usbhid`, slot 9 on the i9: no PCIe there, the 6502 reaches slots 0-14):
  `status` (type, error, connected, event valid), `event` (FIFO head, valid in bit 31), `next` (write: pop), `report` (last raw report, 64 bit),
  `reports` (count), `repeat_delay`, `repeat_rate`. Readable by the host too (`gk.py`), for debugging a real keyboard before any 6502 code exists.
- Tests (`tests/test_usb_hid.py`): Migen simulation of `HidKeyEvents` and the CSRs with synthetic reports; the patched core with a behavioural
  **low-speed keyboard model** in iverilog (`tests/usb/`: NRZI, bit stuffing, CRC5/CRC16 checked, SETUP/IN/ACK/NAK, descriptors, address 0 -> 1, a slightly
  different bit clock than the host) that has to enumerate as a keyboard and deliver its reports.

## GeckOS: `os/arch/litex/devices/con_xosera.a65`
- Plugs into the generic `devices/console.a65` of GeckOS (`CONSOLE_DEVICE`): `console_init`, `printchar`, `getkey`, `crsron/crsroff`, `setscr`, ...;
  virtual screens `video1..video4` with a switch key, BRK and ^Z handled by `console.a65`.
- Text mode of Xosera (80x30, 8x16 font): each virtual screen has its own VRAM page; switching is one write of the display start address.
  Output goes through Xosera's registers (address + data with increment), not a memory mapped screen.
- **ANSI instead of GeckOS screen codes**: the screen interprets a VT100 subset (cursor movement, erase line/screen, SGR colours) and the console runs
  in direct mode, and the keyboard sends the bytes a serial terminal sends (cursor keys -> `ESC [ A`, Home/End/Delete -> `ESC [ n ~`). So the `lsh`
  line editing and history and the planned `ged` work unchanged on both consoles.
- Key map: HID usage -> ASCII for a German layout first (the user's), US as a build option; Ctrl, Shift, AltGr, Caps Lock.
- Init (`lx_init` / the startup script) starts an `lsh` on `video1` beside the one on the serial console.
- Test: the Verilator SoC simulation (`sim/sim_geckos.py --with-xosera`) with key events injected through the CSRs from the host bridge, screen checked
  through the scanout capture (text compared against a rendering of the expected characters, or VRAM read back).

## Order
1. USB core: RTL patches, keyboard model, iverilog test; `HidKeyEvents` + CSRs + Migen tests. **(done)**
2. i9 gateware: `--with-usb-hid` (Pmod port and pin order as options), 12 MHz clock, elaborate test in `tests/test_colorlight.py`; bitstream for the user,
   first check on the board from the host (`gk.py` / CSR reads: type 1, events while typing).
3. `con_xosera.a65` output side in the Verilator simulation (text, scrolling, ANSI), then keyboard input via injected events.
4. Init: `lsh` on `video1`; flash image; test on the i9.
5. Later: mouse on port 2, Versa (`geckos_versa.py`), BIOS (`firmware/boot`) console on Xosera.

## Progress
- **2026-12-06, step 1 done.** `third_party/usb_hid_host` (submodule, 678b013), `gateware/usb_hid_rtl.py` (copy + patches), `gateware/usb_hid.py`
  (`HidKeyEvents`, `UsbHidHost` with CSRs), `tests/usb/usb_kbd_tb.v` (low-speed keyboard model), `tests/test_usb_hid.py` (7 tests, ~35 s: 4 Migen,
  2 core runs in iverilog, 1 run of the whole port converted to Verilog; each iverilog run is ~8-12 s for ~40 ms of USB time with the 1 ms frame
  shortened to 0.1 ms).
- Size of the core alone (yosys `synth_ecp5`): ~800 cells, 307 FFs, 1 DP16KD (the microcode ROM).
- **Found and fixed in the microcode: turnaround window.** The upstream core reaches its `start` (wait for SYNC) only ~3.5 bit times after the
  end of its EOP (`hiz; jmp rcvdt; ldi 104; start`). Swept in the model: upstream decodes devices that answer after >= 3.5 bit times; at 3.0 every
  byte comes one bit shifted (enumeration fails silently: wrong interface class), at <= 2.5 the response is not ACKed. USB allows a device 2 to 7.5
  bit times. With the patch (`start; in` right after `hiz`, `ldi 104` moved into the token subroutines) 2.0 to 8.0 all pass. This may be why some
  keyboards do not work with the upstream core. The test keeps the two corners: 2.0 bit times with the device clock 1.5 % slow, 7.5 with it 1.5 % fast.
- Not checked by the model: data toggles (the core ignores them), SET_PROTOCOL (the core never sends it), full-speed devices (not supported).
- The core reports the zero length status packet of SET_ADDRESS as a report once the device type is known: `report_len` (patched in) filters it;
  NAKed polls produce no report.
- **2026-12-06, step 2 (gateware) in progress.** Board photo: header rows read `3V3 GND NC NC U1N U2N` and `3V3 GND NC NC U1P U2P` (jack 2 on Pmod
  pins 1/7, jack 1 on 2/8); no pull-down resistors visible on D+/D-, a small boost converter (VBUS) near the header. `geckos_colorlight.py
  --with-usb-hid [--usb-pmod pmodf]`: jack 1 on Pmod F (taking the N row as pins 1-6: D- `pmodf:1` C1, D+ `pmodf:5` D2) with `PULLMODE=DOWN`;
  which row is pins 1-6 is not known, so `usbhid_ctrl.swap` exchanges D+/D- at run time and `usbhid_status.dm/dp` show the idle line
  (low-speed device: dm 1, dp 0). PLL: VCO 600 MHz gives sys 50, init 25, usb 12 MHz exactly; not with `--with-hdmi` (four PLL outputs).
  CSR page 9 (`pcie_msi` on the Versa). `tools/usbkbd.py` (status, `--swap`, `--watch` prints key events) checks it from the host.
- **2026-12-06, step 2 on the board.** `i9usb_s2` loaded into the FPGA's RAM: with the N row taken as pins 1-6 the idle keyboard read `dm 0 dp 1`; after
  `--swap 1` it enumerated (`device keyboard`, no errors) and `tools/usbkbd.py --watch` showed every key (letters, keypad, NumLock, Enter) as down/up
  events. So the P row is pins 1-6 on Pmod F: `geckos_colorlight.py` now has D+ on `pmodf:1` (C1) and D- on `pmodf:5` (D2); checked again on the next
  bitstream with `swap 0`. The keyboard is low-speed (the core's limit). The NumLock LED stays off (the core never sends SET_REPORT).
- **2026-12-06, step 3: `os/arch/litex/devices/con_xosera.a65` + `kbd_usbhid.a65`.** The CONSOLE_DEVICE for GeckOS's `devices/console.a65`: four screens
  `video1..video4` = VRAM pages `$0000/$1000/$2000/$3000` (80x30 words), shown by `XR_PA_DISP_ADDR`; a VT100/ANSI subset (header of the file);
  scrolling, insert/delete of lines and characters and erasing with blitter2 fills and copies; the cursor = the cell with foreground and background swapped.
  The OS build includes it when `csr.csv` has the constant `xosera_base` (`os/Makefile` `LX_XOSERA`; the SoC targets add `XOSERA_BASE`), and
  `lx_lsh.a65` autostarts a second `lsh` on `video1` (device 2). Keyboard (only with the `usbhid_*` CSRs): German layout, Atari ST codes for the
  umlauts (the font), cursor/editing keys as VT100 sequences, Ctrl, Caps Lock, AltGr, keypad as digits, Alt+F1..F4 switch screens.
  - Test: `tests/test_con_xosera.py` with a reference terminal model in Python; `RUN_SIM=1` boots the Verilator SoC with Xosera
    (`tools/gkrun.py --xosera`: a separate simulator that rewrites `vram_dump_live.mem` every 2^19 pixel clocks, `sim_geckos.py --dump-vram-every`),
    `cat`s two ANSI test files to `video3`/`video4` and compares every cell (character and colours), and checks banner, prompt and cursor of the
    `lsh` on `video1`. 6 tests, about 2 minutes.
  - Found on the way: **blitter2 decrementing copies need shift amount 3** (with 0 it shifts each word left by one nibble: `0720` -> `0072`);
    `.byt $2c` (BIT abs) skips only 2 bytes, not a 3-byte `lda abs` (wrong bold colour, and a wrong Shift path in the key map); xa's `^` in a string
    starts a control character (`"^"` is a syntax error, use `$5e`); `&&` for a label two block levels up (`getkey`).
  - **Device data must end below `$0800`** (the kernel's bss; `lx_devices` data starts at `-bd 1800` = `$0708`, its bss `$0ce4` is above the
    kernel's `startmem` `$0c80`): the first board build ran to `$0817`. Fixed by one cursor state for all screens, bold/reverse in the flags
    byte and a 5-byte key buffer (`$07fb` on the i9 with Ethernet). Moving the scratch variables to the zero page hung the system after the first
    output to a screen (not understood: xa's zero segment holds no data, or the device code does not run on a zero page of its own); they stay in `.data`.
  - `init` prints `ok!` / `Prepared restart!` for the second `lsh` only after the next input on the serial console (cosmetic).
- **2026-12-06, step 4 on the board (Colorlight i9, HDMI socket of the extension board).** The monitor is on the board's HDMI socket, not a DVI Pmod:
  `--with-hdmi` needed a fourth PLL output, so with `--with-usb-hid` the 12 MHz now comes from a **second PLL** (`ColorlightCRG`). Bitstream
  `build/i9hdmi_s4` (`--with-6502 --firmware hello --with-ethernet --with-floppy --with-bootrom --with-xosera --with-udp-video --with-usb-hid --with-hdmi
  --seed 4`): sys 55.7 MHz, HDMI 5x clock 132 MHz (125), usb 71.6 MHz; seeds 3 and 5 pass too. Flash data image `build/flash_data_i9xo.bin`
  (`make -C os OUT=../build/os_i9xo CSR_CSV=../build/i9usb2_s2/csr.csv LX_NATIVE=1`, `flash_image.py ... --bios build/boot_i9fb/boot.load`, written with
  `load6502.py --no-release` + `fwflash.py`, host verify OK). After loading the bitstream into RAM the 6502 waits in reset: `gk.py cpu release`. Result:
  640x480 picture on the monitor, `lsh` banner and prompt on `video1`, typing works, Alt+F2 shows the (empty) `video2`; `ontty a:video2 c:lsh` starts
  a shell there.
- **2026-12-08, display claim, Xoboing as a GeckOS program, splash (simulation).**
  - **`a:display`** (`devices/disp_xosera.a65`, the last device, only with Xosera): a program that drives Xosera itself opens it for writing.
    `DC_TX_ON` takes the cursor off the screen and sets the claim; while it is set, `con_xosera`'s `DO_IRQ` hook (`xc_claimirq`) does only the
    keyboard part of `do_irq` (direct mode: the key goes to the visible screen's reader; ^C still sends the break signal, so lib6502's `Term`
    closes the program's files; line input mode drops keys) and returns before the output part, so output to `video1`-`video4` waits in its
    streams. Alt+F1..F4 do nothing. A second claim gets `E_DON`. The claim ends when the stream reaches EOF (close, end of the program, ^C): the
    console sets its registers again (`xc_hwinit`: copper off, wait for the blitter, border 0, playfield A text mode on the visible screen,
    `HV_FSCALE` 0, playfield B blanked, B colour 0 transparent, A colours 0-15 the defaults, increments 1) and clears the four text pages unless the
    program wrote `"K"` (it has put them back itself). A user task reaches Xosera's device port at `$EFA0` directly (the upper 16 KB with the
    I/O window are mapped in every task).
  - **Xoboing** (`demos/xoboing`, `make gk`: `build/xoboing/gk/xoboing`, 21.9 KB text, 20.3 KB bss): the llvm-mos port with `-DGECKOS`; claims
    `a:display`, saves the text pages (4 x 2400 words, 19.2 KB in its bss: Xoboing needs 32000 of the 32K VRAM words, so nothing can stay
    beside it), runs until a key (`gk_getc_nb`, new in the SDK) or for `xoboing N` steps, stops the copper, puts the pages back, writes `K`,
    closes. `-c` prints checksums of the tile definitions and bitmap read back from VRAM, `-n` skips the save (the console clears).
  - **Splash**: `inivscr` of `video1` draws a "GeckOmatic" logo (5x7 letters in half-block pixels: glyph 1 of the font is redefined as the upper
    half block, foreground = top pixel, background = bottom pixel) and two text lines, the cursor hidden (`xc_flags` bit 4); the first character
    printed to `video1` (the `lsh` banner) clears it.
  - Test `tests/test_con_xosera.py` (`RUN_SIM=1`, 9 tests, 4.5 minutes): the splash cells from a VRAM dump before `lsh` starts, `xoboing 10 -c`
    (checksums as computed from `tiles.bin` / `bg_real.bin`; `video3`/`video4` and the `video1` cursor intact afterwards), `xoboing 2 -n` (all
    pages blank). Device data on the i9: `$0708-$07fe` (one byte left); `os/Makefile` now fails the build if it passes `$0800`.
- **2026-12-08, on the board (i9, `build/i9hdmi_s4` in FPGA RAM, GeckOS netbooted by TFTP, then written to the flash data area).**
  - The first image hung in the kernel's ROM module scan: the ROM modules had grown to 18,629 bytes, 197 past `$C800` into lib6502 (lib6502 fills
    `$C800-$E200` exactly). The simulation SoC (no Ethernet, floppy, USB) still fit, so the tests passed. Fixed: `board0` (Versa display/DIP
    switches) only when `csr.csv` has `board_*` CSRs (`LX_BOARD`), the display device rewritten compactly; i9 ROM 18,042 bytes (390 free).
    `os/Makefile` now fails when `lxrom.bin` does not fit below lib6502 or the device data passes `$0800`.
  - Xoboing runs on the monitor; started from the serial console it ends with ^C there. Keys typed on the USB keyboard go to the visible
    screen's reader (`video1`'s lsh), not to a program started from another console.
  - Flash data image: `make -C os OUT=../build/os_i9xo4 CSR_CSV=../build/i9hdmi_s4/csr.csv LX_NATIVE=1 LX_ETH_IP=192,168,109,64 LX_ETH_GW=192,168,109,1
    EXTRA_DISK_FILES=../build/xoboing/gk/xoboing`, `flash_image.py ... -o build/flash_data_i9xo4.bin`, written with `load6502.py --no-release` + `fwflash.py`
    (verified).
  - **2026-12-09:** the board did not start after power-up: the SoC held the 6502 in reset (no `autorun`). Fixed (boot ROM => runs after power-up),
    bitstream `build/i9auto_s4` (sys 55.8 MHz) written to the flash and verified; after its reload from the flash the BIOS came up by itself and booted GeckOS.
- **2026-12-20, frame signals instead of polling (simulation and i9).**
  - **Gateware:** Xosera's interrupt as a level (`xosera_rtl.py` patches in `bus_intr_level_o` = `intr_status & intr_mask`; `bus_intr_o` is a one clock strobe) on IRQ source 3 (`XOSERA_IRQ`, `geckos6502.add_xosera_irq`, constant in `csr.csv`). Enable: bit 3 in the high byte of `XM_SYS_CTRL` (`$EFB0`); acknowledge: write `$08` to the low byte of `XM_TIMER` (`$EFB3`). `firmware/xoseratest.py` T4 checks the level, the acknowledge and three real IRQs.
  - **`a:display`:** the program writes `"S"` and its task number (the device is opened through fsdev, so `GETPID` in the device would give fsdev); the device enables the vertical blank interrupt and its IRQ routine sends SIG_USR1 (`SENDSIG`) to that task at every frame. The routine only touches the IRQ controller and `XM_TIMER`, not Xosera's address registers the program may be using. EOF disables the interrupt again.
  - **SDK:** `gk_frame_start(fd)`, `gk_frames`, `gk_wait_frames(n)`, `gk_pause`, `gk_getpid` (docs/GECKOS-SDK.md); `examples/frames.c`.
  - **Xoboing:** waits for the next frame with `gk_wait_frames(1)`; `-p` keeps the old polling of `XR_SCANLINE`. On the i9: 59.3 frames/s, 0 % ping loss and a telnet session that works while it runs; with `-p` 40 % of the pings are lost.
  - **Kernel bug found on the way:** the signals swapped X and Y of a thread that an interrupt had preempted, and xoboing wrote into the kernel (docs/GECKOS-MEMORY.md; fixed in the port's `kernel/tasks.a65`, upstream PR fachat/GeckOS-V2#123). Found with the new write trap (`cpu_ctrl_wprot`) and the bus trace's physical address trigger.
  - **What the other tasks gain (i9, ged run over telnet, 3 runs each, the same with xoboing on the serial console or on a second telnet session):**

    | xoboing | ged start | key echo in ged, median / max |
    |---|---|---|
    | not running | 2.4 s | 140 / 220 ms |
    | frame signals (default) | 2.4-2.5 s | 137 / 226 ms |
    | `-p` (polling) | 27.8 s | 420 / 1441 ms |

    With the frame signals xoboing costs the other tasks practically nothing; polling makes ged start 11 times slower. Most of the 140 ms echo is the network (ping 52 ms on this link).
  - **xoboing from telnet** ended at once: the telnet client sends Enter as CR LF (or CR NUL), and the second byte reached xoboing's key check after the shell had started it. NUL and LF no longer count as keys.
  - **xoboing in the background** (`xoboing &` from telnet) ended as soon as one typed in the foreground program: lsh gives a background
    job a copy of the shell's own standard input (`dostdin`, no job control), so xoboing, the shell and ged all read the same stream, and
    the first byte xoboing got (lost to ged) was its quit key. `<a:nuldev` does not help (the null device cannot be opened for reading).
    Fix: **`xoboing -b &`** never reads its standard input. Stop it with **`kill -BRK <pid>`** (lib6502's `Term` closes `a:display`, as
    with ^C). Plain `kill <pid>` is the kernel `KILL`: lib6502 closes nothing, the display stays claimed (`frames` gets -36, the console
    holds back all output) until the kernel restarts. `sysapps/kill.1.adoc` says `-SIG_BRK`, but `kill` only accepts `-BRK`, `-KILL`,
    `-9`, `-USR1`, `-USR2`, `-CONT`, `-SUSPEND` (upstream documentation bug). On the i9: ged in the foreground got every key while
    `xoboing -b` ran, `kill -BRK` ended it, `frames 10` claimed the display afterwards.
  - **In the i9 flash (2026-12-20):** bitstream `build/i9wp_s8` (IRQ + trap, timing met) and `build/flash_data_i9wp.bin` (BIOS `boot_i9mp4`,
    `make -C os OUT=../build/os_i9wp CSR_CSV=../build/i9wp_s8/csr.csv LX_NATIVE=1 LX_ETH_IP=192,168,109,64 LX_ETH_GW=192,168,109,1
    EXTRA_DISK_FILES="xoboing ged frames"`, written with `load6502.py --no-release` of `boot_i9fb` + `fwflash.py`, host verify OK). The
    bitstream: `openFPGALoader -f --unprotect-flash` failed ("disable protection failed", status register `0x20`: TB set, nothing
    protected), so `tools/spiflash.py unprotect` (new) first, then `openFPGALoader -c cmsisdap -f --verify <bit>`, then `spiflash.py protect`
    (`0x34`). Pitfall: a `spiflash.py` command whose connection breaks (the probe's serial port re-enumerates after the FPGA reloads) can
    leave `spiflash_master_cs` at 1; the BIOS then hangs on its flash reads and every later master command breaks the connection: write
    `spiflash_master_cs` 0. GeckOS boots from the flash, xoboing and frames work over telnet.
- **Next:** keyboard events in the
  simulation; mouse on port 2; Versa; BIOS console; US layout option. The bitstream is not in the SPI flash yet (its bitstream area is block protected:
  `openFPGALoader -f --unprotect-flash`, then `tools/spiflash.py protect` again).
