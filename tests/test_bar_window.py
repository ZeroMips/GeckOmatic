#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# Unit test of the BAR0 window (gateware/bar_window.py) against a model of a LiteDRAM native read port: page register, address translation, the 32-bit
# lane of the 64-bit DRAM word, read only, one DRAM command per read, wait states.

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "gateware"))

from migen import *
from migen.sim import passive

from litedram.common import LiteDRAMNativePort

from bar_window import BarWindow

SIZE = 0x8000

class Bench(Module):
    def __init__(self):
        self.port = LiteDRAMNativePort("read", address_width=24, data_width=64)
        self.submodules.dut = BarWindow(self.port, SIZE)

def word(addr):
    """What the DRAM model returns for a 64-bit word address: two distinguishable 32-bit halves."""
    return ((0xB0000000 | addr) << 32) | (0xA0000000 | addr)

@passive
def dram_model(bench, log, latency=3, ready_wait=2):
    port = bench.port
    while True:
        yield port.cmd.ready.eq(0)
        if (yield port.cmd.valid):
            for _ in range(ready_wait):
                yield
            yield port.cmd.ready.eq(1)
            yield
            log.append(((yield port.cmd.addr), (yield port.cmd.we)))
            adr = log[-1][0]
            yield port.cmd.ready.eq(0)
            for _ in range(latency):
                yield
            while not (yield port.rdata.ready):
                yield
            yield port.rdata.data.eq(word(adr))
            yield port.rdata.valid.eq(1)
            yield
            yield port.rdata.valid.eq(0)
        yield

def read(dut, byte_off):
    s = dut.slave
    yield s.adr.eq(byte_off >> 2)
    yield s.sel.eq(0xf)
    yield s.we.eq(0)
    yield s.cyc.eq(1)
    yield s.stb.eq(1)
    yield
    n = 0
    while not (yield s.ack):
        yield
        n += 1
        assert n < 100, "no ack"
    data = (yield s.dat_r)
    yield s.cyc.eq(0)
    yield s.stb.eq(0)
    yield
    yield
    return data

def write(dut, byte_off, value):
    s = dut.slave
    yield s.adr.eq(byte_off >> 2)
    yield s.sel.eq(0xf)
    yield s.dat_w.eq(value)
    yield s.we.eq(1)
    yield s.cyc.eq(1)
    yield s.stb.eq(1)
    yield
    n = 0
    while not (yield s.ack):
        yield
        n += 1
        assert n < 100, "no ack"
    yield s.cyc.eq(0)
    yield s.stb.eq(0)
    yield s.we.eq(0)
    yield
    yield

def set_page(dut, page):
    yield dut.page.storage.eq(page)
    yield

def run(test):
    bench = Bench()
    log = []
    run_simulation(bench, [test(bench.dut, log), dram_model(bench, log)])
    return log

class TestBarWindow(unittest.TestCase):
    def test_page_offset_and_lane(self):
        def test(dut, log):
            yield from set_page(dut, 3)
            # byte offset 0x14 in the window = 32-bit word 5 of the page = DRAM word (3*0x8000 + 0x14) / 8 = 0x3000 + 2, upper half? 0x14 % 8 = 4: upper lane
            self.assertEqual((yield from read(dut, 0x14)), 0xB0000000 | (0x3000 + 2))
            self.assertEqual((yield from read(dut, 0x10)), 0xA0000000 | (0x3000 + 2))      # lower lane of the same DRAM word
            yield from set_page(dut, 18)
            self.assertEqual((yield from read(dut, SIZE - 4)), 0xB0000000 | ((18 * SIZE + SIZE - 8) // 8))     # last word of the window
            yield from set_page(dut, 0)
            self.assertEqual((yield from read(dut, 0)), 0xA0000000)
        log = run(test)
        self.assertEqual([a for a, we in log], [0x3000 + 2, 0x3000 + 2, (18 * SIZE + SIZE - 8) // 8, 0])
        self.assertTrue(all(we == 0 for a, we in log))

    def test_window_is_read_only(self):
        def test(dut, log):
            yield from set_page(dut, 1)
            yield from write(dut, 8, 0xcafebabe)
            yield from write(dut, SIZE - 4, 0x12345678)
            self.assertEqual((yield from read(dut, 8)), 0xA0000000 | ((SIZE + 8) // 8))
        log = run(test)
        self.assertEqual(len(log), 1)                                     # only the read reached the DRAM port

    def test_every_read_one_dram_command(self):
        def test(dut, log):
            for i in range(16):
                self.assertEqual((yield from read(dut, i * 4)), (0xB0000000 if i % 2 else 0xA0000000) | (i // 2))
        log = run(test)
        self.assertEqual(len(log), 16)

if __name__ == "__main__":
    unittest.main()
