#!/usr/bin/env python3

#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# Derived from gateware/geckos_versa.py and litex-boards targets/colorlight_i5.py (Copyright (c) 2021 Kazumoto Kojima, BSD-2-Clause; the CRG follows its
# structure).

"""GeckOS SoC on the Colorlight i9 (LFE5U-45F-6, v7.2) in the Colorlight extension board: no PCIe.

The same 6502 subsystem as `geckos_versa.py` (soft 6502, MMU, bridge, BRAM, CSR window, bus trace, Xosera, scanout capture), on a board with 8 MB of SDR SDRAM
(`GENSDRPHY`, no read leveling), an 8 MB SPI flash (W25Q64, 1x), two gigabit Broadcom B50612D PHYs on RGMII and one LED. The host link is UARTBone on the `serial`
pins (J17/H18) of the extension board, or Etherbone over UDP (`--with-etherbone`). Video is the 12-bit DVI Pmod (1BitSquared) on the extension board's Pmod
ports D and E (the module's GPDI/HDMI pins are not used yet). Plan and bring-up: docs/COLORLIGHT-I9.md.

python3 gateware/geckos_colorlight.py [--build]       (without --build: generate the Verilog only, a quick elaboration)
"""

import os
import sys
import argparse

_root = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.join(_root, "firmware"))
sys.path.insert(0, os.path.join(_root, "tools"))

from migen import *

from litex.gen import *

from litex_boards.platforms import colorlight_i5, colorlight_5a_75b

from litex.build.generic_platform import Subsignal, Pins, IOStandard, Misc
from litex.build.io import DDROutput
from litex.soc.cores.clock import ECP5PLL
from litex.soc.integration.soc_core import SoCCore
from litex.soc.integration.builder import Builder

from litedram.modules import M12L64322A
from litedram.phy import GENSDRPHY

from litespi.modules import W25Q64, W25Q32JV
from litespi.opcodes import SpiNorFlashOpCodes as Codes

from geckos6502 import CSR_PAGES, add_6502_subsystem, add_xosera_irq
from asm6502 import to_words

# 12-bit DVI Pmod (1BitSquared, TFP410) on the extension board's Pmod ports D and E. Module J2 (R3 R1 G3 G1 / R2 R0 G2 G0) on port D, module J1 (B3 CLK B0 HS / B2 B1 DE VS)
# on port E: the same module layout as on the Versa adapter (geckos_versa.py DVI_PMOD). Pmod pin numbers 0-7 are the pins 1-4 and 7-10. Colours LSB first. [VERIFY against the
# user's wiring: J2 and J1 can be swapped between ports.]
DVI_PMOD = [("dvi_pmod", 0,
    Subsignal("r",   Pins("pmodd:5 pmodd:1 pmodd:4 pmodd:0")),   # R0 R1 R2 R3
    Subsignal("g",   Pins("pmodd:7 pmodd:3 pmodd:6 pmodd:2")),   # G0 G1 G2 G3
    Subsignal("b",   Pins("pmode:2 pmode:5 pmode:4 pmode:0")),   # B0 B1 B2 B3
    Subsignal("hs",  Pins("pmode:3")),
    Subsignal("vs",  Pins("pmode:7")),
    Subsignal("de",  Pins("pmode:6")),
    Subsignal("clk", Pins("pmode:1")),
    IOStandard("LVCMOS33"),
)]

# ZeroMips pmod-floppy (PC 34 pin floppy connector on one 12 pin Pmod, docs/FLOPPY.md) on the extension board's Pmod port G (not shared with the UART, the LED or the DVI Pmod). Pmod pin numbers 0-7 are the pins
# 1-4 and 7-10: IOA0 index, IOA1 motor on, IOA2 direction, IOA3 step, IOB0 write data, IOB1 write gate, IOB2 read data, IOB3 side select (pmod-floppy.kicad_pcb; all lines active low at the connector;
# drive select 1 is tied to GND on the Pmod, track 0 / write protect / disk change are not connected). Pmod G = the top six rows of header P4 of the extension board (checked against its published pinout picture, docs/FLOPPY.md has the table; [VERIFY] with a meter on the real board).
FLOPPY_PMOD = [("floppy", 0,
    Subsignal("index", Pins("pmodg:0")),
    Subsignal("motor", Pins("pmodg:1")),
    Subsignal("dir",   Pins("pmodg:2")),
    Subsignal("step",  Pins("pmodg:3")),
    Subsignal("wdata", Pins("pmodg:4")),
    Subsignal("wgate", Pins("pmodg:5")),
    Subsignal("rdata", Pins("pmodg:6")),
    Subsignal("side",  Pins("pmodg:7")),
    IOStandard("LVCMOS33"),
)]

