# GeckOS SoC on the Colorlight i9 (no PCIe)

Status (2026-11-19): the target elaborates and was synthesized/placed for the feasibility check (results below); nothing has run on the board. Plan and decisions: the user has the i9 v7.2 module in the Colorlight extension board
and wants 6502 + GeckOS + Ethernet + Xosera video first.

## Board facts (litex-boards `platforms/colorlight_i5.py`, wuxx `colorlight_i9_v7.x.md`; to be confirmed on the board)
- FPGA `LFE5U-45F-6BG381C`: the logic of the Versa's LFE5UM-45F (44k LUT4, 108 DP16KD) without SERDES, speed grade 6 (the Versa is 8: expect ~15-20 % lower Fmax).
- SDR SDRAM `M12L64322A`, 8 MB, 32 bit (litex-boards' reference target uses `EM638325`, the same size); 25 MHz clock (P3); SPI flash `W25Q64JVSIQ` 8 MB; one LED (L2); `cpu_reset_n` K18 (pull-up).
- Two Broadcom `B50612D` gigabit PHYs on RGMII (LVCMOS33), sharing MDC (N5), MDIO (P5) and RESET (P4): use `--eth-phy 0|1`, one at a time.
- UART pins J17/H18 (`serial`, shared with pmodj:0/4) or E5/F4 (`serialx`); JTAG and the Pmods through the extension board (DAPLink, `openFPGALoader -c cmsisdap`).
- Extension board Pmods `pmodc..pmodl` (8 pins each; pmodc:3 is the LED on the i9, pmodc:7 the reset button).

## Target: `gateware/geckos_colorlight.py`
```sh
python3 gateware/geckos_colorlight.py --with-6502 --firmware hello --with-ethernet --with-xosera [--seed N] [--build] [--output-dir build/i9_sN]
```
Without `--build` only the Verilog is generated (test: `tests/test_colorlight.py`, seconds). It reuses `geckos6502.add_6502_subsystem` (soft 6502, MMU, bridge, BRAM, bus trace), Xosera and the scanout capture, and the registered Ethernet
stages of `gateware/eth_pipe.py` (on by default, `--no-eth-tx-buffer` to leave them out); it leaves out PCIe, frame DMA, the BAR window, the DIP switches and the display. `sys` defaults to 50 MHz.
Memory map: SDRAM at `0x40000000` (8 MB), flash window 8 MB at `0x10000000`; the Xosera scanout buffers sit at 6 MB (two 600 KB buffers).
The 12-bit DVI Pmod (1BitSquared) goes on the extension board's Pmod ports **D (module J2: R3 R1 G3 G1 / R2 R0 G2 G0) and E (module J1: B3 CLK B0 HS / B2 B1 DE VS)**, the same module layout as on the Versa adapter
[VERIFY against the wiring; J1 and J2 can be swapped].

## What still differs from the Versa and has to be done before the board is useful
1. **SDRAM initialization (done in the firmware, untested on a board).** `firmware/boot/ddr3.c` has an SDR branch (chosen when the CSR map has `sdram_dfii_*` but no ECP5 DDR3 PHY): CKE high, precharge all, mode register with DLL reset (0x120),
   precharge all, two auto refreshes, mode register (0x20: CL 2, burst length 1), then hardware control; no leveling. `tests/test_colorlight.py` compares the values and the command order with the sequence the build generates
   (`software/include/generated/sdram_phy.h`). The host tool `tools/ddr3_init.py` has no SDR variant yet (not needed while the 6502 firmware initializes the SDRAM). Build the firmware for this board with
   `make -C firmware/boot CSR_CSV=../../build/<soc>/csr.csv OUT=../../build/boot_i9 FLASH_SIZE=0x800000` (25 KB of the 31 KB code area).
2. **Flash identity and size (done).** The boot firmware accepts any JEDEC ID except 0 and 0xffffff (Versa `0x20ba18`, i9 `0xef4017`) and takes the flash size from `FLASH_SIZE` (Makefile, 16 MB by default, `0x800000` for the i9); the host tools
   take it from the environment: `GECKOS_FLASH_SIZE=0x800000` (`tools/flash_layout.py`, used by `spiflash.py`, `geckos_target.py`, `fwflash.py`). `tools/flash_jtag.py` is Versa specific (its backup/restore of a 16 MB part). The boot area (0x200000) and the
   FAT image (0x240000, 360 KB) fit in 8 MB; the target uses the flash in 1x mode (the quad enable bit of the part is unknown), 64 KB erase blocks (0xD8) work on the W25Q64.
3. **Host link.** UARTBone needs a USB-UART on J17/H18 (or `serialx` E5/F4); if the extension board has none, use `--with-etherbone` (UDP, `litex_server --udp --udp-ip ...`).
4. **Bring-up checks on the board** (user runs them): SRAM load, scratch register, SDRAM memtest, firmware prompt, `net`/`ping`/`tftp`/`netboot` (gigabit exercises the registered stages), GeckOS from the network and from the flash, Xosera test pattern, scanout capture.
   If the Ethernet link or the CRC counters misbehave, check the B50612D RGMII delays (`tx_delay=0` follows litex-boards).

## Feasibility builds (nextpnr, speed grade 6, 2026-11-19; `--with-6502 --with-ethernet --with-xosera`, PHY 0, `sys` 50 MHz)
Bitstreams are built (`build/i9_s*`, `build/i9sd_s*`); none has been loaded.

| variant | seed | eth (125 MHz) | sys (50 MHz) | pixel (25 MHz) |
|---|---|---|---|---|
| registered stages, MAC datapath in the eth domain (8 bit) | 1 / 2 / 3 | 111.6 / 114.0 / 111.0 **fail** | 63.7 / 62.7 / 64.8 | 71 / 67 / 68 |
| + `--eth-sys-datapath` (padding/CRC/preamble in sys, 32 bit; **now the default**) | 1 / 2 / 3 | 132.4 / 134.6 / 135.8 **pass** | 62.6 / 64.3 / 62.7 | 69 / 68 / 70 |

- Resources (seed 1, sys-datapath): 12,724 LUT4 (29 %), 6,137 FF (14 %), **88 of 108 DP16KD (81 %)**, 1 PLL, 4 global clock buffers (6 of the 8 routable lines free; `tools/check_globals.py` guard OK). The Versa build with PCIe, window and frame DMA needed 27.7k LUT4.
  20 DP16KD remain (the 88 are not broken down; Xosera's memories and the MAC/capture buffers are the large users).
- The worst eth path at speed grade 6 without it is the RX CRC32 checker in the 8 bit eth domain (9.0 ns, 2.7 ns of logic: the checker, its `bufferizeendpoints` stage, and the error flag). Running those stages in `sys` at 32 bit
  (LiteEth `with_sys_datapath`, `add_ethernet(data_width=32)`) removes it: every clock meets timing on all three seeds, with 12-14 MHz of margin on `sys` at 50 MHz (so 60 MHz is realistic).
- Not simulated yet in this configuration: the registered stages' loopback test covers the 8 bit datapath (`tests/test_eth_mac_stages.py`); the 32 bit datapath of `add_ethernet(data_width=32)` needs the same test.

**Verdict:** the design fits the i9 with a large margin in logic and meets timing at speed grade 6 with the Ethernet gigabit clock; what remains is board work (SDRAM init, flash ID/size, host link) listed above, then hardware.

## Board results (2026-11-19 to 2026-11-24)
- **Works on the board:** UARTBone (1 Mbaud over the DAPLink port), SDRAM memtest through the byte-write read-modify-write path, flash ID, the 6502 boot firmware, netboot of GeckOS (`lsh`), slipd/slipmind. 100 Mbit and 1 Gbit.
- **Floppy, boot ROM, flash (2026-11-29/30):** the PC floppy drive on Pmod G works (disk dump by track reads identical to the image in 65 s, GeckOS drive `d:`, boot from a floppy; docs/FLOPPY.md). The boot ROM starts the BIOS from the flash after every reset and `a:reboot` returns to it (docs/BOOTROM.md); a new i9's flash is block protected (`tools/spiflash.py protect` once) and images are written with `tools/fwflash.py`, not `spiflash.py write` (78 B/s).
- **Ethernet to a PC:** the upper jack is PHY 0 (`--eth-phy 0`, the default). `tools/mdio.py --csr-csv CSV` reads the PHY registers: link up/down and autoneg per PHY (a cable on the wrong jack or a dead cable shows as "link down" on both). The BIOS defaults (`firmware/boot/net.h`: IP 192.168.109.64, TFTP server 192.168.108.190:69) are changed at the prompt: `net 192.168.109.64 255.255.255.0 192.168.109.1`, `server 192.168.109.1 6969`; 1 Gbit, a 630 KB TFTP transfer verified by CRC.
- **slipd jam:** not the driver. slipd's file-system-over-TCP client (fstcp, default server 192.168.0.1:8090) retransmits its SYN for ever; `os/Makefile` builds slipd with `-DNO_FSTCP` (docs/NETWORKING.md).
- **Which PHY is which jack:** the two B50612D (BCM5461x family, ID `0x0362 5e62`) answer on MDIO at addresses 0 and 1. The RGMII pins `eth 1` (`--eth-phy 1`) belong to **PHY address 1**; the jack of that PHY is the one that carries traffic with `--eth-phy 1`. Plugging the cable into the other jack gives a link on the other PHY (address 0) and the speed detector
  still reads "1000 Mbit" (an unlinked B50612D runs its RX clock at 125 MHz), but no frame passes: this cost a day of delay and stage experiments. Check with MDIO (below) which PHY has the link (BMSR bit 2).
- **MDIO and counters:** `LiteEthPHYRGMIIAutoSpeed` has the MDIO CSRs (`ethphy_mdio_w/r`, bit-banged from the host: a read is 32 preamble clocks, ST/OP/PHYAD/REGAD, one turnaround clock, 16 data bits sampled after the rising edge) and wire counters (`ethphy_diag_*`: RX_CTL cycles and frame starts,
  preamble bytes, error cycles, TX_CTL cycles and starts; `diag_clear`). The PHY adds both RGMII delays by itself (clock alignment shadow 3 bit 9 = TXC delay, misc control shadow 7 bit 8 = RXC skew), so the FPGA wants `--eth-tx-delay 0`; with `--eth-rx-delay 0` the receive path is clean for
  1,800 random frames of 200/600/1400 bytes with the PHY skew on or off.
- **Gigabit:** link 1000 Mbit full duplex with a USB RTL8153 adapter, netboot 630,784 bytes in 5.6 s (the 6502's one-block TFTP is the limit; 100 Mbit gives the same). The ThinkPad P50's own I219-LM never got past 100 Mbit with any cable or switch port tried (not understood, a different NIC links at 1000 on the same cable).
- **1000 Mbit/s losses (2026-12-17, fixed):** the B50612D loses most frames when the autonegotiation makes it the 1000BASE-T slave; the boot firmware declares it a multiport device (register 9 bit 10) so it becomes master against a PC; since 2026-12-20 it waits for the PHY after power-up (docs/NETWORKING.md).
- **Boots without a console reader (2026-12-20, fixed):** the BIOS and the GeckOS serial driver drop console output when nobody reads the crossover UART (after about 5 s); `tools/bootlog.sh` shows the console from power-on (docs/NETWORKING.md).
- **Open:** in the full-stage build (registered stages, 32 bit datapath) the wire counters saw 288-300 of 300 frames: the RX data capture margin depends on the placement; the default `--eth-rx-delay 2` is probably too high with the PHY's own skew on.
- **HDMI:** `--with-hdmi` (TMDS on the GPDI pins with LiteX's generic `VideoHDMIPHY`, 125 MHz DDR serializer clock): **works on a monitor (2026-12-06)**, 640x480 with the 25.000 MHz pixel clock, showing the GeckOS console on Xosera (docs/PLAN-xosera-console.md). With `--with-usb-hid` the USB clock comes from a second PLL.
