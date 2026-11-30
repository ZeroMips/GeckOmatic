#!/usr/bin/env python3
#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# Receiver of the FPGA's UDP video stream (gateware/udp_video.py, format in tools/udpvideo.py): reassembles the lines into a persistent frame buffer, prints loss and rate statistics once a
# second, and optionally serves the picture as a web page (live view, PNG refreshed by the browser) and/or writes it to a PNG file.
#
#   tools/udpview.py --port 5004 --serve 8790          # then open http://127.0.0.1:8790/
#   tools/udpview.py --port 5004 --save screen.png --seconds 10
#
# The sender starts without configuration: an announce packet (once a second) gives width and height; until it arrives the default 640x480 is used.

import argparse
import http.server
import os
import socket
import struct
import sys
import threading
import time
import zlib

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import udpvideo as uv


def png_rgb(width, height, rgb):
    """RGB888 bytes -> PNG bytes."""
    def chunk(kind, data):
        c = struct.pack(">I", len(data)) + kind + data
        return c + struct.pack(">I", zlib.crc32(kind + data) & 0xffffffff)
    raw = b"".join(b"\x00" + rgb[y * width * 3:(y + 1) * width * 3] for y in range(height))
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(raw, 1)) + chunk(b"IEND", b"")


class Receiver:
    """Owns the reassembler; `run` reads datagrams from a UDP socket until `stop` is set."""
    def __init__(self, width=640, height=480):
        self.lock = threading.Lock()
        self.rep = uv.Reassembler(width, height)
        self.frames_done = 0
        self.stop = threading.Event()
        self.t0 = time.time()
        self.bytes = 0

    def feed(self, datagram):
        with self.lock:
            self.bytes += len(datagram)
            a_before = self.rep.announce
            done = self.rep.feed(datagram)
            a = self.rep.announce
            if a and a is not a_before and (a["width"], a["height"]) != (self.rep.width, self.rep.height) and a["fmt"] == uv.FMT_RGB444_PACKED:
                stats, announce = self.rep.stats, self.rep.announce      # the stream says another size: start a fresh buffer of that size
                self.rep = uv.Reassembler(a["width"], a["height"])
                self.rep.stats, self.rep.announce = stats, announce
            if done:
                self.frames_done += 1
            return done

    def png(self):
        with self.lock:
            return png_rgb(self.rep.width, self.rep.height, self.rep.rgb888())

    def stats(self):
        with self.lock:
            s = dict(self.rep.stats)
            s.update(frames_done=self.frames_done, seconds=time.time() - self.t0, bytes=self.bytes)
            return s

    def run(self, sock):
        sock.settimeout(0.2)
        while not self.stop.is_set():
            try:
                data, _ = sock.recvfrom(4096)
            except socket.timeout:
                continue
            except OSError:
                break
            self.feed(data)


PAGE = b"""<!doctype html><meta charset=utf-8><title>GeckOS UDP video</title>
<style>body{background:#111;color:#ddd;font:14px sans-serif;margin:1em}img{image-rendering:pixelated;max-width:100%;border:1px solid #444}</style>
<h3>GeckOS UDP video</h3><img id=i src=/frame.png><pre id=s></pre>
<script>
async function tick(){ try{ const r = await fetch('/stats'); document.getElementById('s').textContent = await r.text(); }catch(e){}
 document.getElementById('i').src = '/frame.png?' + Date.now(); }
setInterval(tick, 500);
</script>"""


def make_handler(rx):
    class H(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            path = self.path.split("?")[0]
            if path == "/frame.png":
                body, ctype = rx.png(), "image/png"
            elif path == "/stats":
                s = rx.stats()
                body, ctype = ("\n".join("%-14s %s" % (k, ("%.1f" % v) if isinstance(v, float) else v) for k, v in s.items())).encode(), "text/plain"
            elif path in ("/", "/index.html"):
                body, ctype = PAGE, "text/html"
            else:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
    return H


def main():
    ap = argparse.ArgumentParser(description="Receive the FPGA's UDP video stream.")
    ap.add_argument("--port", type=int, default=5004, help="UDP port to listen on")
    ap.add_argument("--bind", default="0.0.0.0", help="address to listen on for the stream")
    ap.add_argument("--width", type=int, default=640)
    ap.add_argument("--height", type=int, default=480)
    ap.add_argument("--serve", type=int, default=0, help="serve the live picture on this HTTP port (localhost only)")
    ap.add_argument("--save", help="write the picture to this PNG file at the end (and with --every)")
    ap.add_argument("--every", type=float, default=0, help="rewrite --save every n seconds")
    ap.add_argument("--seconds", type=float, default=0, help="stop after n seconds (0: run until Ctrl-C)")
    args = ap.parse_args()

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4 << 20)
    sock.bind((args.bind, args.port))
    rx = Receiver(args.width, args.height)
    threading.Thread(target=rx.run, args=(sock,), daemon=True).start()
    if args.serve:
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", args.serve), make_handler(rx))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        print("live view: http://127.0.0.1:%d/" % args.serve)
    print("listening on %s:%d" % (args.bind, args.port))
    t_end = time.time() + args.seconds if args.seconds else None
    last, last_save, prev = time.time(), time.time(), rx.stats()
    try:
        while t_end is None or time.time() < t_end:
            time.sleep(0.1)
            now = time.time()
            if now - last >= 1.0:
                s = rx.stats()
                dt = now - last
                print("%5.1f fps  %6.0f lines/s  %5.2f Mbit/s  bad %d late %d  refresh %d  announce %s" % (
                    (s["frames_done"] - prev["frames_done"]) / dt, (s["lines"] - prev["lines"]) / dt, (s["bytes"] - prev["bytes"]) * 8 / dt / 1e6,
                    s["bad"], s["late"], s["refresh_lines"], "yes" if rx.rep.announce else "no"), flush=True)
                last, prev = now, s
            if args.save and args.every and now - last_save >= args.every:
                open(args.save, "wb").write(rx.png())
                last_save = now
    except KeyboardInterrupt:
        pass
    rx.stop.set()
    if args.save:
        open(args.save, "wb").write(rx.png())
        print("wrote", args.save)


if __name__ == "__main__":
    main()
