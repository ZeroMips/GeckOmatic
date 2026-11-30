#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# The busscope Screen routes (tools/busscope.py): PNG writer, 0x0RGB -> RGB conversion, grab and frame routes against a fake target.

import os
import struct
import sys
import unittest
import zlib

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "tools"))

import busscope
from busscope import png_rgb, rgb_of_words, route_screen_get, route_screen_post, route_screen_frame, ScreenFrame
from geckos_target import TargetError

def decode_png(png):
    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    pos, idat, ihdr = 8, b"", None
    while pos < len(png):
        n, kind = struct.unpack(">I4s", png[pos:pos + 8])
        data = png[pos + 8:pos + 8 + n]
        assert struct.unpack(">I", png[pos + 8 + n:pos + 12 + n])[0] == zlib.crc32(kind + data) & 0xffffffff
        if kind == b"IHDR":
            ihdr = struct.unpack(">IIBBBBB", data)
        elif kind == b"IDAT":
            idat += data
        pos += 12 + n
    w, h = ihdr[0], ihdr[1]
    raw = zlib.decompress(idat)
    rows = [raw[y * (1 + 3 * w) + 1:(y + 1) * (1 + 3 * w)] for y in range(h)]
    assert all(raw[y * (1 + 3 * w)] == 0 for y in range(h))
    return w, h, b"".join(rows)

W, H, FB = 8, 4, 0x47000000

def frame_words():
    return [((y * 3 + x) * 0x111 & 0xfff) ^ (x << 8) for y in range(H) for x in range(W)]

class FakeLayout:
    def __init__(self, with_scanout=True):
        self.registers = {"scanout_status": 0, "scanout_control": 0, "scanout_frame": 0, "scanout_pixels": 0, "scanout_line_pixels": 0, "scanout_fb_addr": 0} if with_scanout else {}

class FakeTarget:
    def __init__(self, with_scanout=True, complete=True, pixels=W * H):
        self.layout = FakeLayout(with_scanout)
        self.words, self.pixels, self.complete = frame_words(), pixels, complete
        self.done, self.frame, self.reads = False, 0, []

    def csr_write(self, name, value):
        assert name == "scanout_control"
        if value & 2:
            self.done = False
        if value & 1 and self.complete:
            self.done, self.frame = True, self.frame + 1

    def csr_read(self, name):
        return {"scanout_status": 0b010 if self.done else 0, "scanout_frame": self.frame, "scanout_pixels": self.pixels,
                "scanout_line_pixels": W, "scanout_fb_addr": FB}[name]

    def read_bus(self, addr, n):
        self.reads.append((addr, n))
        off = addr - FB
        assert 0 <= off and off + n <= W * H * 2
        return struct.pack("<%dH" % len(self.words), *self.words)[off:off + n]

class App:
    def __init__(self, t):
        self.target = t