# MuseLab PMOD-USBHOST v1.0 (two USB-A jacks, bare D+/D-; silkscreen, photo 2026-12-06): one header row reads "3V3 GND NC NC U1N U2N", the other
# "3V3 GND NC NC U1P U2P". On the i9 (Pmod F, 2026-12-06) the P row turned out to be pins 1-6: an idle low-speed keyboard read dm 0 dp 1 with the
# N row taken as pins 1-6 and enumerated after the swap. So U2P pmod:0, U1P pmod:1, U2N pmod:4, U1N pmod:5; jack 1 (the keyboard) on Pmod pins 2/8.
# The CSR `usbhid_ctrl.swap` (gateware/usb_hid.py) still exchanges D+ and D- at run time; `usbhid_status.dm` reads 1 with an idle low-speed device in
# the right order. No pull-down resistors are visible on the board: the FPGA's pull-downs (PULLMODE=DOWN) stand in for the host's 15k.
def usb_host_pmod(port):
    return [("usb_host", 0,
        Subsignal("dp", Pins(f"{port}:1")),     # U1P
        Subsignal("dm", Pins(f"{port}:5")),     # U1N
        IOStandard("LVCMOS33"), Misc("PULLMODE=DOWN")),
    ]

# CRG ----------------------------------------------------------------------------------------------

class ColorlightCRG(LiteXModule):
    """sys and sys_ps (the SDRAM clock, 180 degrees) from the 25 MHz clock, plus the 25 MHz `init` clock (the Xosera pixel clock, as on the Versa)."""
    def __init__(self, platform, sys_clk_freq, with_hdmi=False, with_usb=False):
        self.rst        = Signal()
        self.cd_sys     = ClockDomain()
        self.cd_sys_ps  = ClockDomain()
        self.cd_init    = ClockDomain()
        if with_hdmi:
            self.cd_init5x = ClockDomain()    # 5x the pixel clock (DDR: 10 bits per pixel) for the TMDS serializers of the GPDI/HDMI connector
        if with_usb:
            self.cd_usb = ClockDomain()       # 12 MHz for the USB HID host (gateware/usb_hid.py)

        # # #

        clk25 = platform.request("clk25")
        # the i9 has a reset button (cpu_reset_n); the 5A-75B has none that is free (its button pin is the UART rx)
        rst_n = platform.request("cpu_reset_n") if platform.lookup_request("cpu_reset_n", loose=True) is not None else Constant(1)

        self.pll = pll = ECP5PLL()
        self.comb += pll.reset.eq(~rst_n | self.rst)
        pll.register_clkin(clk25, 25e6)
        pll.create_clkout(self.cd_sys,    sys_clk_freq)
        pll.create_clkout(self.cd_sys_ps, sys_clk_freq, phase=180)   # ideally 90 degrees, as in litex-boards
        pll.create_clkout(self.cd_init,   25e6)
        if with_hdmi:
            pll.create_clkout(self.cd_init5x, 125e6)
        if with_usb and not with_hdmi:
            pll.create_clkout(self.cd_usb, 12e6, margin=0)   # USB low speed allows 1.5 %, the core divides by 8
        elif with_usb:
            # all four outputs of the first PLL are taken (sys, sys_ps, init, init5x): a second PLL (the LFE5U-45 has four) for the 12 MHz
            self.pll_usb = pll_usb = ECP5PLL()
            self.comb += pll_usb.reset.eq(~rst_n | self.rst)
            pll_usb.register_clkin(clk25, 25e6)
            pll_usb.create_clkout(self.cd_usb, 12e6, margin=0)

        # SDRAM clock
        self.specials += DDROutput(1, 0, platform.request("sdram_clock"), ClockSignal("sys_ps"))

