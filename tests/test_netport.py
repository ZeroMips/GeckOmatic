#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause

import os
import sys
import unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.join(ROOT, "gateware"))

from migen import *
from migen.genlib.record import Record

from netport import NetPort

class TestNetPort(unittest.TestCase):
    def test_inject_and_capture(self):
        pads = Record([("source_valid", 1), ("source_data", 8), ("sink_valid", 1), ("sink_data", 8)])
        dut  = NetPort(pads, depth=64)
        sent = []          # what the MAC side (sink_*) sees: (valid, data) per cycle
        got  = []

        def push(b, last):
            yield dut.rx_push.storage.eq(b | (0x100 if last else 0))
            yield dut.rx_push.re.eq(1)
            yield
            yield dut.rx_push.re.eq(0)

        def host():
            # a 3 byte frame and a 2 byte frame
            for i, b in enumerate((0x11, 0x22, 0x33)):
                yield from push(b, i == 2)
            for i, b in enumerate((0x44, 0x55)):
                yield from push(b, i == 1)
            for _ in range(20):
                yield
            # MAC transmits a 4 byte frame
            for b in (1, 2, 3, 4):
                yield pads.source_valid.eq(1)
                yield pads.source_data.eq(b)
                yield
            yield pads.source_valid.eq(0)
            for _ in range(6):
                yield
            n = yield dut.tx_frames.status
            self.assertEqual(n, 1)
            while (yield dut.tx_level.status):
                v = yield dut.tx_data.status
                got.append(v)
                yield dut.tx_pop.re.eq(1)
                yield
                yield dut.tx_pop.re.eq(0)
                yield
            self.assertEqual((yield dut.tx_frames.status), 0)

        def monitor():
            for _ in range(80):
                sent.append(((yield pads.sink_valid), (yield pads.sink_data)))
                yield

        run_simulation(dut, [host(), monitor()])
        self.assertEqual(got, [1, 2, 3, 4 | 0x100])
        # frames contiguous, separated by an idle cycle
        s = "".join("%02x" % d if v else "." for v, d in sent)
        self.assertIn("112233.4455.", s.replace("....", ".").replace("...", ".").replace("..", "."))

if __name__ == "__main__":
    unittest.main()
