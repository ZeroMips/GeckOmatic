# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# gkasm (native/gkasm) against the host xa: the o65 files must be byte identical, see native/tests/oracle.py and docs/PLAN-native-asm.md.

import os
import shutil
import subprocess
import sys
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "native", "tests"))
import oracle  # noqa: E402

HAVE_XA = shutil.which(oracle.XA) is not None and shutil.which("cc") is not None


@unittest.skipUnless(HAVE_XA, "needs xa (source env.sh) and a C compiler")
class TestGkasmOracle(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        for d in ("gkpp", "gkasm"):
            r = subprocess.run(["make", "-C", os.path.join(ROOT, "native", d), "host"], capture_output=True, text=True)
            assert r.returncode == 0, r.stderr

    def check(self, files):
        bad = []
        for f in files:
            for variant in ("", "16"):                       # the 32 bit values of the host build and the 16 bit values of the GeckOS build
                bad += self.check_one(f, variant)
        self.assertEqual(bad, [])

    def check_one(self, f, variant):
        bad = []
        if True:
            oracle.GKASM = os.path.join(ROOT, "native", "gkasm", "build", "gkasm" + variant)
            oracle.GKPP = os.path.join(ROOT, "native", "gkpp", "build", "gkpp" + variant)
            res, ex, eg = oracle.run_pair(f)
            if res in ("DIFF", "GK-FAIL"):
                bad.append("%s (%s): %s %s" % (os.path.relpath(f, ROOT), variant or "32", res, eg.strip()[:200]))
        return bad

    def test_cases(self):
        import glob
        self.check(sorted(glob.glob(os.path.join(ROOT, "native/tests/cases/*.a65")) + glob.glob(os.path.join(ROOT, "examples/*.a65"))))

    def test_xa_testsuite(self):
        import glob
        self.check(sorted(glob.glob(os.path.join(ROOT, "third_party/xa65/xa/tests/*/*.a65"))))


if __name__ == "__main__":
    unittest.main()
