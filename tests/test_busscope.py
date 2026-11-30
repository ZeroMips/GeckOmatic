#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# The web UI server (tools/busscope.py) on a replayed trace: API, decoding through HTTP, loading a trace.

import json
import os
import sys
import threading
import unittest
import urllib.request
from http.server import ThreadingHTTPServer

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.join(ROOT, "tools"))
sys.path.insert(0, os.path.join(ROOT, "gateware"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from busscope import App, ReplaySource, make_handler
from bus_trace_fmt import pack
from test_busdecode import program, layout

def raw_trace(recs, depth=64, trig=9):
    words = []
    for r in recs:
        words += pack(r["ts"], r["adr"], r["data"], r["we"], r["sync"], r["irq"], r["nmi"], r["rst"], r["io"], r["phys"], r["dt"])
    words += [0] * (3*depth - len(words))
    return {"words": words, "count": len(recs), "wr_ptr": len(recs) % depth, "trig_ptr": trig, "depth": depth, "state": 3, "lost": 0}

class TestServer(unittest.TestCase):
    def setUp(self):
        self.app = App(ReplaySource(), layout(), [], False, False)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(self.app, os.path.join(ROOT, "tools", "busscope_ui.html")))
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()

    def get(self, path):
        return json.load(urllib.request.urlopen(self.base + path))

    def post(self, path, obj):
        req = urllib.request.Request(self.base + path, json.dumps(obj).encode(), {"Content-Type": "application/json"})
        return json.load(urllib.request.urlopen(req))

    def test_empty_then_load_and_decode(self):
        self.assertEqual(self.get("/api/status")["count"], 0)
        self.assertEqual(self.get("/api/trace")["records"], [])
        self.assertEqual(self.post("/api/load", raw_trace(program(False))), {"ok": True})
        st = self.get("/api/status")
        self.assertEqual((st["count"], st["state_name"]), (30, "done"))
        t = self.get("/api/trace")
        self.assertEqual(len(t["records"]), 30)
        self.assertEqual(t["console"], "H")
        self.assertEqual(t["meta"]["trigger_index"], 9)
        self.assertEqual([i["text"] for i in t["instructions"]][:3], ["LDX #$00", "LDA $F100,X", "BEQ $F011"])
        self.assertNotIn("mmu", t["records"][0])
        # export gives back the raw trace
        self.assertEqual(self.get("/api/export")["count"], 30)

    def test_ring_order_through_the_api(self):
        recs = program(False)
        depth = 16                                              # the ring holds only the newest 16 records
        words, wr = [0] * (3*depth), 0
        for r in recs:
            w = pack(r["ts"], r["adr"], r["data"], r["we"], r["sync"], r["irq"], r["nmi"], r["rst"], r["io"], r["phys"], r["dt"])
            words[3*wr:3*wr + 3] = w
            wr = (wr + 1) % depth
        self.post("/api/load", {"words": words, "count": depth, "wr_ptr": wr, "trig_ptr": 3, "depth": depth, "state": 3, "lost": 0})
        t = self.get("/api/trace")
        self.assertEqual([r["adr"] for r in t["records"]], [r["adr"] for r in recs[-16:]])   # oldest first
        self.assertEqual(t["meta"]["trigger_index"], (3 - wr) % depth)

    def test_replay_cannot_arm_and_ui_is_served(self):
        with self.assertRaises(urllib.error.HTTPError):
            self.post("/api/arm", {})
        html = urllib.request.urlopen(self.base + "/").read().decode()
        self.assertIn("GeckOS Target Console", html)

if __name__ == "__main__":
    unittest.main()


# The target routes (memory, CSRs, ROM, FS, CPU) on a fake bus ---------------------------------------------------------

from test_geckos_target import mk, FakeBus, layout as target_layout, ROM, DISK
from geckos_target import Target, Symbols

class FakeLive:
    """Just enough of HardwareSource for App: a live source with a Target on a fake bus."""
    live = True
    def __init__(self, target):
        self.target = target
    def status(self):
        return {"state": 0, "count": 0, "wr_ptr": 0, "trig_ptr": 0, "depth": 0, "lost": 0, "timestamp": 0, "cpu_status": 0}
    def raw(self):
        return None
    def close(self):
        pass

class TestTargetRoutes(unittest.TestCase):
    def setUp(self):
        self.t = mk()
        self.app = App(FakeLive(self.t), target_layout(), [], False, False)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(self.app, os.path.join(ROOT, "tools", "busscope_ui.html")))
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()

    def get(self, path):
        return json.load(urllib.request.urlopen(self.base + path))

    def post(self, path, obj, raw=None):
        req = urllib.request.Request(self.base + path, raw if raw is not None else json.dumps(obj).encode(), {"Content-Type": "application/json"})
        return json.load(urllib.request.urlopen(req))

    def error(self, fn, *a):
        try:
            fn(*a)
        except urllib.error.HTTPError as e:
            return json.load(e)["error"]
        self.fail("expected an HTTP error")

    def test_memory_cpu_and_csr(self):
        self.assertTrue(self.get("/api/target")["cpu"]["running"])                   # the fake starts with control = 0: not in reset, not halted
        self.post("/api/cpu", {"action": "halt"})
        self.assertTrue(self.get("/api/cpu")["halt"])
        self.post("/api/mem", {"space": "phys", "addr": "0x100", "hex": "48454c4c4f"})
        r = self.get("/api/mem?space=phys&addr=0x100&len=8")
        self.assertEqual(r["hex"][:10], "48454c4c4f")
        self.assertEqual(self.get("/api/mem?space=bus&addr=0x01000100&len=5")["hex"], "48454c4c4f")
        self.t.regs.uart_rxtx.value = 0x48
        self.assertEqual(self.get("/api/csr?name=uart_rxtx")["value"], 0x48)
        self.post("/api/csr", {"name": "uart_rxtx", "value": "0x41"})
        self.assertIn("csrs", self.get("/api/csr"))
        out = self.post("/api/cpu", {"action": "break", "addr": "0xF123", "kind": "x"})
        self.assertIn("state", out)
        self.assertEqual(self.t.regs.bustrace_adr_value.value, 0xF123)
        self.post("/api/cpu", {"action": "resume"})
        self.assertEqual(self.t.regs.bustrace_control.value, 2)        # resume: the breakpoint halt is off, the history ring is back on

    def test_write_while_running_is_refused(self):
        self.t.regs.cpu_ctrl_control.value = 0
        msg = self.error(self.post, "/api/mem", {"space": "phys", "addr": "0x100", "hex": "00"})
        self.assertIn("halt", msg)
        self.post("/api/mem", {"space": "phys", "addr": "0x100", "hex": "00", "force": True})

    @unittest.skipUnless(os.path.exists(ROM), "no built ROM")
    def test_rom_modules_and_download(self):
        self.t.regs.cpu_ctrl_control.value = 2
        self.t.write("phys", 0x8000, open(ROM, "rb").read())
        mods = self.get("/api/rom")["modules"]
        self.assertEqual([m["name"] for m in mods], ["devices", "init", "fsdev", "mon"])
        data = urllib.request.urlopen(self.base + "/api/rom/get?name=init").read()
        self.assertEqual(data, self.t.rom_module_data("init"))
        self.assertIn("no ROM module", self.error(lambda: urllib.request.urlopen(self.base + "/api/rom/get?name=zz")))

    @unittest.skipUnless(os.path.exists(DISK), "no built disk image")
    def test_filesystem_browse_and_download(self):
        raw = open(DISK, "rb").read()
        self.t.regs.cpu_ctrl_control.value = 2
        self.t.write("phys", 0x50000, raw)
        r = self.get("/api/fs/ls?src=ram&path=/")
        names = [e["name"] for e in r["entries"]]
        self.assertIn("LSH", names)
        self.assertGreater(r["free"], 100000)
        body = urllib.request.urlopen(self.base + "/api/fs/get?src=ram&path=/LSH").read()
        self.assertEqual(body, open(os.path.join(ROOT, "build", "os_sim", "bin", "lsh"), "rb").read())
        self.assertIn("no such file", self.error(self.get, "/api/fs/ls?src=ram&path=/NOSUCH"))

if __name__ == "__main__":
    unittest.main()
