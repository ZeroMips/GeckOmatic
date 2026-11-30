#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# Test of the UDP video viewer (tools/udpview.py): packets over a real UDP socket on localhost end up in the picture, the PNG is valid, the web page and the stats are served.

import os
import random
import socket
import struct
import sys
import threading
import time
import unittest
import urllib.request
import zlib
import http.server

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "tools"))

import udpvideo as uv
import udpview


def decode_png(data):
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    pos, chunks = 8, {}
    while pos < len(data):
        n, kind = struct.unpack(">I4s", data[pos:pos + 8])
        chunks[kind] = data[pos + 8:pos + 8 + n]
        assert struct.unpack(">I", data[pos + 8 + n:pos + 12 + n])[0] == zlib.crc32(kind + chunks[kind]) & 0xffffffff
        pos += 12 + n
    w, h = struct.unpack(">II", chunks[b"IHDR"][:8])
    raw = zlib.decompress(chunks[b"IDAT"])
    rows = [raw[y * (w * 3 + 1) + 1:(y + 1) * (w * 3 + 1)] for y in range(h)]
    return w, h, rows


class TestViewer(unittest.TestCase):
    W, H = 16, 4

    def test_stream_over_udp_to_png_and_web(self):
        rng = random.Random(1)
        pic = [[rng.randrange(4096) for _ in range(self.W)] for _ in range(self.H)]
        rx = udpview.Receiver(self.W, self.H)
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        threading.Thread(target=rx.run, args=(sock,), daemon=True).start()
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), udpview.make_handler(rx))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            tx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            tx.sendto(uv.pack_announce(self.W, self.H, 60), ("127.0.0.1", port))
            for y, row in enumerate(pic):
                tx.sendto(uv.pack_packet(uv.FLAG_LAST if y == self.H - 1 else 0, 5, y, uv.pack_pixels(row)), ("127.0.0.1", port))
            tx.sendto(b"garbage", ("127.0.0.1", port))
            for _ in range(100):
                if rx.stats()["frames_done"] == 1 and rx.stats()["bad"] == 1:
                    break
                time.sleep(0.02)
            self.assertEqual(rx.stats()["frames_done"], 1)
            self.assertEqual(rx.stats()["bad"], 1)
            w, h, rows = decode_png(rx.png())
            self.assertEqual((w, h), (self.W, self.H))
            for y in range(self.H):
                want = bytearray()
                for p in pic[y]:
                    want += bytes([((p >> 8) & 15) * 17, ((p >> 4) & 15) * 17, (p & 15) * 17])
                self.assertEqual(rows[y], bytes(want))
            base = "http://127.0.0.1:%d" % srv.server_address[1]
            self.assertIn(b"GeckOS UDP video", urllib.request.urlopen(base + "/").read())
            self.assertEqual(urllib.request.urlopen(base + "/frame.png").read()[:8], b"\x89PNG\r\n\x1a\n")
            self.assertIn(b"frames_done", urllib.request.urlopen(base + "/stats").read())
        finally:
            rx.stop.set()
            srv.shutdown()
            sock.close()

    def test_an_announce_with_another_size_resizes_the_buffer(self):
        rx = udpview.Receiver(16, 4)
        rx.feed(uv.pack_announce(32, 6, 60))
        self.assertEqual((rx.rep.width, rx.rep.height), (32, 6))
        self.assertEqual(rx.rep.stats["announces"], 1)


if __name__ == "__main__":
    unittest.main()
