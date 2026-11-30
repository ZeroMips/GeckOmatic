#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause

# tools/tcterm.py: GeckOS terminal codes to ANSI.

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "tools"))
from tcterm import TcDecoder

class TestTcDecoder(unittest.TestCase):
    def test_plain_text_and_ansi_pass_through(self):
        d = TcDecoder()
        self.assertEqual(d.feed(b"Hello\r\n\x1b[1mbold\x1b[0m"), b"Hello\r\n\x1b[1mbold\x1b[0m")

    def test_cursor_and_clear_codes(self):
        d = TcDecoder()
        self.assertEqual(d.feed(bytes([0x82, 0x83, 0x81, 0x80])), b"\x1b[A\x1b[B\x1b[C\x1b[D")
        self.assertEqual(d.feed(bytes([0x85])), b"\x1b[H\x1b[2J")
        self.assertEqual(d.feed(bytes([12])), b"\x1b[H\x1b[2J")                     # form feed
        self.assertEqual(d.feed(bytes([0x8c, 0x8d, 0x8e, 0x86, 0x87])), b"\x1b[K\x1b[M\x1b[L\x1b[P\x1b[@")

    def test_cursor_position_is_one_based_and_can_be_split(self):
        d = TcDecoder()
        self.assertEqual(d.feed(bytes([0x91, 0, 0])), b"\x1b[1;1H")
        self.assertEqual(d.feed(bytes([0x91, 3])), b"")                              # the column is in the next chunk
        self.assertEqual(d.feed(bytes([5]) + b"X"), b"\x1b[4;6HX")

    def test_attribute_and_colour(self):
        d = TcDecoder()
        self.assertEqual(d.feed(bytes([0x92, 0x40])), b"\x1b[0;7m")                  # reverse
        self.assertEqual(d.feed(bytes([0x93, 9])), b"\x1b[0;7;38;5;203m")            # light red
        self.assertEqual(d.feed(bytes([0x93, 0x80, 0x92, 0x00])), b"\x1b[0;7m\x1b[0m")   # default colour, attributes off
        self.assertEqual(d.feed(bytes([0x92, 0x30])), b"\x1b[0;4;5m")               # underline + blink

    def test_dropped_and_undefined_codes(self):
        d = TcDecoder()
        self.assertEqual(d.feed(bytes([0x88, 0x89, 0x8a, 0x8b, 0x8f, 0x90]) + b"a"), b"a")
        self.assertEqual(d.feed(bytes([0xa5])), b"?")
        self.assertEqual(d.feed(b"a\x00b"), b"ab")

if __name__ == "__main__":
    unittest.main()
