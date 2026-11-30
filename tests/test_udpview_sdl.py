#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# Tests of the SDL viewer (tools/udpview_sdl.py): the packed-to-RGB conversion against the reference, and a smoke run of the window code with SDL's dummy video driver (no display needed).

import os
import random
import socket
import sys
import threading
import time
import unittest

os.environ.setdefault("SDL_VIDEODRIVER", "dummy")
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "tools"))

import udpvideo as uv
import udpview_sdl as view


def sdl_available():
    import ctypes, ctypes.util
    try:
        ctypes.CDLL(ctypes.util.find_library("SDL2") or "libSDL2-2.0.so.0")
        return True
    except OSError:
        return False


class TestConversion(unittest.TestCase):
    def test_packed_to_rgb_matches_the_reference_reassembler(self):
        rng = random.Random(1)
        rep = uv.Reassembler(16, 4)
        for y in range(4):
            rep.feed(uv.pack_packet(0, 1, y, uv.pack_pixels([rng.randrange(4096) for _ in range(16)])))
        self.assertEqual(view.packed_to_rgb(b"".join(rep.lines), 16), rep.rgb888())

    def test_full_size_frame_is_fast_enough_for_60_fps(self):
        packed = bytes(random.Random(2).randrange(256) for _ in range(960)) * 480
        t = time.time()
        for _ in range(10):
            view.packed_to_rgb(packed, 640)
        self.assertLess((time.time() - t) / 10, 0.016)


class TestOverlay(unittest.TestCase):
    def test_glyph_a_is_drawn_where_the_font_says(self):
        w, h, img = view.render_text(["A"], fg=(255, 0, 0), bg=(0, 0, 1), pad=0)
        self.assertEqual((w, h), (8, 16))
        row = lambda r: "".join("#" if img[(r * 8 + x) * 3] == 255 else "." for x in range(8))
        self.assertEqual([row(r) for r in (3, 4, 5, 6, 8)], ["...#....", "..###...", ".##.##..", "##...##.", "#######."])
        self.assertEqual(bytes(img[0:3]), bytes((0, 0, 1)))            # the background

    def test_blit_copies_the_box_and_clips_at_the_frame_edge(self):
        box = view.render_text(["Hi"], pad=1)
        frame = bytearray(32 * 20 * 3)
        view.blit(frame, 32, 20, box, 4, 2)
        self.assertEqual(frame[(2 * 32 + 4) * 3:(2 * 32 + 4) * 3 + 3], bytes(box[2][0:3]))
        view.blit(frame, 32, 20, box, 30, 15)                           # clipped: must not raise or grow the frame
        view.blit(frame, 32, 20, box, 40, 30)                           # completely outside
        self.assertEqual(len(frame), 32 * 20 * 3)

    def test_statistics_text(self):
        stats = dict(lines=28600, frames=60, missing_lines=12, packets=28600, bad=0, late=1, refresh_lines=0, _bytes=27_700_000)
        prev = (dict(lines=0, frames=0, missing_lines=0, packets=0, bad=0, late=0, refresh_lines=0), 0)
        ann = uv.parse_announce(uv.pack_announce(640, 480, 60, 0, 5, uv.MODE_FULL)[8:])
        text = "\n".join(view.overlay_lines(640, 480, stats, prev, 1.0, ann, 60.0))
        self.assertIn("60.0 frames/s", text)
        self.assertIn("28600 lines/s", text)
        self.assertIn("221.6 Mbit/s", text)
        self.assertIn("loss    12 lines in 60 frames (0.042 %)", text)
        self.assertIn("full, refresh 2^5", text)
        dirty = "\n".join(view.overlay_lines(640, 480, stats, prev, 1.0, uv.parse_announce(uv.pack_announce(640, 480, 60, 0, 5, uv.MODE_DIRTY)[8:]), 60.0))
        self.assertIn("n/a in dirty mode", dirty)
        self.assertIn("waiting for the announce", "\n".join(view.overlay_lines(640, 480, stats, prev, 1.0, None, 60.0)))


@unittest.skipUnless(sdl_available(), "libSDL2 not installed")
class TestWindow(unittest.TestCase):
    def test_stream_to_window_with_the_dummy_driver(self):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        stream = view.Stream(sock, 16, 4)
        stream.thread.start()
        sdl = view.Sdl("test", 16, 4)
        try:
            tx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            pic = [[(y * 16 + x) & 0xfff for x in range(16)] for y in range(4)]
            for y, row in enumerate(pic):
                tx.sendto(uv.pack_packet(uv.FLAG_LAST if y == 3 else 0, 1, y, uv.pack_pixels(row)), ("127.0.0.1", port))
            for _ in range(100):
                if stream.snapshot()[3]["lines"] == 4:
                    break
                time.sleep(0.02)
            packed, w, h, stats, _, _ = stream.snapshot()
            self.assertEqual((w, h, stats["lines"]), (16, 4, 4))
            sdl.present(view.packed_to_rgb(packed, w), w, h)
            sdl.title("hello")
            self.assertEqual(list(sdl.events()), [])
            sdl.set_size(32, 8)                                  # a new size: the texture is recreated
            sdl.present(bytes(32 * 8 * 3), 32, 8)
        finally:
            stream.stop.set()
            sdl.close()
            sock.close()


if __name__ == "__main__":
    unittest.main()
