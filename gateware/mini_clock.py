#!/usr/bin/env python3
#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# Diagnostic design: the SoC's clock and reset generator (crg.py: power-on reset, GSRN input T1, ECP5 PLL, ECLKSYNCB/CLKDIVF sys clock) and nothing
# else, with its state on the user LEDs (lit = true, LED 0 is the first):
#   LED 0  power-on reset done        LED 1  GSRN (T1) is high (not pressed)     LED 2  PLL locked
#   (--with-ethernet adds the RGMII PHY: LED 6 = its RX clock heartbeat)
#   LED 3  sys heartbeat (about 2 Hz, 75 MHz / 2^25)    LED 4  init clock (25 MHz) heartbeat    LED 5  clk100 heartbeat    LED 6, 7  off
# For a design that is silent on the UART with no heartbeat: which stage is stuck.
#   python3 gateware/mini_clock.py --build     # build/mini_clock/mini_clock.bit

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from migen import *
from litex_boards.platforms import lattice_versa_ecp5
from crg import VersaCRG

class MiniClock(Module):
    def __init__(self, platform, with_ethernet=False):
        self.submodules.crg = crg = VersaCRG(platform, 75e6)
        leds = platform.request_all("user_led")
        hb_sys, hb_init, hb_100 = Signal(26), Signal(26), Signal(27)
        self.sync += hb_sys.eq(hb_sys + 1)
        self.sync.init += hb_init.eq(hb_init + 1)
        self.sync.por += hb_100.eq(hb_100 + 1)
        status = Signal(8)
        if with_ethernet:
            # the RGMII PHY exactly as in geckos_versa.py, with no MAC; LED 6: the PHY's RX clock runs (about 2 Hz), LED 7: link status pin of the PHY
            from liteeth.phy.ecp5rgmii import LiteEthPHYRGMII
            self.submodules.ethphy = LiteEthPHYRGMII(clock_pads=platform.request("eth_clocks", 0), pads=platform.request("eth", 0), tx_delay=0e-9, rx_delay=0e-9)
            hb_rx = Signal(27)
            self.sync.eth_rx += hb_rx.eq(hb_rx + 1)
            self.comb += status[6].eq(hb_rx[26])
        self.comb += [
            status[0].eq(crg.por_done), status[1].eq(crg.rst_n), status[2].eq(crg.pll.locked),
            status[3].eq(hb_sys[25]), status[4].eq(hb_init[25]), status[5].eq(hb_100[26]),
            leds.eq(~status),
        ]

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--build", action="store_true")
    ap.add_argument("--with-ethernet", action="store_true", help="add the RGMII PHY of the SoC (LED 6 = its RX clock).")
    ap.add_argument("--output-dir", default="build/mini_clock")
    args = ap.parse_args()
    platform = lattice_versa_ecp5.Platform(device="LFE5UM", toolchain="trellis")
    platform.build(MiniClock(platform, args.with_ethernet), build_dir=args.output_dir, build_name="mini_clock", run=args.build)

if __name__ == "__main__":
    main()
