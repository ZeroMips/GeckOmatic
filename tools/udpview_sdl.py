#!/usr/bin/env python3
#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# Small SDL window for the FPGA's UDP video stream (gateware/udp_video.py, format in tools/udpvideo.py). Python standard library only: SDL2 is used through ctypes
# (libSDL2-2.0.so.0, `apt install libsdl2-2.0-0`), the lines are reassembled by udpvideo.Reassembler in a receiver thread and the picture is presented at the monitor's refresh rate.
#
#   tools/udpview_sdl.py --port 5004
#
# Keys: Esc / q quit, f fullscreen on/off, i statistics overlay on/off, s save screen.png, space pause. The window is resizable (nearest-neighbour scaling, 640x480 by default; the announce packet sets the size).
# The overlay (and the title) show, once a second: frames/s, lines/s, Mbit/s of UDP payload, the lines lost per frame in full mode, bad/late/refresh packets and what the announce packet says.

import argparse
import ctypes
import ctypes.util
import os
import socket
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import udpvideo as uv
from udpview import png_rgb

SDL_INIT_VIDEO = 0x20
SDL_WINDOW_RESIZABLE = 0x20
SDL_WINDOW_FULLSCREEN_DESKTOP = 0x1001
SDL_RENDERER_ACCELERATED = 0x2
SDL_RENDERER_PRESENTVSYNC = 0x4
SDL_TEXTUREACCESS_STREAMING = 1
SDL_PIXELFORMAT_RGB24 = 0x17101803
SDL_QUIT, SDL_KEYDOWN = 0x100, 0x300
SDLK_ESCAPE, SDLK_q, SDLK_f, SDLK_s, SDLK_i, SDLK_SPACE = 27, ord("q"), ord("f"), ord("s"), ord("i"), ord(" ")

_HI17 = bytes((b >> 4) * 17 for b in range(256))      # high nibble repeated: 0xA -> 0xAA
_LO17 = bytes((b & 15) * 17 for b in range(256))


def packed_to_rgb(packed, width):
    """The packed lines (3 bytes per 2 pixels: R0G0 B0R1 G1B1, all lines joined) -> RGB888 bytes, at C speed (slices, translate and strided assignment, no loops over pixels)."""
    b0, b1, b2 = packed[0::3], packed[1::3], packed[2::3]
    out = bytearray(len(b0) * 6)
    out[0::6] = b0.translate(_HI17)       # R0
    out[1::6] = b0.translate(_LO17)       # G0
    out[2::6] = b1.translate(_HI17)       # B0
    out[3::6] = b1.translate(_LO17)       # R1
    out[4::6] = b2.translate(_HI17)       # G1
    out[5::6] = b2.translate(_LO17)       # B1
    return out


