#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# The kernel driver's CSR offsets (driver/geckos-dma/geckos_csr.h) are generated from a csr.csv: the generator output has to match the committed header, and the
# offsets have to match the register map the gateware pins (pages 19 and 20).

import os
import sys
import unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.join(ROOT, "tools"))

from geckos_layout import Layout
from gen_driver_header import render, REGS

CSV = "\n".join(["memory_region,csr,0x00000000,65536,io"] + [
    "csr_register,%s,0x%08x,%d,rw" % (n, a, w) for n, a, w in [
        ("framedma_start", 0x9800, 1), ("framedma_status", 0x9804, 1), ("framedma_frames", 0x9808, 1), ("framedma_words", 0x980c, 1),
        ("framedma_writer_enable", 0xa000, 1), ("framedma_writer_table_value", 0xa004, 2), ("framedma_writer_table_we", 0xa00c, 1),
        ("framedma_writer_table_loop_prog_n", 0xa010, 1), ("framedma_writer_table_level", 0xa018, 1), ("framedma_writer_table_reset", 0xa01c, 1)]])

class TestDriverHeader(unittest.TestCase):
    def test_render_has_every_register_with_its_offset(self):
        import tempfile
        with tempfile.NamedTemporaryFile("w", suffix=".csv", delete=False) as f:
            f.write(CSV + "\n")
        try:
            text = render(Layout(f.name), "x.csv")
        finally:
            os.unlink(f.name)
        for n in REGS:
            self.assertIn("GECKOS_" + n.upper(), text)
        self.assertIn("GECKOS_FRAMEDMA_WRITER_TABLE_VALUE          0x0a004", text)
        self.assertIn("GECKOS_FRAMEDMA_START                       0x09800", text)

    def test_committed_header_matches_the_register_map(self):
        path = os.path.join(ROOT, "driver", "geckos-dma", "geckos_csr.h")
        text = open(path).read()
        import re
        offs = {m.group(1): int(m.group(2), 16) for m in re.finditer(r"#define GECKOS_(\w+)\s+0x([0-9a-f]+)", text)}
        self.assertEqual(offs["FRAMEDMA_START"] // 0x800, 19)             # CSR page 19 (gateware/geckos6502.py)
        self.assertEqual(offs["FRAMEDMA_WRITER_ENABLE"] // 0x800, 20)     # page 20
        self.assertEqual(offs["FRAMEDMA_WRITER_TABLE_VALUE"], offs["FRAMEDMA_WRITER_ENABLE"] + 4)

if __name__ == "__main__":
    unittest.main()
