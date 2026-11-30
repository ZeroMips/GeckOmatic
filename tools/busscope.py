#!/usr/bin/env python3
#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# Web UI for the 6502 bus trace (logic analyzer): arm a trigger, fetch the trace buffer, decode and browse it. Talks to the SoC
# through litex_server (UARTBone, Etherbone or PCIe) or replays a saved trace.
#
#   litex_server --uart --uart-port /dev/ttyUSB1 --uart-baudrate 1000000
#   tools/busscope.py --csr-csv build/geckos_step3/csr.csv --labels build/os_hw_mon/lxkernel.lab --port 8780
#   -> http://localhost:8780            (--replay trace.json: no hardware; the UI's Export button writes such a file)
#
# API: GET /api/info, /api/status, /api/trace, /api/export; POST /api/arm {trigger}, /api/stop, /api/load {raw trace}.

import argparse
import json
import os
import sys
import struct
import tempfile
import threading
import time
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "gateware"))

from bus_trace_fmt import WORDS_PER_RECORD, STATE_NAMES, S_IDLE, order
from busdecode import Decoder, load_labels
from geckos_layout import Layout
from geckos_target import Target, TargetError, Symbols

TRIGGER_FIELDS = ("adr_mask", "adr_value", "data_mask", "data_value", "flags_mask", "flags_value", "post_count")

# Trace sources --------------------------------------------------------------------------------------

class HardwareSource:
    """The bustrace CSRs and memory of a live SoC through litex_server."""
    def __init__(self, csr_csv, host, port, label_files=(), disk_block=0x50, bar0=None):
        from litex.tools.litex_client import RemoteClient
        self._conn = (csr_csv, host, port)
        self.layout = Layout(csr_csv)
        self.bus = RemoteClient(host=host, port=port, csr_csv=csr_csv)
        self.bus.open()
        self.origin = self.layout.regions["bustrace"][0]
        self.regs = self.bus.regs
        self.live = True
        self.target = Target(self.bus, self.layout, Symbols(label_files), disk_block=disk_block)
        if bar0:
            if "barwin_page" not in self.layout.registers:
                raise SystemExit("--bar0: this SoC has no BAR0 window (barwin_page): build with PCIe and gateware/bar_window.py")
            from bar0 import Bar0
            self.target.fast = Bar0.open(bar0, self.layout)       # main RAM reads (frame buffer, disk, task memory) through the PCIe BAR
        if "bustrace_arm" in self.layout.registers and self.target.trace_state() == 0:
            self.target.history_on()     # the trace ring records the newest cycles from now on (Debug > Last instructions)

    def reconnect(self):
        """litex_server closes a client after a bus error (a UART timeout, ...): open a new connection and re-point everything at it."""
        from litex.tools.litex_client import RemoteClient
        csr_csv, host, port = self._conn
        try:
            self.bus.close()
        except Exception:
            pass
        self.bus = RemoteClient(host=host, port=port, csr_csv=csr_csv)
        self.bus.open()
        self.regs = self.bus.regs
        self.target.bus, self.target.regs = self.bus, self.bus.regs

    def status(self):
        r = self.regs
        return {"state": r.bustrace_status.read() & 3, "count": r.bustrace_count.read(), "wr_ptr": r.bustrace_wr_ptr.read(),
                "trig_ptr": r.bustrace_trig_ptr.read(), "depth": r.bustrace_depth.read(), "lost": r.bustrace_lost.read(),
                "timestamp": r.bustrace_timestamp.read(), "cpu_status": r.cpu_ctrl_status.read()}

    def arm(self, cfg):
        for name in TRIGGER_FIELDS:
            getattr(self.regs, "bustrace_" + name).write(int(cfg.get(name, 0)))
        # control: halt_on_done = hardware breakpoint (the CPU stops when the capture is done), free_run = ignore the trigger
        self.regs.bustrace_control.write((1 if cfg.get("halt_on_done") else 0) | (2 if cfg.get("free_run") else 0))
        self.regs.bustrace_arm.write(1)

    def stop(self):
        self.regs.bustrace_stop.write(1)

    def raw(self):
        st = self.status()
        nwords = WORDS_PER_RECORD * st["depth"]
        words = []
        for i in range(0, nwords, 256):
            n = min(256, nwords - i)
            got = self.bus.read(self.origin + 4*i, n)
            words += [got] if isinstance(got, int) else list(got)
        return {"words": words, "count": st["count"], "wr_ptr": st["wr_ptr"], "trig_ptr": st["trig_ptr"], "depth": st["depth"],
                "state": st["state"], "lost": st["lost"]}

    def close(self):
        self.bus.close()