# The 8x16 glyphs of ASCII 0x20-0x7e (the standard VGA BIOS font, from Xosera's rtl/tilesets/font_vga_8x16w.mem), 16 bytes each, one row per byte, bit 7 = leftmost pixel.
FONT_HEX = (
    "00000000000000000000000000000000000000183c3c3c18180018180000000000006666662400000000000000000000"
    "0000006c6cfe6c6c6cfe6c6c000000000018187cc6c2c07c0686c67c181800000000000000c2c60c183066c600000000"
    "000000386c6c3876dccccc7600000000000030303060000000000000000000000000000c183030303030180c00000000"
    "00000030180c0c0c0c0c1830000000000000000000663cff3c66000000000000000000000018187e1818000000000000"
    "0000000000000000001818183000000000000000000000fe000000000000000000000000000000000000181800000000"
    "00000002060c183060c08000000000000000007cc6cedef6e6c6c67c0000000000000018387818181818187e00000000"
    "0000007cc6060c183060c6fe000000000000007cc606063c0606c67c000000000000000c1c3c6cccfe0c0c1e00000000"
    "000000fec0c0c0fc0606c67c000000000000003860c0c0fcc6c6c67c00000000000000fec6060c183030303000000000"
    "0000007cc6c6c67cc6c6c67c000000000000007cc6c6c67e06060c780000000000000000181800000018180000000000"
    "00000000181800000018183000000000000000060c18306030180c06000000000000000000007e00007e000000000000"
    "0000006030180c060c183060000000000000007cc6c60c1818001818000000000000007cc6c6dedededcc07c00000000"
    "00000010386cc6c6fec6c6c600000000000000fc6666667c666666fc000000000000003c66c2c0c0c0c2663c00000000"
    "000000f86c66666666666cf800000000000000fe66626878686266fe00000000000000fe66626878686060f000000000"
    "0000003c66c2c0c0dec6663a00000000000000c6c6c6c6fec6c6c6c6000000000000003c181818181818183c00000000"
    "0000001e0c0c0c0c0ccccc7800000000000000e6666c6c786c6c66e600000000000000f060606060606266fe00000000"
    "000000c6eefefed6c6c6c6c600000000000000c6e6f6fedecec6c6c600000000000000386cc6c6c6c6c66c3800000000"
    "000000fc6666667c606060f0000000000000007cc6c6c6c6d6de7c0c0e000000000000fc6666667c6c6666e600000000"
    "0000007cc6c660380cc6c67c000000000000007e7e5a18181818183c00000000000000c6c6c6c6c6c6c6c67c00000000"
    "000000c6c6c6c6c6c66c381000000000000000c6c6c6c6d6d6fe7c6c00000000000000c6c66c3838386cc6c600000000"
    "000000666666663c1818183c00000000000000fec68c183060c2c6fe000000000000003c303030303030303c00000000"
    "00000080c0e070381c0e0602000000000000003c0c0c0c0c0c0c0c3c000000000010386cc60000000000000000000000"
    "00000000000000000000000000ff000000303018000000000000000000000000000000000000780c7ccccc7600000000"
    "000000e06060786c6666667c000000000000000000007cc6c0c0c67c000000000000001c0c0c3c6ccccccc7600000000"
    "0000000000007cc6fec0c67c00000000000000386c6460f0606060f00000000000000000000076cccccc7c0ccc780000"
    "000000e060606c76666666e60000000000000018180038181818183c000000000000000606000e0606060666663c0000"
    "000000e06060666c786c66e60000000000000038181818181818183c00000000000000000000ecfed6d6d6c600000000"
    "000000000000dc6666666666000000000000000000007cc6c6c6c67c00000000000000000000dc6666667c6060f00000"
    "00000000000076cccccc7c0c0c1e0000000000000000dc76666060f0000000000000000000007cc6701cc67c00000000"
    "000000103030fc303030361c00000000000000000000cccccccccc7600000000000000000000666666663c1800000000"
    "000000000000c6c6d6d6fe6c00000000000000000000c66c38386cc600000000000000000000c6c6c6c67e060cf80000"
    "000000000000fecc183066fe000000000000000e181818701818180e0000000000000018181818001818181800000000"
    "000000701818180e181818700000000000000076dc0000000000000000000000"
)
FONT = [bytes.fromhex(FONT_HEX[i * 32:(i + 1) * 32]) for i in range(95)]


def render_text(lines, fg=(255, 255, 255), bg=(0, 0, 0), pad=4):
    """Text lines -> (width, height, RGB bytearray) of a box with 8x16 glyphs on a solid background."""
    cols = max(len(l) for l in lines)
    w, h = cols * 8 + 2 * pad, len(lines) * 16 + 2 * pad
    img = bytearray(bytes(bg) * (w * h))
    for ly, text in enumerate(lines):
        for cx, ch in enumerate(text):
            code = ord(ch)
            glyph = FONT[code - 32] if 32 <= code < 127 else FONT[ord("?") - 32]
            for row in range(16):
                bits = glyph[row]
                if not bits:
                    continue
                base = ((pad + ly * 16 + row) * w + pad + cx * 8) * 3
                for px in range(8):
                    if bits & (0x80 >> px):
                        img[base + px * 3: base + px * 3 + 3] = bytes(fg)
    return w, h, img


def blit(frame, frame_w, frame_h, box, x, y):
    """Copies the box (render_text) into the RGB frame (a bytearray) at (x, y), clipped, one slice per row."""
    bw, bh, img = box
    if x >= frame_w or y >= frame_h:
        return
    cw = min(bw, frame_w - x)
    for r in range(min(bh, frame_h - y)):
        d = ((y + r) * frame_w + x) * 3
        frame[d:d + cw * 3] = img[r * bw * 3:(r * bw + cw) * 3]


def overlay_lines(w, h, stats, prev, dt, announce, view_fps):
    """The statistics text, from the counters now and a second ago (`prev`, `dt` seconds ago)."""
    d = {k: stats.get(k, 0) - prev[0].get(k, 0) for k in ("lines", "frames", "missing_lines", "packets", "bad", "late", "refresh_lines")}
    mbit = (stats["_bytes"] - prev[1]) * 8 / dt / 1e6
    out = ["UDP video %dx%d" % (w, h),
           "stream  %5.1f frames/s  %6.0f lines/s" % (d["frames"] / dt, d["lines"] / dt),
           "rate    %6.1f Mbit/s payload  %5.0f pkt/s" % (mbit, d["packets"] / dt)]
    full = announce and announce["mode"] == uv.MODE_FULL
    if full and d["frames"]:
        out.append("loss    %d lines in %d frames (%.3f %%)" % (d["missing_lines"], d["frames"], 100.0 * d["missing_lines"] / (d["frames"] * h)))
    elif announce:
        out.append("loss    n/a in dirty mode  (refresh %d lines/s)" % (d["refresh_lines"] / dt))
    else:
        out.append("loss    waiting for the announce packet")
    out.append("total   bad %d  late %d  lost lines %d" % (stats["bad"], stats["late"], stats["missing_lines"]))
    if announce:
        out.append("sender  %dx%d %d fps %s, refresh 2^%d frames" % (announce["width"], announce["height"], announce["fps"], "full" if full else "dirty", announce["refresh_log2"]))
    out.append("window  %.0f pictures/s   [i] hide" % view_fps)
    return out


