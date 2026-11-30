# 6502 Colorlight i9 Baseboard – Connection Overview

Nov 30, 2026 · @Dirk

The baseboard turns a Colorlight i9 v7.2 (LFE5U-45F, SODIMM-200) into a 6502 computer, using all 106 of the module's GPIOs. Around the module: a W65C02S socket wired so a W65C816 also fits, an integrated floppy interface, HDMI, microSD, two USB host ports for keyboard and mouse handled in the FPGA, an FT2232H for JTAG and console, and the Ethernet expansion connector of the Muse Lab board. All FPGA I/O is 3.3 V. The remaining 24 GPIOs go to three PMOD connectors.

Pin data comes from the i9 v7.x pinout in wuxx/Colorlight-FPGA-Projects and from the Muse Lab i5/i9 extension board schematic. HDMI and UART pins are taken from that board unchanged, so the existing LiteX platform definitions apply.

## Block diagram

&#91;embedded content: baseboard blocks around the i9 module\]

The FPGA is the chipset: the 6502, storage, video, keyboard and network all connect only to the module, never to each other.

## Power

The board runs from a single 5 V input rated 3 A. A local 3.3 V regulator supplies everything outside the module.

| Rail | Source | Consumers | Estimate |
| --- | --- | --- | --- |
| 5 V in | USB-C (FT2232H port, 5.1 kΩ Rd on CC1/CC2); optional barrel jack, ORed with a Schottky | Everything | 3 A peak |
| 5 V module | SODIMM pins 2, 4, 6, 8, 10, 12 | Colorlight i9 (makes its own core and I/O rails) | 0.5–1 A (verify) |
| 5 V floppy | 4-pin Berg power header | 3.5" drive | 0.5 A running, about 1 A at spin-up |
| 5 V USB host | TPS2052B dual load switch | Keyboard and mouse | 0.5 A limit per port |
| 5 V HDMI | Via the HDMI protection IC | Monitor's DDC EEPROM | 55 mA |
| 3.3 V local | 1 A regulator | 6502, SD card, FT2232H, floppy pull-ups and buffers, USB ESD | about 0.3 A |
| 12 V (optional) | Footprint for a 12 V input | Only for 5.25" drives (Molex power header) | – |

Ground: SODIMM pins 1, 3, 5, 7, 9, 11, 39, 40, 55, 56, 105–108, 157, 158, 199, 200, all to a solid ground plane.

The module does not export its 3.3 V. The Muse Lab board also makes its own 3.3 V with an AMS1117. The 6502 therefore runs from the local 3.3 V, while the FPGA I/O uses the module's internal 3.3 V. Both rails start from the same 5 V within a few milliseconds.

The 6502's RESB gets a **10 kΩ pull-down**, not a pull-up. That keeps the CPU in reset until the gateware is loaded and releases it.

## Colorlight i9 module

The i9 v7.2 plugs into a standard 200-pin DDR2 SODIMM socket. Copy its position, keying and mounting from the Muse Lab board.

- **On the module:** LFE5U-45F-6BG381C, 8 MB SDRAM (M12L64322A), 8 MB SPI flash (W25Q64JV), 2 × Broadcom B50612D Gigabit PHYs, 25 MHz oscillator on ball P3. None of these use SODIMM pins.
- **Ethernet:** the PHYs' MDI pairs come out on SODIMM pins 15–36, and the magnetics sit on the separate Ethernet board.
- **JTAG is not on the SODIMM.** It's on four pads of the module (J27 TCK, J31 TMS, J32 TDI, J30 TDO). The Muse Lab board reaches them through a 4-hole footprint labelled TCK, TMS, TDI, TDO. Copy that footprint at exactly the same position relative to the SODIMM socket.
- **Shared LED pin:** SODIMM pin 41 (ball L2) also drives the module's LED D2.
- **No connection:** SODIMM pins 13, 14, 19, 20, 25, 26, 31, 32, 37, 38, 43, 45, 47, 53 and 159–198 are not connected on the module.
- **I/O voltage:** all GPIOs are used as LVCMOS33. The Muse Lab board runs all its headers at 3.3 V.

