#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# The GeckOS development environment (docs/GECKOS-DEV.md): the examples build into valid o65 files; with RUN_SIM=1 they run in the Verilator simulation (about 5 minutes).

import os
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.join(ROOT, "tools"))

import elf2o65

CLANG = os.path.join(ROOT, "deps", "llvm-mos-sdk", "llvm-mos", "bin", "mos-common-clang")


def gkcc(src, out):
    r = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "gkcc.py"), os.path.join(ROOT, "examples", src), "-o", out], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    return r.stdout


@unittest.skipUnless(os.path.exists(CLANG), "llvm-mos SDK not installed")
class TestBuild(unittest.TestCase):
    def test_c_examples_build_into_valid_o65(self):
        with tempfile.TemporaryDirectory() as d:
            for name in ("hello.c", "args.c", "mycat.c", "printf.c", "ged.c"):
                out = os.path.join(d, name.split(".")[0])
                gkcc(name, out)
                o = elf2o65.decode(open(out, "rb").read())
                self.assertEqual(o["undefined"], ["LIB6502"], name)
                self.assertEqual(o["tbase"], 0x1000)
                self.assertEqual(len(o["text"]), o["tlen"])
                # every relocation lies inside its segment
                for off, _, _, _ in o["text_relocs"]:
                    self.assertLess(off, o["tlen"])
                self.assertLessEqual(o["zlen"], 32)

    @unittest.skipUnless(shutil.which("xa"), "xa65 not installed")
    def test_assembly_example_builds(self):
        with tempfile.TemporaryDirectory() as d:
            out = os.path.join(d, "hellos")
            gkcc("hellos.a65", out)
            o = elf2o65.decode(open(out, "rb").read())
            self.assertEqual(o["undefined"], ["LIB6502"])


def make(args, cwd, **kw):
    return subprocess.run(["make", "-s", *args], cwd=cwd, capture_output=True, text=True, **kw)


@unittest.skipUnless(os.path.exists(CLANG) and shutil.which("xa") and shutil.which("make"), "llvm-mos SDK, xa65 and make needed")
class TestMakefile(unittest.TestCase):
    """sdk/gk.mk: a project Makefile with a C program, a program of several sources, an assembly program and a header."""
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="gkmk-")
        w = lambda name, text: open(os.path.join(self.d, name), "w").write(text)
        w("util.h", "int twice(int x);\n")
        w("util.c", '#include "util.h"\nint twice(int x) { return 2 * x; }\n')
        w("calc.c", '#include <stdio.h>\n#include "util.h"\nint main(int argc, char **argv) { printf("%d\\n", twice(argc)); return 0; }\n')
        w("hello.c", '#include <stdio.h>\nint main(void) { puts("hi"); return 0; }\n')
        w("asm.a65", '#include "lib6502.i65"\nmain\t.(\n\trts\n\t.)\n')
        w("Makefile", "PROGS = hello calc asm\ncalc_SRC = calc.c util.c\ncalc_ARGS = a b\nGKROOT = %s\ninclude $(GKROOT)/sdk/gk.mk\n" % os.path.abspath(ROOT))

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def test_build_incremental_and_header_dependency(self):
        r = make([], self.d)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        for n in ("hello", "calc", "asm"):
            o = elf2o65.decode(open(os.path.join(self.d, "build", n + ".o65"), "rb").read())
            if n != "asm":                                          # (the assembly program calls no library function: no import)
                self.assertEqual(o["undefined"], ["LIB6502"], n)
        r = make(["-n"], self.d)                                    # nothing to do
        self.assertEqual(r.stdout.strip(), "", r.stdout)
        os.utime(os.path.join(self.d, "util.h"))                    # a header: every C program is built again (the headers of the directory are prerequisites)
        r = make(["-n"], self.d)
        self.assertIn("gkcc.py", r.stdout)
        self.assertIn("calc.c util.c", r.stdout)

    def test_run_targets_disk_floppy_and_clean(self):
        self.assertEqual(make([], self.d).returncode, 0)
        r = make(["-n", "run"], self.d)
        self.assertIn("gkrun.py", r.stdout)
        self.assertIn('--cmd "calc a b"', r.stdout)
        self.assertIn('--cmd "hello "', r.stdout)
        r = make(["-n", "run-calc", "ARGS=x y z"], self.d)
        self.assertIn('--cmd "calc x y z"', r.stdout)
        self.assertEqual(make(["disk"], self.d).returncode, 0)
        self.assertEqual(sorted(os.listdir(os.path.join(self.d, "build", "disk"))), ["asm", "calc", "hello"])
        if shutil.which("mformat"):
            r = make(["floppy"], self.d)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertEqual(os.path.getsize(os.path.join(self.d, "build", "floppy.img")), 1474560)
        self.assertEqual(make(["clean"], self.d).returncode, 0)
        self.assertFalse(os.path.exists(os.path.join(self.d, "build")))

    def test_missing_source_and_empty_progs_are_reported(self):
        open(os.path.join(self.d, "Makefile"), "w").write("PROGS = nosuch\nGKROOT = %s\ninclude $(GKROOT)/sdk/gk.mk\n" % os.path.abspath(ROOT))
        r = make([], self.d)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn('no source for program "nosuch"', r.stderr)
        open(os.path.join(self.d, "Makefile"), "w").write("GKROOT = %s\ninclude $(GKROOT)/sdk/gk.mk\n" % os.path.abspath(ROOT))
        self.assertIn("set PROGS", make([], self.d).stderr)

    def test_examples_makefile_builds_everything(self):
        r = make(["-C", os.path.join(ROOT, "examples"), "OUT=" + os.path.join(self.d, "ex")], ROOT)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(sorted(os.listdir(os.path.join(self.d, "ex"))), ["args.o65", "ged.o65", "hello.o65", "hellos.o65", "mycat.o65", "printf.o65"])


