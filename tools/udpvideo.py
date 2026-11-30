#!/usr/bin/env python3
#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# Reference for the UDP video stream of the FPGA (docs/PLAN-udp-video.md, gateware/udp_video.py): packet format, line packing, the line hash, and a receiver-side
# reassembler. The gateware tests compare their output byte for byte with this module; a viewer (tools/udpview.py, later) uses `Reassembler`.
#
# Packet format version 1 (big endian), UDP payload = 8 byte header + data:
#   0  u16  magic 0x4756 ("GV")
#   2  u8   flags: bit 0 last line of the frame, bit 1 refresh line (sent although unchanged), bit 7 announce packet
#   3  u8   pixel format: 0 = RGB444 packed, 2 pixels in 3 bytes (R0G0 B0R1 G1B1)
#   4  u16  frame number (wraps)
#   6  u16  line number
#   8  ...  one line: width * 3 / 2 bytes (960 for 640 pixels); an announce packet has the 10 byte announce payload instead
# Announce payload: width u16, height u16, fps u8, format u8, refresh_log2 u8, mode u8, spare u32 (12 bytes: the sender's 32 bit port needs whole words). The sender repeats it about once a second so that a receiver can start without
# configuration.
#
# The line hash of the dirty-line mode is the CRC-32 (zlib, Ethernet polynomial) of the packed line bytes.

import struct
import zlib

MAGIC            = 0x4756
FMT_RGB444_PACKED = 0
FLAG_LAST        = 0x01
FLAG_REFRESH     = 0x02
FLAG_ANNOUNCE    = 0x80
HEADER_LEN       = 8
ANNOUNCE_LEN     = 12

MODE_DIRTY, MODE_FULL = 0, 1


def pack_pixels(pixels):
    """Pixels as 12 bit values 0xRGB (R in bits 11:8) -> packed bytes, 2 pixels in 3 bytes: (R0 G0) (B0 R1) (G1 B1). An odd last pixel is padded with a black one."""
    pixels = list(pixels)
    if len(pixels) % 2:
        pixels.append(0)
    out = bytearray()
    for i in range(0, len(pixels), 2):
        r0, g0, b0 = (pixels[i] >> 8) & 15, (pixels[i] >> 4) & 15, pixels[i] & 15
        r1, g1, b1 = (pixels[i + 1] >> 8) & 15, (pixels[i + 1] >> 4) & 15, pixels[i + 1] & 15
        out += bytes([(r0 << 4) | g0, (b0 << 4) | r1, (g1 << 4) | b1])
    return bytes(out)


def unpack_pixels(data):
    """Packed bytes -> list of 12 bit pixels (inverse of pack_pixels; a length that is not a multiple of 3 drops the tail)."""
    pixels = []
    for i in range(0, len(data) - len(data) % 3, 3):
        b0, b1, b2 = data[i], data[i + 1], data[i + 2]
        pixels.append(((b0 >> 4) << 8) | ((b0 & 15) << 4) | (b1 >> 4))
        pixels.append(((b1 & 15) << 8) | ((b2 >> 4) << 4) | (b2 & 15))
    return pixels


def line_hash(packed):
    """The hash the sender keeps per line to find changed lines."""
    return zlib.crc32(packed) & 0xffffffff


def pack_packet(flags, frame, line, payload, fmt=FMT_RGB444_PACKED):
    return struct.pack(">HBBHH", MAGIC, flags, fmt, frame & 0xffff, line & 0xffff) + bytes(payload)


def pack_announce(width=640, height=480, fps=60, fmt=FMT_RGB444_PACKED, refresh_log2=5, mode=MODE_DIRTY):
    payload = struct.pack(">HHBBBBI", width, height, fps, fmt, refresh_log2, mode, 0)
    return pack_packet(FLAG_ANNOUNCE, 0, 0, payload, fmt)


