#!/usr/bin/env python3
#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# MFM for PC floppy disks (IBM System 34 format) in Python, the reference for gateware/floppy.py (docs/FLOPPY.md):
#   - a track generator: sectors -> MFM cells -> flux transition intervals (in half cells, `T`: 1 us for HD, 2 us for DD),
#     with fault injection (bad CRC) and jitter,
#   - a reference decoder with the same rules as the gateware (interval classes S/M/L, the `LMLM` sync of the A1 mark with its
#     missing clock, byte alignment from the sync, header and data records with CRC-16),
#   - helpers to turn the flux times into the per clock `flux` strobes of a simulation and to read the oscilloscope capture
#     `WFM01.BIN` of ZeroMips/floppy-fun (62.5 Msample/s, bit 1 = read data, bit 0 = index).
#
# Intervals between flux transitions: 2 half cells (S, "10"), 3 (M, "100"), 4 (L, "1000"). MFM puts a clock bit and a data bit in every bit cell,
# the clock bit is 1 only between two 0 data bits. The A1 mark is the word 0x4489 (the clock between the 0 data bits 4 and 5 is missing): its intervals are L M L M,
# a sequence regular MFM never contains. Three of them (with the C2 mark 0x5224 in the index record) start every record.

import random
import struct

SYNC_A1 = 0x4489
SYNC_C2 = 0x5224

S, M, L, ERR = 0, 1, 2, 3


def crc16(data, crc=0xFFFF):
    """CRC-16/CCITT-FALSE (poly 0x1021), as the floppy controllers; fed with the marks and the record, then the two CRC bytes give 0."""
    for b in data:
        crc ^= b << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) & 0xFFFF if crc & 0x8000 else (crc << 1) & 0xFFFF
    return crc


# Encoder ------------------------------------------------------------------------------------------------------------------------------------

class Cells:
    """A growing list of half cells (clock, data, clock, data, ...) of one track."""
    def __init__(self):
        self.bits = []
        self.prev = 0                      # the last data bit

    def byte(self, b):
        for i in range(7, -1, -1):
            d = (b >> i) & 1
            self.bits += [1 if (self.prev == 0 and d == 0) else 0, d]
            self.prev = d

    def data(self, bs):
        for b in bs:
            self.byte(b)

    def word(self, w):
        """A literal 16 bit cell pattern (the marks with their missing clock)."""
        for i in range(15, -1, -1):
            self.bits.append((w >> i) & 1)
        self.prev = w & 1


def build_track(sectors, gap3=27, index_record=True, gap4a=80, gap1=50, size=None):
    """sectors: list of dicts(c, h, r, n=2, data=bytes, bad_header_crc=False, bad_data_crc=False, deleted=False, no_data=False) in track order.
    -> list of half cells (0/1). A track is padded with 4E gap bytes to `size` bytes (HD: 12500 at 300 rpm, DD: 6250) if given."""
    c = Cells()
    if index_record:
        c.data([0x4E] * gap4a)
        c.data([0x00] * 12)
        for _ in range(3):
            c.word(SYNC_C2)
        c.byte(0xFC)
        c.data([0x4E] * gap1)
    for s in sectors:
        n = s.get("n", 2)
        data = bytes(s.get("data", bytes(128 << n)))
        c.data([0x00] * 12)
        for _ in range(3):
            c.word(SYNC_A1)
        hdr = bytes([0xFE, s["c"], s["h"], s["r"], n])
        crc = crc16(bytes([0xA1] * 3) + hdr)
        if s.get("bad_header_crc"):
            crc ^= 0x0101
        c.data(hdr + struct.pack(">H", crc))
        c.data([0x4E] * 22)
        if not s.get("no_data"):
            c.data([0x00] * 12)
            for _ in range(3):
                c.word(SYNC_A1)
            dam = 0xF8 if s.get("deleted") else 0xFB
            body = bytes([dam]) + data
            crc = crc16(bytes([0xA1] * 3) + body)
            if s.get("bad_data_crc"):
                crc ^= 0x0001
            c.data(body + struct.pack(">H", crc))
        c.data([0x4E] * gap3)
    if size is not None:
        while len(c.bits) < size * 16:
            c.byte(0x4E)
    return c.bits


def iso_sectors(cyl, head, spt=18, interleave=1, fill=None):
    """The sectors of one track of a standard PC disk, 512 bytes each; `fill(c, h, r)` -> bytes (default: a pattern that identifies c, h, r)."""
    if fill is None:
        def fill(c, h, r):
            return bytes(((c * 7 + h * 5 + r * 3 + i) ^ (i >> 3)) & 0xFF for i in range(512))
    order = []
    r = 1
    for _ in range(spt):
        while r in order:
            r += 1
        order.append(r)
        r += interleave
        if r > spt:
            r = 1
    return [dict(c=cyl, h=head, r=r, n=2, data=fill(cyl, head, r)) for r in order]


def cells_to_intervals(bits):
    """Half cells -> intervals (in half cells) between the 1s (the flux transitions); the first transition is the time base."""
    out, last = [], None
    for i, b in enumerate(bits):
        if b:
            if last is not None:
                out.append(i - last)
            last = i
    return out


def jitter_intervals(intervals, jitter, seed=1):
    """Intervals in half cells as floats: every transition moves by up to +-jitter half cells (so an interval by up to 2*jitter)."""
    rnd = random.Random(seed)
    pos, t = [], 0.0
    for iv in intervals:
        t += iv
        pos.append(t + rnd.uniform(-jitter, jitter))
    out, last = [], 0.0
    for p in pos:
        out.append(p - last)
        last = p
    return out


