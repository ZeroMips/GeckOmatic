#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause

# tools/ddr3_init.py against a model of the DFII/PHY CSRs: a DRAM that returns what was written when the module's read bitslip and delay are in a
# window (and sets burstdet), garbage otherwise. The leveling must find the bitslip and the middle of the window.

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "tools"))
from ddr3_init import Ddr3, lfsr32, CMD_RDDATA, CMD_WRDATA, SOFTWARE, HARDWARE

class Reg:
    def __init__(self, on_write=None, on_read=None):
        self.value, self.on_write, self.on_read = 0, on_write, on_read
    def write(self, v):
        self.value = v
        if self.on_write: self.on_write(v)
    def read(self):
        return self.on_read() if self.on_read else self.value

class Model:
    """Two modules, 8 delays, 4 bitslips; module m reads correctly at bitslip good[m] and delays in window[m] = (lo, hi)."""
    def __init__(self, good=((2, (2, 5)), (1, (3, 6)))):
        self.good, self.sel = good, 0
        self.delay, self.bitslip = [0, 0], [0, 0]
        self.wr = [0, 0]
        self.rd = [0, 0]
        self.seen = 0
        self.log = []
        self.regs = type("Regs", (), {})()
        r = self.regs
        r.sdram_dfii_control = Reg(lambda v: self.log.append(("control", v)))
        for p in (0, 1):
            for n in ("command", "address", "baddress"):
                setattr(r, "sdram_dfii_pi%d_%s" % (p, n), Reg())
            setattr(r, "sdram_dfii_pi%d_command_issue" % p, Reg(lambda v, p=p: self.issue(p)))
            setattr(r, "sdram_dfii_pi%d_wrdata" % p, Reg(lambda v, p=p: self.wr.__setitem__(p, v)))
            setattr(r, "sdram_dfii_pi%d_rddata" % p, Reg(on_read=lambda p=p: self.rd[p]))
        r.ddrphy_dly_sel = Reg(lambda v: setattr(self, "sel", v))
        r.ddrphy_rdly_dq_rst = Reg(lambda v: self.each(lambda m: self.delay.__setitem__(m, 0)))
        r.ddrphy_rdly_dq_inc = Reg(lambda v: self.each(lambda m: self.delay.__setitem__(m, (self.delay[m] + 1) % 8)))
        r.ddrphy_rdly_dq_bitslip_rst = Reg(lambda v: self.each(lambda m: self.bitslip.__setitem__(m, 0)))
        r.ddrphy_rdly_dq_bitslip = Reg(lambda v: self.each(lambda m: self.bitslip.__setitem__(m, (self.bitslip[m] + 1) % 4)))
        r.ddrphy_burstdet_clr = Reg(lambda v: setattr(self, "seen", 0))
        r.ddrphy_burstdet_seen = Reg(on_read=lambda: self.seen)

    def each(self, fn):
        if self.sel in (1, 2):                    # 0xff only pauses the DQSBUFMs
            fn(self.sel.bit_length() - 1)

    def ok(self, m):
        b, (lo, hi) = self.good[m]
        return self.bitslip[m] == b and lo <= self.delay[m] <= hi

    def issue(self, phase):
        cmd = getattr(self.regs, "sdram_dfii_pi%d_command" % phase).value
        if cmd & CMD_RDDATA:
            for p in (0, 1):
                data = bytearray(self.wr[p].to_bytes(8, "little"))
                for m in (0, 1):
                    if not self.ok(m):
                        data[m] ^= 0xff
                        data[m + 4] ^= 0xff
                self.rd[p] = int.from_bytes(bytes(data), "little")
            self.seen = sum(1 << m for m in (0, 1) if self.ok(m))

class TestDdr3Init(unittest.TestCase):
    def test_lfsr(self):
        self.assertEqual(lfsr32(1), 0x80200003)          # (1 >> 1) ^ taps
        self.assertEqual(lfsr32(2), 1)

    def test_leveling_finds_window(self):
        model = Model()
        ddr = Ddr3(model.regs, log=lambda *a: None)
        result = ddr.init()
        self.assertEqual(result[0][:2], (2, 3))           # bitslip 2, window 2..5 -> middle 3
        self.assertEqual(result[1][:2], (1, 4))           # bitslip 1, window 3..6 -> middle 4
        self.assertTrue(result[0][3] and result[1][3])
        self.assertEqual(model.delay, [3, 4])
        self.assertEqual(model.bitslip, [2, 1])
        self.assertEqual(model.log[0], ("control", SOFTWARE))
        self.assertEqual(model.log[-1], ("control", HARDWARE))

    def test_no_window_fails(self):
        model = Model(good=((9, (0, 7)), (1, (3, 6))))    # module 0 never reads correctly
        result = Ddr3(model.regs, log=lambda *a: None).init()
        self.assertFalse(result[0][3])
        self.assertTrue(result[1][3])

if __name__ == "__main__":
    unittest.main()