# GeckOS SoC ---------------------------------------------------------------------------------------

class GeckOSColorlightSoC(SoCCore):
    csr_map = dict(CSR_PAGES)  # Pinned CSR pages: the 6502 slots.
    csr_map["usbhid"] = csr_map.pop("pcie_msi")  # USB keyboard: slot 9 (no PCIe on this board)
    csr_map["floppy"] = csr_map.pop("ddrphy")   # the 6502 reaches CSR slots 0-14 only: the floppy reader takes the slot of the DDR3 PHY, which this board does not have (page 22 would be host-only)

    def add_udp_video_core(self, phy, cpu_ip, video_ip, video_mac):
        """The CPU's MAC and the streamer's own UDP/IP stack on one PHY: LiteEth's hybrid UDP/IP core (as LiteX's add_etherbone(with_ethmac=True) builds it, without Etherbone). Frames to `video_mac`
        go to the hardware path (ARP, UDP; no ICMP), everything else to the CPU's wishbone slots (the `ethmac` region and CSRs the 6502 driver and the boot firmware already use). Padding, CRC
        and preamble run in sys at 32 bit (with_sys_datapath), the UDP user port is 8 bit in sys."""
        from liteeth.core import LiteEthUDPIPCore
        from litex.soc.integration.soc import SoCRegion, add_ip_address_constants, add_mac_address_constants
        ethcore = LiteEthUDPIPCore(
            phy         = phy,
            mac_address = video_mac,
            ip_address  = video_ip,
            clk_freq    = self.clk_freq,
            arp_entries = 1,
            dw          = 32,
            with_ip_broadcast = False,
            with_icmp   = False,
            with_sys_datapath = True,
            interface   = "hybrid",
            endianness  = self.cpu.endianness,
        )
        ethcore.cd = "sys"
        ethcore.autocsr_exclude = {"mac"}
        self.add_module(name="ethcore_video", module=ethcore)
        # 32 bit user port, one word per clock (200 MB/s): an 8 bit port (50 MB/s at 50 MHz) is slower than the gigabit PHY and the transmit stream runs dry in the middle of a frame (found on the board:
        # 1.4 million bursts of 4 bytes per second at the RGMII pins, nothing on the wire). LiteEth's store-and-forward would fix that, but its RX drop FIFO and TX packet FIFO miss the 125 MHz timing.
        self.udp_video_port = ethcore.udp.crossbar.get_port(5004, dw=32, cd="sys")

        # The CPU's MAC: the same regions, slaves and constants as add_ethernet.
        self.ethmac = ethmac = ethcore.mac
        rx_size = ethmac.rx_slots.constant * ethmac.slot_size.constant
        tx_size = ethmac.tx_slots.constant * ethmac.slot_size.constant
        self.bus.add_region("ethmac", SoCRegion(origin=self.mem_map.get("ethmac", None), size=rx_size + tx_size, linker=True, cached=False))
        base = self.bus.regions["ethmac"].origin
        self.bus.add_slave(name="ethmac_rx", slave=ethmac.bus_rx, region=SoCRegion(origin=base, size=rx_size, mode="r", linker=False, cached=False))
        self.bus.add_slave(name="ethmac_tx", slave=ethmac.bus_tx, region=SoCRegion(origin=base + rx_size, size=tx_size, linker=False, cached=False))
        add_ip_address_constants(self, "LOCALIP", cpu_ip)
        self.add_ethernet_timing_constraints(phy)

    def __init__(self, platform, sys_clk_freq=int(50e6), uart_baudrate=1000000, flash_clk_freq=25e6, firmware=None, with_ethernet=False, with_etherbone=False, eth_phy=0,
                 eth_ip="192.168.1.50", eth_tx_buffer=True, eth_sys_datapath=True, rmw_ram=True, with_hdmi=False, eth_diag=False, with_udp_video=False, udp_video_ip="192.168.109.65", udp_video_mac=0x024745434b31, eth_inband=False, eth_fixed_1g=False, eth_tx_delay=0.0, eth_rx_delay=2.0, board="i9", bus_trace_depth=1024, with_xosera=False, with_floppy=False, with_bootrom=False, sdram_cache_words=2048, with_usb_hid=False, usb_pmod="pmodf", output_dir="build/geckos_colorlight"):
        assert not with_hdmi or (with_xosera and board == "i9"), "--with-hdmi needs --with-xosera and the i9 board"
        self.crg = ColorlightCRG(platform, sys_clk_freq, with_hdmi=with_hdmi, with_usb=with_usb_hid)

        SoCCore.__init__(self, platform, sys_clk_freq,
            cpu_type      = None,
            integrated_sram_size = 0,  # The 6502 BRAM is added with the bridge.
            uart_name     = "crossover+uartbone",
            uart_baudrate = uart_baudrate,
            ident         = "GeckOS SoC on Colorlight " + ("i9" if board == "i9" else "5A-75B"),
            ident_version = True,
        )

        # SDR SDRAM (M12L64322A, 8 MB x32, 1:1): no leveling; LiteX's SDR init (or the 6502 firmware) runs the mode register sequence.
        self.sdrphy = GENSDRPHY(platform.request("sdram"), sys_clk_freq)
        self.add_sdram("sdram",
            phy           = self.sdrphy,
            module        = M12L64322A(sys_clk_freq, "1:1"),
            l2_cache_size = 0,  # No CPU cache lines on this bus.
        )

        # SPI flash (W25Q64JV, 8 MB), 1x: the reference target does the same (the quad enable bit of the part is not known), with the master CSRs for erase/program.
        flash_module = W25Q64 if board == "i9" else W25Q32JV          # 8 MB (i9) / 4 MB (5A-75B v7.0 and later)
        self.add_spi_flash(mode="1x", module=flash_module(Codes.READ_1_1_1), clk_freq=flash_clk_freq, with_master=True)

        # Ethernet (optional): one of the two B50612D PHYs on RGMII, 10/100/1000 (dynamic link). The MDC/MDIO/RESET pins are shared by both PHYs: use one at a time.
        # The registered MAC stages (gateware/eth_pipe.py) are on by default: the speed grade is 6.
        if with_ethernet or with_etherbone:
            # The Broadcom B50612D sends no RGMII in-band status (found on the board: the status CSR read 0 although frames arrived and decoded), so the link speed is
            # measured from the receive clock (gateware/rgmii_speed.py); --eth-inband selects the LiteEth PHY that reads the in-band status (the Versa's way).
            if eth_fixed_1g:
                # the stock litex-boards PHY: a fixed gigabit datapath, no in-band status, no speed detection (a diagnostic: 10/100 do not work with it)
                from liteeth.phy.ecp5rgmii import LiteEthPHYRGMII
                self.ethphy = LiteEthPHYRGMII(
                    clock_pads = platform.request("eth_clocks", eth_phy),
                    pads       = platform.request("eth", eth_phy),
                    tx_delay   = eth_tx_delay*1e-9,
                    rx_delay   = eth_rx_delay*1e-9,
                    with_inband_status = False,
                )
            elif eth_inband:
                from liteeth.phy.ecp5rgmii import LiteEthPHYRGMII
                self.ethphy = LiteEthPHYRGMII(
                    clock_pads = platform.request("eth_clocks", eth_phy),
                    pads       = platform.request("eth", eth_phy),
                    tx_delay   = eth_tx_delay*1e-9,  # default 0, as the litex-boards target for this board [VERIFY the B50612D delays on the board]
                    rx_delay   = eth_rx_delay*1e-9,
                    with_dynamic_link = True,
                )
            else:
                from rgmii_speed import LiteEthPHYRGMIIAutoSpeed
                self.ethphy = LiteEthPHYRGMIIAutoSpeed(
                    clock_pads   = platform.request("eth_clocks", eth_phy),
                    pads         = platform.request("eth", eth_phy),
                    sys_clk_freq = sys_clk_freq,
                    tx_delay     = eth_tx_delay*1e-9,
                    rx_delay     = eth_rx_delay*1e-9,
                    with_diag    = eth_diag,
                )
            eth_mac_phy = self.ethphy
            if eth_tx_buffer:
                from eth_pipe import LiteEthPHYTxBuffered, install_registered_stages
                install_registered_stages()
                self.eth_tx_pipe = eth_mac_phy = LiteEthPHYTxBuffered(self.ethphy)
            if with_udp_video:
                assert with_ethernet and with_xosera and not with_etherbone, "--with-udp-video needs --with-ethernet and --with-xosera (and not --with-etherbone)"
                self.add_udp_video_core(eth_mac_phy, eth_ip, udp_video_ip, udp_video_mac)
            elif with_etherbone:
                # host access over UDP (litex_server --udp), with the CPU's MAC next to it if --with-ethernet
                self.add_etherbone(phy=eth_mac_phy, ip_address=eth_ip, with_ethmac=with_ethernet)
            elif with_ethernet:
                # eth_sys_datapath: padding, CRC and preamble run in `sys` at 32 bit (LiteEth with_sys_datapath, add_ethernet data_width=32) instead of in the 125 MHz eth domain at 8 bit:
                # the RX CRC checker was the worst eth path at speed grade 6 (docs/COLORLIGHT-I9.md).
                self.add_ethernet(phy=eth_mac_phy, local_ip=eth_ip, data_width=32 if eth_sys_datapath else 8)

        # 6502 subsystem (soft core, bridge, MMU, BRAM) with the BRAM initialized from `firmware` (a 64 KB image of the physical blocks $00-$0F). With the boot ROM the
        # 6502 runs after power-up (the ROM loads the BIOS from the flash, which boots GeckOS: the board starts by itself); without it, it stays in reset until the host
        # releases it (cpu_ctrl.control.reset). tools/load6502.py sets the reset itself before loading. No DIP switches or display on this board.
        if firmware is not None:
            add_6502_subsystem(self,
                bram_contents   = to_words(firmware),
                irq_sources     = [self.uart.ev.irq, self.timer0.ev.irq],
                bus_trace_depth = bus_trace_depth,
                board           = None,
                with_dev        = with_xosera,
                sdram_cache_words = sdram_cache_words,                       # main RAM cache of the CPU bridge (0 = none), never over the floppy DMA buffer
                sdram_cache_end   = 0xEB if with_floppy else 0xEE,
                bootrom         = __import__("bootrom").build() if with_bootrom else None,     # boot ROM overlay: loads the BIOS record from the flash after every reset (gateware/bootrom.py)
                autorun         = with_bootrom,
            )

            # The SDRAM's DQM pins are tied to ground on this board: no byte mask, a write changes the whole 32-bit word. The 6502 writes single bytes: partial writes to the
            # main RAM become read-modify-write (gateware/wb_rmw.py). Found on the board: the memtest failed with 65535 errors while host word writes were fine.
            if rmw_ram:
                from wb_rmw import WishboneRMW
                from litex.soc.interconnect import wishbone
                m   = self.bus.masters["cpu6502"]
                new = wishbone.Interface(data_width=m.data_width, address_width=m.address_width, addressing=m.addressing)
                ram = self.bus.regions["main_ram"]
                self.cpu_rmw = WishboneRMW(m, new, (ram.origin, ram.size))
                self.bus.masters["cpu6502"] = new

            # Xosera video on the device port $EFA0, out to the DVI Pmod; pixel clock = the 25 MHz `init` clock (as on the Versa: the DVI Pmod samples on the falling edge, the
            # clock pin gets the inverted pixel clock from a DDR output register).
            if with_xosera:
                from xosera import Xosera
                platform.add_extension(DVI_PMOD)
                dvi = platform.request("dvi_pmod")
                self.xosera = xosera = Xosera(platform, self.cpu_bridge, os.path.join(os.path.abspath(output_dir), "gateware"), cd_pix="init")
                add_xosera_irq(self, xosera)                # vertical blank etc. as IRQ source 3 (gateware/geckos6502.py)
                self.add_constant("XOSERA_BASE", 0xEFA0)   # 6502 address of the Xosera registers: GeckOS builds its console (os/Makefile LX_XOSERA)
                self.sync.init += [
                    dvi.r.eq(xosera.red), dvi.g.eq(xosera.green), dvi.b.eq(xosera.blue),
                    dvi.hs.eq(xosera.hsync), dvi.vs.eq(xosera.vsync), dvi.de.eq(xosera.de),
                ]
                self.specials += DDROutput(i1=0, i2=1, o=dvi.clk, clk=ClockSignal("init"))

                # UDP video: the same pixel stream as UDP packets from the FPGA's own IP (docs/PLAN-udp-video.md).
                if with_udp_video:
                    from udp_video import UdpVideo
                    self.udpvid = udpvid = UdpVideo(cd_pix="init", sys_clk_freq=sys_clk_freq, endianness=self.cpu.endianness)
                    self.comb += [
                        udpvid.red.eq(xosera.red), udpvid.green.eq(xosera.green), udpvid.blue.eq(xosera.blue), udpvid.de.eq(xosera.de),
                        udpvid.source.connect(self.udp_video_port.sink),
                        self.udp_video_port.source.ready.eq(1),
                    ]

                # HDMI on the GPDI connector (TMDS, pseudo differential LVCMOS33D pins of the platform): the same pixel stream, 4 bits per colour repeated to 8, LiteX's generic
                # VideoHDMIPHY (TMDS encoders in the pixel domain, a CDC and a 10:2 gearbox into the 5x clock, DDR outputs). Pixel clock 25.000 MHz (VGA says 25.175).
                if with_hdmi:
                    from litex.soc.cores.video import VideoHDMIPHY
                    self.hdmi_phy = hdmi_phy = VideoHDMIPHY(platform.request("gpdi"), clock_domain="init")
                    self.comb += [
                        hdmi_phy.sink.valid.eq(1),
                        hdmi_phy.sink.de.eq(xosera.de), hdmi_phy.sink.hsync.eq(xosera.hsync), hdmi_phy.sink.vsync.eq(xosera.vsync),
                        hdmi_phy.sink.r.eq(Cat(xosera.red, xosera.red)), hdmi_phy.sink.g.eq(Cat(xosera.green, xosera.green)), hdmi_phy.sink.b.eq(Cat(xosera.blue, xosera.blue)),
                    ]

                # Scanout capture of the final pixel stream into SDRAM: two 600 KB buffers at 6 MB of the 8 MB, one-shot or continuous (`scanout_mode`).
                from scanout_capture import ScanoutCapture
                fb_offset = 0x00600000
                port = self.sdram.crossbar.get_port(mode="write")
                self.scanout = scan = ScanoutCapture(port, cd_pix="init",
                    fb_bus_addr = self.bus.regions["main_ram"].origin + fb_offset,
                    fb_word     = fb_offset // (port.data_width // 8),
                    fb_words    = 640*480*2 // (port.data_width // 8),
                )
                self.comb += [
                    scan.red.eq(xosera.red), scan.green.eq(xosera.green), scan.blue.eq(xosera.blue), scan.de.eq(xosera.de),
                ]

        # Floppy drive (read only): MFM decoder, stepper and drive control (gateware/floppy.py, CSR page `floppy`); the sector reader is a bus master that writes the sector into the SDRAM.
        if with_floppy:
            from floppy import FloppyReader
            platform.add_extension(FLOPPY_PMOD)
            self.floppy = FloppyReader(platform.request("floppy"), sys_clk_freq, ram_base=self.bus.regions["main_ram"].origin)
            self.bus.add_master(name="floppy", master=self.floppy.bus)

        # USB keyboard on jack 1 of the PMOD-USBHOST (gateware/usb_hid.py, CSR page `usbhid`; docs/PLAN-xosera-console.md).
        if with_usb_hid:
            from usb_hid import UsbHidHost
            platform.add_extension(usb_host_pmod(usb_pmod))
            self.usbhid = UsbHidHost(platform, platform.request("usb_host"), sys_clk_freq, os.path.join(os.path.abspath(output_dir), "gateware"))

        # LED (active low): heartbeat. On the 5A-75B the LED pin is the UART tx.
        if board == "i9":
            led = platform.request("user_led_n")
            heartbeat = Signal(26)
            self.sync += heartbeat.eq(heartbeat + 1)
            self.comb += led.eq(~heartbeat[25])

