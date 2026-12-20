#!/usr/bin/env python3

#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# Derived from litepcie/bench/soft/versa.py (Copyright (c) 2026 Dirk Eibach, BSD-2-Clause, part of LitePCIe) and
# litex-boards targets/lattice_versa_ecp5.py (Copyright (c) 2018-2019 Florent Kermarrec, David Shah, BSD-2-Clause).

"""GeckOS SoC on the Lattice ECP5 Versa (LFE5UM-45F, Gen1 x1 PCIe): step 1, no CPU.

LitePCIe soft PHY endpoint (BAR0 -> Wishbone/CSR, MSI, NO DMA), crossover UART + UARTBone, DDR3 (LiteDRAM, no L2
cache) and the SPI flash (LiteSPI, quad, with the master CSRs). The 6502 bridge, MMU and BRAM are added in step 2.

Board and host (see third_party/ecp5-pcie-core/docs/runbook.md): jumper J4 on pins 3 and 5, bitstream in the SPI flash
(--flash-freq 62.0) with --ltssm-autostart, host cold booted, never reconfigure the FPGA while the card is enumerated.

python3 gateware/geckos_versa.py [--build]       (without --build: generate the Verilog only, a quick elaboration)
"""

import os
import sys
import argparse

_root = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.join(_root, "firmware"))
sys.path.insert(0, os.path.join(_root, "tools"))

from migen import *
from migen.genlib.cdc import MultiReg

from litex.gen import *

from litex_boards.platforms import lattice_versa_ecp5
from crg import VersaCRG
from geckos6502 import CSR_PAGES, add_6502_subsystem, add_xosera_irq
from asm6502    import to_words

from litex.build.generic_platform import Subsignal, Pins, IOStandard
from litex.soc.integration.soc_core import SoCCore
from litex.soc.integration.builder import Builder

from litedram.modules import MT41K64M16
from litedram.phy import ECP5DDRPHY

from litespi.modules import N25Q128A13
from litespi.opcodes import SpiNorFlashOpCodes as Codes

from litepcie.phy.soft                   import SoftPCIEPHY
from litepcie.phy.soft.serdes.ecp5       import ECP5PCIeSerDes
from litepcie.software                   import generate_litepcie_software

# 12-bit DVI Pmod on the Pmod ports A and B of ecp5-versa-pmod (X4), from its out/pinmap.csv: module J2 (R3 R1 G3 G1 / R2 R0 G2 G0) on port A,
# module J1 (B3 CLK B0 HS / B2 B1 DE VS) on port B. All X4 IOs are 3.3 V LVCMOS. Colours LSB first.
DVI_PMOD = [("dvi_pmod", 0,
    Subsignal("r",   Pins("C13 B13 A13 A12")),   # R0 R1 R2 R3
    Subsignal("g",   Pins("C14 A14 E13 D13")),   # G0 G1 G2 G3
    Subsignal("b",   Pins("A9 C10 E14 D14")),    # B0 B1 B2 B3
    Subsignal("hs",  Pins("D12")),
    Subsignal("vs",  Pins("E12")),
    Subsignal("de",  Pins("B10")),
    Subsignal("clk", Pins("D11")),
    IOStandard("LVCMOS33"),
)]

# GeckOS SoC ---------------------------------------------------------------------------------------

