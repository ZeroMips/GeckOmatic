#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# Verilator simulation tests: run sim/sim_geckos.py with a firmware and wait for its UART output. Slow (a Verilator
# compile per run), so they only run with RUN_SIM=1:   RUN_SIM=1 python3 -m pytest -q tests/test_sim.py

import os
import signal
import subprocess
import sys
import time
import unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")

def run_sim(firmware, expect, fail_markers=("FAIL",), timeout=900, extra_args=(), send=None):
    """Returns the console output up to `expect` (or whatever was seen at the timeout / a failure marker).

    send=(prompt, text): when `prompt` has appeared on the console, `text` is typed into the simulated UART (stdin).
    """
    out_dir = os.path.join(ROOT, "build", f"sim_{firmware}")
    proc = subprocess.Popen(
        [sys.executable, os.path.join(ROOT, "sim", "sim_geckos.py"), "--firmware", firmware, "--output-dir", out_dir, *extra_args],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.PIPE if send else subprocess.DEVNULL,
        start_new_session=True,
    )
    seen, deadline, sent = "", time.time() + timeout, False
    try:
        fd = proc.stdout.fileno()
        os.set_blocking(fd, False)
        while time.time() < deadline:
            try:
                chunk = os.read(fd, 65536)
            except BlockingIOError:
                chunk = None
            if chunk:
                seen += chunk.decode(errors="replace").replace("\0", "")
                if send and not sent and send[0] in seen:
                    proc.stdin.write(send[1].encode()); proc.stdin.flush(); sent = True
                if expect in seen or any(m in seen for m in fail_markers):
                    break
            elif proc.poll() is not None:
                break
            else:
                time.sleep(0.2)
    finally:
        try:
            os.killpg(proc.pid, signal.SIGTERM)  # python, verilator build and the simulation binary
        except ProcessLookupError:
            pass
        proc.wait()
    return seen

@unittest.skipUnless(os.environ.get("RUN_SIM") == "1", "set RUN_SIM=1 to run the Verilator simulations")
class TestSim(unittest.TestCase):
    def test_hello(self):
        out = run_sim("hello", "Hello from the 6502")
        self.assertIn("Hello from the 6502", out)

    def test_selftest(self):
        out = run_sim("selftest", "SELFTEST PASS")
        for marker in ("T1 ok", "T2 ok", "T3 ok", "T4 ok", "SELFTEST PASS"):
            self.assertIn(marker, out, out[-500:])
        self.assertNotIn("FAIL", out)

    def test_xosera(self):
        # Xosera (RTL of third_party/xosera, patched copy) on the device port $EFA0: VRAM and colour memory through the host registers, the vblank flag,
        # the vblank interrupt as IRQ source 3 (level, acknowledge, real IRQs)
        out = run_sim("xoseratest", "XOSERA PASS", extra_args=("--with-xosera",))
        for marker in ("T0 ok", "T1 ok", "T2 ok", "T3 ok", "T4 level ok", "T4 ok", "XOSERA PASS"):
            self.assertIn(marker, out, out[-500:])
        self.assertNotIn("FAIL", out)

BUILD_HINT = "make -C os OUT=../build/{d} CSR_CSV=../build/sim_geckos/csr.csv {v}"
LOAD_MON   = os.path.join(ROOT, "build", "os_sim_mon", "gecko.load")    # ROM-resident monitor, no disk (LX_SHELL=mon)
LOAD_SHELL = os.path.join(ROOT, "build", "os_sim", "gecko.load")        # lsh from the FAT disk image

def load_args(path):
    return open(path).read().split()                                     # --load file@addr ...

LOAD_BOOT  = os.path.join(ROOT, "build", "boot_sim", "boot.load")       # boot firmware (llvm-mos C): make -C firmware/boot CSR_CSV=../../build/sim_geckos/csr.csv OUT=../../build/boot_sim MEMTEST_BLOCKS=2

@unittest.skipUnless(os.environ.get("RUN_SIM") == "1" and os.path.exists(LOAD_BOOT),
                     "needs RUN_SIM=1 and the boot firmware: make -C firmware/boot CSR_CSV=../../build/sim_geckos/csr.csv OUT=../../build/boot_sim MEMTEST_BLOCKS=2")
