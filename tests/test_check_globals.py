#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "tools"))

from check_globals import check

PROMOTE = "Info: Promoting globals...\n" + "".join("Info:     promoting clock net %s to global network\n" % n for n in
    ["sys_clk", "pcie_clk", "eth_rx", "clk100$TRELLIS_IO_IN"])


def routed(nets):
    return "Info: Routing globals...\n" + "".join("Info:     routing clock net $glbnet$%s using global %d\n" % (n, g) for n, g in nets)


class TestCheckGlobals(unittest.TestCase):
    def test_all_routed(self):
        log = PROMOTE + "Info: \tDCCA:       4/     56    7%\n" + routed([("clk100$TRELLIS_IO_IN", 0), ("eth_rx", 1), ("pcie_clk", 2), ("sys_clk", 3)])
        problems, notes = check(log)
        self.assertEqual(problems, [])
        self.assertIn("global  3  sys_clk", notes)

    def test_routed_on_upper_lines_is_fine(self):
        log = PROMOTE + routed([("clk100$TRELLIS_IO_IN", 0), ("eth_rx", 8), ("pcie_clk", 9), ("sys_clk", 1)])
        self.assertEqual(check(log)[0], [])

    def test_silently_dropped_net(self):
        # the failure of YosysHQ/nextpnr#1821: sys_clk is promoted (DCCA exists) but gets no global line
        log = PROMOTE + "Info: \tDCCA:       4/     56    7%\n" + routed([("clk100$TRELLIS_IO_IN", 0), ("eth_rx", 1), ("pcie_clk", 2)])
        problems, _ = check(log)
        self.assertEqual(len(problems), 2)
        self.assertIn("sys_clk", problems[0])
        self.assertIn("4 DCCA", problems[1])

    def test_not_a_nextpnr_log(self):
        problems, _ = check("hello\n")
        self.assertEqual(len(problems), 1)

    def test_real_logs_if_present(self):
        root = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "build")
        for name, ok in (("geckos_step6_s11", False), ("geckos_step9_nopor_s13", True)):
            path = os.path.join(root, name, "litex.log")
            if not os.path.exists(path):
                continue
            with open(path, errors="replace") as f:
                self.assertEqual(check(f.read())[0] == [], ok, name)


if __name__ == "__main__":
    unittest.main()
