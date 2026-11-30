#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# The boot firmware boots GeckOS from a floppy (firmware/boot/floppy.c, docs/FLOPPY.md): in the Verilator simulation with the floppy model there is no flash, so the firmware finds no boot table, reads GKFL.BIN
# (a flash-layout image, tools/flash_image.py) from the root directory of a FAT12 floppy, copies the images and starts GeckOS: the `lsh` prompt appears. Slow (about 4 minutes of simulated boot):
#   RUN_SIM=1 python3 -m pytest -q tests/test_floppyboot_sim.py

import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.join(ROOT, "tools"))


@unittest.skipUnless(os.environ.get("RUN_SIM") == "1" and shutil.which("xa") and shutil.which("mformat"), "set RUN_SIM=1 (needs xa65, mtools, verilator)")
class TestFloppyBoot(unittest.TestCase):
    def test_firmware_boots_geckos_from_a_floppy(self):
        import gkrun
        d = tempfile.mkdtemp(prefix="gkfb-")
        self.addCleanup(shutil.rmtree, d, True)
        py = sys.executable
        dummy = os.path.join(d, "dummy.img")
        subprocess.run([py, os.path.join(ROOT, "tools", "mkfloppy.py"), "--format", "1440", "-o", dummy, "--files", os.path.join(ROOT, "examples", "Makefile")], check=True, capture_output=True)
        gkrun.select_sim([], dummy)                                    # the simulator variant with the floppy model (compiled once)
        gkrun.ensure_sim()
        loads = gkrun.build_os([])                                     # GeckOS and its FAT disk for this simulator's CSRs
        csv = os.path.join(gkrun.SIM, "csr.csv")
        fw = os.path.join(d, "fw")
        subprocess.run(["make", "-C", os.path.join(ROOT, "firmware", "boot"), "CSR_CSV=" + csv, "OUT=" + fw, "MEMTEST_BLOCKS=2"], check=True, capture_output=True)
        gkfl = os.path.join(d, "gkfl.bin")
        subprocess.run([py, os.path.join(ROOT, "tools", "flash_image.py"), "--images", os.path.join(gkrun.OSDIR, "gecko.load"), "--fat", os.path.join(gkrun.OSDIR, "disk.img"), "--fat-phys", "0x50000", "-o", gkfl],
                       check=True, capture_output=True)
        img = os.path.join(d, "boot.img")
        subprocess.run([py, os.path.join(ROOT, "tools", "mkfloppy.py"), "--format", "1440", "-o", img, "--files", gkfl], check=True, capture_output=True)
        gkrun.select_sim([], img)
        gkrun.write_images(open(os.path.join(fw, "boot.load")).read().split())
        con = gkrun.Console()
        out, t0 = "", time.time()
        try:
            while time.time() - t0 < 1500:
                con.pump()
                out = con.text
                if "sh v0" in out and "# " in out.split("sh v0")[-1]:
                    break
                time.sleep(0.2)
        finally:
            os.killpg(con.p.pid, 9)
        self.assertIn("Trying the floppy (GKFL.BIN)", out)
        self.assertIn("floppy: gkfl.bin", out)
        self.assertIn("Booting...", out)
        self.assertIn("sh v0", out, out[-1500:])


if __name__ == "__main__":
    unittest.main()
