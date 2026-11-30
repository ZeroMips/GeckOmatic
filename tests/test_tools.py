#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause

import os
import sys
import tempfile
import unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.join(ROOT, "tools"))

from geckos_layout import Layout, LayoutError
from csr2inc import generate
from load6502 import load_image, to_words

CSV = """\
csr_base,uart,0x00000000,,
csr_register,uart_rxtx,0x00000000,1,rw
csr_register,uart_txfull,0x00000004,1,ro
csr_register,timer0_load,0x00000800,1,rw
csr_register,sdram_dfii_pi0_address,0x00002840,1,rw
csr_register,pcie_phy_big,0x00005800,40,rw
csr_register,csr_far,0x00007800,1,ro
csr_register,wide_reg,0x00001000,2,rw
memory_region,main_ram,0x40000000,134217728,cached
memory_region,spiflash,0x10000000,16777216,cached
memory_region,bram6502,0x01000000,65536,cached
memory_region,csr,0x00000000,65536,io
constant,config_clock_frequency,75000000
"""

class FakeBus:
    def __init__(self):
        self.mem = {}
    def write(self, addr, words):
        for i, w in enumerate(words):
            self.mem[addr + 4*i] = w
    def read(self, addr, n=1):
        return [self.mem.get(addr + 4*i, 0) for i in range(n)]

def layout():
    with tempfile.NamedTemporaryFile("w", suffix=".csv", delete=False) as f:
        f.write(CSV)
    try:
        return Layout(f.name)
    finally:
        os.unlink(f.name)

class TestLayout(unittest.TestCase):
    def test_cpu_addr(self):
        l = layout()
        self.assertEqual(l.cpu_addr("uart_rxtx"),    0xE800)
        self.assertEqual(l.cpu_addr("uart_txfull"),  0xE804)
        self.assertEqual(l.cpu_addr("timer0_load"),  0xE800 + 1*0x80)
        self.assertEqual(l.cpu_addr("sdram_dfii_pi0_address"), 0xE800 + 5*0x80 + 0x40)
        self.assertEqual(l.cpu_addr("wide_reg"),     0xE800 + 2*0x80)
        self.assertIsNone(l.cpu_addr("pcie_phy_big"))   # 160 bytes do not fit a 128-byte slot
        self.assertIsNone(l.cpu_addr("csr_far"))        # page 15: not a 6502 slot

    def test_phys_to_bus(self):
        l = layout()
        self.assertEqual(l.phys_to_bus(0x0123),  0x01000123)
        self.assertEqual(l.phys_to_bus(0x0FFFC, 4), 0x0100FFFC)
        self.assertEqual(l.phys_to_bus(0x10000), 0x40000000)
        self.assertEqual(l.phys_to_bus(0x42ABC), 0x40000000 + 0x42ABC - 0x10000)
        with self.assertRaises(LayoutError):
            l.phys_to_bus(0xF0000)                      # flash window is read only
        with self.assertRaises(LayoutError):
            l.phys_to_bus(0x0FFFC, 8)                   # crosses BRAM / RAM

class TestCSR2Inc(unittest.TestCase):
    def test_xa(self):
        out = generate(layout(), "xa")
        self.assertIn("#define UART_RXTX $e800", out)
        self.assertIn("#define UART_TXFULL $e804", out)
        self.assertIn("#define TIMER0_LOAD $e880", out)
        self.assertIn("#define CONFIG_CLOCK_FREQUENCY 75000000", out)
        self.assertIn("Host-only", out)
        self.assertNotIn("CSR_FAR $", out)

    def test_c(self):
        self.assertIn("#define UART_TXFULL 0xe804u", generate(layout(), "c"))

class TestLoad(unittest.TestCase):
    def test_load_bram_and_ram(self):
        l, bus = layout(), FakeBus()
        data = bytes(range(10))                         # not a multiple of 4: padded
        load_image(bus, l, 0x0E200, data, verify=True)
        self.assertEqual(bus.mem[0x0100E200], 0x03020100)
        self.assertEqual(bus.mem[0x0100E204], 0x07060504)
        self.assertEqual(bus.mem[0x0100E208], 0x00000908)
        load_image(bus, l, 0x20000, b"\xaa\xbb\xcc\xdd", verify=True)
        self.assertEqual(bus.mem[0x40000000 + 0x10000], 0xDDCCBBAA)

    def test_load_split_at_boundary(self):
        l, bus = layout(), FakeBus()
        load_image(bus, l, 0x0FFF8, bytes(range(16)))
        self.assertEqual(bus.mem[0x0100FFF8], 0x03020100)
        self.assertEqual(bus.mem[0x0100FFFC], 0x07060504)
        self.assertEqual(bus.mem[0x40000000],  0x0B0A0908)
        self.assertEqual(bus.mem[0x40000004],  0x0F0E0D0C)

    def test_verify_detects_mismatch(self):
        l = layout()
        class Bad(FakeBus):
            def read(self, addr, n=1):
                return [0xdeadbeef] * n
        with self.assertRaises(LayoutError):
            load_image(Bad(), l, 0x1000, b"\x01\x02\x03\x04", verify=True)

    def test_barrier_reads_back_and_detects_a_lost_burst(self):
        l = layout()
        class Counting(FakeBus):
            reads = 0
            def read(self, addr, n=1):
                Counting.reads += 1
                return super().read(addr, n)
        bus = Counting()
        load_image(bus, l, 0x2000, bytes(range(256)) * 16, barrier=1024)     # 4 KB: a barrier read every 2 chunks of 128 words? every KB
        self.assertGreaterEqual(Counting.reads, 3)
        class Dropping(FakeBus):                    # drops every write after the first: the barrier read sees the old value
            n = 0
            def write(self, addr, words):
                Dropping.n += 1
                if Dropping.n == 1:
                    super().write(addr, words)
        with self.assertRaises(LayoutError):
            load_image(Dropping(), l, 0x2000, bytes(range(256)) * 16, barrier=512)

    def test_flash_and_alignment_rejected(self):
        l, bus = layout(), FakeBus()
        with self.assertRaises(LayoutError):
            load_image(bus, l, 0xF0000, b"1234")
        with self.assertRaises(LayoutError):
            load_image(bus, l, 0x1001, b"1234")

if __name__ == "__main__":
    unittest.main()