class ReplaySource:
    """A saved raw trace (the Export of the UI)."""
    live = False
    def __init__(self, path=None):
        self.data = json.load(open(path)) if path else None
    def load(self, data):
        self.data = data
    def status(self):
        d = self.data or {"count": 0, "wr_ptr": 0, "trig_ptr": 0, "depth": 0, "state": S_IDLE, "lost": 0}
        return {"state": d.get("state", 3), "count": d["count"], "wr_ptr": d["wr_ptr"], "trig_ptr": d["trig_ptr"],
                "depth": d["depth"], "lost": d.get("lost", 0), "timestamp": 0, "cpu_status": None}
    def arm(self, cfg):  raise RuntimeError("replay source: nothing to arm")
    def stop(self):      raise RuntimeError("replay source: nothing to stop")
    def raw(self):       return self.data
    def close(self):     pass

# Application ----------------------------------------------------------------------------------------

class App:
    def __init__(self, source, layout, labels, cmos, eth):
        self.source, self.lock = source, threading.Lock()
        self.decoder = Decoder(layout, labels=labels, cmos=cmos, eth=eth)
        self.last_raw = None
        self.target = getattr(source, "target", None)
        self.console_text = ""
        self.info = {"live": source.live, "cmos": cmos, "labels": len(labels), "csr": layout is not None, "target": self.target is not None}

    def retry(self, fn):
        """Run fn(); after a dropped connection to litex_server reconnect once and run it again."""
        try:
            return fn()
        except (BrokenPipeError, ConnectionError, TimeoutError, OSError) as e:
            if not hasattr(self.source, "reconnect"):
                raise
            self.source.reconnect()
            return fn()

    def trace(self, fetch=True):
        with self.lock:
            if fetch or self.last_raw is None:
                self.last_raw = self.retry(self.source.raw)
            raw = self.last_raw
        if raw is None:
            return {"records": [], "instructions": [], "console": "", "mmu_log": [], "stats": {}, "meta": {}}
        recs = order(raw["words"], raw["count"], raw["wr_ptr"], raw["depth"])
        out = self.decoder.decode(recs)
        for r in out["records"]:
            r.pop("mmu", None)        # the UI replays mmu_log
            r.pop("csr", None)
        # index of the trigger record in the ordered list
        n = len(recs)
        trig = None
        if n and raw["state"] != 1 and (raw["state"] != 0):
            start = (raw["wr_ptr"] - min(raw["count"], raw["depth"])) % raw["depth"]
            trig = (raw["trig_ptr"] - start) % raw["depth"]
            if trig >= n:
                trig = None
        out["instructions"] = [{"pc": i["pc"], "bytes": i["bytes"], "text": i["text"], "sym": i["sym"], "first": i["first"],
                                "ncycles": len(i["cycles"]), "exact": i["exact"]} for i in out["instructions"]]
        out["csr_events"] = out["csr_events"][:2000]
        out["meta"] = {"depth": raw["depth"], "count": raw["count"], "trigger_index": trig, "state": raw["state"], "lost": raw.get("lost", 0)}
        return out

# Target routes (memory, CSRs, ROM, flash, FS, CPU, console) --------------------------------------------

def need_target(app):
    if app.target is None:
        raise TargetError("no live target (replay mode)")
    return app.target

def q1(q, name, default=None):
    v = q.get(name, [default])[0]
    return default if v is None else v