## FPGA pin assignment

All 106 SODIMM GPIOs, in SODIMM order: 6502 38, PMOD 24, floppy 15, HDMI 11, SD 7, USB host 6, console 2, LEDs 2, button 1. The 6502 takes the block of SODIMM pins 109–156, floppy and HDMI the odd pins 57–103, USB and console the even pins 84–104, and the PMODs the rest. Pin numbers in brackets are the 6502 socket or floppy connector pins.

| SODIMM | Ball | Signal | Block | Notes |
| --- | --- | --- | --- | --- |
| 41 | L2 | LED0 (also module LED D2) | LED |  |
| 42 | R1 | PMOD A pin 1 | PMOD |  |
| 44 | T1 | PMOD A pin 2 | PMOD |  |
| 46 | U1 | PMOD A pin 3 | PMOD |  |
| 48 | Y2 | PMOD A pin 4 | PMOD |  |
| 49 | K18 | PMOD A pin 10 | PMOD |  |
| 50 | W1 | PMOD A pin 7 | PMOD |  |
| 51 | C18 | PMOD C pin 9 | PMOD |  |
| 52 | V1 | PMOD A pin 8 | PMOD |  |
| 54 | M1 | PMOD A pin 9 | PMOD |  |
| 57 | T18 | RDATA (floppy 30) | Floppy | in |
| 58 | N2 | PMOD B pin 1 | PMOD |  |
| 59 | R18 | INDEX (floppy 8) | Floppy | in |
| 60 | N3 | PMOD B pin 2 | PMOD |  |
| 61 | R17 | TRK00 (floppy 26) | Floppy | in |
| 62 | T2 | PMOD B pin 3 | PMOD |  |
| 63 | P17 | WPT (floppy 28) | Floppy | in |
| 64 | M3 | PMOD B pin 4 | PMOD |  |
| 65 | M17 | DSKCHG (floppy 34) | Floppy | in |
| 66 | T3 | PMOD B pin 7 | PMOD |  |
| 67 | T17 | DENSEL (floppy 2) | Floppy | out |
| 68 | R3 | PMOD B pin 8 | PMOD |  |
| 69 | U18 | MOTEA (floppy 10) | Floppy | out |
| 70 | N4 | PMOD B pin 9 | PMOD |  |
| 71 | U17 | DRVSB (floppy 12) | Floppy | out |
| 72 | M4 | PMOD B pin 10 | PMOD |  |
| 73 | P18 | DRVSA (floppy 14) | Floppy | out |
| 74 | L4 | PMOD C pin 1 | PMOD |  |
| 75 | N17 | MOTEB (floppy 16) | Floppy | out |
| 76 | L5 | PMOD C pin 2 | PMOD |  |
| 77 | N18 | DIR (floppy 18) | Floppy | out |
| 78 | P16 | PMOD C pin 3 | PMOD |  |
| 79 | M18 | STEP (floppy 20) | Floppy | out |
| 80 | J16 | PMOD C pin 4 | PMOD |  |
| 81 | L20 | WDATA (floppy 22) | Floppy | out |
| 82 | J18 | PMOD C pin 7 | PMOD |  |
| 83 | L18 | WGATE (floppy 24) | Floppy | out |
| 84 | J17 | UART TX (FPGA → FT2232H BDBUS1) | Console | as Muse Lab board |
| 85 | K20 | SIDE1 (floppy 32) | Floppy | out |
| 86 | H18 | UART RX (FT2232H BDBUS0 → FPGA) | Console | as Muse Lab board |
| 87 | K19 | TMDS CLK− | HDMI | as Muse Lab board |
| 88 | H17 | USB1 D+ | USB host | 27 Ω series |
| 89 | J20 | HPD | HDMI | in, via protection IC |
| 90 | G18 | USB1 D− | USB host | 27 Ω series |
| 91 | J19 | TMDS CLK+ | HDMI | as Muse Lab board |
| 92 | H16 | VBUS\_EN (both ports) | USB host | TPS2052B EN1 and EN2 |
| 93 | H20 | TMDS D0− | HDMI | as Muse Lab board |
| 94 | F18 | VBUS\_FAULT (both ports) | USB host | in, FLT1 and FLT2 wired-OR, 10 k pull-up |
| 95 | G20 | DDC SCL | HDMI | via level shifter |
| 96 | G16 | LED1 | LED |  |
| 97 | G19 | TMDS D0+ | HDMI | as Muse Lab board |
| 98 | E18 | PMOD C pin 8 | PMOD |  |
| 99 | F20 | DDC SDA | HDMI | via level shifter |
| 100 | F17 | BUTTON | Button | in, 10 k pull-up |
| 101 | F19 | TMDS D1− | HDMI | as Muse Lab board |
| 102 | F16 | USB2 D+ | USB host | 27 Ω series |
| 103 | E20 | TMDS D1+ | HDMI | as Muse Lab board |
| 104 | E16 | USB2 D− | USB host | 27 Ω series |
| 109 | E19 | PHI2 (6502 pin 37) | 6502 | 33 Ω series |
| 110 | E17 | A0 (9) | 6502 |  |
| 111 | D20 | RWB (34) | 6502 |  |
| 112 | D18 | A1 (10) | 6502 |  |
| 113 | D19 | TMDS D2− | HDMI | as Muse Lab board |
| 114 | D17 | A2 (11) | 6502 |  |
| 115 | C20 | TMDS D2+ | HDMI | as Muse Lab board |
| 116 | G5 | A3 (12) | 6502 |  |
| 117 | B20 | RESB (40) | 6502 | 10 k pull-down |
| 118 | D16 | A4 (13) | 6502 |  |
| 119 | B19 | RDY (2) | 6502 | 3.3 k pull-up, open-drain |
| 120 | F5 | A5 (14) | 6502 |  |
| 121 | B18 | IRQB (4) | 6502 | 10 k pull-up |
| 122 | E6 | A6 (15) | 6502 |  |
| 123 | A19 | NMIB (6) | 6502 | 10 k pull-up |
| 124 | E5 | A7 (16) | 6502 |  |
| 125 | C17 | BE (36) | 6502 | 10 k pull-up |
| 126 | F4 | A8 (17) | 6502 |  |
| 127 | A18 | SYNC / VPA (7) | 6502 |  |
| 128 | E4 | A9 (18) | 6502 |  |
| 129 | D3 | VPB (1) | 6502 |  |
| 130 | F1 | A10 (19) | 6502 |  |
| 131 | C4 | MLB (5) | 6502 |  |
| 132 | F3 | A11 (20) | 6502 |  |
| 133 | B4 | PHI1O / ABORTB (3) | 6502 | 10 k pull-up, FPGA input on 65C02 |
| 134 | G3 | A12 (22) | 6502 |  |
| 135 | C3 | NC / E (35) | 6502 |  |
| 136 | H3 | A13 (23) | 6502 |  |
| 137 | E3 | SOB / MX (38) | 6502 | 10 k pull-up |
| 138 | H4 | A14 (24) | 6502 |  |
| 139 | A3 | PHI2O / VDA (39) | 6502 | FPGA input on 65C02 |
| 140 | H5 | A15 (25) | 6502 |  |
| 141 | C2 | SD CLK | SD | 22 Ω series |
| 142 | J4 | D0 (33) | 6502 |  |
| 143 | B1 | SD CMD | SD | 47 k pull-up |
| 144 | J5 | D1 (32) | 6502 |  |
| 145 | C1 | SD DAT0 | SD | 47 k pull-up |
| 146 | K3 | D2 (31) | 6502 |  |
| 147 | D2 | SD DAT1 | SD | 47 k pull-up |
| 148 | K4 | D3 (30) | 6502 |  |
| 149 | D1 | SD DAT2 | SD | 47 k pull-up |
| 150 | K5 | D4 (29) | 6502 |  |
| 151 | E2 | SD DAT3 | SD | 47 k pull-up |
| 152 | B3 | D5 (28) | 6502 |  |
| 153 | E1 | SD CD | SD | in, 10 k pull-up |
| 154 | A2 | D6 (27) | 6502 |  |
| 155 | F2 | PMOD C pin 10 | PMOD |  |
| 156 | B2 | D7 (26) | 6502 |  |