class TestScreen(unittest.TestCase):
    def test_conversion_and_png(self):
        # 0x0RGB: a 4-bit value v becomes v * 17
        self.assertEqual(rgb_of_words(struct.pack("<3H", 0x0F00, 0x00F0, 0x0123)), bytes([255, 0, 0, 0, 255, 0, 0x11, 0x22, 0x33]))
        rgb = bytes(range(24))
        self.assertEqual(decode_png(png_rgb(4, 2, rgb)), (4, 2, rgb))

    def test_status_without_scanout(self):
        self.assertEqual(route_screen_get(App(FakeTarget(with_scanout=False)), {}, None), {"available": False})
        with self.assertRaises(TargetError):
            route_screen_frame(App(FakeTarget(with_scanout=False)), {"grab": ["1"]}, None)

    def test_grab_and_frame(self):
        t = FakeTarget()
        st = route_screen_post(App(t), {}, {"action": "grab"})
        self.assertTrue(st["done"] and not st["bad"])
        self.assertEqual((st["width"], st["pixels"], st["frame"]), (W, W * H, 1))
        res = route_screen_frame(App(t), {}, None)
        self.assertIsInstance(res, ScreenFrame)
        w, h, rgb = decode_png(res.png)
        self.assertEqual((w, h), (W, H))
        self.assertEqual(rgb, rgb_of_words(struct.pack("<%dH" % (W * H), *frame_words())))
        self.assertEqual(res.headers["X-Width"], str(W))

    def test_rgb_conversion_equals_the_per_pixel_definition(self):
        import random
        r = random.Random(7)
        raw = bytes(r.getrandbits(8) for _ in range(2 * 3000))                  # includes the unused top nibble of every pixel
        x = [v * 17 for v in range(16)]
        ref = b"".join(bytes((x[(c >> 8) & 15], x[(c >> 4) & 15], x[c & 15])) for c in struct.unpack("<3000H", raw))
        self.assertEqual(rgb_of_words(raw), ref)

    def test_frame_with_grab_and_rowstep(self):
        t = FakeTarget()
        res = route_screen_frame(App(t), {"grab": ["1"], "rowstep": ["2"]}, None)
        w, h, rgb = decode_png(res.png)
        self.assertEqual((w, h), (W, H))                                         # full height: every line read is repeated
        self.assertEqual(t.reads, [(FB, W * 2), (FB + 2 * W * 2, W * 2)])      # lines 0 and 2 only
        full = rgb_of_words(struct.pack("<%dH" % (W * H), *frame_words()))
        row = lambda y: full[y * W * 3:(y + 1) * W * 3]
        self.assertEqual([rgb[y * W * 3:(y + 1) * W * 3] for y in range(H)], [row(0), row(0), row(2), row(2)])
        self.assertEqual(res.headers["X-Height"], str(H))
        self.assertEqual(res.headers["X-Frame"], "1")

    def test_no_frame_yet_and_incomplete_capture(self):
        with self.assertRaises(TargetError):
            route_screen_frame(App(FakeTarget()), {}, None)                      # nothing grabbed
        t = FakeTarget(complete=False)
        orig = busscope.screen_grab
        busscope.screen_grab = lambda tt, timeout=3.0: orig(tt, timeout=0.05)   # the capture never finishes: a clear error, quickly
        try:
            with self.assertRaises(TargetError):
                route_screen_post(App(t), {}, {"action": "grab"})
        finally:
            busscope.screen_grab = orig

    def test_http(self):
        # through the real handler: the PNG route (image/png + frame headers), the JSON status and an error as a 500 with a message
        import json
        import threading
        import urllib.request
        from http.server import ThreadingHTTPServer
        class Source:
            live, target = True, FakeTarget()
        app = busscope.App.__new__(busscope.App)
        app.source, app.lock, app.target = Source(), threading.Lock(), Source.target
        ui = os.path.join(os.path.dirname(busscope.__file__), "busscope_ui.html")
        srv = ThreadingHTTPServer(("127.0.0.1", 0), busscope.make_handler(app, ui))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{srv.server_address[1]}"
        try:
            with urllib.request.urlopen(base + "/api/screen/frame?grab=1") as r:
                self.assertEqual(r.headers["Content-Type"], "image/png")
                self.assertEqual((r.headers["X-Width"], r.headers["X-Height"], r.headers["X-Frame"]), (str(W), str(H), "1"))
                self.assertEqual(decode_png(r.read())[:2], (W, H))
            with urllib.request.urlopen(base + "/api/screen") as r:
                self.assertEqual(json.load(r)["frame"], 1)
            Source.target.layout = FakeLayout(with_scanout=False)
            with self.assertRaises(urllib.error.HTTPError) as cm:
                urllib.request.urlopen(base + "/api/screen/frame?grab=1")
            self.assertEqual(cm.exception.code, 500)
            self.assertIn("no scanout", json.load(cm.exception)["error"])
            with urllib.request.urlopen(base + "/") as r:
                self.assertIn(b'id="sec-screen"', r.read())
        finally:
            srv.shutdown()

    def test_partial_line_is_an_error(self):
        t = FakeTarget(pixels=W * H - 3)
        t.done = True
        with self.assertRaises(TargetError):
            route_screen_frame(App(t), {}, None)

if __name__ == "__main__":
    unittest.main()