# Reference decoder --------------------------------------------------------------------------------------------------------------------------

def classify(iv):
    """Interval in half cells (float) -> S, M, L or ERR (boundaries 1.5, 2.5, 3.5, 4.5, like the gateware)."""
    if iv < 1.5:
        return ERR
    if iv < 2.5:
        return S
    if iv < 3.5:
        return M
    if iv < 4.5:
        return L
    return ERR


def decode_bytes(intervals):
    """Interval stream -> list of (byte, is_sync) like gateware/floppy.py's MFMDecoder: a byte every 16 half cells counted from the last sync, the sync emits its A1."""
    hist = []
    sr, cnt, aligned = 0, 0, False
    out = []
    for iv in intervals:
        sym = classify(iv)
        if sym == ERR:
            aligned = False
            hist = []
            continue
        hist = (hist + [sym])[-4:]
        sync = hist == [L, M, L, M]
        n = sym + 2
        for k in range(n):
            sr = ((sr << 1) | (1 if k == n - 1 else 0)) & 0xFFFF
            cnt = (cnt + 1) & 15
            if k == n - 1 and sync:
                out.append((sum(((sr >> (2 * i)) & 1) << i for i in range(8)), True))
                cnt, aligned = 0, True
            elif aligned and cnt == 0:
                out.append((sum(((sr >> (2 * i)) & 1) << i for i in range(8)), False))
    return out


def parse_records(byte_stream):
    """(byte, is_sync) list -> records: ("hdr", c, h, r, n, crc_ok), ("data", bytes, crc_ok, deleted), ("abort",)."""
    recs = []
    state, marks = "idle", 0
    crc, buf, last_n = 0xFFFF, [], 2
    deleted = False
    for b, sync in byte_stream:
        if sync and not (state == "mark" and marks < 3):
            if state in ("hdr", "data"):
                recs.append(("abort",))
            if b != 0xA1:
                state = "idle"
                continue
            crc, marks, state = crc16([b]), 1, "mark"
            continue
        if sync:
            if b != 0xA1:
                state = "idle"
                continue
            crc, marks = crc16([b], crc), marks + 1
            continue
        if state == "mark":
            if marks != 3:
                state = "idle"
                continue
            crc = crc16([b], crc)
            if b == 0xFE:
                state, buf = "hdr", []
            elif b in (0xFB, 0xF8):
                state, buf, deleted = "data", [], b == 0xF8
            else:
                state = "idle"
        elif state == "hdr":
            crc = crc16([b], crc)
            buf.append(b)
            if len(buf) == 6:
                recs.append(("hdr", buf[0], buf[1], buf[2], buf[3], crc == 0))
                if crc == 0:
                    last_n = buf[3]
                state = "idle"
        elif state == "data":
            crc = crc16([b], crc)
            buf.append(b)
            if len(buf) == (128 << min(last_n, 3)) + 2:
                recs.append(("data", bytes(buf[:-2]), crc == 0, deleted))
                state = "idle"
    return recs


# Stimulus for simulations ---------------------------------------------------------------------------------------------------------------------

def flux_clocks(intervals, cell):
    """Generator: 1 on the clock of each flux transition, else 0; an interval of x half cells lasts round(x * cell) clocks."""
    err = 0.0
    for iv in intervals:
        want = iv * cell + err
        n = max(1, int(round(want)))
        err = want - n
        for _ in range(n - 1):
            yield 0
        yield 1


def read_capture(path, rate=62.5e6, limit=None):
    """The oscilloscope capture WFM01.BIN of floppy-fun: one byte per sample (bit 1 read data, bit 0 index), 62.5 Msample/s.
    -> (intervals in microseconds between the falling edges of the read data, list of the sample numbers of the index pulses (falling edges))."""
    data = open(path, "rb").read(limit if limit else -1)
    rd_fall, ix_fall = [], []
    last_rd = last_ix = 1
    for i, v in enumerate(data):          # plain Python: no numpy in the project environment (a few seconds for the 15 MB capture)
        rd, ix = (v >> 1) & 1, v & 1
        if last_rd and not rd:
            rd_fall.append(i)
        if last_ix and not ix:
            ix_fall.append(i)
        last_rd, last_ix = rd, ix
    return [(b - a) / (rate / 1e6) for a, b in zip(rd_fall, rd_fall[1:])], ix_fall


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description="decode the oscilloscope capture of floppy-fun (WFM01.BIN) with the reference decoder")
    ap.add_argument("capture")
    ap.add_argument("--half-cell-us", type=float, default=1.0, help="half cell in microseconds (HD 1.0, DD 2.0)")
    a = ap.parse_args()
    iv, idx = read_capture(a.capture)
    print("flux transitions: %d, index pulses at samples %s" % (len(iv) + 1, idx))
    recs = parse_records(decode_bytes([x / a.half_cell_us for x in iv]))
    for r in recs:
        if r[0] == "hdr":
            print("header  C=%d H=%d R=%d N=%d %s" % (r[1], r[2], r[3], r[4], "ok" if r[5] else "CRC ERROR"))
        elif r[0] == "data":
            print("data    %d bytes %s%s" % (len(r[1]), "ok" if r[2] else "CRC ERROR", " (deleted)" if r[3] else ""))
        else:
            print("abort")