## 6502 socket

All 38 signal pins of the DIP-40 socket go to the FPGA, so a W65C816 drops in with only a gateware change. VDD (pin 8) is local 3.3 V and VSS (pin 21) is GND. Fit 100 nF directly at pins 8 and 21, plus 10 µF nearby.

Pins that differ between the two CPUs:

| Socket pin | W65C02S | W65C816S | Board |
| --- | --- | --- | --- |
| 3 | PHI1O (output) | ABORTB (input) | 10 k pull-up; FPGA input by default |
| 7 | SYNC | VPA | FPGA input |
| 35 | NC | E (output) | FPGA input |
| 38 | SOB (input) | MX (output) | 10 k pull-up; FPGA input by default |
| 39 | PHI2O (output) | VDA (output) | FPGA input |

- **Default to inputs:** the gateware keeps pins 3, 35, 38 and 39 as inputs unless a 65C816 build drives ABORTB.
- **65C816 bank byte:** appears on D0–D7 while PHI2 is low; the bridge latches it.
- **RDY is bidirectional on WDC parts:** WAI pulls it low. The FPGA only ever drives it low or releases it; the pull-up does the high level.
- **RESB:** pulled down, so the CPU stays in reset until the gateware releases it.
- **PHI2 routing:** 33 Ω series resistor at the FPGA side and a short trace. Keep the bus traces to the socket short.
- **Debug header:** a 2×20 header carrying the address, data and control lines plus GND, for a logic analyzer.