@unittest.skipUnless(os.environ.get("RUN_SIM") == "1" and os.path.exists(CLANG) and shutil.which("xa"), "set RUN_SIM=1 (needs llvm-mos, xa65, mtools, verilator)")
class TestRun(unittest.TestCase):
    def test_examples_run_in_the_simulation(self):
        examples = [os.path.join(ROOT, "examples", f) for f in ("hello.c", "hellos.a65", "mycat.c", "printf.c")]
        r = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "gkrun.py"), *examples, "--cmd", "hello a b", "--cmd", "hellos", "--cmd", "mycat board.txt nosuch", "--cmd", "printf",
                            "--timeout", "400"], capture_output=True, text=True, timeout=2400)
        out = r.stdout
        self.assertEqual(r.returncode, 0, out[-1500:])
        for want in ("Hello from C on GeckOS!", "argv[1] = a", "argv[2] = b", "Hello from assembly on GeckOS!", "GECKOS 6502", "nosuch: cannot open",
                     "string text, char x, decimal -42, unsigned 65535, hex beef, long 123456"):
            self.assertIn(want, out)


if __name__ == "__main__":
    unittest.main()


@unittest.skipUnless(os.environ.get("RUN_SIM") == "1" and shutil.which("xa") and shutil.which("mformat"), "set RUN_SIM=1 (needs xa65, mtools, verilator)")
class TestFloppyDrive(unittest.TestCase):
    """The block driver of the floppy (os/arch/litex/devices/drv_floppy.a65, drive d:) in the simulation with the floppy drive model (gateware/floppy_model.py): mount, list, read, HD and DD."""
    def run_gkrun(self, image, *cmds):
        r = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "gkrun.py"), "--floppy", image, *[a for c in cmds for a in ("--cmd", c)], "--timeout", "600"],
                           capture_output=True, text=True, timeout=2400)
        self.assertEqual(r.returncode, 0, r.stdout[-1500:] + r.stderr[-500:])
        return r.stdout

    def make_image(self, fmt):
        d = tempfile.mkdtemp(prefix="gkfl-")
        self.addCleanup(shutil.rmtree, d, True)
        img = os.path.join(d, "disk%d.img" % fmt)
        r = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "mkfloppy.py"), "--format", str(fmt), "-o", img, "--files", os.path.join(ROOT, "examples", "Makefile")], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return img

    def test_hd_floppy_lists_and_reads(self):
        out = self.run_gkrun(self.make_image(1440), "ls d:", "cat d:readme.txt")
        self.assertIn("README", out)
        self.assertIn("BLOCKS", out)
        self.assertIn("GeckOS floppy test disk, 1440 KB: 80 tracks, 2 sides, 18 sectors", out)
        self.assertIn("Bytes free", out)

    def test_file_over_three_tracks_comes_through_the_track_cache(self):
        """11000 bytes = 22 sectors on three tracks of a DD disk: the driver reads whole tracks into its cache (docs/FLOPPY.md) and wc counts every byte."""
        d = tempfile.mkdtemp(prefix="gkfl-")
        self.addCleanup(shutil.rmtree, d, True)
        big = os.path.join(d, "big.txt")
        open(big, "w").write("0123456789\n" * 1000)
        img = os.path.join(d, "disk720.img")
        r = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "mkfloppy.py"), "--format", "720", "-o", img, "--files", big], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("1000 1000 11000 d:big.txt", self.run_gkrun(img, "wc d:big.txt"))

    def test_dd_floppy_lists_and_reads(self):
        out = self.run_gkrun(self.make_image(720), "ls d:", "cat d:readme.txt")
        self.assertIn("GeckOS floppy test disk, 720 KB: 80 tracks, 2 sides, 9 sectors", out)


@unittest.skipUnless(os.environ.get("RUN_SIM") == "1" and shutil.which("xa") and shutil.which("mformat"), "set RUN_SIM=1 (needs xa65, mtools, verilator)")
class TestRebootDevice(unittest.TestCase):
    def test_echo_to_the_reboot_device_restarts_geckos(self):
        """`echo x >a:reboot` resets the 6502 (CSR cpu_ctrl_reboot, os/arch/litex/devices/reboot_litex.a65): the init messages appear again. gkrun waits for a bare `#` prompt that the restart does not end in: it times out, the output is what counts."""
        r = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "gkrun.py"), "--cmd", "ls a:", "--cmd", "echo x >a:reboot", "--timeout", "120"], capture_output=True, text=True, timeout=1500)
        out = r.stdout.replace("\r", "")
        self.assertIn("reboot", out.split("Init V1.0 booting")[0])                   # the device is in the list of a: (printed before the restart)
        self.assertIn("Init V1.0 booting", out.split("reboot", 1)[-1])                  # the init messages appear a second time, after the listing
        self.assertIn("Prepared restart!", out)

