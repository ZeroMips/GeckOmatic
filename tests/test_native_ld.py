# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# gkld (native/gkld) against ldo65 of xa65: the same objects, the same options, and the linked files must mean the same
# (native/tests/o65.py decodes both: header, bytes, relocation entries, undefined labels, globals). The link lines come from
# third_party/xa65/xa/tests/ldoreloc/Makefile; own cases link objects made from native/tests/ld/*.a65.

import glob
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "native", "tests"))
import o65  # noqa: E402

XA = "xa"
LDO = shutil.which("ldo65") or os.path.join(ROOT, "third_party/xa65/xa/ldo65")
GKLD = os.path.join(ROOT, "native", "gkld", "build", "gkld")
GKASM = os.path.join(ROOT, "native", "gkasm", "build", "gkasm")
GKPP = os.path.join(ROOT, "native", "gkpp", "build", "gkpp")
HAVE = shutil.which(XA) is not None and os.path.exists(LDO) and shutil.which("cc") is not None


def link_pair(objs, flags, work):
    a, b = os.path.join(work, "a.ldo"), os.path.join(work, "b.gk")
    ra = subprocess.run([LDO, *flags, "-o", a, *objs], capture_output=True, text=True)
    rb = subprocess.run([GKLD, *flags, "-o", b, *objs], capture_output=True, text=True)
    return ra, rb, a, b


@unittest.skipUnless(HAVE, "needs xa and ldo65 (source env.sh) and a C compiler")
class TestGkld(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        for d in ("gkpp", "gkasm", "gkld"):
            r = subprocess.run(["make", "-C", os.path.join(ROOT, "native", d), "host"], capture_output=True, text=True)
            assert r.returncode == 0, r.stderr

    def compare(self, objs, flags, work, name):
        ra, rb, a, b = link_pair(objs, flags, work)
        if ra.returncode != 0:
            self.assertNotEqual(rb.returncode, 0, "%s: ldo65 fails (%s), gkld does not" % (name, ra.stderr.strip()[:100]))
            return
        self.assertEqual(rb.returncode, 0, "%s: gkld failed: %s" % (name, rb.stderr))
        da, db = o65.decode(open(a, "rb").read()), o65.decode(open(b, "rb").read())
        for k in da:
            if k == "mode":
                continue                                    # ldo65 sets bits (e.g. the alignment note) that gkld does not need
            self.assertEqual(da[k], db[k], "%s: %s differs" % (name, k))

    def test_ldoreloc(self):
        d = os.path.join(ROOT, "third_party/xa65/xa/tests/ldoreloc")
        work = tempfile.mkdtemp()
        lines = open(os.path.join(d, "Makefile")).read().split("\n")
        objs = {}
        for s in glob.glob(os.path.join(d, "*.s")):
            n = os.path.basename(s)[:-2]
            o = os.path.join(work, n + ".o65")
            subprocess.run([XA, "-R", "-c", "-o", o, s], capture_output=True, check=True)
            objs[n] = o
        n = 0
        for i, l in enumerate(lines):
            m = re.match(r"\t\.\./\.\./ldo65 (.*) -o \$@ (.*?)( && exit 1 \|\| exit 0)?$", l)
            m2 = re.match(r"\t\.\./\.\./ldo65 ?(.*?) ?-o \$@ ([\w. ]+)", l)
            if not m2 or "$<" in l:
                continue
            flags = m2.group(1).split()
            files = [objs[f[:-4]] for f in m2.group(2).split() if f.endswith(".o65")]
            if not files:
                continue
            self.compare(files, flags, work, l.strip())
            n += 1
        self.assertGreater(n, 10)

    def test_own_cases(self):
        work = tempfile.mkdtemp()
        cases = sorted(glob.glob(os.path.join(ROOT, "native/tests/ld/*"))) if os.path.isdir(os.path.join(ROOT, "native/tests/ld")) else []
        for c in cases:
            srcs = sorted(glob.glob(os.path.join(c, "*.a65")))
            objs = []
            for s in srcs:
                o = os.path.join(work, os.path.basename(c) + "_" + os.path.basename(s)[:-4] + ".o65")
                subprocess.run([XA, "-XMASM", "-R", "-c", "-LLIB6502", "-I" + os.path.join(ROOT, "third_party/GeckOS-V2/include"), s, "-o", o], capture_output=True, check=True)
                objs.append(o)
            self.compare(objs, ["-U"], work, c)
            # the same with objects made by gkasm
            gobjs = []
            for s in srcs:
                pp = os.path.join(work, "g_" + os.path.basename(c) + "_" + os.path.basename(s)[:-4] + ".pp")
                o = pp[:-3] + ".o65"
                subprocess.run([GKPP, "-I" + os.path.join(ROOT, "third_party/GeckOS-V2/include"), s, "-o", pp], capture_output=True, check=True)
                subprocess.run([GKASM, "-XMASM", "-R", "-c", "-LLIB6502", pp, "-o", o], capture_output=True, check=True)
                gobjs.append(o)
            self.compare(gobjs, ["-U"], work, c + " (gkasm objects)")


if __name__ == "__main__":
    unittest.main()
