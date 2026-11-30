#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# The host side of the BAR0 window (tools/bar0.py) against a bytearray standing in for the BAR: the page register store and the window content
# (the hardware is played by the page hook), reads across page boundaries, unaligned ranges, range checks, the Target.read_bus fast path.

import os
import struct
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "tools"))

import bar0
from bar0 import Bar0, WINDOW, SIZE, BAR
from geckos_target import Target, TargetError

RAM, RAM_SIZE, PAGE_CSR = 0x40000000, 0x1000000, 0x8800

def ddr3_byte(off):
    return (off * 7 + 3) & 0xff

class FakeBar:
    """BAR memory + a hook that fills the window with the DDR3 page, like the hardware does after the page store."""
    def __init__(self):
        self.mem = bytearray(BAR)
        self.pages = []
        self.stores = 0

    def hook(self, page):
        self.pages.append(page)
        base = page * SIZE
        self.mem[WINDOW:WINDOW + SIZE] = bytes(ddr3_byte(base + i) for i in range(SIZE))

def make():
    fb = FakeBar()
    return fb, Bar0(fb.mem, PAGE_CSR, RAM, RAM_SIZE, page_hook=fb.hook)

class TestBar0(unittest.TestCase):
    def test_read_within_a_page(self):
        fb, b = make()
        got = b.read(RAM + 0x1234, 16)
        self.assertEqual(got, bytes(ddr3_byte(0x1234 + i) for i in range(16)))
        self.assertEqual(fb.pages, [0])
        self.assertEqual(struct.unpack_from("<I", fb.mem, PAGE_CSR)[0], 0)

    def test_read_across_pages_and_unaligned(self):
        fb, b = make()
        start = 5 * SIZE - 7                       # 7 bytes before a page boundary, unaligned
        got = b.read(RAM + start, 100)
        self.assertEqual(got, bytes(ddr3_byte(start + i) for i in range(100)))
        self.assertEqual(fb.pages, [4, 5])
        self.assertEqual(struct.unpack_from("<I", fb.mem, PAGE_CSR)[0], 5)

    def test_page_store_only_when_the_page_changes(self):
        fb, b = make()
        b.read(RAM + 10, 4)
        b.read(RAM + 20, 4)
        b.read(RAM + SIZE + 20, 4)
        b.read(RAM + 30, 4)
        self.assertEqual(fb.pages, [0, 1, 0])

    def test_frame_sized_read(self):
        fb, b = make()
        n = 640 * 480 * 2
        off = 0x70000
        got = b.read(RAM + off, n)
        self.assertEqual(len(got), n)
        self.assertEqual(got[:8] + got[-8:], bytes(ddr3_byte(off + i) for i in range(8)) + bytes(ddr3_byte(off + n - 8 + i) for i in range(8)))
        self.assertEqual(len(fb.pages), len(set(fb.pages)))     # every page selected once, in order
        self.assertEqual(fb.pages, sorted(fb.pages))

    def test_range_checks(self):
        fb, b = make()
        self.assertTrue(b.covers(RAM, 4) and b.covers(RAM + RAM_SIZE - 4, 4))
        self.assertFalse(b.covers(RAM - 4, 8) or b.covers(RAM + RAM_SIZE - 2, 4) or b.covers(0x10000000, 4))
        with self.assertRaises(ValueError):
            b.read(RAM + RAM_SIZE - 2, 4)

    def test_target_uses_the_fast_path_for_main_ram_only(self):
        fb, b = make()
        class Bus:
            regs = None
            def __init__(self): self.reads = []
            def read(self, addr, n=1):
                self.reads.append((addr, n))
                return [0x01020304] * n
        class Layout:
            regions = {}
        t = Target.__new__(Target)
        t.bus, t.fast = Bus(), b
        self.assertEqual(t.read_bus(RAM + 0x20, 4), bytes(ddr3_byte(0x20 + i) for i in range(4)))
        self.assertEqual(t.bus.reads, [])                         # not through the slow bus
        self.assertEqual(t.read_bus(0x10000, 4), bytes([4, 3, 2, 1]))   # the bus trace RAM: the ordinary path
        self.assertEqual(len(t.bus.reads), 1)
        for addr in (0x01000200, 0x20000, 0x3ffffffe):                       # BRAM, just above BAR0, just below the main RAM: not reachable over PCIe
            with self.assertRaises(TargetError):
                t.read_bus(addr, 4)
            with self.assertRaises(TargetError):
                t.write_bus(addr, b"\0\0\0\0")
        with self.assertRaises(TargetError):
            t.write_bus(RAM + 0x20, b"\0\0\0\0")                            # the window is read only
        self.assertEqual(len(t.bus.reads), 1)                                  # none of them went to the bus

if __name__ == "__main__":
    unittest.main()
