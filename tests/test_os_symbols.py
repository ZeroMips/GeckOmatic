#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# The GeckOS port (os/arch/litex) refers to CSRs by the names that tools/csr2inc.py derives from csr.csv. This checks
# that every such name exists for the SoCs that have been generated (skipped when there is no csr.csv yet).

import glob
import os
import re
import sys
import unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.join(ROOT, "tools"))

from geckos_layout import Layout
from csr2inc import generate

# Names defined by the port itself (litex.i65), not by csr.csv.
OWN = {"UART_EV_TX", "UART_EV_RX"}
CSV = [p for p in (os.path.join(ROOT, "build", d, "csr.csv") for d in ("sim_geckos", "geckos_step2")) if os.path.exists(p)]

class TestPortSymbols(unittest.TestCase):
    def used(self):
        names = set()
        for path in glob.glob(os.path.join(ROOT, "os", "arch", "litex", "**", "*"), recursive=True):
            if path.endswith((".a65", ".i65")) and os.path.basename(path) != "csr.i65":
                with open(path) as f:
                    names |= set(re.findall(r"\b(UART_[A-Z0-9_]+|TIMER0_[A-Z0-9_]+|IRQ_CTRL_[A-Z0-9_]+|CONFIG_CLOCK_FREQUENCY)\b", f.read()))
        return names - OWN

    @unittest.skipUnless(CSV, "no generated csr.csv (build a SoC first)")
    def test_csr_names_exist(self):
        used = self.used()
        self.assertTrue(used, "no CSR names found in os/arch/litex")
        for csv in CSV:
            defined = set(re.findall(r"^#define (\w+) ", generate(Layout(csv), "xa"), re.M))
            self.assertEqual(sorted(used - defined), [], csv)

    def test_port_files_present(self):
        for rel in ("litex.i65", "config.i65", "kernel/kinit.a65", "kernel/kenv.a65", "devices/lxdev.a65",
                    "devices/ser_litex.a65", "lxkernel.a65", "lxlib.a65", "lx_devices.a65", "lx_init.a65", "lx_end.a65"):
            self.assertTrue(os.path.exists(os.path.join(ROOT, "os", "arch", "litex", rel)), rel)

if __name__ == "__main__":
    unittest.main()