class Sdl:
    """The few SDL2 calls the viewer needs."""
    def __init__(self, title, width, height):
        name = ctypes.util.find_library("SDL2") or "libSDL2-2.0.so.0"
        self.lib = lib = ctypes.CDLL(name)
        lib.SDL_CreateWindow.restype = ctypes.c_void_p
        lib.SDL_CreateWindow.argtypes = [ctypes.c_char_p, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_uint32]
        lib.SDL_CreateRenderer.restype = ctypes.c_void_p
        lib.SDL_CreateRenderer.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_uint32]
        lib.SDL_CreateTexture.restype = ctypes.c_void_p
        lib.SDL_CreateTexture.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_int, ctypes.c_int, ctypes.c_int]
        lib.SDL_UpdateTexture.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int]
        lib.SDL_RenderCopy.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
        lib.SDL_RenderClear.argtypes = [ctypes.c_void_p]
        lib.SDL_RenderPresent.argtypes = [ctypes.c_void_p]
        lib.SDL_SetWindowTitle.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
        lib.SDL_SetWindowFullscreen.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        lib.SDL_DestroyTexture.argtypes = [ctypes.c_void_p]
        lib.SDL_GetError.restype = ctypes.c_char_p
        lib.SDL_PollEvent.argtypes = [ctypes.c_void_p]
        if lib.SDL_Init(SDL_INIT_VIDEO) != 0:
            raise RuntimeError("SDL_Init: %s" % lib.SDL_GetError().decode())
        self.window = lib.SDL_CreateWindow(title.encode(), 0x2FFF0000, 0x2FFF0000, width, height, SDL_WINDOW_RESIZABLE)   # SDL_WINDOWPOS_UNDEFINED
        if not self.window:
            raise RuntimeError("SDL_CreateWindow: %s" % lib.SDL_GetError().decode())
        self.renderer = lib.SDL_CreateRenderer(self.window, -1, SDL_RENDERER_ACCELERATED | SDL_RENDERER_PRESENTVSYNC)
        if not self.renderer:
            self.renderer = lib.SDL_CreateRenderer(self.window, -1, 0)          # software fallback
        if not self.renderer:
            raise RuntimeError("SDL_CreateRenderer: %s" % lib.SDL_GetError().decode())
        self.texture = None
        self.size = None
        self.fullscreen = False
        self.event = ctypes.create_string_buffer(64)

    def set_size(self, width, height):
        if self.size == (width, height):
            return
        if self.texture:
            self.lib.SDL_DestroyTexture(self.texture)
        self.texture = self.lib.SDL_CreateTexture(self.renderer, SDL_PIXELFORMAT_RGB24, SDL_TEXTUREACCESS_STREAMING, width, height)
        if not self.texture:
            raise RuntimeError("SDL_CreateTexture: %s" % self.lib.SDL_GetError().decode())
        self.size = (width, height)

    def present(self, rgb, width, height):
        self.set_size(width, height)
        self.lib.SDL_UpdateTexture(self.texture, None, bytes(rgb), width * 3)
        self.lib.SDL_RenderClear(self.renderer)
        self.lib.SDL_RenderCopy(self.renderer, self.texture, None, None)
        self.lib.SDL_RenderPresent(self.renderer)

    def title(self, text):
        self.lib.SDL_SetWindowTitle(self.window, text.encode())

    def toggle_fullscreen(self):
        self.fullscreen = not self.fullscreen
        self.lib.SDL_SetWindowFullscreen(self.window, SDL_WINDOW_FULLSCREEN_DESKTOP if self.fullscreen else 0)

    def events(self):
        """Yields ("quit",) and ("key", sym) for the pending events."""
        while self.lib.SDL_PollEvent(self.event):
            kind = int.from_bytes(self.event.raw[0:4], "little")
            if kind == SDL_QUIT:
                yield ("quit",)
            elif kind == SDL_KEYDOWN:
                yield ("key", int.from_bytes(self.event.raw[20:24], "little", signed=True))

    def close(self):
        self.lib.SDL_Quit()