def parse_packet(datagram):
    """-> dict (flags, fmt, frame, line, payload) or None for anything that is not a version 1 video packet (garbage never raises)."""
    if len(datagram) < HEADER_LEN:
        return None
    magic, flags, fmt, frame, line = struct.unpack(">HBBHH", bytes(datagram[:HEADER_LEN]))
    if magic != MAGIC:
        return None
    return dict(flags=flags, fmt=fmt, frame=frame, line=line, payload=bytes(datagram[HEADER_LEN:]))


def parse_announce(payload):
    if len(payload) < ANNOUNCE_LEN:
        return None
    width, height, fps, fmt, refresh_log2, mode, _ = struct.unpack(">HHBBBBI", bytes(payload[:ANNOUNCE_LEN]))
    return dict(width=width, height=height, fps=fps, fmt=fmt, refresh_log2=refresh_log2, mode=mode)


def frame_newer(a, b):
    """True if the 16 bit frame number a is newer than b (serial number arithmetic: the distance is less than half the range)."""
    return a != b and ((a - b) & 0xffff) < 0x8000


class Reassembler:
    """Keeps a persistent frame buffer and applies the lines as the packets arrive.

    - a packet of a newer frame starts that frame (the lines of the older one that never came stay as they were: that is what the refresh mode repairs),
    - a packet of an older frame (late, reordered) is counted and dropped, a duplicate of a line of the current frame overwrites it,
    - `stats["missing_lines"]` counts, in full mode (announce packet), the lines that did not arrive of every completed frame: the loss measure,
    - garbage, wrong format and wrong sizes are counted and ignored, never raised.
    `feed` returns True when the packet carried the last line of a frame (the viewer presents then).
    """
    def __init__(self, width=640, height=480):
        self.width, self.height = width, height
        self.line_bytes = width * 3 // 2
        self.lines = [bytes(self.line_bytes)] * height          # packed lines, black at first
        self.frame = None                                       # newest frame number seen
        self.seen = set()                                       # lines of the current frame that have arrived
        self.announce = None
        self.stats = dict(packets=0, bad=0, late=0, lines=0, refresh_lines=0, frames=0, lost_lines=0, announces=0, missing_lines=0)

    def feed(self, datagram):
        pk = parse_packet(datagram)
        if pk is None:
            self.stats["bad"] += 1
            return False
        if pk["flags"] & FLAG_ANNOUNCE:
            a = parse_announce(pk["payload"])
            if a is None:
                self.stats["bad"] += 1
            else:
                self.announce = a
                self.stats["announces"] += 1
            return False
        if pk["fmt"] != FMT_RGB444_PACKED or len(pk["payload"]) != self.line_bytes or pk["line"] >= self.height:
            self.stats["bad"] += 1
            return False
        self.stats["packets"] += 1
        if self.frame is None or frame_newer(pk["frame"], self.frame):
            if self.frame is not None:
                # In full mode every line of every frame is sent: the lines of the frame that just ended that never came were lost (the first frame seen may have been joined half way: not counted).
                if self.stats["frames"] > 0 and self.announce and self.announce["mode"] == MODE_FULL:
                    self.stats["missing_lines"] += self.height - len(self.seen)
                self.stats["frames"] += 1
            self.frame, self.seen = pk["frame"], set()
        elif pk["frame"] != self.frame:
            self.stats["late"] += 1
            return False
        self.lines[pk["line"]] = pk["payload"]
        self.seen.add(pk["line"])
        self.stats["lines"] += 1
        if pk["flags"] & FLAG_REFRESH:
            self.stats["refresh_lines"] += 1
        return bool(pk["flags"] & FLAG_LAST)

    def pixels(self):
        """The picture as a list of rows of 12 bit pixels."""
        return [unpack_pixels(line) for line in self.lines]

    def rgb888(self):
        """The picture as RGB888 bytes (a nibble is repeated: 0xA -> 0xAA), row after row."""
        out = bytearray()
        for row in self.pixels():
            for p in row:
                out += bytes([((p >> 8) & 15) * 17, ((p >> 4) & 15) * 17, (p & 15) * 17])
        return bytes(out)

    def ppm(self):
        return b"P6\n%d %d\n255\n" % (self.width, self.height) + self.rgb888()