## Floppy interface

A shrouded 2×17 header carries all 15 floppy signals, so two drives work on a standard PC cable. That's 7 more than the pmod-floppy, which lacked Track 00, Write Protect, Disk Change and Density Select and had drive select tied to GND. All odd pins are GND; pins 4 and 6 stay open.

- **From the drive (5):** RDATA, INDEX, TRK00, WPT, DSKCHG. They are open-collector and active low. Each gets a pull-up to 3.3 V: 4.7 kΩ is proven on the pmod-floppy; 1–2.2 kΩ gives sharper RDATA edges on a long cable. Optional: a 74LVC14A footprint with 0 Ω bypass for hysteresis on RDATA and INDEX. It inverts, so the gateware polarity follows the population option.
- **To the drive (10):** DENSEL, MOTEA, DRVSB, DRVSA, MOTEB, DIR, STEP, WDATA, WGATE, SIDE1, all active low. Buffer choice, still open:
  - **Modern 3.5" drives only:** one 74LVC244 as a push-pull buffer, the same levels as the pmod-floppy.
  - **Also old drives with 5 V terminators:** two 74LVC07A (open-drain) plus 1–2.2 kΩ pull-ups to 3.3 V; the lower value on WDATA.
- **Power:** 4-pin Berg header with 5 V for 3.5" drives. Optional 4-pin Molex with 12 V for 5.25" drives.
- **Gateware reuse:** the floppy-fun read path (mfm\_quantize, mfm\_sync, sector\_header, sector\_data) sits behind a WD177x-compatible register set at $E8E0 and a VIA subset at $E8F0, as GeckOS's drv\_wd1770.a65 expects.

## HDMI

The four TMDS pairs use the same balls and the same 100 nF series capacitors as the Muse Lab board, so LiteX's HDMI output works unchanged. Each P/N pair sits on the A/B pads of one FPGA I/O, as the pseudo-differential output needs.

- **New over the Muse Lab board:** DDC, hot-plug detect and ESD protection. One TPD12S016-class chip handles it: ESD on all lines, 5 V current limit for the connector, DDC level shifting to 5 V, HPD to 3.3 V.
- **Not connected:** CEC.
- **Routing:** 100 Ω differential pairs, short, over solid ground.

## microSD

A push-push microSD socket in 4-bit mode, for LiteSDCard.

