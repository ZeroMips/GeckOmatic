#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause

import os
import sys
import unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.join(ROOT, "gateware"))

from migen import *

from board_io import BoardIO
from local_regs import LocalRegs, BOARD_DIP, BOARD_ALNUM_LO, BOARD_ALNUM_HI, BOARD_CTRL, FLASH_WINDOW

class Bridge:
    def __init__(self):
        self.local_stb  = Signal()
        self.local_adr  = Signal(7)
        self.local_we   = Signal()
        self.local_din  = Signal(8)
        self.local_dout = Signal(8)
        self.flash_window = Signal(8)
        self.rom_active = Signal()      # boot ROM overlay state and its switch-off strobe (gateware/cpu_bridge.py)
        self.rom_off    = Signal()

class DUT(Module):
    def __init__(self):
        self.bridge = Bridge()
        self.board  = BoardIO()
        self.submodules.board = self.board
        self.submodules.regs  = LocalRegs(self.bridge, board=self.board)

def wr(dut, adr, val):
    b = dut.bridge
    yield b.local_adr.eq(adr)
    yield b.local_din.eq(val)
    yield b.local_we.eq(1)
    yield b.local_stb.eq(1)
    yield
    yield b.local_stb.eq(0)
    yield b.local_we.eq(0)
    yield

def rd(dut, adr):
    b = dut.bridge
    yield b.local_adr.eq(adr)
    yield
    yield
    return (yield b.local_dout)

class TestBoardIO(unittest.TestCase):
    def test_6502_and_host(self):
        dut = DUT()
        def gen():
            # DIP switches
            yield dut.board.dip_pins.eq(0xa5)
            yield
            yield
            self.assertEqual((yield dut.board.ctrl), 3)         # reset: display and DIP active low (Versa)
            self.assertEqual((yield from rd(dut, BOARD_DIP)), 0x5a)
            self.assertEqual((yield dut.board.host_dip.status), 0x5a)
            self.assertEqual((yield dut.board.host_dip_raw.status), 0xa5)
            yield from wr(dut, BOARD_CTRL, 0)                  # DIP active high
            self.assertEqual((yield from rd(dut, BOARD_DIP)), 0xa5)
            # display from the 6502
            yield from wr(dut, BOARD_ALNUM_LO, 0x81)
            yield from wr(dut, BOARD_ALNUM_HI, 0xff)           # only 7 bits are used
            self.assertEqual((yield dut.board.alnum), 0x7f81)
            self.assertEqual((yield dut.board.alnum_pins), 0x7f81)
            self.assertEqual((yield from rd(dut, BOARD_ALNUM_HI)), 0x7f)
            self.assertEqual((yield dut.board.host_alnum_now.status), 0x7f81)
            # polarity of the display
            yield from wr(dut, BOARD_CTRL, 1)
            self.assertEqual((yield dut.board.alnum_pins), 0x7f81 ^ 0x7fff)
            # the host loads the display
            yield dut.board.host_alnum.storage.eq(0x1234)
            yield dut.board.host_alnum.re.eq(1)
            yield
            yield dut.board.host_alnum.re.eq(0)
            yield
            self.assertEqual((yield from rd(dut, BOARD_ALNUM_LO)), 0x34)
            self.assertEqual((yield from rd(dut, BOARD_ALNUM_HI)), 0x12)
            # the flash window still works
            yield from wr(dut, FLASH_WINDOW, 7)
            self.assertEqual((yield from rd(dut, FLASH_WINDOW)), 7)
            self.assertEqual((yield dut.bridge.flash_window), 7)
        run_simulation(dut, gen())

    def test_romctl_register(self):
        """ROMCTL ($EF85): reads the overlay state, a write of 0 pulses rom_off (the boot ROM switches itself off), a write of 1 does not."""
        from local_regs import ROMCTL
        dut = DUT()
        def gen():
            yield dut.bridge.rom_active.eq(1)
            yield
            self.assertEqual((yield from rd(dut, ROMCTL)), 1)
            offs = []
            yield dut.bridge.local_adr.eq(ROMCTL)
            yield dut.bridge.local_we.eq(1)
            yield dut.bridge.local_stb.eq(1)
            yield dut.bridge.local_din.eq(1)
            yield
            offs.append((yield dut.bridge.rom_off))
            yield dut.bridge.local_din.eq(0)
            yield
            offs.append((yield dut.bridge.rom_off))
            yield dut.bridge.local_stb.eq(0)
            yield dut.bridge.local_we.eq(0)
            yield
            self.assertEqual(offs, [0, 1])
            yield dut.bridge.rom_active.eq(0)
            yield
            self.assertEqual((yield from rd(dut, ROMCTL)), 0)
        run_simulation(dut, gen())

if __name__ == "__main__":
    unittest.main()
