#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# Tests of the UDP video reference (tools/udpvideo.py): packing, the packet format, the line hash and the reassembler (loss, reordering, duplicates, wrapped frame numbers, garbage).

import os
import random
import sys
import unittest
import zlib

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "tools"))

import udpvideo as uv


def rand_line(rng, width=640):
    return [rng.randrange(4096) for _ in range(width)]


class TestPacking(unittest.TestCase):
    def test_known_layout(self):
        # pixels 0xABC and 0x123: bytes (A B) (C 1) (2 3)
        self.assertEqual(uv.pack_pixels([0xABC, 0x123]), bytes([0xAB, 0xC1, 0x23]))

    def test_roundtrip(self):
        rng = random.Random(1)
        for _ in range(20):
            line = rand_line(rng)
            packed = uv.pack_pixels(line)
            self.assertEqual(len(packed), 960)
            self.assertEqual(uv.unpack_pixels(packed), line)

    def test_odd_pixel_count_is_padded_with_black(self):
        self.assertEqual(uv.unpack_pixels(uv.pack_pixels([0xFFF])), [0xFFF, 0])

    def test_hash_is_crc32(self):
        data = bytes(range(256)) * 3 + bytes(192)
        self.assertEqual(uv.line_hash(data), zlib.crc32(data))
        self.assertNotEqual(uv.line_hash(data), uv.line_hash(data[:-1] + b"\x01"))


class TestPacket(unittest.TestCase):
    def test_header_bytes(self):
        pk = uv.pack_packet(uv.FLAG_LAST | uv.FLAG_REFRESH, 0x1234, 479, b"\xaa\xbb")
        self.assertEqual(pk, bytes([0x47, 0x56, 0x03, 0x00, 0x12, 0x34, 0x01, 0xDF, 0xAA, 0xBB]))
        d = uv.parse_packet(pk)
        self.assertEqual((d["flags"], d["frame"], d["line"], d["payload"]), (3, 0x1234, 479, b"\xaa\xbb"))

    def test_frame_and_line_wrap_to_16_bits(self):
        d = uv.parse_packet(uv.pack_packet(0, 0x12345, 0x10001, b""))
        self.assertEqual((d["frame"], d["line"]), (0x2345, 1))

    def test_garbage_is_not_a_packet(self):
        rng = random.Random(2)
        self.assertIsNone(uv.parse_packet(b""))
        self.assertIsNone(uv.parse_packet(b"GV"))
        self.assertIsNone(uv.parse_packet(b"XX" + bytes(20)))
        for _ in range(500):
            junk = bytes(rng.randrange(256) for _ in range(rng.randrange(0, 40)))
            r = uv.parse_packet(junk)          # must not raise
            self.assertTrue(r is None or r["payload"] == junk[8:])

    def test_announce(self):
        pk = uv.pack_announce(640, 480, 60, uv.FMT_RGB444_PACKED, 5, uv.MODE_FULL)
        d = uv.parse_packet(pk)
        self.assertTrue(d["flags"] & uv.FLAG_ANNOUNCE)
        self.assertEqual(len(d["payload"]), uv.ANNOUNCE_LEN)
        self.assertEqual(uv.parse_announce(d["payload"]), dict(width=640, height=480, fps=60, fmt=0, refresh_log2=5, mode=1))
        self.assertIsNone(uv.parse_announce(b"short"))

    def test_serial_number_arithmetic(self):
        self.assertTrue(uv.frame_newer(1, 0))
        self.assertTrue(uv.frame_newer(0, 0xffff))
        self.assertFalse(uv.frame_newer(0xffff, 0))
        self.assertFalse(uv.frame_newer(5, 5))


def send_frame(rep, frame, rows, last_line=None, drop=(), flags_for=lambda y: 0):
    """Feeds the lines of a frame; returns whether the last-line packet was seen."""
    done = False
    n = len(rows)
    for y, row in enumerate(rows):
        if y in drop:
            continue
        flags = flags_for(y) | (uv.FLAG_LAST if y == n - 1 else 0)
        done |= rep.feed(uv.pack_packet(flags, frame, y, uv.pack_pixels(row)))
    return done


