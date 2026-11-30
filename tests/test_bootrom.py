#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# The boot ROM (gateware/bootrom.py, firmware/bootrom/bootrom.a65): the ROM image itself, the BIOS record format, and (RUN_SIM=1) the Verilator simulation of the SoC with the overlay: a reset runs the ROM, which loads
# a BIOS record from the flash stand-in into the BRAM and starts it, falls through to the BRAM's own vector without a record, and hangs on a damaged one.

import os
import shutil
import sys
import tempfile
import unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.join(ROOT, "gateware"))
sys.path.insert(0, os.path.join(ROOT, "tools"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import bootrom
from asm6502 import Asm

UART_RXTX, UART_TXFULL = 0xE800, 0xE804


def bios_body(text="BIOS from the flash\r\n", size=0):
    """A little 'BIOS' linked at $0200 that prints `text` on the UART and then loops; `size` pads it (to cross 4 KB blocks of the flash)."""
    a = Asm()
    a.org(0x0200)
    a.op("ldx", 0, "imm")
    a.label("next")
    a.op("lda", "msg", "absx")
    a.op("beq", "done")
    a.label("wait")
    a.op("ldy", UART_TXFULL, "abs")
    a.op("bne", "wait")
    a.op("sta", UART_RXTX, "abs")
    a.op("sta", UART_RXTX + 3, "abs")
    a.op("inx")
    a.op("jmp", "next")
    a.label("done")
    a.label("loop")
    a.op("jmp", "loop")
    a.label("msg")
    a.ascii(text)
    end = a.pc
    body = bytes(a.image()[0x0200:end])
    return body + bytes((i * 31 + 7) & 0xFF for i in range(max(0, size - len(body))))


VECTORS = bytes([0x00, 0x02, 0x00, 0x02, 0x00, 0x02, 0x00, 0x02])       # all vectors to $0200 (NMI $FFFA, reset $FFFC, IRQ $FFFE; $FFF8-$FFF9 unused)


class TestRom(unittest.TestCase):
    def test_rom_image(self):
        rom = bootrom.build(window=0x22)
        self.assertEqual(len(rom), 256)
        self.assertEqual(rom[0xFC:0xFE], bytes([0x00, 0xFF]))                 # reset vector -> $FF00 (the first byte of the ROM)
        self.assertEqual(rom[0xFA:0xFC][1], 0xFF)
        # the write that switches the overlay off is the last instruction before $FFE0, and the trampoline stores `jmp ($fffc)` at $FFE0
        self.assertEqual(rom[0xDD:0xE0], bytes([0x8D, 0x85, 0xEF]))           # sta $ef85
        self.assertIn(bytes([0xA9, 0x6C, 0x8D, 0xE0, 0xFF]), bytes(rom))
        self.assertEqual(bootrom.build(window=0)[0:0xFF], bootrom.build(window=0)[0:0xFF])
        self.assertNotEqual(bootrom.build(window=0), bootrom.build(window=0x22))   # the flash window of the record is a parameter

    def test_record_format(self):
        body = bytes(range(200))
        rec = bootrom.bios_record(body, VECTORS)
        self.assertEqual(rec[:4], b"GKBI")
        self.assertEqual(int.from_bytes(rec[4:6], "little"), 200)
        self.assertEqual(int.from_bytes(rec[6:8], "little"), sum(body) & 0xFFFF)
        self.assertEqual(rec[8:16], VECTORS)
        self.assertEqual(rec[16:], body)
        with self.assertRaises(ValueError):
            bootrom.bios_record(bytes(bootrom.BIOS_MAX + 1), VECTORS)
        with self.assertRaises(ValueError):
            bootrom.bios_record(body, bytes(7))


@unittest.skipUnless(os.environ.get("RUN_SIM") == "1" and shutil.which("xa"), "set RUN_SIM=1 (needs xa65 and verilator)")
class TestBootRomSim(unittest.TestCase):
    def sim(self, record, firmware, expect, timeout=900):
        from test_sim import run_sim
        d = tempfile.mkdtemp(prefix="gkbr-")
        self.addCleanup(shutil.rmtree, d, True)
        args = ["--bootrom"]
        if record is not None:
            rec = os.path.join(d, "bios.rec")
            open(rec, "wb").write(record)
            args = ["--bios-record", rec]
        return run_sim(firmware, expect, fail_markers=("FAIL",), timeout=timeout, extra_args=args)

    def test_loads_the_bios_from_the_flash_record_and_starts_it(self):
        # the BRAM holds `hello`, but the reset goes through the ROM: the flash record wins; the body is bigger than 4 KB: the copy crosses a block of the flash window
        out = self.sim(bootrom.bios_record(bios_body("BIOS from the flash\r\n", size=9000), VECTORS), "hello", "BIOS from the flash")
        self.assertIn("BIOS from the flash", out)
        self.assertNotIn("Hello from the 6502", out)

    def test_without_a_record_the_bram_vector_is_used(self):
        out = self.sim(None, "hello", "Hello from the 6502")
        self.assertIn("Hello from the 6502", out)

    def test_a_damaged_record_hangs_in_the_rom(self):
        rec = bytearray(bootrom.bios_record(bios_body("never printed\r\n", size=300), VECTORS))
        rec[100] ^= 0xFF                                                     # a body byte: the checksum no longer fits
        out = self.sim(bytes(rec), "hello", "never printed", timeout=120)
        self.assertNotIn("never printed", out)
        self.assertNotIn("Hello from the 6502", out)


@unittest.skipUnless(os.environ.get("RUN_SIM") == "1", "set RUN_SIM=1 (needs verilator)")
class TestRebootCsr(unittest.TestCase):
    def test_the_reboot_csr_restarts_the_6502(self):
        """firmware/rebootest.py prints R and asks for a reboot: the 6502 starts again from the vector, so the R repeats."""
        from test_sim import run_sim
        out = run_sim("rebootest", "RRRR", timeout=600)
        self.assertIn("RRRR", out, out[-200:])


if __name__ == "__main__":
    unittest.main()