class TestBootFirmware(unittest.TestCase):
    def test_splash(self):
        # The C firmware (llvm-mos) prints the LiteX splash and the BIOS style section layout on the UART, tests the main RAM through the MMU (the
        # simulated SoC has no DDR3 PHY: the SDRAM init is skipped).
        out = run_sim("empty", "litex\x1b[0m> ", fail_markers=("Memory initialization failed",), timeout=1800, extra_args=load_args(LOAD_BOOT))
        import re
        out = re.sub(r"\x1b\[[0-9;]*m", "", out)                         # the BIOS prints titles and keys in ANSI bold
        for marker in ("Build your hardware, easily!", "(c) Copyright 2012-2026 Enjoy-Digital", "LiteX git sha1:", " SoC ", "MAIN-RAM:", " Initialization ",
                       "Memtest at 0x40000000", "Memtest OK", " Boot ", "No boot medium found", "litex>"):
            self.assertIn(marker, out, out[-800:])

@unittest.skipUnless(os.environ.get("RUN_SIM") == "1" and os.path.exists(LOAD_MON),
                     "needs RUN_SIM=1 and the images: " + BUILD_HINT.format(d="os_sim_mon", v="LX_SHELL=mon"))
class TestGeckOSMonitor(unittest.TestCase):
    def test_boot_to_monitor(self):
        out = run_sim("empty", 'MON V1.4', fail_markers=("failed!",), timeout=1800, extra_args=load_args(LOAD_MON))
        for marker in ("Init V1.0 booting", 'Start "fsdev": ok!', 'Start "mon": ok!', "MON V1.4"):
            self.assertIn(marker, out, out[-800:])

    def test_monitor_takes_input(self):
        # Type "m 8000" into the UART: the receive interrupt, the stream, the monitor and the transmit path are all involved.
        # The monitor echoes the command and prints a dump line ",8000 <bytes>" (the first ROM word is the end pointer of the
        # devices module).
        out = run_sim("empty", ",8000 ", fail_markers=("failed!",), timeout=1800, extra_args=load_args(LOAD_MON),
                      send=("MON V1.4", "m 8000\r"))
        tail = out[out.index("MON V1.4"):]
        self.assertIn("m 8000", tail, tail[-600:])        # echoed
        self.assertIn(",8000 ", tail, tail[-600:])        # dump line

@unittest.skipUnless(os.environ.get("RUN_SIM") == "1" and os.path.exists(LOAD_SHELL),
                     "needs RUN_SIM=1 and the images: " + BUILD_HINT.format(d="os_sim", v=""))
class TestGeckOSShell(unittest.TestCase):
    def test_shell_from_disk(self):
        # init starts fsfat (the disk image in main RAM, read through SETBLK), then lsh is loaded from c: and prints its banner.
        out = run_sim("empty", "Prepared restart!", fail_markers=("failed!", "UNKNOWN"), timeout=2400, extra_args=load_args(LOAD_SHELL))
        for marker in ('Start "fsfat": ok!', 'Start "c:lsh', "sh v0.2", "# ok!"):
            self.assertIn(marker, out, out[-800:])

    def test_shell_runs_ls_from_disk(self):
        # Type "ls": lsh loads the ls program from the disk and lists the directory (all the disk's files and the free space).
        out = run_sim("empty", "Bytes free", fail_markers=("UNKNOWN",), timeout=2400, extra_args=load_args(LOAD_SHELL),
                      send=("Prepared restart!", "ls\r"))
        tail = out[out.index("Prepared restart!"):]
        for marker in ("LSH ", "CAT ", "HEXDUMP", "Bytes free"):
            self.assertIn(marker, tail, tail[-800:])

    def test_shell_survives_several_commands(self):
        # Regression for the kernel stack leak (docs/HARDWARE.md, "kernel stack leak"): every UART interrupt used to leave 2 bytes (SAVEMEM
        # without RESTOREMEM) on the kernel stack until it wrapped, and the task that was running when it happened (ls, ps) died on a BRK.
        # Two commands in a row, the second one lists the tasks including itself.
        out = run_sim("empty", "ps ", fail_markers=("UNKNOWN",), timeout=3600, extra_args=load_args(LOAD_SHELL),
                      send=("Prepared restart!", "ls\rps\r"))
        tail = out[out.index("Prepared restart!"):]
        for marker in ("Bytes free", "PID Name", "c:lsh", "ps "):
            self.assertIn(marker, tail, tail[-800:])

if __name__ == "__main__":
    unittest.main()
