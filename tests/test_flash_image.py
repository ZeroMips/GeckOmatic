#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause

import os
import sys
import tempfile
import unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.join(ROOT, "tools"))

from flash_layout import *
from flash_image import build, parse_load_file

class TestFlashImage(unittest.TestCase):
    def test_header_roundtrip(self):
        entries = [{"name": "lxrom.bin", "offset": 0x201000, "length": 8477, "phys": 0x8000, "flags": 0},
                   {"name": "lxkernel.bin", "offset": 0x204000, "length": 7680, "phys": 0xE200, "flags": FLAG_BOOT_ENTRY}]
        h = pack_header(entries)
        self.assertEqual(len(h), HEADER_SIZE)
        self.assertEqual(unpack_header(h), entries)
        with self.assertRaises(ValueError):
            unpack_header(b"\xff" * HEADER_SIZE)

    def test_build_layout(self):
        rom, lib, kern = b"R" * 8477, b"L" * 6656, b"K" * 7680
        fat = bytes(range(256)) * 2 * 100
        data, entries = build([(rom, "lxrom.bin", 0x8000), (lib, "lxlib.bin", 0xC800), (kern, "lxkernel.bin", 0xE200)], fat)
        self.assertEqual(len(data), BOOT_SIZE + len(fat))
        # every image sits at a 4 KB aligned flash offset, inside the boot area, with its bytes intact
        for e in entries[:3]:
            self.assertEqual(e["offset"] % SECTOR, 0)
            self.assertGreaterEqual(e["offset"], BOOT_OFFSET + HEADER_SIZE)
            self.assertLess(e["offset"] + e["length"], BOOT_OFFSET + BOOT_SIZE)
        self.assertEqual(data[entries[0]["offset"] - BOOT_OFFSET:][:8477], rom)
        self.assertEqual(data[entries[2]["offset"] - BOOT_OFFSET:][:7680], kern)
        self.assertEqual(entries[2]["flags"], FLAG_BOOT_ENTRY)
        # the FAT image: at 0x240000 = window 36 of the flash window
        self.assertEqual(entries[3], {"name": "fat", "offset": FAT_OFFSET, "length": len(fat), "phys": 0, "flags": 0})
        self.assertEqual(data[FAT_OFFSET - BOOT_OFFSET:], fat)
        self.assertEqual(FAT_OFFSET % BLOCK64, 0)
        self.assertEqual(FAT_WINDOW0, 36)
        # the table in the image knows all entries
        self.assertEqual([e["name"] for e in unpack_header(data[:HEADER_SIZE])], ["lxrom.bin", "lxlib.bin", "lxkernel.bin", "fat"])
        # gaps are erased flash (0xff): programming them is a no-op
        gap = data[entries[0]["offset"] - BOOT_OFFSET + 8477:entries[1]["offset"] - BOOT_OFFSET]
        self.assertGreater(len(gap), 0)
        self.assertEqual(set(gap), {0xFF})
        self.assertEqual(set(data[HEADER_SIZE - 100:HEADER_SIZE]), {0xFF})        # header padding

    def test_too_big_and_bad_fat(self):
        with self.assertRaises(ValueError):
            build([(b"x" * BOOT_SIZE, "big", 0x8000)])
        with self.assertRaises(ValueError):
            build([], b"x" * 100)                            # not a multiple of 512

    def test_parse_gecko_load(self):
        with tempfile.NamedTemporaryFile("w", suffix=".load", delete=False) as f:
            f.write("--load /a/lxrom.bin@32768\t --load /a/lxkernel.bin@57856\t --load /a/disk.img@327680\n")
        try:
            self.assertEqual(parse_load_file(f.name), [("/a/lxrom.bin", 32768), ("/a/lxkernel.bin", 57856), ("/a/disk.img", 327680)])
        finally:
            os.unlink(f.name)

if __name__ == "__main__":
    unittest.main()


class TestBiosRecord(unittest.TestCase):
    def test_bios_record_sits_at_its_fixed_position_outside_the_table(self):
        sys.path.insert(0, os.path.join(ROOT, "gateware"))
        import bootrom
        self.assertEqual(BIOS_OFFSET, bootrom.BIOS_FLASH_OFFSET)         # tools/flash_layout.py and the boot ROM agree
        self.assertEqual(BIOS_OFFSET % 0x10000, 0)                       # a 64 KB flash window of its own
        rec = bootrom.bios_record(bytes(range(256)) * 20, bytes([0, 0, 1, 2, 0, 2, 3, 4]))
        data, entries = build([(b"K" * 7680, "lxkernel.bin", 0xE200)], None, 0, rec)
        off = BIOS_OFFSET - BOOT_OFFSET
        self.assertEqual(data[off:off + len(rec)], rec)
        self.assertEqual(len(data), BOOT_SIZE)
        self.assertEqual([e["name"] for e in entries], ["lxkernel.bin"])  # not an entry: the boot firmware would copy it to $0200
        with self.assertRaises(ValueError):
            build([(b"K" * (off - HEADER_SIZE + 1), "big.bin", 0x8000)], None, 0, rec)   # the images must not run into the record