- 22 Ω series resistor on CLK; 47 kΩ pull-ups on CMD and DAT0–DAT3.
- Card-detect switch to an FPGA input with a 10 kΩ pull-up.
- 3.3 V supply with 100 nF plus 10 µF at the socket.

## USB keyboard and mouse (host, in the FPGA)

Two USB-A receptacles, each driven directly by the FPGA at low or full speed, with one HID host core instance per port. A keyboard and a mouse can be plugged in at the same time.

- **Data lines:** USB1 on H17/G18, USB2 on F16/E16. 27 Ω series resistors and 15 kΩ pull-downs to GND on all four lines (host side).
- **Protection:** one USBLC6-2SC6 per port for ESD.
- **VBUS:** one TPS2052B dual load switch, 500 mA per port. EN1 and EN2 share one FPGA pin; the two open-drain fault outputs are wired together to one FPGA input with a 10 kΩ pull-up. The gateware switches both ports together and reads one fault flag.
- No hub support planned; keyboard and mouse plug in directly.

## FT2232H (JTAG and console)

A USB-C port with an FT2232H gives the PC JTAG and the console. The same port powers the board.

- **Channel A, JTAG (MPSSE):** ADBUS0 TCK, ADBUS1 TDI, ADBUS2 TDO, ADBUS3 TMS. They go to the module's JTAG pads through 100 Ω series resistors, as on the Muse Lab board. openFPGALoader supports this directly.
- **Channel B, UART:** BDBUS0 (TXD) to FPGA RX on H18, BDBUS1 (RXD) from FPGA TX on J17. Used for UARTBone and the crossover console.
- **Support parts:** 12 MHz crystal, 93LC56 EEPROM for the device description, ESD protection on D+/D−, 5.1 kΩ Rd on CC1 and CC2.

## Ethernet expansion connector

The Muse Lab board's 2×15 header P1 is copied pin for pin, so the existing Ethernet board plugs in unchanged. It carries the MDI pairs of both PHYs from SODIMM pins 15–36 (ETH1 on the odd pins, ETH2 on the even pins) plus 3.3 V and GND. The magnetics and RJ45 jacks stay on the Ethernet board.

- Route each MDI pair as a 100 Ω differential pair, length-matched within the pair, with no stubs.
- Take the exact P1 pinout from the i5/i9 extension board schematic. Check it against your Ethernet board before layout.

## LEDs, button and PMOD connectors

Two LEDs and one button use 3 GPIOs; the remaining 24 go to three double-row PMOD connectors (2×6, 12 pins each), all at 3.3 V.