class TestReassembler(unittest.TestCase):
    W, H = 16, 6

    def picture(self, seed):
        rng = random.Random(seed)
        return [rand_line(rng, self.W) for _ in range(self.H)]

    def test_full_frame(self):
        rep = uv.Reassembler(self.W, self.H)
        pic = self.picture(3)
        self.assertTrue(send_frame(rep, 7, pic))
        self.assertEqual(rep.pixels(), pic)
        self.assertEqual(rep.stats["lines"], self.H)
        self.assertEqual(len(rep.rgb888()), self.W * self.H * 3)
        self.assertTrue(rep.ppm().startswith(b"P6\n16 6\n255\n"))

    def test_rgb888_repeats_the_nibble(self):
        rep = uv.Reassembler(2, 1)
        rep.feed(uv.pack_packet(uv.FLAG_LAST, 0, 0, uv.pack_pixels([0xA05, 0x0F1])))
        self.assertEqual(rep.rgb888(), bytes([0xAA, 0x00, 0x55, 0x00, 0xFF, 0x11]))

    def test_lost_line_keeps_the_old_content_until_the_refresh_repairs_it(self):
        rep = uv.Reassembler(self.W, self.H)
        old, new = self.picture(4), self.picture(5)
        send_frame(rep, 1, old)
        send_frame(rep, 2, new, drop={2})
        self.assertEqual(rep.pixels()[2], old[2])
        self.assertEqual([r for i, r in enumerate(rep.pixels()) if i != 2], [r for i, r in enumerate(new) if i != 2])
        rep.feed(uv.pack_packet(uv.FLAG_REFRESH, 3, 2, uv.pack_pixels(new[2])))      # the refresh of line 2 in a later frame
        self.assertEqual(rep.pixels(), new)
        self.assertEqual(rep.stats["refresh_lines"], 1)

    def test_late_packet_of_an_older_frame_is_dropped(self):
        rep = uv.Reassembler(self.W, self.H)
        a, b = self.picture(6), self.picture(7)
        send_frame(rep, 10, a)
        send_frame(rep, 11, b, drop={1})
        rep.feed(uv.pack_packet(0, 10, 1, uv.pack_pixels(a[1])))                     # reordered: arrives after frame 11 started
        self.assertEqual(rep.stats["late"], 1)
        self.assertEqual(rep.pixels()[1], a[1])                                      # frame 11 never sent line 1: still the old one, not changed by the late packet
        rep.feed(uv.pack_packet(0, 11, 1, uv.pack_pixels(b[1])))
        self.assertEqual(rep.pixels(), b)

    def test_duplicates_are_harmless(self):
        rep = uv.Reassembler(self.W, self.H)
        pic = self.picture(8)
        send_frame(rep, 1, pic)
        send_frame(rep, 1, pic)
        self.assertEqual(rep.pixels(), pic)

    def test_wrapped_frame_number(self):
        rep = uv.Reassembler(self.W, self.H)
        a, b = self.picture(9), self.picture(10)
        send_frame(rep, 0xffff, a)
        send_frame(rep, 0, b)                       # 0 is newer than 0xffff
        self.assertEqual(rep.pixels(), b)
        self.assertEqual(rep.stats["late"], 0)

    def test_garbage_never_raises(self):
        rep = uv.Reassembler(self.W, self.H)
        rng = random.Random(11)
        for _ in range(2000):
            kind = rng.randrange(4)
            if kind == 0:
                pk = bytes(rng.randrange(256) for _ in range(rng.randrange(0, 60)))
            elif kind == 1:                          # right magic, random rest
                pk = b"GV" + bytes(rng.randrange(256) for _ in range(rng.randrange(0, 60)))
            elif kind == 2:                          # a line with the wrong size or an out of range line number
                pk = uv.pack_packet(rng.randrange(256) & ~uv.FLAG_ANNOUNCE, rng.randrange(65536), rng.randrange(65536), bytes(rng.randrange(0, 30)))
            else:
                pk = uv.pack_packet(uv.FLAG_ANNOUNCE, 0, 0, bytes(rng.randrange(0, 20)))
            rep.feed(pk)
        st = rep.stats
        self.assertGreater(st["bad"], 1000)                                        # nearly everything random is garbage
        self.assertEqual(st["packets"], st["lines"] + st["late"])                  # every accepted line packet is either applied or late
        self.assertEqual(len(rep.lines), self.H)
        self.assertTrue(all(len(l) == rep.line_bytes for l in rep.lines))

    def test_missing_lines_are_counted_in_full_mode_only(self):
        rep = uv.Reassembler(self.W, self.H)
        rep.feed(uv.pack_announce(self.W, self.H, 60, 0, 5, uv.MODE_FULL))
        pic = self.picture(12)
        send_frame(rep, 1, pic, drop={0})                       # the first frame seen may have been joined half way: not counted
        send_frame(rep, 2, pic, drop={1, 3})
        send_frame(rep, 3, pic)
        send_frame(rep, 4, pic)
        self.assertEqual(rep.stats["missing_lines"], 2)         # frame 2 lost two lines; frames 3 and 4 are complete (frame 4 has not ended yet)
        dirty = uv.Reassembler(self.W, self.H)
        dirty.feed(uv.pack_announce(self.W, self.H, 60, 0, 5, uv.MODE_DIRTY))
        for f in range(1, 5):
            send_frame(dirty, f, pic, drop={1})
        self.assertEqual(dirty.stats["missing_lines"], 0)

    def test_announce_is_remembered(self):
        rep = uv.Reassembler()
        rep.feed(uv.pack_announce(640, 480, 60))
        self.assertEqual(rep.announce["width"], 640)
        self.assertEqual(rep.stats["announces"], 1)


if __name__ == "__main__":
    unittest.main()
