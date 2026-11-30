# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# gateware/rgmii_speed.py: the link speed measured from the receive clock frequency.

import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "gateware"))

from migen import *
from litex.gen import LiteXModule

from rgmii_speed import RGMIISpeedDetect

SYS_PERIOD = 20          # ns: 50 MHz

class DUT(LiteXModule):
    def __init__(self):
        self.clock_domains.cd_eth_rx = ClockDomain("eth_rx")
        self.det = RGMIISpeedDetect(50e6, window_bits=10)

def measure(rx_period_ns, windows=8):
    dut = DUT()
    seen = []
    def tb():
        for _ in range(windows * 1024 + 200):
            yield
        seen.append(((yield dut.det.link), (yield dut.det.speed)))
    run_simulation(dut, {"sys": [tb()]}, clocks={"sys": SYS_PERIOD, "eth_rx": rx_period_ns})
    return seen[0]

def test_125_25_and_2_5_mhz():
    assert measure(8) == (1, 2)          # 125 MHz: 1000 Mbit/s
    assert measure(40) == (1, 1)         # 25 MHz: 100 Mbit/s
    assert measure(400) == (1, 0)        # 2.5 MHz: 10 Mbit/s

def test_no_receive_clock_is_no_link():
    # a clock far slower than 2.5 MHz (here 0.25 MHz) is "no link"
    assert measure(4000)[0] == 0
