#!/usr/bin/env python3
#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# simframes.py LOG OUTDIR : turns the "FRAME n" / "PX rgb" lines of `sim/sim_geckos.py --with-xosera --dump-frames FIRST:COUNT` into PNGs
# (OUTDIR/frame_<n>.png). The log does not carry the width: 640 is assumed
# (the video mode of the Xosera build), a frame with a different pixel count is reported and written with the nearest height.

import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from busscope import png_rgb

WIDTH = 640

def frames(path):
    cur, pix = None, []
    for line in open(path, errors="replace"):
        m = re.match(r"(FRAME\s+(\d+)|PX ([0-9a-f]{3}))\s*$", line.strip())
        if not m:
            continue
        if m.group(2):
            if cur is not None:
                yield cur, pix
            cur, pix = int(m.group(2)), []
        elif cur is not None:
            pix.append(int(m.group(3), 16))
    if cur is not None:
        yield cur, pix

def main(argv):
    if len(argv) != 3:
        print("usage: simframes.py LOG OUTDIR", file=sys.stderr)
        return 2
    os.makedirs(argv[2], exist_ok=True)
    n = 0
    for num, pix in frames(argv[1]):
        h = len(pix) // WIDTH
        rgb = bytearray()
        for v in pix[:h * WIDTH]:
            rgb += bytes(((v >> 8 & 15) * 17, (v >> 4 & 15) * 17, (v & 15) * 17))
        out = os.path.join(argv[2], f"frame_{num}.png")
        open(out, "wb").write(png_rgb(WIDTH, h, bytes(rgb)))
        note = "" if len(pix) == WIDTH * 480 else f"  (!) {len(pix)} pixels, expected {WIDTH * 480}"
        print(f"{out}: {WIDTH}x{h}{note}")
        n += 1
    return 0 if n else 1

if __name__ == "__main__":
    sys.exit(main(sys.argv))
