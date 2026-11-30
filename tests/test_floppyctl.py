#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# tools/floppyctl.py against a model of the gateware's CSR interface (a disk image behind it, sector reads that fail on request): spin-up, recalibration, seeks, retries, the dump.

import os
import sys

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.join(ROOT, "tools"))

import pytest

from floppyctl import Floppy, FloppyError


class Reg:
    def __init__(self, dev, name):
        self.dev, self.name = dev, name

    def write(self, v):
        self.dev.write(self.name, v)

    def read(self):
        return self.dev.read(self.name)


class FakeDrive:
    """CSRs of gateware/floppy.py in front of a disk image (80 tracks, 2 sides, 18 sectors) and a RAM."""
    def __init__(self, image, ram_base=0x40000000, spin=True, fail=None):
        self.img, self.ram_base, self.spin, self.fail = image, ram_base, spin, fail or {}
        self.reg = {}
        self.pos, self.valid = 0, False
        self.index = 0
        self.ram = {}
        self.reads = []
        self.status = 0
        self.mask = 0
        self.track_reads = 0

    def __getattr__(self, name):
        if name.startswith("floppy_"):
            return Reg(self, name)
        raise AttributeError(name)

    def write(self, name, v):
        self.reg[name] = v
        if name == "floppy_recal" and v:
            self.pos, self.valid = 0, True
        elif name == "floppy_seek":
            assert self.valid, "seek before recal"
            self.pos = v
        elif name == "floppy_read":
            self.do_track() if v & 2 else self.do_read()

    def read(self, name):
        if name == "floppy_index_count":
            if self.reg.get("floppy_drive", 0) & 1 and self.spin:
                self.index = (self.index + 1) & 0xFF
            return self.index
        if name == "floppy_index_period":
            return int(0.2 * 50e6)
        if name == "floppy_stepstatus":
            return int(self.valid) << 1 | self.pos << 8
        if name == "floppy_status":
            return self.status
        if name == "floppy_trackmask":
            return self.mask
        raise KeyError(name)

    def do_read(self):
        tg = self.reg["floppy_target"]
        t, h, s = tg & 0xFF, (tg >> 8) & 0xFF, (tg >> 16) & 0xFF
        dma = self.reg["floppy_dma"]
        blk, slot = dma & 0xFF, (dma >> 8) & 7
        self.reads.append((t, h, s, self.pos))
        n = self.fail.get((t, h, s), 0)
        if self.pos != t or n > 0:                    # wrong track, or an injected failure
            if n > 0:
                self.fail[(t, h, s)] = n - 1
            self.status = 1 << 1 | 1 << 6                                     # done, timeout
            return
        off = ((t * 2 + h) * 18 + (s - 1)) * 512
        data = self.img[off:off + 512]
        base = (self.ram_base - 0x10000 + (blk << 12) + (slot << 9)) >> 2
        for i in range(128):
            self.ram[base + i] = int.from_bytes(data[4 * i:4 * i + 4], "little")
        self.status = 1 << 1 | 1 << 2 | 1 << 3                                # done, data_ok, hdr_seen

    def do_track(self):
        tg = self.reg["floppy_target"]
        t, h = tg & 0xFF, (tg >> 8) & 0xFF
        dma = self.reg["floppy_dma"]
        blk = dma & 0xFF
        nsec = self.reg["floppy_nsec"]
        self.track_reads += 1
        self.mask = 0
        if self.pos != t:
            self.status = 1 << 1 | 1 << 6
            return
        for s in range(1, nsec + 1):
            n = self.fail.get((t, h, s), 0)
            if n > 0:                                    # a sector that does not come (counted per access: the next track read gets it)
                self.fail[(t, h, s)] = n - 1
                continue
            off = ((t * 2 + h) * 18 + (s - 1)) * 512
            data = self.img[off:off + 512]
            base = (self.ram_base - 0x10000 + (blk << 12) + ((s - 1) << 9)) >> 2
            for i in range(128):
                self.ram[base + i] = int.from_bytes(data[4 * i:4 * i + 4], "little")
            self.mask |= 1 << (s - 1)
        full = (1 << nsec) - 1
        self.status = 1 << 1 | (1 << 2 if self.mask == full else 1 << 6)

    def read_words(self, addr, n):
        return [self.ram.get((addr >> 2) + i, 0xDEADBEEF) for i in range(n)]      # (a missing sector leaves stale memory)


