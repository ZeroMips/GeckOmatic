#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause

# tools/spiflash.py against a model of the LiteSPI master CSRs and an N25Q128A: ID, status, write enable, 64 KB sector erase, page program
# (NOR semantics: a program can only clear bits), reads through the memory mapped window, and the guard of the bitstream area.

import os
import subprocess
import sys
import unittest

TOOLS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "tools")
sys.path.insert(0, TOOLS)
from spiflash import Flash, PAGE, SECTOR, check_range

class Reg:
    def __init__(self, write=None, read=None):
        self.value, self._w, self._r = 0, write, read
    def write(self, v):
        self.value = v
        if self._w: self._w(v)
    def read(self):
        return self._r() if self._r else self.value

class Model:
    """Flash plus the LiteSPI master: transfers of `len` bits, right aligned, MSB first; CS framing; the flash acts when CS rises."""
    def __init__(self, size=2 * 1024 * 1024):
        self.mem = bytearray(b"\xff" * size)
        self.wel, self.wip_polls = 0, 0
        self.rx, self.rx_valid, self.frame = 0, False, bytearray()
        self.regs = type("Regs", (), {})()
        r = self.regs
        r.spiflash_master_cs = Reg(self.on_cs)
        r.spiflash_master_phyconfig = Reg()
        r.spiflash_master_rxtx = Reg(self.on_tx, self.on_rx)
        r.spiflash_master_status = Reg(read=lambda: 1 | (2 if self.rx_valid else 0))

    # master
    def on_cs(self, v):
        if v == 0 and self.frame:
            self.commit(bytes(self.frame))
        self.frame = bytearray()

    def on_tx(self, value):
        bits = self.regs.spiflash_master_phyconfig.value & 0xff
        data = value.to_bytes(bits // 8, "big")
        resp = bytearray()
        for b in data:
            pos = len(self.frame)
            self.frame.append(b)
            resp.append(self.reply(pos, b))
        self.rx, self.rx_valid = int.from_bytes(resp, "big"), True

    def on_rx(self):
        self.rx_valid = False
        return self.rx

    # flash
    def reply(self, pos, byte):
        cmd = self.frame[0]
        if cmd == 0x9F:
            return (0x20, 0xba, 0x18)[pos - 1] if 1 <= pos <= 3 else 0xff
        if cmd == 0x05:
            return (self.wel << 1) if pos >= 1 else 0xff
        return 0xff

    def commit(self, f):
        cmd = f[0]
        if cmd == 0x06:
            self.wel = 1
        elif cmd == 0xD8 and self.wel:
            a = int.from_bytes(f[1:4], "big") & ~(SECTOR - 1)
            self.mem[a:a + SECTOR] = b"\xff" * SECTOR
            self.wel = 0
        elif cmd == 0x02 and self.wel:
            a = int.from_bytes(f[1:4], "big")
            assert a % PAGE + len(f) - 4 <= PAGE, "page program crosses a page"
            for i, b in enumerate(f[4:]):
                self.mem[a + i] &= b
            self.wel = 0

class FakeBus:
    def __init__(self, model):
        self.regs = model.regs
        self.model = model
        self.mems = type("Mems", (), {"spiflash": type("M", (), {"base": 0x10000000})()})()
    def read(self, addr, length=1):
        off = addr - 0x10000000
        return [int.from_bytes(self.model.mem[off + 4 * i: off + 4 * i + 4], "little") for i in range(length)]

class TestSpiFlash(unittest.TestCase):
    def setUp(self):
        self.m = Model()
        self.f = Flash(FakeBus(self.m))
        # the flash reads wait for WIP: the model is never busy
        self.f.wait_ready = lambda timeout=30.0: None

    def test_id_and_status(self):
        self.assertEqual(self.f.id(), bytes([0x20, 0xba, 0x18]))
        self.assertEqual(self.f.status(), 0)

    def test_read_through_window(self):
        self.m.mem[0x200000 - 8:0x200000] = bytes(range(8))
        self.m.mem[0x1000:0x1006] = b"hello!"
        self.assertEqual(self.f.read(0x1000, 6), b"hello!")
        self.assertEqual(self.f.read(0x1001, 3), b"ell")                      # unaligned start and end
        self.assertEqual(self.f.read(0, 1020 * 4), bytes(self.m.mem[:4080]))  # more than one burst of 255 words

    def test_erase_program_verify(self):
        self.m.mem[0x10000:0x10010] = b"\0" * 16
        self.f.erase_sector(0x10000)
        self.assertEqual(self.m.mem[0x10000:0x10010], b"\xff" * 16)
        data = bytes((i * 7) & 0xff for i in range(PAGE))
        self.f.program_page(0x10100, data)
        self.assertEqual(self.f.read(0x10100, PAGE), data)
        self.assertEqual(self.f.read(0x100ff, 1), b"\xff")                    # neighbours untouched
        self.assertEqual(self.f.read(0x10200, 1), b"\xff")

    def test_program_only_clears_bits(self):
        self.f.program_page(0x20000, b"\x0f" * 4)
        self.f.program_page(0x20000, b"\xf0" * 4)                             # without an erase the result is the AND
        self.assertEqual(self.f.read(0x20000, 4), b"\x00" * 4)

    def test_write_enable_is_required(self):
        # a program without WEL must not change anything: the model clears WEL after every operation
        self.f._cmd([0x06])
        self.f._cmd([0x02, 0, 0x30, 0, 0xaa])
        self.assertEqual(self.m.mem[0x3000], 0xaa)
        self.f._cmd([0x02, 0, 0x30, 1, 0x55])                                 # WEL gone
        self.assertEqual(self.m.mem[0x3001], 0xff)

    def test_bitstream_guard(self):
        with self.assertRaises(SystemExit):
            check_range(0x1fff00, 0x200, allow_bitstream=False)
        with self.assertRaises(SystemExit):
            check_range(0, 4, allow_bitstream=False)
        check_range(0x200000, 0x1000, allow_bitstream=False)                  # the boot area is fine
        check_range(0, 4, allow_bitstream=True)
        with self.assertRaises(SystemExit):
            check_range(0xfff000, 0x2000, allow_bitstream=True)               # beyond the end of the flash

if __name__ == "__main__":
    unittest.main()
