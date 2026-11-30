#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# The simulation stand-in of the floppy reader (gateware/floppy_model.py): the same CSRs as the real reader, a sector copied from an image region into main RAM, timeouts for the wrong track / rate / motor off.

import os
import sys
import unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.join(ROOT, "gateware"))
sys.path.insert(0, os.path.join(ROOT, "tools"))

from migen import *
from migen.sim import passive

from floppy import FloppyReader
from floppy_model import FloppyImageModel
from floppyctl import status_fields

RAM_BASE, IMAGE_BASE = 0x40000000, 0x50000000


def image(n_sectors=2880):
    return bytes((i * 13 + (i >> 9) * 5) & 0xFF for i in range(n_sectors * 512))


def csr_names(m):
    return sorted(n for n in dir(m) if n.startswith("_") and not n.startswith("__") and hasattr(getattr(m, n), "simple_csrs"))


class TestModel(unittest.TestCase):
    def run_model(self, script, hd_media=True, img=None):
        img = img or image()
        dut = FloppyImageModel(8e6, RAM_BASE, IMAGE_BASE, hd_media=hd_media, ms_clocks=20, read_ms=3)
        mem = {}
        words = [int.from_bytes(img[i:i + 4], "little") for i in range(0, len(img), 4)]
        out = {}

        @passive
        def bus():
            while True:
                yield dut.bus.ack.eq(0)
                yield
                if (yield dut.bus.cyc) and (yield dut.bus.stb):
                    adr = yield dut.bus.adr
                    if (yield dut.bus.we):
                        mem[adr] = yield dut.bus.dat_w
                    else:
                        base = IMAGE_BASE >> 2
                        yield dut.bus.dat_r.eq(words[adr - base])
                    yield dut.bus.ack.eq(1)
                    yield

        def wait_idle(what, limit=200000):
            for _ in range(limit):
                yield
                if not (yield what):
                    return
            raise AssertionError("timeout")

        def stim():
            yield from script(dut, out, wait_idle)

        run_simulation(dut, [stim(), bus()])
        return out, mem, img

    def read(self, dut, track, head, sector, block=0x20, slot=1, timeout=200):
        yield from dut._target.write(track | (head << 8) | (sector << 16))
        yield from dut._dma.write(block | (slot << 8))
        yield from dut._timeout.write(timeout)
        yield from dut._read.write(1)
        for _ in range(4):
            yield
        for _ in range(100000):
            yield
            if not (yield dut._status.fields.busy):
                break
        st = 0
        for k, o in dict(busy=0, done=1, data_ok=2, hdr_seen=3, data_crc=4, hdr_crc=5, timeout=6, overrun=7, deleted=8, aborted=9, bad_dma=10).items():
            st |= (yield getattr(dut._status.fields, k)) << o
        return status_fields(st)

    def test_same_csrs_as_the_real_reader(self):
        pads = Record([("index", 1), ("motor", 1), ("dir", 1), ("step", 1), ("wdata", 1), ("wgate", 1), ("rdata", 1), ("side", 1)])
        self.assertEqual(csr_names(FloppyReader(pads, 8e6, RAM_BASE)), csr_names(FloppyImageModel(8e6, RAM_BASE, IMAGE_BASE)))

    def test_read_sector_after_recal_and_seek(self):
        def script(dut, out, wait_idle):
            yield from dut._drive.write(0b101)                       # motor on, side 0, HD
            yield from dut._step.write(2 | (3 << 8))                 # fast stepping: 2 ms, settle 3 ms
            yield from dut._recal.write(1)
            for _ in range(10):
                yield
            yield from wait_idle(dut._stepstatus.fields.busy)
            yield from dut._seek.write(5)
            for _ in range(10):
                yield
            yield from wait_idle(dut._stepstatus.fields.busy)
            out["pos"] = (yield dut._stepstatus.fields.pos)
            out["st"] = yield from self.read(dut, 5, 1, 7)
            out["seen"] = ((yield dut._seen.fields.track), (yield dut._seen.fields.head), (yield dut._seen.fields.sector))
            out["idx"] = yield dut._index_count.status
        out, mem, img = self.run_model(script)
        self.assertEqual(out["pos"], 5)
        self.assertEqual((out["st"]["done"], out["st"]["data_ok"], out["st"]["timeout"]), (1, 1, 0), out["st"])
        self.assertEqual(out["seen"], (5, 1, 7))
        lba = (5 * 2 + 1) * 18 + 6
        base = (RAM_BASE - 0x10000 + (0x20 << 12) + (1 << 9)) >> 2
        data = b"".join(mem[base + i].to_bytes(4, "little") for i in range(128))
        self.assertEqual(data, img[lba * 512:lba * 512 + 512])
        self.assertEqual(sorted(mem), list(range(base, base + 128)))

    def test_wrong_track_wrong_rate_motor_off_and_bad_block_time_out_or_refuse(self):
        def script(dut, out, wait_idle):
            yield from dut._step.write(2 | (3 << 8))
            yield from dut._drive.write(0b101)
            yield from dut._recal.write(1)
            for _ in range(10):
                yield
            yield from wait_idle(dut._stepstatus.fields.busy)
            out["wrong_track"] = yield from self.read(dut, 9, 0, 1, timeout=30)        # head is on track 0
            yield from dut._drive.write(0b001)                                          # DD rate on an HD disk
            out["wrong_rate"] = yield from self.read(dut, 0, 0, 1, timeout=30)
            yield from dut._drive.write(0b100)                                          # motor off
            out["motor_off"] = yield from self.read(dut, 0, 0, 1, timeout=30)
            yield from dut._drive.write(0b101)
            out["bad_block"] = yield from self.read(dut, 0, 0, 1, block=0xEE)
            out["bad_sector"] = yield from self.read(dut, 0, 0, 19, timeout=30)         # HD has 18 sectors per track
            out["good"] = yield from self.read(dut, 0, 0, 18)
        out, mem, img = self.run_model(script)
        for k in ("wrong_track", "wrong_rate", "motor_off", "bad_sector"):
            self.assertEqual((out[k]["timeout"], out[k]["data_ok"]), (1, 0), (k, out[k]))
        self.assertEqual((out["bad_block"]["bad_dma"], out["bad_block"]["data_ok"]), (1, 0))
        self.assertEqual((out["good"]["data_ok"], out["good"]["timeout"]), (1, 0), out["good"])

    def test_track_read_gives_the_whole_track(self):
        def script(dut, out, wait_idle):
            yield from dut._step.write(2 | (3 << 8))
            yield from dut._drive.write(0b101)
            yield from dut._recal.write(1)
            for _ in range(10):
                yield
            yield from wait_idle(dut._stepstatus.fields.busy)
            yield from dut._seek.write(3)
            for _ in range(10):
                yield
            yield from wait_idle(dut._stepstatus.fields.busy)
            yield from dut._target.write(3 | (1 << 8))
            yield from dut._dma.write(0x30)
            yield from dut._timeout.write(300)
            yield from dut._nsec.write(18)
            yield from dut._read.write(2)
            for _ in range(4):
                yield
            for _ in range(400000):
                yield
                if not (yield dut._status.fields.busy):
                    break
            out["ok"] = (yield dut._status.fields.data_ok), (yield dut._status.fields.timeout)
            out["mask"] = yield dut._trackmask.status
        out, mem, img = self.run_model(script)
        self.assertEqual(out["ok"], (1, 0))
        self.assertEqual(out["mask"], (1 << 18) - 1)
        lba0 = (3 * 2 + 1) * 18
        base = (RAM_BASE - 0x10000 + (0x30 << 12)) >> 2
        data = b"".join(mem[base + i].to_bytes(4, "little") for i in range(18 * 128))
        self.assertEqual(data, img[lba0 * 512:(lba0 + 18) * 512])

    def test_dd_media_geometry(self):
        img = image(1440)
        def script(dut, out, wait_idle):
            yield from dut._step.write(2 | (3 << 8))
            yield from dut._drive.write(0b001)                                          # DD rate matches the DD image
            yield from dut._recal.write(1)
            for _ in range(10):
                yield
            yield from wait_idle(dut._stepstatus.fields.busy)
            yield from dut._seek.write(2)
            for _ in range(10):
                yield
            yield from wait_idle(dut._stepstatus.fields.busy)
            out["st"] = yield from self.read(dut, 2, 1, 9, slot=0)
        out, mem, _ = self.run_model(script, hd_media=False, img=img)
        self.assertEqual(out["st"]["data_ok"], 1, out["st"])
        lba = (2 * 2 + 1) * 9 + 8
        base = (RAM_BASE - 0x10000 + (0x20 << 12)) >> 2
        self.assertEqual(b"".join(mem[base + i].to_bytes(4, "little") for i in range(128)), img[lba * 512:lba * 512 + 512])


if __name__ == "__main__":
    unittest.main()
