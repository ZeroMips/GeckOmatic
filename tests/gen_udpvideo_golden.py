#!/usr/bin/env python3
#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# Makes host/geckos-view/tests/golden/udpvideo.json: a scripted stream (full frames, a lost line, a late packet, duplicates, a wrapped frame number, garbage, announce) and what the reference
# receiver (tools/udpvideo.py) ends up with after every step, for tests/udpvideo_golden.rs (the Rust receiver must agree). Run it again when the reference changes.

import json
import os
import random
import sys

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.join(ROOT, "tools"))

import udpvideo as uv

W, H = 8, 4
rng = random.Random(42)


def pic():
    return [[rng.randrange(4096) for _ in range(W)] for _ in range(H)]


steps, rep = [], uv.Reassembler(W, H)


def feed(datagram, note):
    rep.feed(datagram)
    words = b"".join(p.to_bytes(2, "little") for row in rep.pixels() for p in row)
    steps.append(dict(note=note, packet=datagram.hex(), words=words.hex(), stats=dict(rep.stats)))


def frame(n, p, drop=(), flags=lambda y: 0):
    for y in range(H):
        if y not in drop:
            feed(uv.pack_packet(flags(y) | (uv.FLAG_LAST if y == H - 1 else 0), n, y, uv.pack_pixels(p[y])), "frame %d line %d" % (n, y))


a, b, c = pic(), pic(), pic()
feed(uv.pack_announce(W, H, 60, 0, 5, uv.MODE_FULL), "announce full")
frame(1, a)
frame(2, b, drop={1, 3})
feed(uv.pack_packet(0, 1, 2, uv.pack_pixels(a[2])), "late packet of frame 1")
frame(3, c)
frame(3, c)
feed(b"garbage", "garbage")
feed(uv.pack_packet(0, 3, 0, bytes(5)), "wrong size")
feed(uv.pack_packet(0, 3, H, uv.pack_pixels(c[0])), "line out of range")
frame(0xffff, a)
frame(0, b)
feed(uv.pack_packet(uv.FLAG_REFRESH, 1, 2, uv.pack_pixels(c[2])), "late refresh")
out = os.path.join(ROOT, "host", "geckos-view", "tests", "golden", "udpvideo.json")
os.makedirs(os.path.dirname(out), exist_ok=True)
json.dump(dict(width=W, height=H, steps=steps), open(out, "w"), indent=1)
print("wrote", out, len(steps), "steps")