def route_target(app, q, body):
    t = need_target(app)
    return {"cpu": t.cpu_status(), "mmu": t.mmu_map(), "regions": {k: list(v) for k, v in t.layout.regions.items()},
            "rom_base": t.rom_base, "disk_block": t.disk_block, "symbols": len(t.symbols.items)}

def route_mem_get(app, q, body):
    t = need_target(app)
    space, n = q1(q, "space", "cpu"), int(q1(q, "len", "256"), 0)
    addr = t.symbols.resolve(q1(q, "addr", "0"))
    if n < 1 or n > 0x10000:
        raise TargetError("length 1..65536")
    data = t.read(space, addr, n, io=q1(q, "io", "0") == "1")
    labels = {}
    if space == "cpu":
        for a, name in t.symbols.items:
            if addr <= a < addr + n:
                labels[a] = name
    return {"space": space, "addr": addr, "hex": data.hex(), "labels": labels}

def route_mem_post(app, q, body):
    t = need_target(app)
    t.write(body["space"], t.symbols.resolve(str(body["addr"])), bytes.fromhex(body["hex"]), force=bool(body.get("force")))
    return {"ok": True}

def route_csr_get(app, q, body):
    t = need_target(app)
    if "name" in q:
        return {"name": q["name"][0], "value": t.csr_read(q["name"][0])}
    return {"csrs": [{"name": n, "addr": a, "words": w, "mode": m} for n, (a, w, m) in sorted(t.layout.registers.items(), key=lambda kv: kv[1][0])]}

def route_csr_post(app, q, body):
    t = need_target(app)
    t.csr_write(body["name"], int(str(body["value"]), 0))
    return {"ok": True}

def route_rom(app, q, body):
    t = need_target(app)
    mods, _ = t.rom_modules()
    out = {"modules": mods}
    try:
        out["flash"] = t.flash_boot_table()
    except Exception:
        out["flash"] = None
    return out

def route_flash_read(app, q, body):
    t = need_target(app)
    off, n = int(q1(q, "offset", "0"), 0), int(q1(q, "len", "256"), 0)
    return {"hex": t.read("flash", off, n).hex(), "offset": off}

def route_fs_ls(app, q, body):
    t = need_target(app)
    fat = t.fs(q1(q, "src", "ram"))
    return {"path": q1(q, "path", "/"), "entries": fat.ls(q1(q, "path", "/")), "label": fat.label, "free": fat.free_clusters * fat.clus_bytes}

def route_fs_get(app, q, body):
    t = need_target(app)
    return t.fs(q1(q, "src", "ram")).read(q1(q, "path", "/"))        # bytes: sent as a download

def route_fs_put(app, q, raw):
    t = need_target(app)
    path = q1(q, "path", "")
    if not path.startswith("/"):
        raise TargetError("path must start with /")
    with tempfile.NamedTemporaryFile(delete=False) as f:
        f.write(raw)
    try:
        n = t.fs_modify(q1(q, "src", "ram"), ["mcopy", "-o", f.name, "::" + path])
    finally:
        os.unlink(f.name)
    return {"ok": True, "blocks": n}

def route_fs_rm(app, q, body):
    t = need_target(app)
    return {"ok": True, "blocks": t.fs_modify(q1(q, "src", "ram"), ["mdel", "::" + body["path"]])}

def route_fs_mkdir(app, q, body):
    t = need_target(app)
    return {"ok": True, "blocks": t.fs_modify(q1(q, "src", "ram"), ["mmd", "::" + body["path"]])}

def cpu_state(t):
    st = t.cpu_status()
    st["mmu"] = t.mmu_map()
    st["trace_state"] = t.trace_state()
    st["break_hit"] = t.break_hit()
    return st

def route_cpu_get(app, q, body):
    return cpu_state(need_target(app))

