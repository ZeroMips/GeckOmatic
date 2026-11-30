#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "gateware"))

from migen import *
from migen.sim import passive

from csr_window import CSRWindow

CSR_BASE = 0xf0000000


@passive
def wb_slave(dut, mem, log, wait=0):
    """Wishbone slave model: word-addressed dict, `wait` extra cycles before ack, access log."""
    wb = dut.wishbone
    while True:
        if (yield wb.cyc) and (yield wb.stb):
            adr = (yield wb.adr)
            we  = (yield wb.we)
            if we:
                mem[adr] = (yield wb.dat_w)
                log.append(("w", adr, mem[adr]))
            else:
                log.append(("r", adr, mem.get(adr, 0)))
            for _ in range(wait):
                yield
            if not we:
                yield wb.dat_r.eq(mem.get(adr, 0))
            yield wb.ack.eq(1)
            yield
            yield wb.ack.eq(0)
            yield wb.dat_r.eq(0)
        yield


def access(dut, slot, off, we, din=0):
    """One 6502 access: hold stb until ack. Returns read data."""
    yield dut.slot.eq(slot)
    yield dut.off.eq(off)
    yield dut.we.eq(we)
    yield dut.din.eq(din)
    yield dut.stb.eq(1)
    yield
    timeout = 0
    while not (yield dut.ack):
        yield
        timeout += 1
        assert timeout < 100, "no ack"
    data = (yield dut.dout)
    yield dut.stb.eq(0)
    yield
    return data


def run(test, mem, log, wait=0):
    dut = CSRWindow(csr_base=CSR_BASE)
    run_simulation(dut, [test(dut), wb_slave(dut, mem, log, wait)])


def word_adr(slot, off):
    return (CSR_BASE >> 2) + slot*(0x800 >> 2) + (off >> 2)


class TestCSRWindow(unittest.TestCase):
    def test_read_word_one_bus_access(self):
        mem, log = {word_adr(2, 0x14): 0xA1B2C3D4}, []
        def test(dut):
            b0 = yield from access(dut, 2, 0x14, 0)
            b1 = yield from access(dut, 2, 0x15, 0)
            b2 = yield from access(dut, 2, 0x16, 0)
            b3 = yield from access(dut, 2, 0x17, 0)
            self.assertEqual([b0, b1, b2, b3], [0xD4, 0xC3, 0xB2, 0xA1])
        run(test, mem, log)
        # One strobe per word, not per byte: essential for registers with read side effects.
        self.assertEqual(log, [("r", word_adr(2, 0x14), 0xA1B2C3D4)])

    def test_write_commits_on_byte3(self):
        mem, log = {}, []
        def test(dut):
            yield from access(dut, 5, 0x08, 1, 0x11)
            yield from access(dut, 5, 0x09, 1, 0x22)
            yield from access(dut, 5, 0x0A, 1, 0x33)
            self.assertEqual(log, [])  # nothing on the bus yet
            yield from access(dut, 5, 0x0B, 1, 0x44)
        run(test, mem, log)
        self.assertEqual(log, [("w", word_adr(5, 0x08), 0x44332211)])

    def test_mapping(self):
        mem, log = {}, []
        def test(dut):
            yield from access(dut, 0,  0x00, 0)
            yield from access(dut, 14, 0x7C, 0)
            yield from access(dut, 3,  0x20, 0)
        run(test, mem, log)
        self.assertEqual([a for _, a, _ in log],
            [word_adr(0, 0), word_adr(14, 0x7C), word_adr(3, 0x20)])
        # Slot n is the n-th 2 KB CSR page.
        self.assertEqual(word_adr(14, 0) - word_adr(0, 0), 14*0x200)

    def test_wait_states(self):
        mem, log = {word_adr(1, 0): 0x55}, []
        def test(dut):
            self.assertEqual((yield from access(dut, 1, 0, 0)), 0x55)
            yield from access(dut, 1, 3, 1, 0x01)
        run(test, mem, log, wait=5)
        self.assertEqual(len(log), 2)

    def test_separate_read_and_write_latches(self):
        mem, log = {word_adr(1, 0): 0xDDCCBBAA}, []
        def test(dut):
            # Interleave: read low byte, write low bytes of another word, then read the upper bytes.
            self.assertEqual((yield from access(dut, 1, 0, 0)), 0xAA)
            yield from access(dut, 4, 0, 1, 0x01)
            yield from access(dut, 4, 1, 1, 0x02)
            self.assertEqual((yield from access(dut, 1, 1, 0)), 0xBB)
            self.assertEqual((yield from access(dut, 1, 2, 0)), 0xCC)
            yield from access(dut, 4, 2, 1, 0x03)
            yield from access(dut, 4, 3, 1, 0x04)
            self.assertEqual((yield from access(dut, 1, 3, 0)), 0xDD)
        run(test, mem, log)
        self.assertEqual(mem[word_adr(4, 0)], 0x04030201)


if __name__ == "__main__":
    unittest.main()
