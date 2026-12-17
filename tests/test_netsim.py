#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# GeckOS network end to end in the Verilator simulation: the SoC with the LiteEth MAC (sim PHY model) and the netport CSRs
# (gateware/netport.py), GeckOS with the eth0 driver and the distribution disk; init starts `slipd -i 192.168.0.64 a:eth0` at boot
# (os/arch/litex/lx_lsh.a65, LX_SLIPD; no Xosera here, so its output goes to the null device). The test
# injects an ARP request and ICMP echo requests as a host would and expects the ARP reply and an echo reply with matching ident,
# sequence number, data and valid checksums. Very slow (about 10 minutes to the shell, the 6502 is simulated at kHz speed):
#   RUN_NET_SIM=1 python3 -m pytest -q tests/test_netsim.py
# The first echo request right after the stack started was lost once, so the test retries like ping does.

import os
import subprocess
import sys
import time
import unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.join(ROOT, "tools"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_hostflow import wait_port, spawn, kill

SIM_PORT, SERVER_PORT = 4446, 11236
OUT_DIR = os.path.join(ROOT, "build", "sim_net")
OS_DIR  = os.path.join(ROOT, "build", "os_net")

@unittest.skipUnless(os.environ.get("RUN_NET_SIM") == "1", "slow: RUN_NET_SIM=1")
class TestNetworkSim(unittest.TestCase):
    def test_arp_and_ping(self):
        logs = os.path.join(ROOT, "build", "logs")
        os.makedirs(logs, exist_ok=True)
        env = dict(os.environ)
        sim = server = None
        try:
            # the simulation SoC with the MAC first (it writes csr.csv), then GeckOS for exactly that CSR map
            subprocess.run([sys.executable, os.path.join(ROOT, "sim", "sim_geckos.py"), "--host-bridge", "--with-ethernet", *os.environ.get("SIM_ETH_ARGS", "").split(), "--generate-only",
                            "--output-dir", OUT_DIR], check=True, capture_output=True, timeout=1800)
            subprocess.run(["make", "-C", os.path.join(ROOT, "os"), "OUT=" + OS_DIR, "CSR_CSV=" + os.path.join(OUT_DIR, "csr.csv")],
                           check=True, capture_output=True, timeout=900)
            self.assertTrue(os.path.exists(os.path.join(OS_DIR, "bin", "slipd")), "the build has no network programs (no MAC in csr.csv?)")
            sim = spawn([sys.executable, os.path.join(ROOT, "sim", "sim_geckos.py"), "--host-bridge", "--with-ethernet", *os.environ.get("SIM_ETH_ARGS", "").split(), "--tcp-port", str(SIM_PORT),
                         "--output-dir", OUT_DIR], os.path.join(logs, "netsim_sim.log"))
            self.assertTrue(wait_port(SIM_PORT, 900), "the simulation did not open its UARTBone port")
            server = spawn(["litex_server", "--uart", "--uart-port", f"socket://127.0.0.1:{SIM_PORT}", "--uart-baudrate", "1000000",
                            "--bind-port", str(SERVER_PORT)], os.path.join(logs, "netsim_server.log"))
            self.assertTrue(wait_port(SERVER_PORT, 60), "litex_server did not start")
            csv = os.path.join(OUT_DIR, "csr.csv")
            args = open(os.path.join(OS_DIR, "gecko.load")).read().split()
            r = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "load6502.py"), "--csr-csv", csv, "--port", str(SERVER_PORT), *args],
                               capture_output=True, text=True, timeout=1800)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

            from litex.tools.litex_client import RemoteClient
            from xover import Console
            import nettest
            bus = RemoteClient(port=SERVER_PORT, csr_csv=csv)
            bus.open()
            try:
                con, port = Console(bus), nettest.NetPort(bus)

                def wait_text(marker, timeout):
                    end = time.time() + timeout
                    while time.time() < end:
                        con.poll()
                        if marker in con.text:
                            return True
                        time.sleep(1)
                    return False

                self.assertTrue(wait_text("# ok!", 1800), "no shell: " + repr(con.text[-200:]))
                time.sleep(60)                                       # init starts slipd after the shell
                con.text = ""
                for ch in "ps\r":
                    con.send(ch)
                    time.sleep(0.3)
                self.assertTrue(wait_text("slipd", 300), "slipd is not running: " + repr(con.text[-300:]))

                port.send(nettest.arp_request())
                fr = port.recv_wait(900, lambda f: f["kind"] == "arp" and f.get("op") == 2)
                self.assertIsNotNone(fr, "no ARP reply")
                arp = nettest.parse_frame(fr)
                self.assertEqual(arp["spa"], nettest.SoC_IP)
                self.assertEqual(arp["sha"], nettest.SoC_MAC)

                reply = None
                for seq in range(1, 6):                              # like ping: one request per try
                    port.send(nettest.icmp_frame(ident=0x4321, seq=seq))
                    fr = port.recv_wait(300, lambda f: f["kind"] == "icmp")
                    if fr:
                        reply = nettest.parse_frame(fr)
                        break
                self.assertIsNotNone(reply, "no echo reply to 5 requests")
                self.assertEqual((reply["icmp_type"], reply["icmp_code"]), (0, 0))
                self.assertEqual((reply["ident"], reply["seq"], reply["data"]), (0x4321, seq, b"geckos"))
                self.assertTrue(reply["ip_ok"] and reply["icmp_ok"], "bad checksums")
                self.assertEqual((reply["ip_src"], reply["ip_dst"]), (nettest.SoC_IP, nettest.HOST_IP))
                print("echo reply after %d request(s)" % seq)

                # telnet: slipd starts tlogin through a second thread and forkto (the stack split in kernel/kenv.a65 and the slipd
                # forkto patch, os/arch/litex/sysapps/slipd/rsh-forkto.patch); the login prompt must arrive
                sport, iss = 40023, 0x1000
                port.send(nettest.tcp_frame(sport, 23, iss, 0, 0x02, options=nettest.LINUX_SYN_OPTIONS))
                fr = port.recv_wait(900, lambda f: f["kind"] == "tcp" and f["dport"] == sport and f["flags"] & 0x12 == 0x12)
                self.assertIsNotNone(fr, "no SYN-ACK from port 23")
                synack = nettest.parse_frame(fr)
                self.assertEqual(synack["ack"], iss + 1)
                self.assertTrue(synack["tcp_ok"], "bad TCP checksum")
                rcv = synack["seq"] + 1
                port.send(nettest.tcp_frame(sport, 23, iss + 1, rcv, 0x10))
                text, end = b"", time.time() + 1800
                while b"login:" not in text and time.time() < end:
                    fr = port.recv_wait(300, lambda f: f["kind"] == "tcp" and f["dport"] == sport)
                    if fr is None:
                        break
                    seg = nettest.parse_frame(fr)
                    if seg["data"] and seg["seq"] == rcv:
                        text += seg["data"]
                        rcv += len(seg["data"])
                        port.send(nettest.tcp_frame(sport, 23, iss + 1, rcv, 0x10))
                self.assertIn(b"login:", text, "no login prompt over telnet: %r" % text[-200:])
                port.send(nettest.tcp_frame(sport, 23, iss + 1, rcv, 0x04))      # reset: done
                print("telnet login prompt received")
            finally:
                bus.close()
        finally:
            for p in (server, sim):
                if p:
                    kill(p)

if __name__ == "__main__":
    unittest.main()
