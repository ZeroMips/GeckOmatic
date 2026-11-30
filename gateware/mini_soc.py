#!/usr/bin/env python3
#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# Diagnostic SoC: the SoC's CRG (crg.py), UARTBone (1 Mbaud on the FTDI port) and optionally the LiteEth MAC with the RGMII PHY, no PCIe,
# no DDR3, no 6502. LED 7 = sys heartbeat. For bisecting "the Ethernet design does not answer on the UARTBone" (docs/HARDWARE.md).
#   python3 gateware/mini_soc.py --with-ethernet --build --output-dir build/mini_soc_eth

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from migen import *
from litex.gen import *
from litex.soc.integration.soc_core import SoCMini
from litex.soc.integration.builder import Builder
from litex_boards.platforms import lattice_versa_ecp5
from crg import VersaCRG

class MiniSoC(SoCMini):
    def __init__(self, platform, with_ethernet=False, eth_phy=0, with_ddr3=False, with_pcie=False, hold_phy_reset=False, tie_stop=False, tie_reset=False, with_por=True, clock_leds=False, dummy_clk=False, lean_leds=False, sys_clk_freq=75e6):
        SoCMini.__init__(self, platform, clk_freq=sys_clk_freq, ident="mini soc")
        self.add_uartbone(name="serial", baudrate=1000000)      # SoCMini has no UART unless asked: uart_name alone creates nothing
        self.crg = VersaCRG(platform, sys_clk_freq, with_por=with_por)
        if with_ddr3:
            from litedram.modules import MT41K64M16
            from litedram.phy import ECP5DDRPHY
            self.ddrphy = ECP5DDRPHY(platform.request("ddram"), sys_clk_freq=sys_clk_freq)
            # diagnostics: tie the ECLK stop / the sys reset of the DDR PHY init off (the DDR3 does not initialize properly then)
            self.comb += [self.crg.stop.eq(0 if tie_stop else self.ddrphy.init.stop), self.crg.reset.eq(0 if tie_reset else self.ddrphy.init.reset)]
            self.add_sdram("sdram", phy=self.ddrphy, module=MT41K64M16(sys_clk_freq, "1:2"), l2_cache_size=0)
        else:
            self.comb += [self.crg.stop.eq(0), self.crg.reset.eq(0)]
        if with_pcie:
            # as in geckos_versa.py: ispCLOCK enable/reset, soft PHY, BAR0 bridge, no DMA
            from litepcie.phy.soft import SoftPCIEPHY
            from litepcie.phy.soft.serdes.ecp5 import ECP5PCIeSerDes
            self.comb += [platform.request("refclk_en").eq(1), platform.request("refclk_rst_n").eq(1)]
            pads = platform.request("pcie_x1")
            serdes = ECP5PCIeSerDes(platform, pads, link_freq=75e6, analog="wizard")
            self.serdes = serdes
            self.pcie_phy = pcie_phy = SoftPCIEPHY(platform, pads, serdes=serdes, data_width=64, bar0_size=0x20000, link_freq=75e6,
                                                   vendor_id=0x1204, device_id=0xec11)
            pcie_phy.add_timing_constraints(self.crg.cd_sys.clk)
            pcie_phy.add_debug(enable_reset=1)
            self.add_pcie(phy=pcie_phy, ndmas=0, address_width=32)
        leds = platform.request_all("user_led")
        # LEDs (lit = true): 0 power-on reset done, 1 GSRN (T1) high, 2 PLL locked, 3 sys heartbeat, 4 init clock (25 MHz) heartbeat,
        # 5 clk100 heartbeat, 6 DDR PHY init stop (ECLK stopped), 7 DDR PHY init reset (sys held in reset)
        hb, hb_init, hb_100 = Signal(26), Signal(26), Signal(27)
        self.sync += hb.eq(hb + 1)
        self.sync.init += hb_init.eq(hb_init + 1)
        if with_por:
            self.sync.por += hb_100.eq(hb_100 + 1)
        hb_2x = Signal(28)
        if not lean_leds:
            self.sync.sys2x_i += hb_2x.eq(hb_2x + 1)       # counted directly in the PLL's 150 MHz output domain (makes it a global clock net)
        last_led = hb_2x[26]
        if dummy_clk:
            # one more global clock net with a trivial counter (tests whether the number of global clock buffers matters); LED 7 shows it
            self.cd_dummy = ClockDomain()
            self.crg.pll.create_clkout(self.cd_dummy, 50e6)
            dummy = Signal(28)
            self.sync.dummy += dummy.eq(dummy + 1)
            last_led = dummy[25]
        if lean_leds:
            self.comb += leds.eq(~Cat(self.crg.por_done, self.crg.rst_n, self.crg.pll.locked, hb[25], hb_init[25], Constant(0, 3)))
        elif clock_leds:
            # which clocks are alive (about 1-3 Hz blinks): 0 sys, 1 init (25 MHz), 2 PLL sys2x_i (150 MHz), 3 eth_rx, 4 pcie_clk, 5 pcie_pipe_clk, 6 pcie_rx0_clk, 7 pcie_link_clk
            def beat(cd, bit):
                c = Signal(bit + 1)
                sync = getattr(self.sync, cd)
                sync += [c.eq(c + 1)]
                return c[bit]
            self.comb += leds.eq(~Cat(hb[25], hb_init[25], beat("sys2x_i", 27), beat("eth_rx", 24), beat("pcie", 25), beat("pcie_pipe", 25), beat("pcie_rx0", 24), beat("pcie_link", 25)))
        else:
          self.comb += leds.eq(~Cat(self.crg.por_done, self.crg.rst_n, self.crg.pll.locked, hb[25], hb_init[25], (hb_100[26] if with_por else hb_2x[25]), hb_2x[27], last_led))
        # LEDs 6, 7 (this version): the PLL's 150 MHz output (/2^28, /2^27: about 1.1 Hz and 2.2 Hz blink)
        if with_ethernet:
            from liteeth.phy.ecp5rgmii import LiteEthPHYRGMII
            self.ethphy = LiteEthPHYRGMII(clock_pads=platform.request("eth_clocks", eth_phy), pads=platform.request("eth", eth_phy), tx_delay=0e-9, rx_delay=0e-9, with_dynamic_link=True)
            if hold_phy_reset:
                # the PHY stays in reset after configuration until the host writes ethphy_crg_reset = 0 (isolates what the running PHY does to the rest)
                self.ethphy.crg._reset.storage.reset = Constant(1)
            self.add_ethernet(phy=self.ethphy, local_ip="192.168.1.50")

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--with-ethernet", action="store_true")
    ap.add_argument("--eth-phy", default=0, type=int, choices=[0, 1])
    ap.add_argument("--with-ddr3", action="store_true")
    ap.add_argument("--with-pcie", action="store_true")
    ap.add_argument("--hold-phy-reset", action="store_true")
    ap.add_argument("--no-por", action="store_true")
    ap.add_argument("--dummy-clk", action="store_true")
    ap.add_argument("--lean-leds", action="store_true", help="LEDs 0-4 only (por_done, rst_n, locked, sys hb, init hb): no extra global clock nets")
    ap.add_argument("--clock-leds", action="store_true")
    ap.add_argument("--tie-stop", action="store_true")
    ap.add_argument("--tie-reset", action="store_true")
    ap.add_argument("--seed", default=1, type=int)
    ap.add_argument("--build", action="store_true")
    ap.add_argument("--output-dir", default="build/mini_soc")
    args = ap.parse_args()
    platform = lattice_versa_ecp5.Platform(device="LFE5UM", toolchain="trellis")
    soc = MiniSoC(platform, args.with_ethernet, args.eth_phy, args.with_ddr3, args.with_pcie, args.hold_phy_reset, args.tie_stop, args.tie_reset, not args.no_por, args.clock_leds, args.dummy_clk, args.lean_leds)
    builder = Builder(soc, output_dir=args.output_dir, compile_software=False)
    builder.build(run=args.build, seed=args.seed)

if __name__ == "__main__":
    main()
