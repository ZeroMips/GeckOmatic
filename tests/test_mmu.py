#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "gateware"))

from migen import *

from mmu import MMU6502


def write_reg(dut, idx, value):
    yield dut.cpu_adr.eq(0xEFF0 + idx)
    yield dut.din.eq(value)
    yield dut.we.eq(1)
    yield
    yield dut.we.eq(0)
    yield


def read_reg(dut, idx):
    yield dut.cpu_adr.eq(0xEFF0 + idx)
    yield
    return (yield dut.dout)


def translate(dut, cpu_adr):
    yield dut.cpu_adr.eq(cpu_adr)
    yield
    return (yield dut.phys_adr)


class TestMMU(unittest.TestCase):
    def run_dut(self, gen):
        dut = MMU6502()
        run_simulation(dut, gen(dut))

    def test_identity_after_reset(self):
        def gen(dut):
            for blk in range(16):
                phys = yield from translate(dut, blk * 0x1000 + 0x123)
                self.assertEqual(phys, blk * 0x1000 + 0x123)
                self.assertEqual((yield from read_reg(dut, blk)), blk)
        self.run_dut(gen)

    def test_remap_and_readback(self):
        def gen(dut):
            yield from write_reg(dut, 3, 0x42)
            self.assertEqual((yield from read_reg(dut, 3)), 0x42)
            phys = yield from translate(dut, 0x3ABC)
            self.assertEqual(phys, 0x42ABC)
            # Neighbours untouched.
            self.assertEqual((yield from translate(dut, 0x2ABC)), 0x02ABC)
            self.assertEqual((yield from translate(dut, 0x4ABC)), 0x04ABC)
        self.run_dut(gen)

    def test_io_window_decode(self):
        def gen(dut):
            for adr, io, mmu in [
                (0xE7FF, 0, 0), (0xE800, 1, 0), (0xEF7F, 1, 0),
                (0xEFEF, 1, 0), (0xEFF0, 1, 1), (0xEFFF, 1, 1), (0xF000, 0, 0),
            ]:
                yield dut.cpu_adr.eq(adr)
                yield
                self.assertEqual((yield dut.is_io),  io,  hex(adr))
                self.assertEqual((yield dut.is_mmu), mmu, hex(adr))
        self.run_dut(gen)

    def test_write_outside_mmu_ignored(self):
        def gen(dut):
            yield dut.cpu_adr.eq(0xEF80)  # I/O window but not an MMU register
            yield dut.din.eq(0x55)
            yield dut.we.eq(1)
            yield
            yield dut.we.eq(0)
            yield
            for i in range(16):
                self.assertEqual((yield from read_reg(dut, i)), i)
        self.run_dut(gen)

    def test_cpu_reset_restores_identity(self):
        def gen(dut):
            yield from write_reg(dut, 5, 0x99)
            yield from write_reg(dut, 15, 0x07)
            yield dut.rst.eq(1)
            yield
            yield dut.rst.eq(0)
            yield
            for i in range(16):
                self.assertEqual((yield from read_reg(dut, i)), i)
        self.run_dut(gen)


if __name__ == "__main__":
    unittest.main()
