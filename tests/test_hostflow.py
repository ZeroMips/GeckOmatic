#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# The host flow exactly as on the Versa, against the simulation: sim/sim_geckos.py --host-bridge (crossover UART + UARTBone on a
# TCP port) <- litex_server --uart <- tools/hw_smoke.py (CSR/timer/BRAM checks, tools/load6502.py, release, crossover console).
# Slow (a Verilator compile): RUN_SIM=1, and the GeckOS images of the monitor build (see tests/test_sim.py).

import os
import signal
import subprocess
import sys
import time
import unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
LOAD_MON = os.path.join(ROOT, "build", "os_sim_mon", "gecko.load")

SIM_PORT, SERVER_PORT = 4444, 11234

def listening(port):
    """True if something listens on the TCP port. Read from /proc/net/tcp: connecting to probe would use up the single client
    connection of the simulation's serial2tcp."""
    for path in ("/proc/net/tcp", "/proc/net/tcp6"):
        try:
            lines = open(path).read().splitlines()[1:]
        except OSError:
            continue
        for line in lines:
            fields = line.split()
            if fields[3] == "0A" and int(fields[1].rsplit(":", 1)[1], 16) == port:   # state 0A = LISTEN
                return True
    return False

def wait_port(port, timeout):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if listening(port):
            return True
        time.sleep(0.5)
    return False

def spawn(cmd, log):
    return subprocess.Popen(cmd, stdout=open(log, "wb"), stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True)

def kill(proc):
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except ProcessLookupError:
        pass
    proc.wait()

@unittest.skipUnless(os.environ.get("RUN_SIM") == "1" and os.path.exists(LOAD_MON),
                     "needs RUN_SIM=1 and the monitor images (make -C os OUT=../build/os_sim_mon ... LX_SHELL=mon)")
class TestHostFlow(unittest.TestCase):
    def test_load_release_and_console(self):
        logs = os.path.join(ROOT, "build", "logs")
        os.makedirs(logs, exist_ok=True)
        out_dir = os.path.join(ROOT, "build", "sim_host")
        sim = server = None
        try:
            sim = spawn([sys.executable, os.path.join(ROOT, "sim", "sim_geckos.py"), "--host-bridge", "--tcp-port", str(SIM_PORT),
                         "--output-dir", out_dir], os.path.join(logs, "hostflow_sim.log"))
            self.assertTrue(wait_port(SIM_PORT, 900), "the simulation did not open its UARTBone port")
            server = spawn(["litex_server", "--uart", "--uart-port", f"socket://127.0.0.1:{SIM_PORT}", "--uart-baudrate", "1000000",
                            "--bind-port", str(SERVER_PORT)], os.path.join(logs, "hostflow_server.log"))
            self.assertTrue(wait_port(SERVER_PORT, 60), "litex_server did not start")
            args = open(LOAD_MON).read().split()
            smoke = subprocess.run(
                [sys.executable, os.path.join(ROOT, "tools", "hw_smoke.py"), "--csr-csv", os.path.join(out_dir, "csr.csv"),
                 "--port", str(SERVER_PORT), "--verify", *args, "--expect", "MON V1.4", "--send", "m 8000\r", "--expect2", ",8000 ",
                 "--timeout", "900"],
                capture_output=True, text=True, timeout=3000)
            print(smoke.stdout)
            self.assertEqual(smoke.returncode, 0, smoke.stdout + smoke.stderr)
            # The logic analyzer on the running system: arm on the timer interrupt handler (read of TIMER0_EV_PENDING) with 300 cycles after it, fetch through the UI's own source
            # class and decode (the monitor is running and polling)
            sys.path.insert(0, os.path.join(ROOT, "tools"))
            from busscope import HardwareSource, App
            from geckos_layout import Layout
            csv = os.path.join(out_dir, "csr.csv")
            src = HardwareSource(csv, "localhost", SERVER_PORT)
            try:
                src.arm({"adr_mask": 0xFFFF, "adr_value": 0xE898, "post_count": 300})     # trigger on the timer interrupt handler reading TIMER0_EV_PENDING
                deadline = time.time() + 600
                while src.status()["state"] != 3 and time.time() < deadline:
                    time.sleep(0.5)
                self.assertEqual(src.status()["state"], 3, "the trace buffer never reached DONE while the 6502 runs")
                app = App(src, Layout(csv), [], False, False)
                t = app.trace()
                self.assertGreaterEqual(len(t["records"]), 300)
                self.assertTrue(any(r["io"] for r in t["records"]), "no I/O cycles in a running GeckOS?")
                self.assertGreater(len(t["instructions"]), 20)
                self.assertTrue(any(e["name"].startswith(("uart_", "timer0_", "irq_ctrl_", "cpu_ctrl_")) for e in t["csr_events"]), t["csr_events"][:5])
                print("bus trace:", len(t["records"]), "cycles,", len(t["instructions"]), "instructions,",
                      sorted({e["name"] for e in t["csr_events"]})[:6])
            finally:
                src.close()
            for step in ("scratch write/read", "6502 held in reset", "timer0 counts down", "BRAM write/read",
                         "console shows 'MON V1.4'", "ALL PASS"):
                self.assertIn(step, smoke.stdout)
        finally:
            for p in (server, sim):
                if p is not None:
                    kill(p)

if __name__ == "__main__":
    unittest.main()