# Build --------------------------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(description="GeckOS SoC on the Colorlight i9 (no PCIe).")
    parser.add_argument("--board",           default="i9", choices=["i9", "5a-75b"], help="Colorlight i9 (v7.2) or 5A-75B (v8.0: LFE5U-25F, 8 MB SDRAM, 4 MB flash; no video, UART on the LED/button pins of J19).")
    parser.add_argument("--build",           action="store_true", help="Build bitstream (default: generate the Verilog only).")
    parser.add_argument("--sys-clk-freq",    default=50e6, type=float, help="System clock (Hz).")
    parser.add_argument("--seed",            default=1, type=int, help="nextpnr seed.")
    parser.add_argument("--flash-freq",      default=None, type=float, help="Bitstream SPI flash read frequency (MHz) for flash boot.")
    parser.add_argument("--with-6502",       action="store_true", help="Add the 6502 subsystem (soft core, bridge, MMU, BRAM).")
    parser.add_argument("--firmware",        default="hello", help="Firmware module in firmware/ for the BRAM init (with --with-6502).")
    parser.add_argument("--uart-baudrate",   default=1000000, type=int, help="Baud rate of UARTBone and of the crossover UART's host side (a USB-UART on J17/H18).")
    parser.add_argument("--bus-trace-depth", default=1024, type=int, help="Records of the 6502 bus trace buffer (0 = none).")
    parser.add_argument("--with-xosera",     action="store_true", help="Xosera video on the DVI Pmod, Pmod ports D and E (needs --with-6502).")
    parser.add_argument("--with-floppy",     action="store_true", help="PC floppy drive on the pmod-floppy Pmod, extension board Pmod port G (read only, docs/FLOPPY.md).")
    parser.add_argument("--with-usb-hid",    action="store_true", help="USB keyboard on jack 1 of the PMOD-USBHOST (low-speed HID host, 12 MHz clock; CSR page usbhid; docs/PLAN-xosera-console.md).")
    parser.add_argument("--usb-pmod",        default="pmodf", choices=["pmodf", "pmodi", "pmodk", "pmodl"], help="Extension board Pmod port of the PMOD-USBHOST.")
    parser.add_argument("--with-bootrom",    action="store_true", help="Boot ROM overlay on $FF00-$FFFF: after every 6502 reset it loads the BIOS (boot firmware) from the BIOS record in the flash (tools/flash_image.py --bios) and starts it; without a record the BRAM's own vector is used (gateware/bootrom.py).")
    parser.add_argument("--sdram-cache-words", type=int, default=2048, help="main RAM cache of the CPU bridge, in 32 bit words (a power of two, at least 2048; 0 = none): hits take 2 clocks instead of about 12 (docs/measurements.md)")
    parser.add_argument("--with-ethernet",   action="store_true", help="LiteEth MAC on one of the two RGMII PHYs.")
    parser.add_argument("--with-etherbone",  action="store_true", help="Etherbone (host access over UDP) on the same PHY.")
    parser.add_argument("--eth-phy",         default=0, type=int, choices=[0, 1], help="Ethernet PHY (0 or 1).")
    parser.add_argument("--eth-ip",          default="192.168.1.50", help="IP address of the Ethernet/Etherbone interface.")
    parser.add_argument("--no-eth-tx-buffer", action="store_true", help="Leave out the registered MAC stages (gateware/eth_pipe.py).")
    parser.add_argument("--no-eth-sys-datapath", action="store_true", help="MAC padding/CRC/preamble in the 125 MHz eth domain at 8 bit instead of in sys at 32 bit (the default: the 8 bit RX CRC checker misses 125 MHz at speed grade 6).")
    parser.add_argument("--eth-diag",        action="store_true", help="Wire-level RGMII counters (ethphy_diag_*) in the auto-speed PHY; they cost eth_rx timing.")
    parser.add_argument("--with-udp-video",  action="store_true", help="Stream the Xosera picture as UDP packets from the FPGA's own IP (hybrid MAC; needs --with-ethernet and --with-xosera; docs/PLAN-udp-video.md).")
    parser.add_argument("--udp-video-ip",    default="192.168.109.65", help="IP address of the video streamer (the CPU stack keeps --eth-ip).")
    parser.add_argument("--with-hdmi",       action="store_true", help="HDMI on the GPDI connector too (needs --with-xosera; i9 only): TMDS from the same pixel stream, 125 MHz DDR serializer clock.")
    parser.add_argument("--eth-fixed-1g",    action="store_true", help="Diagnostic: the stock litex-boards PHY with a fixed gigabit datapath (no speed detection; 10/100 do not work).")
    parser.add_argument("--eth-tx-delay",   default=0.0, type=float, help="RGMII TX clock delay added in the FPGA, ns (0: the PHY adds it; litex-boards).")
    parser.add_argument("--eth-rx-delay",   default=2.0, type=float, help="RGMII RX data delay added in the FPGA, ns (LiteEth default 2).")
    parser.add_argument("--eth-inband",     action="store_true", help="Dynamic 10/100/1000 datapath from the PHY's in-band status (the Versa's way). The i9's B50612D has none: default is a fixed gigabit datapath.")
    parser.add_argument("--no-rmw-ram",     action="store_true", help="No read-modify-write for the 6502's byte writes to the SDRAM (the i9's SDRAM has no byte mask: leave it on).")
    parser.add_argument("--pnr-opts",        default="", help="Extra nextpnr-ecp5 options.")
    parser.add_argument("--output-dir",      default="build/geckos_colorlight", help="Build directory.")
    args = parser.parse_args()
    if args.with_xosera and not args.with_6502:
        parser.error("--with-xosera needs --with-6502")
    if args.with_xosera and args.board != "i9":
        parser.error("--with-xosera: the 5A-75B has no video output and only 56 block RAMs")

    if args.board == "i9":
        platform = colorlight_i5.Platform(board="i9", toolchain="trellis")
    else:
        platform = colorlight_5a_75b.Platform(revision="8.0", toolchain="trellis")
    soc      = GeckOSColorlightSoC(platform,
        sys_clk_freq    = int(args.sys_clk_freq),
        firmware        = __import__(args.firmware).build() if args.with_6502 else None,
        uart_baudrate   = args.uart_baudrate,
        with_ethernet   = args.with_ethernet,
        with_etherbone  = args.with_etherbone,
        eth_phy         = args.eth_phy,
        eth_ip          = args.eth_ip,
        eth_tx_buffer   = not args.no_eth_tx_buffer,
        eth_sys_datapath = not args.no_eth_sys_datapath,
        rmw_ram         = not args.no_rmw_ram,
        eth_inband      = args.eth_inband,
        with_hdmi       = args.with_hdmi,
        with_udp_video  = args.with_udp_video,
        eth_diag        = args.eth_diag,
        udp_video_ip    = args.udp_video_ip,
        eth_fixed_1g    = args.eth_fixed_1g,
        eth_tx_delay    = args.eth_tx_delay,
        eth_rx_delay    = args.eth_rx_delay,
        board           = args.board,
        bus_trace_depth = args.bus_trace_depth,
        with_xosera     = args.with_xosera,
        with_floppy     = args.with_floppy,
        with_bootrom    = args.with_bootrom,
        sdram_cache_words = args.sdram_cache_words,
        with_usb_hid    = args.with_usb_hid,
        usb_pmod        = args.usb_pmod,
        output_dir      = args.output_dir,
    )
    builder = Builder(soc, output_dir=args.output_dir, csr_csv=os.path.join(args.output_dir, "csr.csv"))
    # nextpnr's own log next to the netlist, for the global clock line guard below (tools/check_globals.py)
    soc.platform.toolchain._pnr_opts += " --log nextpnr.log " + args.pnr_opts
    builder.build(run=args.build, seed=args.seed, **({} if args.flash_freq is None else {"freq": args.flash_freq}))

    if args.build:
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "tools"))
        from check_globals import check
        with open(os.path.join(builder.output_dir, "gateware", "nextpnr.log"), errors="replace") as f:
            problems, notes = check(f.read())
        print("\n".join(notes))
        if problems:
            raise SystemExit("ERROR (global clock lines): " + "; ".join(problems) +
                             "\nUse a nextpnr with PR #1822 or remove a clock domain, see docs/NETWORKING.md.")

if __name__ == "__main__":
    main()