def route_cpu_post(app, q, body):
    t = need_target(app)
    act = body.get("action")
    out = {}
    if act == "halt":       t.halt()
    elif act == "resume":   t.resume()
    elif act == "reset":    t.reset()
    elif act == "release":  t.release()
    elif act == "step":
        tr = t.step(int(body.get("count", 1)))
        out["cycles"] = [{k: r[k] for k in ("i", "t", "adr", "we", "data", "region", "text", "io")} for r in tr["records"][-int(body.get("count", 1)):]]
    elif act == "break":
        t.breakpoint(t.symbols.resolve(str(body["addr"])), body.get("kind", "x"))
    elif act == "where":
        instrs, tr = t.where(int(body.get("count", 12)))
        out["instructions"] = [{"pc": i["pc"], "bytes": i["bytes"], "text": i["text"], "sym": i["sym"], "exact": i["exact"]} for i in instrs]
        out["cycles"] = len(tr["records"])
    else:
        raise TargetError(f"unknown cpu action {act!r}")
    out["state"] = cpu_state(t)
    return out

def route_console_get(app, q, body):
    t = need_target(app)
    new = t.console().poll()
    app.console_text = (app.console_text + new)[-20000:]
    return {"new": new, "text": app.console_text}

def route_console_post(app, q, body):
    t = need_target(app)
    t.console().send(body["text"])
    return {"ok": True}

def route_symbols(app, q, body):
    t = need_target(app)
    return {"symbols": [{"addr": a, "name": n} for a, n in t.symbols.search(q1(q, "q", ""))]}

# HTTP -----------------------------------------------------------------------------------------------

# Screen (Xosera scanout capture, gateware/scanout_capture.py) -----------------------------------------------

def png_rgb(width, height, rgb):
    """PNG (8-bit RGB, no filter) of `rgb` (width*height*3 bytes), without any imaging library."""
    def chunk(kind, data):
        c = kind + data
        return struct.pack(">I", len(data)) + c + struct.pack(">I", zlib.crc32(c) & 0xffffffff)
    rows = b"".join(b"\0" + rgb[y*width*3:(y + 1)*width*3] for y in range(height))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows, 6)) + chunk(b"IEND", b""))

# 0x0RGB little-endian 16-bit pixels -> 8-bit RGB (a 4-bit value v becomes v * 17). The high byte of a pixel holds R in its low nibble, the low byte
# holds G (high nibble) and B (low nibble): three byte translations and three strided stores, all in C (a per-pixel Python loop took 0.3-0.6 s per
# frame on the Futro's GX-222GC).
_TAB_R = bytes((v & 15) * 17 for v in range(256))
_TAB_G = bytes((v >> 4) * 17 for v in range(256))
_TAB_B = bytes((v & 15) * 17 for v in range(256))

def rgb_of_words(raw):
    raw = raw[:len(raw) & ~1]
    n = len(raw) // 2
    out = bytearray(3 * n)
    out[0::3] = raw[1::2].translate(_TAB_R)
    out[1::3] = raw[0::2].translate(_TAB_G)
    out[2::3] = raw[0::2].translate(_TAB_B)
    return bytes(out)

def screen_status(t):
    """Scanout capture state, or {"available": False} if the SoC has none."""
    if "scanout_status" not in t.layout.registers:
        return {"available": False}
    st = t.csr_read("scanout_status")
    return {"available": True, "busy": bool(st & 1), "done": bool(st & 2), "bad": bool(st & 4), "frame": t.csr_read("scanout_frame"),
            "pixels": t.csr_read("scanout_pixels"), "width": t.csr_read("scanout_line_pixels"), "fb_addr": t.csr_read("scanout_fb_addr")}

def screen_grab(t, timeout=3.0):
    """Clears, grabs one frame and waits for it. Returns the status; raises if the capture does not finish."""
    if "scanout_control" not in t.layout.registers:
        raise TargetError("this SoC has no scanout capture")
    t.csr_write("scanout_control", 2)
    t.csr_write("scanout_control", 1)
    end = time.time() + timeout
    while time.time() < end:
        st = screen_status(t)
        if st["done"]:
            return st
        time.sleep(0.01)
    raise TargetError("scanout capture did not finish (is Xosera running? no frame start seen)")