- **LEDs:** LED0 on L2 (also lights the module's own LED D2), LED1 on G16. Active high through about 1 kΩ resistors. LED2 was dropped to free a pin for the third PMOD.
- **Button:** F17, 10 kΩ pull-up, switch to GND. The gateware decides what it does (6502 reset or NMI).
- **PMOD pinout:** standard Digilent order, I/O on pins 1–4 and 7–10, GND on 5 and 11, 3.3 V on 6 and 12. Each PMOD's 3.3 V through its own polyfuse or current-limited switch.

| PMOD pin | PMOD A | PMOD B | PMOD C |
| --- | --- | --- | --- |
| 1 | R1 | N2 | L4 |
| 2 | T1 | N3 | L5 |
| 3 | U1 | T2 | P16 |
| 4 | Y2 | M3 | J16 |
| 7 | W1 | T3 | J18 |
| 8 | V1 | R3 | E18 |
| 9 | M1 | N4 | C18 |
| 10 | K18 | M4 | F2 |

PMOD C's last three pins (E18, C18, F2) sit away from the others on the SODIMM, so their traces are longer. Fine for slow peripherals; put fast ones on PMOD A or B.

## Cost estimate

Parts come to about $58–90 per board; the first working board costs about €120–170 including a prototype PCB order of 5 boards. Each further board from that order costs only its parts, about €55–85. Small-part prices are estimates from typical distributor prices.

| Item | Qty | Per board | Basis |
| --- | --- | --- | --- |
| Colorlight i9 v7.2 module | 1 | $30–50 | AliExpress offers from about €25 to the $50 module plus baseboard combo; avoid resellers |
| W65C02S6TPG-14 | 1 | $9–11 | Mouser $11.04 (1), Jameco $8.95 |
| FT2232HL | 1 | $4.50–5 | DigiKey €4.58 (1); LCSC from $11.39 if JLCPCB assembles |
| Small ICs: TPS2052B, TPD12S016, 3× USBLC6, floppy buffers, 3.3 V regulator, EEPROM, crystal | – | $5–6 | estimate |
| Connectors: SODIMM, HDMI, 2× USB-A, USB-C, microSD, floppy 2×17, Berg, 3× PMOD, DIP-40 socket, Ethernet 2×15, debug header | – | $6.50–13 | estimate |
| Passives, LEDs, button, polyfuses | about 150 | $3–5 | estimate |
| **Parts total** |  | **$58–90** |  |
| W65C816S (optional) | 1 | +$12 | Mouser $12.10 (1) |
| ZIF socket instead of turned-pin (optional) | 1 | +$10–15 | estimate |

Per order of 5 boards:

- **PCB, 4-layer:** $20–40. JLCPCB starts at $7 for 10×10 cm; this board will be larger.
- **Assembly (optional):** $25–60 setup and extended-part fees. Worth it for the FT2232H, the USB-C connector and the HDMI protection IC.
- **Shipping and import to Germany:** $20–40 plus 19% import VAT.

Prices checked 2026-11-30: [Mouser W65C02S via Findchips](https://www.findchips.com/search/W65C02S), [Jameco W65C02S](https://www.jameco.com/z/W65C02S6TPG-14-Western-Design-Center-MPU-8-Bit-14MHz-65KB-Memory-40-Pin-PDIP_2143638.html), [W65C816 via Findchips](https://www.findchips.com/search/w65c816), [DigiKey FT2232HL](https://www.digikey.de/en/products/detail/ftdi-future-technology-devices-international-ltd/FT2232HL-REEL/1986053), [LCSC FT2232HL](https://www.lcsc.com/product-image/C27882.html), [JLCPCB 4-layer pricing](https://jlcpcb.com/features/prototype-pcb-way), [Colorlight i5/i9 AliExpress offer](https://groups.google.com/g/fpga-wars-explorando-el-lado-libre/c/GRkJt_G-lc4), [Tom Verbeure on the Muse Lab combo](https://tomverbeure.github.io/2021/01/22/The-Colorlight-i5-as-FPGA-development-board.html).

## Open items before layout

- [ ] Floppy output buffer: 74LVC244 (modern 3.5" only) or 74LVC07A with pull-ups (also old terminated drives)
- [ ] 12 V input and Molex floppy power for 5.25" drives: yes or no
- [ ] Check that all module GPIO banks are at 3.3 V (VCCIO)
- [ ] Measure the i9 module's 5 V current under load to confirm the 3 A input rating (both USB ports at their 0.5 A limit plus floppy spin-up reach about 3.5 A)
- [ ] Take the JTAG pad positions and the P1 Ethernet pinout from the Muse Lab board files
- [ ] Check the HDMI and UART pins against the LiteX colorlight\_i5 platform (i9 revision 7.2)
- [ ] Check the W65C02S and W65C816S DIP-40 pinouts against the current WDC datasheets
- [ ] Pick the USB HID host core (two instances, keyboard and mouse) and confirm its licence fits
- [ ] Choose the HDMI protection IC and check it works with the AC-coupled TMDS lines

## Sources

- [Colorlight i9 v7.x pinout (wuxx/Colorlight-FPGA-Projects)](https://github.com/wuxx/Colorlight-FPGA-Projects/blob/master/colorlight_i9_v7.x.md)
- [Muse Lab i5/i9 extension board schematic](https://github.com/wuxx/Colorlight-FPGA-Projects/tree/master/schematic)
- [pmod-floppy](https://github.com/zeromips/pmod-floppy)
- [floppy-fun](https://github.com/ZeroMips/floppy-fun)
- [GeckOS V2](https://github.com/fachat/GeckOS-V2)