class GeckOSSoC(SoCCore):
    csr_map = dict(CSR_PAGES)  # Pinned CSR pages: the 6502 slots.

    def __init__(self, platform, sys_clk_freq=int(75e6), link_freq=75e6, ltssm_autostart=False, analog="wizard",
        with_analyzer=False, vendor_id=0x1204, device_id=0xec11, uart_baudrate=1000000, flash_clk_freq=25e6,
        firmware=None, with_ethernet=False, with_etherbone=False, eth_phy=0, eth_ip="192.168.1.50", bus_trace_depth=1024, with_pcie=True, with_por=True, eth_tx_buffer=False,
        with_xosera=False, with_bar_window=False, pcie_regstage=False, third_dram_port=False, with_frame_dma=False, output_dir="build/geckos_versa"):
        # CRG: sys = sys2x/2 (DDR edge clock), see litex-boards. pcie_pipe/pcie_link come from the PHY.
        self.crg = VersaCRG(platform, sys_clk_freq, with_por=with_por)

        SoCCore.__init__(self, platform, sys_clk_freq,
            cpu_type      = None,
            integrated_sram_size = 0,  # The 6502 BRAM is added with the bridge.
            uart_name     = "crossover+uartbone",
            uart_baudrate = uart_baudrate,
            ident         = "GeckOS SoC on Versa ECP5",
            ident_version = True,
        )

        # without --no-pcie only: the PCIe soft PHY. Ethernet + DDR3 + PCIe together does not start on the Versa (docs/NETWORKING.md), so
        # the network build leaves PCIe out.
        if with_pcie:
            # Reference clock generator (ispCLOCK) enable and reset: without them the SERDES refclk pins
            # stay without a clock.
            self.comb += [
                platform.request("refclk_en").eq(1),
                platform.request("refclk_rst_n").eq(1),
            ]

            # PCIe (soft PHY, no DMA) ------------------------------------------------------------------
            pads = platform.request("pcie_x1")
            self.serdes   = serdes = ECP5PCIeSerDes(platform, pads, link_freq=link_freq, analog=analog)
            self.pcie_phy = pcie_phy = SoftPCIEPHY(platform, pads, serdes=serdes,
                data_width = 64,
                bar0_size  = 0x20000,
                link_freq  = link_freq,
                vendor_id  = vendor_id,
                device_id  = device_id,
            )
            pcie_phy.add_timing_constraints(self.crg.cd_sys.clk)
            pcie_phy.add_debug(enable_reset=int(ltssm_autostart))
            pcie_phy.add_ltssm_tracer()
            self.add_pcie(phy=pcie_phy, ndmas=0, address_width=32)
            if pcie_regstage:
                # Registered stage between the PCIe master and the SoC bus: the master's FSM and its stream `ready` into the RX datapath depend on `bus.ack`
                # combinationally, which was the critical path of `sys` (gateware/wb_regstage.py, docs/measurements.md).
                from wb_regstage import WishboneRegStage
                from litex.soc.interconnect import wishbone
                mm  = self.bus.masters["pcie_mmap"]
                new = wishbone.Interface(data_width=mm.data_width, address_width=mm.address_width, addressing=mm.addressing)
                self.pcie_regstage = WishboneRegStage(mm, new)
                self.bus.masters["pcie_mmap"] = new

        # DDR3 (MT41K64M16, 1:2 rate: DDR3-300 at 75 MHz sys) -------------------------------------
        self.ddrphy = ECP5DDRPHY(platform.request("ddram"), sys_clk_freq=sys_clk_freq)
        self.comb += self.crg.stop.eq(self.ddrphy.init.stop)
        self.comb += self.crg.reset.eq(self.ddrphy.init.reset)
        self.add_sdram("sdram",
            phy           = self.ddrphy,
            module        = MT41K64M16(sys_clk_freq, "1:2"),
            l2_cache_size = 0,  # No CPU cache lines on this bus.
        )

        # SPI flash (N25Q128A13, quad) with the master CSRs for erase/program --------------------------
        self.add_spi_flash(mode="4x", module=N25Q128A13(Codes.READ_1_1_4), clk_freq=flash_clk_freq, with_master=True)

        # Ethernet (optional): one of the two Marvell 88E1512 PHYs of the Versa on RGMII (LiteEth), 10/100/1000 (dynamic link).
        # The ECP5 PHY needs no PLL: the TX clock is the RX clock the PHY delivers (so no cable: no clock). The pinned litex-boards
        # target uses 0 ns RGMII delays in the FPGA: the 88E1512 has to add them. Etherbone is a host bridge over UDP
        # (litex_server --udp --udp-ip <ip>), the MAC gives a packet interface (SRAM slots on the bus, CSRs, IRQ).
        if with_ethernet or with_etherbone:
            from liteeth.phy.ecp5rgmii import LiteEthPHYRGMII
            self.ethphy = LiteEthPHYRGMII(
                clock_pads = platform.request("eth_clocks", eth_phy),
                pads       = platform.request("eth", eth_phy),
                tx_delay   = 0e-9,
                rx_delay   = 0e-9,
                with_dynamic_link = True,     # 10/100/1000 from the PHY's in-band status (the fixed 1 Gbit/s datapath drops every frame on a 100 Mbit link)
            )
            if with_etherbone:
                self.add_etherbone(phy=self.ethphy, ip_address=eth_ip, with_ethmac=with_ethernet)   # also adds the MAC if asked
            elif with_ethernet:
                eth_mac_phy = self.ethphy
                if eth_tx_buffer:      # registered ready between the MAC and the PHY: the 125 MHz eth_tx path (gateware/eth_pipe.py)
                    from eth_pipe import LiteEthPHYTxBuffered, install_registered_stages
                    install_registered_stages()      # and a registered stage behind the TX CDC FIFO
                    self.eth_tx_pipe = eth_mac_phy = LiteEthPHYTxBuffered(self.ethphy)
                self.add_ethernet(phy=eth_mac_phy, local_ip=eth_ip)

        # 6502 subsystem (soft core, bridge, MMU, BRAM) --------------------------------------------
        # The BRAM is initialized with `firmware` (a 64 KB image of the physical blocks $00-$0F); the 6502 stays in
        # reset until the host releases it (cpu_ctrl.control.reset).
        if firmware is not None:
            # Board I/O: the 8 DIP switches and the alphanumeric (14 segment) display, for the 6502 (local registers) and the host.
            from board_io import BoardIO, ALNUM_SEGMENTS
            board = BoardIO()
            # The platform file declares the decimal point pin (U1) as LVCMOS25, but U1 is in bank 8 (3.3 V: SPI flash, resets);
            # nextpnr rejects the mix. Own resource with U1 at LVCMOS33 [VERIFY the LED driver on the board accepts 3.3 V].
            from litex.build.generic_platform import Subsignal, Pins, IOStandard
            platform.add_extension([("geckos_alnum", 0,
                Subsignal("a", Pins("M20"), IOStandard("LVCMOS25")), Subsignal("b", Pins("L18"), IOStandard("LVCMOS25")), Subsignal("c", Pins("M19"), IOStandard("LVCMOS25")), Subsignal("d", Pins("L16"), IOStandard("LVCMOS25")),
                Subsignal("e", Pins("L17"), IOStandard("LVCMOS25")), Subsignal("f", Pins("M18"), IOStandard("LVCMOS25")), Subsignal("g", Pins("N16"), IOStandard("LVCMOS25")), Subsignal("h", Pins("M17"), IOStandard("LVCMOS25")),
                Subsignal("j", Pins("N18"), IOStandard("LVCMOS25")), Subsignal("k", Pins("P17"), IOStandard("LVCMOS25")), Subsignal("l", Pins("N17"), IOStandard("LVCMOS25")), Subsignal("m", Pins("P16"), IOStandard("LVCMOS25")),
                Subsignal("n", Pins("R16"), IOStandard("LVCMOS25")), Subsignal("p", Pins("R17"), IOStandard("LVCMOS25")), Subsignal("dp", Pins("U1"), IOStandard("LVCMOS33")),
            )])
            alnum = platform.request("geckos_alnum")
            self.comb += Cat(*[getattr(alnum, n) for n in ALNUM_SEGMENTS]).eq(board.alnum_pins)
            self.specials += MultiReg(platform.request_all("user_dip_btn"), board.dip_pins)
            add_6502_subsystem(self,
                bram_contents = to_words(firmware),
                irq_sources   = [self.uart.ev.irq, self.timer0.ev.irq],
                bus_trace_depth = bus_trace_depth,
                board         = board,
                with_dev      = with_xosera,
            )

            # Xosera video on the device port $EFA0 (gateware/xosera.py), out to the 12-bit DVI Pmod (1BitSquared, TFP410/SiI164) on the
            # ports A and B of our ecp5-versa-pmod adapter (X4). Pixel clock = the 25 MHz `init` clock: no extra clock net (docs/NETWORKING.md,
            # global clock lines). The DVI Pmod samples on the falling edge: the clock pin gets the inverted pixel clock from a DDR output
            # register (as upstream does on the iCEBreaker), the data pins are registered.
            if with_xosera:
                from litex.build.io import DDROutput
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

                # Scanout capture: one frame (or, in continuous mode, frame after frame into two alternating buffers) of the final pixel stream into DDR3 (host grabs, reads it through the bus: the
                # busscope viewer tab; over PCIe once BAR0 has a window onto DDR3). 640x480 x 16 bit = 600 KB at 112 MB into the 128 MB.
                from scanout_capture import ScanoutCapture
                fb_offset = 0x07000000
                if with_bar_window and with_pcie:
                    # One crossbar port for the capture (write) and the BAR0 window (read): a third master costs `sys` timing (docs/measurements.md).
                    from dram_port_mux import DRAMPortMux
                    self.dram_mux = DRAMPortMux(self.sdram.crossbar.get_port(mode="both"))
                    port = self.dram_mux.wport
                else:
                    port = self.sdram.crossbar.get_port(mode="write")
                self.scanout = scan = ScanoutCapture(port, cd_pix="init",
                    fb_bus_addr = self.bus.regions["main_ram"].origin + fb_offset,
                    fb_word     = fb_offset // (port.data_width // 8),
                    fb_words    = 640*480*2 // (port.data_width // 8),
                )
                self.comb += [
                    scan.red.eq(xosera.red), scan.green.eq(xosera.green), scan.blue.eq(xosera.blue), scan.de.eq(xosera.de),
                ]

        # Frame DMA: the captured frame from the DDR3 frame buffer into host memory through a LitePCIe DMA writer (scatter-gather, descriptors written by the host
        # into the writer's CSRs `framedma_writer_*`, one `framedma_start` per frame). A LiteDRAM read port of its own (gateware/frame_dma.py).
        if with_frame_dma:
            assert with_pcie and with_xosera, "--with-frame-dma needs PCIe and Xosera (the scanout capture)"
            from litepcie.frontend.dma import LitePCIeDMAWriter
            from frame_dma import FrameDMA
            dma_port = self.sdram.crossbar.get_port(mode="read")
            self.framedma_writer = LitePCIeDMAWriter(
                endpoint      = self.pcie_endpoint,
                port          = self.pcie_endpoint.crossbar.get_master_port(write_only=True),
                with_table    = True,
                table_depth   = 16,
                address_width = 32,
                data_width    = dma_port.data_width,
            )
            # Two frame buffers (A at fb_offset, B right behind it): the capture can run continuously (`scanout_mode`) while the sender reads the buffer of the
            # last completed frame, and the sender's lock keeps the capture off the buffer being read.
            self.framedma = FrameDMA(dma_port, self.framedma_writer.sink, fb_word=fb_offset // (dma_port.data_width // 8), fb_words=640*480*2 // (dma_port.data_width // 8),
                buf=self.scanout.last_buf)
            self.comb += [
                self.scanout.dma_busy.eq(self.framedma.busy_out),
                self.scanout.dma_buf.eq(self.framedma.buf_out),
            ]

        # BAR0 window onto DDR3 (read only, 32 KB pages, page register CSR `barwin_page`): the host reads the frame buffer and any DDR3 content with plain
        # 32-bit loads through the PCIe BAR. The window reads through a LiteDRAM port of its own (gateware/bar_window.py explains why not the shared SoC bus),
        # shared with the scanout capture if there is one (gateware/dram_port_mux.py). A separate third port missed 75 MHz `sys` (docs/measurements.md).
        if with_pcie and with_bar_window:
            from bar_window import BarWindow
            from litex.soc.integration.soc import SoCRegion
            self.barwin = BarWindow(self.dram_mux.rport if with_xosera else self.sdram.crossbar.get_port(mode="read"))
            self.bus.add_slave("barwin", self.barwin.slave, SoCRegion(origin=0x18000, size=0x8000, mode="r"))

        # Test of the crossbar cost: a second read window onto DDR3 on a third LiteDRAM master of its own (main bus, capture/window mux, this one), at bus address
        # $02000000 (outside BAR0, so reachable by UARTBone and the host tools only), page register CSR `barwin2_page`.
        if third_dram_port:
            from bar_window import BarWindow
            from litex.soc.integration.soc import SoCRegion
            self.barwin2 = BarWindow(self.sdram.crossbar.get_port(mode="read"))
            self.bus.add_slave("barwin2", self.barwin2.slave, SoCRegion(origin=0x02000000, size=0x8000, mode="r"))

        # Leds (active low) ------------------------------------------------------------------------
        # With PCIe: 0 TX ready, 1 RX locked, 2 PERST# asserted, 3 receiver detected, 4 RX idle, 5 link up, 6 L0,
        # 7 heartbeat (the bitstream runs, no slot needed). Without PCIe: only the heartbeat on LED 7.
        leds = platform.request_all("user_led")
        if with_pcie:
            phy  = pcie_phy.phy_layer
            lane = serdes.lanes[0]
            detected = Signal()
            self.sync.pcie_pipe += If(lane.detect_done, detected.eq(lane.rx_detected))
            heartbeat = Signal(26)
            self.sync += heartbeat.eq(heartbeat + 1)
            self.comb += [
                leds[0].eq(~serdes.ready),
                leds[1].eq(~serdes.rx_ready),
                leds[2].eq(~serdes.perst),
                leds[3].eq(~detected),
                leds[4].eq(~lane.rx_elecidle),
                leds[5].eq(~phy.ltssm.link_up),
                leds[6].eq(~phy.ltssm.l0),
                leds[7].eq(~heartbeat[25]),
            ]

        else:
            heartbeat = Signal(26)
            self.sync += heartbeat.eq(heartbeat + 1)
            self.comb += leds.eq(~Cat(Constant(0, 7), heartbeat[25]))

        # Analyzer ---------------------------------------------------------------------------------
        if with_analyzer and with_pcie:
            from litescope import LiteScopeAnalyzer
            ltssm_state = Signal(6)
            self.specials += MultiReg(phy.ltssm.state, ltssm_state, "pcie_pipe")
            self.analyzer = LiteScopeAnalyzer([
                    lane.source.valid, lane.source.data, lane.source.ctrl,
                    lane.sink.valid,   lane.sink.data,   lane.sink.ctrl,
                    lane.rx_elecidle,  lane.tx_elecidle, lane.rx_errors, lane.ready,
                    lane.tx_detect_rx, lane.detect_done, lane.rx_detected,
                    phy.ts_chk.detected, phy.ts_chk.error, phy.eios_det.detected,
                    ltssm_state,
                ],
                depth        = 1024,
                clock_domain = "pcie_pipe",
                csr_csv      = "analyzer.csv",
            )