def screen_read(t, st, rowstep=1):
    """Reads the captured frame: (width, height, png bytes). rowstep > 1 reads every n-th line only (faster over a slow link) and repeats it
    n times, so the picture has its full height (only coarser)."""
    width = st["width"] or 640
    height = (st["pixels"] // width) if st["pixels"] else 480
    if st["pixels"] and st["pixels"] % width:
        raise TargetError(f"captured {st['pixels']} pixels with a first line of {width}: not a whole number of lines")
    lines = []
    for y in range(0, height, rowstep):
        line = rgb_of_words(t.read_bus(st["fb_addr"] + y*width*2, width*2))
        lines.extend([line] * min(rowstep, height - y))    # each line read stands for `rowstep` lines: the picture keeps its true height
    return width, len(lines), png_rgb(width, len(lines), b"".join(lines))

def route_screen_get(app, q, body):
    return screen_status(need_target(app))

def route_screen_post(app, q, body):
    t = need_target(app)
    act = body.get("action", "grab")
    if act == "clear":
        t.csr_write("scanout_control", 2)
        return screen_status(t)
    if act == "grab":
        return screen_grab(t)
    raise TargetError("action: grab or clear")

def route_screen_frame(app, q, body):
    """PNG of the frame; with grab=1 a new frame is captured first. Returns (headers, png) through app-level handling."""
    t = need_target(app)
    st = screen_grab(t) if q1(q, "grab", "0") == "1" else screen_status(t)
    if not st["available"]:
        raise TargetError("this SoC has no scanout capture")
    if not st["done"]:
        raise TargetError("no captured frame yet (grab first)")
    w, h, png = screen_read(t, st, int(q1(q, "rowstep", "1")))
    return ScreenFrame(png, {"X-Frame": str(st["frame"]), "X-Bad": "1" if st["bad"] else "0", "X-Width": str(w), "X-Height": str(h)})

class ScreenFrame:
    def __init__(self, png, headers):
        self.png, self.headers = png, headers

GET_ROUTES = {"/api/target": route_target, "/api/mem": route_mem_get, "/api/csr": route_csr_get, "/api/rom": route_rom,
              "/api/flash/read": route_flash_read, "/api/fs/ls": route_fs_ls, "/api/fs/get": route_fs_get, "/api/cpu": route_cpu_get,
              "/api/console": route_console_get, "/api/symbols": route_symbols, "/api/screen": route_screen_get,
              "/api/screen/frame": route_screen_frame}
POST_ROUTES = {"/api/mem": route_mem_post, "/api/csr": route_csr_post, "/api/fs/put": route_fs_put, "/api/fs/rm": route_fs_rm,
               "/api/fs/mkdir": route_fs_mkdir, "/api/cpu": route_cpu_post, "/api/console": route_console_post,
               "/api/screen": route_screen_post}

def make_handler(app, ui_path):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def send(self, code, body, ctype="application/json", headers=None):
            if not isinstance(body, bytes):
                body = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def raw_body(self):
            return self.rfile.read(int(self.headers.get("Content-Length", 0)))

        def body_json(self):
            return json.loads(self.raw_body() or b"{}")

        def target_call(self, fn, q, body):
            with app.lock:                       # one bus access at a time (litex_server is a single request/response stream)
                return app.retry(lambda: fn(app, q, body))

        def do_GET(self):
            u = urlparse(self.path)
            path, q = u.path, parse_qs(u.query)
            try:
                if path in ("/", "/index.html"):
                    self.send(200, open(ui_path, "rb").read(), "text/html; charset=utf-8")
                elif path == "/api/info":
                    self.send(200, app.info)
                elif path == "/api/status":
                    with app.lock:
                        st = app.retry(app.source.status)
                    st["state_name"] = STATE_NAMES[st["state"]]
                    self.send(200, st)
                elif path == "/api/trace":
                    self.send(200, app.trace(fetch="nofetch" not in q))
                elif path == "/api/export":
                    with app.lock:
                        raw = app.source.raw() if app.last_raw is None else app.last_raw
                    self.send(200, raw)
                elif path in GET_ROUTES:
                    fn = GET_ROUTES[path]
                    res = self.target_call(fn, q, None)
                    if isinstance(res, ScreenFrame):
                        self.send(200, res.png, "image/png", res.headers)
                    elif isinstance(res, bytes):                   # file download
                        name = os.path.basename(q1(q, "path", "file")) or "file"
                        self.send(200, res, "application/octet-stream", {"Content-Disposition": f'attachment; filename="{name}"'})
                    else:
                        self.send(200, res)
                elif path == "/api/rom/get":
                    data = self.target_call(lambda a, qq, b: need_target(a).rom_module_data(q1(qq, "name", "")), q, None)
                    self.send(200, data, "application/octet-stream", {"Content-Disposition": f'attachment; filename="{q1(q, "name")}.bin"'})
                else:
                    self.send(404, {"error": "not found"})
            except Exception as e:                       # report to the UI, keep serving
                self.send(500, {"error": f"{type(e).__name__}: {e}"})

        def do_POST(self):
            u = urlparse(self.path)
            path, q = u.path, parse_qs(u.query)
            try:
                if path == "/api/arm":
                    with app.lock:
                        app.source.arm(self.body_json())
                    self.send(200, {"ok": True})
                elif path == "/api/stop":
                    with app.lock:
                        app.source.stop()
                    self.send(200, {"ok": True})
                elif path == "/api/load":
                    data = self.body_json()
                    if not hasattr(app.source, "load"):
                        raise RuntimeError("loading a trace needs --replay (no hardware source)")
                    with app.lock:
                        app.source.load(data)
                        app.last_raw = data
                    self.send(200, {"ok": True})
                elif path in POST_ROUTES:
                    fn = POST_ROUTES[path]
                    body = self.raw_body() if fn is route_fs_put else json.loads(self.raw_body() or b"{}")
                    self.send(200, self.target_call(fn, q, body))
                else:
                    self.send(404, {"error": "not found"})
            except Exception as e:
                self.send(500, {"error": f"{type(e).__name__}: {e}"})
    return Handler

def main():
    p = argparse.ArgumentParser(description="Web UI for the 6502 bus trace.")
    p.add_argument("--csr-csv", help="csr.csv of the gateware (register names, trace address); required for a live source")
    p.add_argument("--host", default="localhost", help="litex_server host")
    p.add_argument("--server-port", type=int, default=1234, help="litex_server port")
    p.add_argument("--replay", nargs="?", const="", default=None, help="Replay a saved trace (JSON) instead of a live SoC; without a file: start empty, load one in the UI")
    p.add_argument("--labels", action="append", default=[], help="xa label file (.lab) for code symbols (repeatable)")
    p.add_argument("--disk-block", type=lambda x: int(x, 0), default=0x50, help="4 KB block of the FAT disk image in physical memory")
    p.add_argument("--cmos", action="store_true", help="Decode the W65C02S opcodes (the real CPU)")
    p.add_argument("--eth", action="store_true", help="Physical blocks $EE-$EF are the Ethernet packet buffers")
    p.add_argument("--port", type=int, default=8780, help="HTTP port of the UI")
    p.add_argument("--bind", default="127.0.0.1")
    p.add_argument("--bar0", metavar="BDF", help="PCI address of the card (01:00.0): read the main RAM through the BAR0 window (needs root on the machine with the card)")
    args = p.parse_args()

    layout = Layout(args.csr_csv) if args.csr_csv else None
    labels = []
    for f in args.labels:
        labels += load_labels(f)
    if args.replay is not None:
        source = ReplaySource(args.replay or None)
    else:
        if layout is None:
            p.error("a live source needs --csr-csv")
        source = HardwareSource(args.csr_csv, args.host, args.server_port, args.labels, args.disk_block, args.bar0)
    app = App(source, layout, labels, args.cmos, args.eth)
    server = ThreadingHTTPServer((args.bind, args.port), make_handler(app, os.path.join(HERE, "busscope_ui.html")))
    print(f"busscope: http://{args.bind}:{args.port}  ({'live' if source.live else 'replay'}, {len(labels)} labels)", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        source.close()

if __name__ == "__main__":
    main()
