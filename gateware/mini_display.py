#!/usr/bin/env python3
#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# Minimal standalone design (no SoC, no PCIe, no DDR3) that tests the 14 segment display of the ECP5 Versa, and as a side effect the
# DIP switches and the user LEDs. Purpose: the display has stayed dark in the SoC design, this isolates the pins, the voltages and the
# polarity from everything else.
#
# What you should see (the cycle is about 25 s and repeats):
#   phase 0 (6 s)  one segment at a time (a b c d e f g h j k l m n p dp, 0.4 s each), pins driven LOW  for "lit"
#   phase 1 (3.2 s)  all segments, pins driven LOW  for "lit"
#   phase 2 (6 s)  one segment at a time, pins driven HIGH for "lit"
#   phase 3 (3.2 s)  all segments, pins driven HIGH for "lit"
#   Unknown polarity does not matter: one of the two pairs of phases must show something. Which one tells the polarity.
#   The dp pin is the 3.3 V one (bank 8, see geckos_versa.py).
# DIP switch 8 ON: all 15 display pins held low (a lit display or 0 V at a segment pin); DIP switch 7 ON (8 OFF): all held high.
# LEDs (active low): LED 0-1 = phase number (binary), LED 2 = heartbeat (about 6 Hz blink), LED 3-7 = DIP switches 1-5 (switch ON = LED on,
# so this also tests the switches; no polarity applied, the pins are shown as they are).
#
#   source env.sh
#   python3 gateware/mini_display.py --build        # about a minute; bitstream: build/mini_display/gateware/mini_display.bit
#   (loading it into the SRAM is a hardware step for the user: openFPGALoader or tools/flash_jtag.py without writing the flash)

import argparse
import os
import sys

from migen import *

from litex.build.generic_platform import Subsignal, Pins, IOStandard
from litex_boards.platforms import lattice_versa_ecp5

SEGMENTS = ["a", "b", "c", "d", "e", "f", "g", "h", "j", "k", "l", "m", "n", "p", "dp"]
PINS     = dict(a="M20", b="L18", c="M19", d="L16", e="L17", f="M18", g="N16", h="M17", j="N18", k="P17", l="N17", m="P16", n="R16", p="R17", dp="U1")
CLK      = 100e6

def alnum_resource():
    subs = [Subsignal(n, Pins(PINS[n]), IOStandard("LVCMOS33" if n == "dp" else "LVCMOS25")) for n in SEGMENTS]
    return ("mini_alnum", 0, *subs)

FULL = (1 << len(SEGMENTS)) - 1

class DisplayPattern(Module):
    """The pattern logic without pins: alnum (15 pin levels in SEGMENTS order), phase, heartbeat. `step` = clock cycles per 0.4 s."""
    def __init__(self, step):
        self.alnum = Signal(len(SEGMENTS))
        self.phase = Signal(2)
        self.index = Signal(4)             # 0..14 walking segment
        self.hb    = Signal(24)
        self.force_low  = Signal()         # static override: all 15 pins low (for a multimeter)
        self.force_high = Signal()         # static override: all 15 pins high

        counter = Signal(max=step)
        hold    = Signal(3)                # 0.4 s ticks in the "all" phases (8 ticks = 3.2 s)
        tick    = Signal()
        walking = Signal()
        phase, index = self.phase, self.index
        self.comb += [
            tick.eq(counter == step - 1),
            walking.eq(~phase[0]),         # phases 0 and 2 walk, 1 and 3 light everything
        ]
        self.sync += [
            counter.eq(counter + 1),
            If(tick, counter.eq(0)),
            self.hb.eq(self.hb + 1),
            If(tick,
                If(walking,
                    If(index == len(SEGMENTS) - 1, index.eq(0), phase.eq(phase + 1)).Else(index.eq(index + 1)),
                ).Else(
                    If(hold == 7, hold.eq(0), index.eq(0), phase.eq(phase + 1)).Else(hold.eq(hold + 1)),
                ),
            ),
        ]
        lit = Signal(len(SEGMENTS))
        self.comb += If(walking, lit.eq(1 << index)).Else(lit.eq((1 << len(SEGMENTS)) - 1))
        # phases 0 and 1 drive the lit segments low, phases 2 and 3 high
        self.comb += self.alnum.eq(Mux(self.force_low, 0, Mux(self.force_high, FULL, Mux(phase[1], lit, ~lit))))

class MiniDisplay(Module):
    def __init__(self, platform):
        platform.add_extension([alnum_resource()])
        clk100 = platform.request("clk100")
        self.clock_domains.cd_sys = ClockDomain()
        self.comb += self.cd_sys.clk.eq(clk100)       # no PLL: 100 MHz straight from the LVDS input
        alnum = platform.request("mini_alnum")
        leds  = platform.request_all("user_led")
        dips  = platform.request_all("user_dip_btn")

        self.submodules.pattern = pat = DisplayPattern(int(CLK * 0.4))
        for i, n in enumerate(SEGMENTS):
            self.comb += getattr(alnum, n).eq(pat.alnum[i])

        # DIP switch 8 ON: all display pins static low, DIP switch 7 ON: all static high (measure with a multimeter).
        self.comb += [pat.force_low.eq(~dips[7]), pat.force_high.eq(~dips[6] & dips[7])]

        # LEDs are active low: pin low = lit.
        status = Signal(8)
        self.comb += [
            status[0:2].eq(pat.phase),
            status[2].eq(pat.hb[23]),              # bit 23 of a 100 MHz counter: blinks at about 6 Hz
            status[3:8].eq(~Cat(*[dips[i] for i in range(5)])),   # switch ON = pin low = LED lit
        ]
        self.comb += leds.eq(~status)

def main():
    ap = argparse.ArgumentParser(description="Minimal display test for the ECP5 Versa.")
    ap.add_argument("--build", action="store_true", help="run yosys and nextpnr (otherwise only write the Verilog)")
    ap.add_argument("--output-dir", default="build/mini_display")
    args = ap.parse_args()
    platform = lattice_versa_ecp5.Platform(device="LFE5UM", toolchain="trellis")
    top = MiniDisplay(platform)
    platform.build(top, build_dir=args.output_dir, build_name="mini_display", run=args.build)

if __name__ == "__main__":
    main()
