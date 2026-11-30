#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause

import argparse
import os
import sys
import tempfile
import unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.join(ROOT, "tools"))

from flash_jtag import plan, FlashError, backup_ok, run
from flash_layout import FLASH_SIZE, BOOT_OFFSET

def ns(**kw):
    base = dict(command="write-data", host_halted=True, execute=False, dir="flash-backup", file="x.bin", offset=hex(BOOT_OFFSET),
                size="0x1000", i_have_a_backup=False, raw=False)
    base.update(kw)
    return argparse.Namespace(**base)

class TestPlan(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.file = os.path.join(self.tmp.name, "data.bin")
        open(self.file, "wb").write(b"\x55" * 5000)

    def tearDown(self):
        self.tmp.cleanup()

    def test_host_halted_is_required(self):
        with self.assertRaises(FlashError) as e:
            plan(ns(host_halted=False, file=self.file))
        self.assertIn("halt", str(e.exception))

    def test_write_data_command_line(self):
        (desc, argv), = plan(ns(file=self.file))
        self.assertEqual(argv, ["openFPGALoader", "-b", "ecp5_evn", "-f", "--file-type", "raw", "-o", "2097152", "--verify", self.file])

    def test_write_data_refuses_the_bitstream_area_and_overflow(self):
        with self.assertRaises(FlashError):
            plan(ns(file=self.file, offset="0x1FF000"))
        with self.assertRaises(FlashError):
            plan(ns(file=self.file, offset="0x0"))
        with self.assertRaises(FlashError):
            plan(ns(file=self.file, offset=hex(FLASH_SIZE - 100)))      # 5000 bytes do not fit

    def test_bitstream_needs_acknowledged_verified_backup(self):
        bit = os.path.join(self.tmp.name, "design.bit")
        open(bit, "wb").write(b"\x00" * 1000)
        with self.assertRaises(FlashError):
            plan(ns(command="write-bitstream", file=bit, dir=self.tmp.name))                      # no --i-have-a-backup
        with self.assertRaises(FlashError):
            plan(ns(command="write-bitstream", file=bit, dir=self.tmp.name, i_have_a_backup=True))  # no backup files
        a, b = (os.path.join(self.tmp.name, n) for n in ("flash_A.bin", "flash_B.bin"))
        open(a, "wb").write(b"\xff" * FLASH_SIZE)
        open(b, "wb").write(b"\xff" * FLASH_SIZE)
        self.assertTrue(backup_ok(self.tmp.name))
        steps = plan(ns(command="write-bitstream", file=bit, dir=self.tmp.name, i_have_a_backup=True))
        self.assertEqual(steps[0][1][:4], ["openFPGALoader", "-b", "ecp5_evn", "-f"])
        open(b, "r+b").write(b"\x00")                                                              # the dumps differ now
        self.assertFalse(backup_ok(self.tmp.name))
        with self.assertRaises(FlashError):
            plan(ns(command="write-bitstream", file=bit, dir=self.tmp.name, i_have_a_backup=True))

    def test_backup_and_dump_plans(self):
        steps = plan(ns(command="backup", dir="bk"))
        self.assertEqual(len(steps), 3)
        self.assertEqual(steps[0][1][3:], ["--dump-flash", "--file-size", str(FLASH_SIZE), "-o", "0", os.path.join("bk", "flash_A.bin")])
        self.assertEqual(steps[1][1][-1], os.path.join("bk", "flash_B.bin"))
        self.assertIn(str(FLASH_SIZE), steps[0][1])
        (_, argv), = plan(ns(command="dump", file="out.bin", offset="0x200000", size="0x1000"))
        self.assertEqual(argv[3:], ["--dump-flash", "--file-size", "4096", "-o", "2097152", "out.bin"])

    def test_dry_run_executes_nothing(self):
        calls = []
        import flash_jtag
        orig = flash_jtag.subprocess.run
        class Done:
            returncode = 0
        flash_jtag.subprocess.run = lambda *a, **k: (calls.append(a), Done())[1]
        try:
            run(plan(ns(file=self.file)), execute=False)
            self.assertEqual(calls, [])
            run(plan(ns(file=self.file)), execute=True)
            self.assertEqual(len(calls), 1)
        finally:
            flash_jtag.subprocess.run = orig

if __name__ == "__main__":
    unittest.main()
