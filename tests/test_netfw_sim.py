#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# The network commands of the boot firmware (firmware/boot/net.c: ARP, IPv4, ICMP echo, UDP, TFTP client) against a frame-level peer
# (tools/nettest.py SimHost) in the Verilator simulation: `net`, `ping`, `server`, `tftp` (CRC of the file in main RAM) and a missing file.
# Slow (a Verilator compile plus a few minutes of simulated boot):   RUN_NET_SIM=1 python3 -m pytest -q tests/test_netfw_sim.py

import os
import subprocess
import sys
import time
import unittest
import zlib

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.join(ROOT, "tools"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_hostflow import wait_port, spawn, kill

SIM_PORT, SERVER_PORT = 4447, 11237
OUT_DIR = os.path.join(ROOT, "build", "sim_net")
FW_DIR  = os.path.join(ROOT, "build", "boot_sim_net")

@unittest.skipUnless(os.environ.get("RUN_NET_SIM") == "1", "slow: RUN_NET_SIM=1")
class TestNetworkFirmware(unittest.TestCase):
    def test_ping_and_tftp(self):
        logs = os.path.join(ROOT, "build", "logs")
        os.makedirs(logs, exist_ok=True)
        sim = server = None
        try:
            subprocess.run([sys.executable, os.path.join(ROOT, "sim", "sim_geckos.py"), "--host-bridge", "--with-ethernet", *os.environ.get("SIM_ETH_ARGS", "").split(), "--generate-only",
                            "--output-dir", OUT_DIR], check=True, capture_output=True, timeout=1800)
            subprocess.run(["make", "-C", os.path.join(ROOT, "firmware", "boot"), "CSR_CSV=" + os.path.join(OUT_DIR, "csr.csv"), "OUT=" + FW_DIR,
                            "MEMTEST_BLOCKS=2"], check=True, capture_output=True, timeout=600)
            sim = spawn([sys.executable, os.path.join(ROOT, "sim", "sim_geckos.py"), "--host-bridge", "--with-ethernet", *os.environ.get("SIM_ETH_ARGS", "").split(), "--tcp-port", str(SIM_PORT),
                         "--output-dir", OUT_DIR], os.path.join(logs, "netfw_sim.log"))
            self.assertTrue(wait_port(SIM_PORT, 900), "the simulation did not open its UARTBone port")
            server = spawn(["litex_server", "--uart", "--uart-port", f"socket://127.0.0.1:{SIM_PORT}", "--uart-baudrate", "1000000",
                            "--bind-port", str(SERVER_PORT)], os.path.join(logs, "netfw_server.log"))
            self.assertTrue(wait_port(SERVER_PORT, 60), "litex_server did not start")
            csv = os.path.join(OUT_DIR, "csr.csv")
            r = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "load6502.py"), "--csr-csv", csv, "--port", str(SERVER_PORT),
                                "--no-release", *open(os.path.join(FW_DIR, "boot.load")).read().split()], capture_output=True, text=True, timeout=600)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

            from litex.tools.litex_client import RemoteClient
            from xover import Console
            import nettest
            payload = bytes((i * 13 + 5) & 255 for i in range(1300))              # three TFTP blocks, the last one short
            host = nettest.SimHost(files={"test.bin": payload}, tftp_port=6969)
            bus = RemoteClient(port=SERVER_PORT, csr_csv=csv)
            bus.open()
            try:
                con, port = Console(bus), nettest.NetPort(bus)
                bus.regs.cpu_ctrl_control.write(0)                                 # release: the firmware starts

                def reconnect():                                                   # the simulation can be too slow for litex_server's UART timeout
                    nonlocal bus
                    try:
                        bus.close()
                    except Exception:
                        pass
                    time.sleep(1.0)
                    bus = RemoteClient(port=SERVER_PORT, csr_csv=csv)
                    bus.open()
                    con.bus = bus
                    port.regs = bus.regs

                def step():
                    try:
                        con.poll()
                    except (OSError, ConnectionError, TimeoutError):
                        reconnect()
                        return
                    fr = port.recv()
                    while fr is not None:
                        for out in host.handle(fr):
                            port.send(out)
                        fr = port.recv()
                    time.sleep(0.02)                                               # every bridge access costs the simulation real time: do not starve the 6502

                def wait_text(marker, timeout):
                    end = time.time() + timeout
                    start = len(con.text)
                    while time.time() < end:
                        step()
                        if marker in con.text[start:]:
                            return True
                    return False

                prompt = "litex\x1b[0m> "
                self.assertTrue(wait_text(prompt, 1800), "no prompt: " + repr(con.text[-300:]))

                def cmd(text, marker, timeout=900):
                    con.text = ""
                    for ch in text + "\r":
                        con.send(ch)
                    self.assertTrue(wait_text(marker, timeout), "%r: no %r in %r" % (text, marker, con.text[-300:]))

                cmd("net 192.168.0.64 255.255.255.0 192.168.0.1", "link up")
                self.assertIn("IP 192.168.0.64", con.text)
                cmd("ping 192.168.0.1", "reply from 192.168.0.1")
                self.assertIn("arp who-has", host.log)
                cmd("server 192.168.0.1 6969", prompt)
                cmd("tftp test.bin 20000", "CRC-32 %08x" % zlib.crc32(payload))
                self.assertIn("1300 bytes", con.text)
                self.assertEqual([m for m in host.log if m.startswith("ack")], ["ack 1", "ack 2", "ack 3"])
                cmd("tftp missing.bin 20000", "File not found")
            finally:
                bus.close()
        finally:
            for p in (server, sim):
                if p:
                    kill(p)

if __name__ == "__main__":
    unittest.main()