def image(tracks=80):
    return bytes((i * 31 + (i >> 9) * 7) & 0xFF for i in range(tracks * 2 * 18 * 512))


def make(dev, **kw):
    return Floppy(dev, dev.read_words, sleep=lambda s: None, **kw)


def test_spin_up_recal_and_dump_identical():
    img = image(4)
    dev = FakeDrive(img)
    fl = make(dev)
    assert abs(fl.spin_up() - 0.2) < 1e-9
    fl.recal()
    out, bad = fl.dump(tracks=4)
    assert out == img and bad == []
    assert dev.reg["floppy_drive"] & 4                     # HD rate


def test_no_index_pulses_is_diagnosed():
    fl = make(FakeDrive(image(1), spin=False), clock=iter([i * 0.5 for i in range(1000)]).__next__)
    with pytest.raises(FloppyError, match="no index pulses"):
        fl.spin_up(timeout=3)


def test_retries_and_unreadable_sectors():
    img = image(2)
    dev = FakeDrive(img, fail={(1, 1, 5): 2, (0, 0, 3): 99})
    fl = make(dev)
    fl.spin_up()
    fl.recal()
    out, bad = fl.dump(tracks=2, retries=4)
    assert [b[:3] for b in bad] == [(0, 0, 3)]
    assert out[:512 * 2] == img[:512 * 2]
    off = 2 * 512
    assert out[off:off + 512] == bytes([0xE5]) * 512
    # sector (1,1,5) missed the first two track reads (one failure counted per access) and then came with a single read
    i = ((1 * 2 + 1) * 18 + 4) * 512
    assert out[i:i + 512] == img[i:i + 512]
    assert sum(1 for r in dev.reads if r[:3] == (1, 1, 5)) == 1
    assert sum(1 for r in dev.reads if r[:3] == (0, 0, 3)) == 4        # the sector that never comes: all four single tries


def test_seek_before_recal_is_refused_by_the_model_and_seek_works_after():
    dev = FakeDrive(image(3))
    fl = make(dev)
    fl.spin_up()
    fl.recal()
    fl.seek(2)
    assert dev.pos == 2
    st, data = fl.read_sector(2, 1, 4)
    assert st["data_ok"] and data == image(3)[((2 * 2 + 1) * 18 + 3) * 512:][:512]
    assert dev.reg["floppy_drive"] & 2                     # head 1 selected


def test_dump_by_track_is_the_default_and_fills_in_missing_sectors_one_by_one():
    img = image(2)
    dev = FakeDrive(img, fail={(1, 0, 4): 2})              # sector 4 of track 1 is missing from two track reads (then the single read gets it)
    fl = make(dev)
    fl.spin_up()
    fl.recal()
    out, bad = fl.dump(tracks=2)
    assert out == img and bad == []
    assert dev.track_reads == 2 * 2 + 1                       # 4 tracks/sides, one repeated
    assert dev.reads and all(r[:2] == (1, 0) for r in dev.reads)   # only (1,0) needed single reads
    assert {r[2] for r in dev.reads} == {4}


def test_dump_without_track_reads_still_works():
    img = image(1)
    dev = FakeDrive(img)
    fl = make(dev)
    fl.spin_up()
    fl.recal()
    out, bad = fl.dump(tracks=1, by_track=False)
    assert out == img and bad == []
    assert dev.track_reads == 0