class Stream:
    """Receiver thread: datagrams -> Reassembler (the picture is read under the lock)."""
    def __init__(self, sock, width=640, height=480):
        self.sock = sock
        self.lock = threading.Lock()
        self.rep = uv.Reassembler(width, height)
        self.stop = threading.Event()
        self.bytes = 0
        self.thread = threading.Thread(target=self.run, daemon=True)

    def run(self):
        self.sock.settimeout(0.2)
        while not self.stop.is_set():
            try:
                data, _ = self.sock.recvfrom(4096)
            except socket.timeout:
                continue
            except OSError:
                break
            with self.lock:
                self.bytes += len(data)
                self.rep.feed(data)
                a = self.rep.announce
                if a and a["fmt"] == uv.FMT_RGB444_PACKED and (a["width"], a["height"]) != (self.rep.width, self.rep.height) and a["width"] % 2 == 0:
                    stats, announce = self.rep.stats, self.rep.announce
                    self.rep = uv.Reassembler(a["width"], a["height"])
                    self.rep.stats, self.rep.announce = stats, announce

    def snapshot(self):
        with self.lock:
            st = dict(self.rep.stats)
            st["_bytes"] = self.bytes
            return b"".join(self.rep.lines), self.rep.width, self.rep.height, st, self.bytes, self.rep.announce


def main():
    ap = argparse.ArgumentParser(description="SDL viewer for the FPGA's UDP video stream.")
    ap.add_argument("--port", type=int, default=5004)
    ap.add_argument("--bind", default="0.0.0.0")
    ap.add_argument("--width", type=int, default=640)
    ap.add_argument("--height", type=int, default=480)
    ap.add_argument("--seconds", type=float, default=0, help="quit after n seconds (0: until the window is closed)")
    args = ap.parse_args()

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4 << 20)
    sock.bind((args.bind, args.port))
    stream = Stream(sock, args.width, args.height)
    stream.thread.start()
    sdl = Sdl("GeckOS UDP video (waiting)", args.width, args.height)
    t_end = time.time() + args.seconds if args.seconds else None
    snap = stream.snapshot()
    prev, prev_t = (snap[3], snap[4]), time.time()
    paused, shot, hud_on = False, False, True
    hud_box, last_title, presented = None, 0, 0
    try:
        running = True
        frame_t = time.time()
        while running and (t_end is None or time.time() < t_end):
            for ev in sdl.events():
                if ev[0] == "quit" or (ev[0] == "key" and ev[1] in (SDLK_ESCAPE, SDLK_q)):
                    running = False
                elif ev[0] == "key" and ev[1] == SDLK_f:
                    sdl.toggle_fullscreen()
                elif ev[0] == "key" and ev[1] == SDLK_i:
                    hud_on = not hud_on
                elif ev[0] == "key" and ev[1] == SDLK_SPACE:
                    paused = not paused
                elif ev[0] == "key" and ev[1] == SDLK_s:
                    shot = True
            packed, w, h, stats, nbytes, announce = stream.snapshot()
            if not paused:
                rgb = packed_to_rgb(packed, w)
                if hud_on and hud_box:
                    blit(rgb, w, h, hud_box, 8, 8)
                sdl.present(rgb, w, h)
                presented += 1
            else:
                time.sleep(0.02)
            if shot:
                open("screen.png", "wb").write(png_rgb(w, h, bytes(packed_to_rgb(packed, w))))
                print("wrote screen.png")
                shot = False
            # at most 60 pictures per second even without vsync: a busy loop would starve the receiver thread (the GIL) and lose packets
            time.sleep(max(0.0, 1 / 60 - (time.time() - frame_t)))
            frame_t = time.time()
            now = time.time()
            if now - last_title >= 1.0:
                dt = now - prev_t
                lines = overlay_lines(w, h, stats, prev, dt, announce, presented / dt)
                hud_box = render_text(lines, fg=(255, 255, 255), bg=(0, 0, 0))
                sdl.title("GeckOS UDP video %dx%d  %.0f lines/s  %.1f Mbit/s  bad %d late %d%s" % (
                    w, h, (stats["lines"] - prev[0]["lines"]) / dt, (nbytes - prev[1]) * 8 / dt / 1e6, stats["bad"], stats["late"], "  [paused]" if paused else ""))
                prev, prev_t, last_title, presented = (stats, nbytes), now, now, 0
    except KeyboardInterrupt:
        pass
    stream.stop.set()
    st = stream.snapshot()[3]
    print("%d lines, %d bad, %d late, %d refresh lines, announce %s" % (st["lines"], st["bad"], st["late"], st["refresh_lines"], "yes" if stream.rep.announce else "no"))
    sdl.close()


if __name__ == "__main__":
    main()