# Build --------------------------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(description="GeckOS SoC on the Lattice ECP5 Versa (step 1: PCIe + DDR3 + SPI flash).")
    parser.add_argument("--build",           action="store_true", help="Build bitstream (default: generate the Verilog only).")
    parser.add_argument("--sys-clk-freq",    default=75e6, type=float, help="System clock (Hz).")
    parser.add_argument("--link-freq",       default=75e6, type=float, help="pcie_link clock (Hz).")
    parser.add_argument("--analog",          default="wizard", choices=["lattice", "wizard", "default"], help="DCU analog set.")
    parser.add_argument("--vendor-id",       default=0x1204, type=lambda x: int(x, 0), help="PCI vendor ID (Lattice).")
    parser.add_argument("--device-id",       default=0xec11, type=lambda x: int(x, 0), help="PCI device ID (ECP5 Gen1 x1).")
    parser.add_argument("--eth-tx-buffer",   action="store_true", help="Registered stages in the Ethernet transmit path: before the PHY and behind the CDC FIFO (gateware/eth_pipe.py), for the 125 MHz eth_tx timing.")
    parser.add_argument("--no-por",          action="store_true", help="No power-on-reset counter on clk100 (saves one global clock buffer, see docs/HANDOFF-2026-11-15.md).")
    parser.add_argument("--no-pcie",         action="store_true", help="Leave PCIe out (Ethernet + DDR3 + PCIe does not start, docs/NETWORKING.md).")
    parser.add_argument("--with-analyzer",   action="store_true", help="LiteScope analyzer on the lane.")
    parser.add_argument("--ltssm-autostart", action="store_true", help="LTSSM enabled at reset, not disabled by PERST#.")
    parser.add_argument("--flash-freq",      default=None, type=float, help="Bitstream SPI flash read frequency (MHz), 62.0 for flash boot.")
    parser.add_argument("--with-6502",       action="store_true", help="Add the 6502 subsystem (soft core, bridge, MMU, BRAM).")
    parser.add_argument("--firmware",        default="hello", help="Firmware module in firmware/ for the BRAM init (with --with-6502).")
    parser.add_argument("--uart-baudrate",   default=1000000, type=int, help="Baud rate of UARTBone (and of the crossover UART's host side), FT2232H channel B.")
    parser.add_argument("--bus-trace-depth", default=1024, type=int, help="Records of the 6502 bus trace buffer (0 = none). One record per bus cycle, 12 bytes.")
    parser.add_argument("--with-xosera",     action="store_true", help="Xosera video (device port $EFA0) on the 12-bit DVI Pmod of our ecp5-versa-pmod adapter (needs --with-6502).")
    parser.add_argument("--with-bar-window", action="store_true", help="Read only window onto DDR3 at BAR0 offset 0x18000 (page register CSR barwin_page). Meets 75 MHz sys only together with --pcie-regstage (docs/measurements.md).")
    parser.add_argument("--pcie-regstage",   action="store_true", help="Registered Wishbone stage between the PCIe master and the SoC bus (shortens the critical path of sys).")
    parser.add_argument("--third-dram-port", action="store_true", help="Test: a second read window onto DDR3 on a third LiteDRAM master of its own, at bus address 0x02000000.")
    parser.add_argument("--with-frame-dma",  action="store_true", help="Frame DMA: the captured frame into host memory through a LitePCIe DMA writer (needs --with-xosera).")
    parser.add_argument("--with-etherbone",  action="store_true", help="Etherbone (UDP host bridge) on an Ethernet port.")
    parser.add_argument("--with-ethernet",   action="store_true", help="LiteEth MAC (packet interface) on an Ethernet port.")
    parser.add_argument("--eth-phy",         default=0, type=int, choices=[0, 1], help="Which RJ45/PHY of the Versa (0 = PHY1, 1 = PHY2).")
    parser.add_argument("--eth-ip",          default="192.168.1.50", help="IP address of the SoC.")
    parser.add_argument("--seed",            default=1, type=int, help="nextpnr seed.")
    parser.add_argument("--pnr-opts",        default="", help="Extra nextpnr-ecp5 options, e.g. \"--placer-heap-timingweight 40 --router router2\".")
    parser.add_argument("--driver",          action="store_true", help="Generate the PCIe driver.")
    parser.add_argument("--output-dir",      default="build/geckos_versa", help="Build directory.")
    args = parser.parse_args()
    if args.with_xosera and not args.with_6502:
        parser.error("--with-xosera needs --with-6502")

    platform = lattice_versa_ecp5.Platform(device="LFE5UM", toolchain="trellis")
    soc      = GeckOSSoC(platform,
        sys_clk_freq    = int(args.sys_clk_freq),
        link_freq       = args.link_freq,
        analog          = args.analog,
        with_analyzer   = args.with_analyzer,
        ltssm_autostart = args.ltssm_autostart,
        vendor_id       = args.vendor_id,
        device_id       = args.device_id,
        firmware        = __import__(args.firmware).build() if args.with_6502 else None,
        uart_baudrate   = args.uart_baudrate,
        with_ethernet   = args.with_ethernet,
        with_etherbone  = args.with_etherbone,
        eth_phy         = args.eth_phy,
        eth_ip          = args.eth_ip,
        bus_trace_depth = args.bus_trace_depth,
        with_pcie       = not args.no_pcie,
        with_por        = not args.no_por,
        eth_tx_buffer   = args.eth_tx_buffer,
        with_xosera     = args.with_xosera,
        with_bar_window = args.with_bar_window,
        pcie_regstage   = args.pcie_regstage,
        third_dram_port = args.third_dram_port,
        with_frame_dma  = args.with_frame_dma,
        output_dir      = args.output_dir,
    )
    builder = Builder(soc, output_dir=args.output_dir, csr_csv=os.path.join(args.output_dir, "csr.csv"))
    # nextpnr's own log next to the netlist, for the global clock line guard below (tools/check_globals.py)
    soc.platform.toolchain._pnr_opts += " --log nextpnr.log " + args.pnr_opts
    builder.build(run=args.build, seed=args.seed, **({} if args.flash_freq is None else {"freq": args.flash_freq}))

    if args.build:
        # nextpnr promotes more clock nets than it routes onto global lines without a message (YosysHQ/nextpnr#1821): such a clock is dead
        # on the board. Fail the build here instead of finding out on the hardware.
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "tools"))
        from check_globals import check
        with open(os.path.join(builder.output_dir, "gateware", "nextpnr.log"), errors="replace") as f:
            problems, notes = check(f.read())
        print("\n".join(notes))
        if problems:
            raise SystemExit("ERROR (global clock lines): " + "; ".join(problems) +
                             "\nUse a nextpnr with PR #1822 or remove a clock domain, see docs/NETWORKING.md.")

    if args.driver:
        generate_litepcie_software(soc, os.path.join(builder.output_dir, "driver"))

if __name__ == "__main__":
    main()
