# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# gkpp, gkasm and gkld as GeckOS programs in the Verilator simulation (RUN_SIM=1, about 25 minutes: every tool is a 46 KB file and
# loading is slow): preprocess, assemble, link and run programs on the simulated 6502, see docs/PLAN-native-asm.md.

import os
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
GKRUN = os.path.join(ROOT, "tools", "gkrun.py")


@unittest.skipUnless(os.environ.get("RUN_SIM") == "1", "RUN_SIM=1 boots the simulated SoC")
class TestNativeOnDevice(unittest.TestCase):
    def test_pipeline(self):
        r = subprocess.run(["make", "-C", os.path.join(ROOT, "native"), "gk"], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr[-500:])
        work = tempfile.mkdtemp()
        progs = []
        for p in ("gkpp", "gkasm", "gkld"):
            d = os.path.join(work, p + ".o65")
            shutil.copy(os.path.join(ROOT, "build", "native", p), d)
            progs.append(d)
        files = []
        inc = os.path.join(ROOT, "third_party", "GeckOS-V2", "include")
        for f in ("lib6502.i65", "kdefs.i65", "inet.i65"):
            d = os.path.join(work, f)
            shutil.copy(os.path.join(inc, f), d)                      # copy follows the symlink and keeps the name
            files += ["--file", d]
        for f in ("native/tests/dev/lk_a.a65", "native/tests/dev/lk_b.a65", "native/tests/dev/mini.a65", "examples/hellos.a65"):
            files += ["--file", os.path.join(ROOT, f)]
        cmds = ["gkpp -o mini.pp mini.a65", "gkasm -R -LLIB6502 -o mini mini.pp", "mini",
                "gkpp -o lk_a.pp lk_a.a65", "gkasm -R -c -LLIB6502 -o lk_a.o65 lk_a.pp",
                "gkpp -o lk_b.pp lk_b.a65", "gkasm -R -c -LLIB6502 -o lk_b.o65 lk_b.pp",
                "gkld -LLIB6502 -o lk lk_a.o65 lk_b.o65", "lk",
                "gkpp -o hs.pp hellos.a65", "gkasm -R -LLIB6502 -o hs hs.pp", "hs"]
        args = [sys.executable, GKRUN, *progs, *files, "--timeout", "2400", "--boot-timeout", "400"]
        for c in cmds:
            args += ["--cmd", c]
        r = subprocess.run(args, capture_output=True, text=True, timeout=7200)
        out = r.stdout.replace("\r", "")
        self.assertIn("The native assembler works", out)           # mini: gkpp (define, macro) + gkasm
        self.assertIn("Linked on the device", out)                 # two objects linked by gkld
        self.assertIn("Hello from assembly on GeckOS!", out)       # the real lib6502.i65 / kdefs.i65 through gkpp
        for bad in ("cannot", "error", "unsupported", "Child terminated"):
            self.assertNotIn(bad, out)


if __name__ == "__main__":
    unittest.main()
