#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# Simulation tests of the floppy reader (gateware/floppy.py) against the Python MFM reference and track generator (tools/mfmtrack.py): decoder bytes (also with
# jitter, DD timing), header/data records, the sector reader into a Wishbone memory (good sector, wrong sector, bad data CRC, timeout, bad DMA block) and the stepper.
# The half cell is 8 clocks (decoder tests) or 5 clocks (reader tests) here; a real HD half cell is 1 us = 50-58 clocks, which would make the simulation far too slow.

import os
import sys
import unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.join(ROOT, "gateware"))
sys.path.insert(0, os.path.join(ROOT, "tools"))

from migen import *
from migen.sim import passive

from floppy import MFMDecoder, FloppyReader, Stepper, crc16_ccitt_byte
import mfmtrack as mt

CELL = 8
CELL_R = 5          # half cell of the reader tests (clocks); the sys clock of that bench is 5 MHz so that the default `cell` register is this


def track_intervals(sectors, **kw):
    return mt.cells_to_intervals(mt.build_track(sectors, **kw))


class DecoderBench(Module):
    def __init__(self):
        self.submodules.dec = MFMDecoder()


def run_decoder(intervals, cell=CELL):
    """-> list of (byte, is_sync) the gateware decoder produces for these intervals (half cells)."""
    dut = DecoderBench()
    got = []

    def stim():
        yield dut.dec.cell.eq(cell)
        yield
        for bit in mt.flux_clocks(intervals, cell):
            yield dut.dec.flux.eq(bit)
            yield
            if (yield dut.dec.stb):
                got.append(((yield dut.dec.data), bool((yield dut.dec.is_sync))))
        yield dut.dec.flux.eq(0)
        for _ in range(8):
            yield
            if (yield dut.dec.stb):
                got.append(((yield dut.dec.data), bool((yield dut.dec.is_sync))))

    run_simulation(dut, stim())
    return got


class TestMFMDecoder(unittest.TestCase):
    def test_crc_function(self):
        class B(Module):
            def __init__(self):
                self.crc, self.d, self.out = Signal(16), Signal(8), Signal(16)
                self.comb += self.out.eq(crc16_ccitt_byte(self.crc, self.d))
        b = B()
        data = bytes([0xA1, 0xA1, 0xA1, 0xFE, 1, 2, 3, 2])

        def t():
            crc = 0xFFFF
            for x in data:
                yield b.crc.eq(crc)
                yield b.d.eq(x)
                yield
                crc = yield b.out
            self.assertEqual(crc, mt.crc16(data))
        run_simulation(b, t())

    def test_bytes_equal_reference(self):
        iv = track_intervals(mt.iso_sectors(2, 0, spt=2), gap4a=8, gap1=4)
        got = run_decoder(iv)
        ref = mt.decode_bytes(iv)
        self.assertEqual(got, ref)
        self.assertEqual(sum(1 for _, s in got if s), 2 * 6)            # three sync A1 before the header and three before the data of each sector (the index record has the C2 marks)
        self.assertGreater(len(got), 2 * 540)

    def test_jitter(self):
        iv = mt.jitter_intervals(track_intervals(mt.iso_sectors(2, 1, spt=2), gap4a=8, gap1=4), 0.2, seed=7)
        recs = mt.parse_records(run_decoder(iv, cell=10))
        self.assertEqual([r for r in recs if r[0] == "data" and r[2]].__len__(), 2)

    def test_dd_uses_double_cell(self):
        # the same stream with the half cell of DD (16 clocks): the decoder just gets `cell` = 16
        iv = track_intervals(mt.iso_sectors(0, 0, spt=1), gap4a=4, gap1=2)
        self.assertEqual(run_decoder(iv, cell=16), mt.decode_bytes(iv))

    def test_error_loses_alignment_until_next_sync(self):
        s = mt.iso_sectors(1, 0, spt=1)
        iv = track_intervals(s, gap4a=4, gap1=2)
        bad = list(iv)
        # a 6 half cell interval in the middle of the data record, then the stream goes on: the record is lost, a record after a good sync is fine again
        pos = len(iv) // 2
        bad[pos] = 6
        tail = track_intervals(mt.iso_sectors(1, 0, spt=1), gap4a=4, gap1=2)
        recs = mt.parse_records(run_decoder(bad + tail))
        self.assertEqual(len([r for r in recs if r[0] == "data" and r[2]]), 1)


class ReaderBench(Module):
    def __init__(self, sys_clk_freq=CELL_R * 1e6, ram_base=0x40000000):
        self.pads = Record([("index", 1), ("motor", 1), ("dir", 1), ("step", 1), ("wdata", 1), ("wgate", 1), ("rdata", 1), ("side", 1)])
        self.submodules.fl = FloppyReader(self.pads, sys_clk_freq, ram_base)
        self.mem = {}


def read_sector(sectors, track, head, sector, block=0x20, off=1, repeat=2, timeout_ms=700, hd=True, jitter=None, cell_override=None, extra_idle=0, track_read=False, nsec=None, **kw):
    """Run the reader on `repeat` revolutions of the track; -> (status fields, memory dict (word address -> value), seen)."""
    dut = ReaderBench()
    fl, pads = dut.fl, dut.pads
    ints = track_intervals(sectors, **kw)
    if jitter:
        ints = mt.jitter_intervals(ints, jitter)
    out = {}

    @passive
    def memory():
        while True:
            yield fl.bus.ack.eq(0)
            yield
            if (yield fl.bus.cyc) and (yield fl.bus.stb) and (yield fl.bus.we):
                dut.mem[(yield fl.bus.adr)] = (yield fl.bus.dat_w)
                yield fl.bus.ack.eq(1)
                yield

    def stim():
        yield pads.rdata.eq(1)
        yield pads.index.eq(1)
        yield from fl._drive.write((1 if hd else 0) << 2)
        yield from fl._target.write(track | (head << 8) | (sector << 16))
        yield from fl._dma.write(block | (off << 8))
        yield from fl._timeout.write(timeout_ms)
        for _ in range(4):
            yield
        if nsec is not None:
            yield from fl._nsec.write(nsec)
        yield from fl._read.write(2 if track_read else 1)
        for _ in range(4):
            yield
        cell = (CELL_R if hd else 2 * CELL_R)
        for rev in range(repeat):
            yield pads.index.eq(0)
            for _ in range(4):
                yield
            yield pads.index.eq(1)
            prev, n = 0, 0
            for bit in mt.flux_clocks(ints, cell):
                yield pads.rdata.eq(0 if (bit or prev) else 1)       # a 2 clock low pulse; the falling edge is the flux transition (the intervals stay exact)
                prev = bit
                yield
                n += 1
                if n % 32 == 0 and not (yield fl._status.fields.busy):     # stop as soon as the reader is done
                    break
            yield pads.rdata.eq(1)
            if not (yield fl._status.fields.busy):
                break
        for _ in range(extra_idle):
            yield
        for _ in range(60):
            yield
        # (the CSRStatus registers are not part of this bench's design: read the field signals, packed like the registers)
        names = dict(busy=0, done=1, data_ok=2, hdr_seen=3, data_crc=4, hdr_crc=5, timeout=6, overrun=7, deleted=8, aborted=9, bad_dma=10, decode_errors=16)
        out["status"] = 0
        for k, o in names.items():
            out["status"] |= (yield getattr(fl._status.fields, k)) << o
        out["mask"] = yield fl._trackmask.status
        out["seen"] = 0
        for k, o in dict(track=0, head=8, sector=16, headers=24).items():
            out["seen"] |= (yield getattr(fl._seen.fields, k)) << o

    run_simulation(dut, [stim(), memory()])
    return out, dut.mem


def status_fields(v):
    names = dict(busy=0, done=1, data_ok=2, hdr_seen=3, data_crc=4, hdr_crc=5, timeout=6, overrun=7, deleted=8, aborted=9, bad_dma=10)
    d = {k: (v >> o) & 1 for k, o in names.items()}
    d["decode_errors"] = (v >> 16) & 0xFF
    return d


def mem_bytes(mem, base_word, n=512):
    out = bytearray()
    for i in range(n // 4):
        out += mem.get(base_word + i, 0xDEADBEEF).to_bytes(4, "little")
    return bytes(out)


class TestReader(unittest.TestCase):
    RAM_BASE = 0x40000000

    def word_base(self, block, off):
        return (self.RAM_BASE - 0x10000 + (block << 12) + (off << 9)) >> 2

    def sectors(self, cyl=5, head=1, spt=3):
        return mt.iso_sectors(cyl, head, spt=spt)

    def test_reads_the_wanted_sector(self):
        secs = self.sectors()
        out, mem = read_sector(secs, 5, 1, 2, block=0x20, off=3, gap4a=8, gap1=4)
        st = status_fields(out["status"])
        self.assertEqual((st["done"], st["data_ok"], st["hdr_seen"], st["data_crc"], st["timeout"], st["overrun"]), (1, 1, 1, 0, 0, 0), st)
        want = [s for s in secs if s["r"] == 2][0]["data"]
        self.assertEqual(mem_bytes(mem, self.word_base(0x20, 3)), want)
        self.assertEqual(sorted(mem), list(range(self.word_base(0x20, 3), self.word_base(0x20, 3) + 128)))      # nothing else was written
        self.assertEqual((out["seen"] >> 0) & 0xFF, 5)
        self.assertLessEqual(st["decode_errors"], 1)          # at most the first interval of the stream (idle before the first transition is out of range)

    def test_track_read_collects_all_sectors_in_any_order(self):
        secs = mt.iso_sectors(5, 1, spt=4, interleave=2)               # physical order 1 3 2 4
        self.assertEqual([s["r"] for s in secs], [1, 3, 2, 4])
        out, mem = read_sector(secs, 5, 1, 0, block=0x20, off=0, track_read=True, nsec=4, gap4a=4, gap1=2, repeat=3)
        st = status_fields(out["status"])
        self.assertEqual((st["done"], st["data_ok"], st["timeout"], st["data_crc"], st["overrun"]), (1, 1, 0, 0, 0), st)
        self.assertEqual(out["mask"], 0b1111)
        base = self.word_base(0x20, 0)
        for s in secs:
            self.assertEqual(mem_bytes(mem, base + (s["r"] - 1) * 128), s["data"], s["r"])
        self.assertEqual(sorted(mem), list(range(base, base + 4 * 128)))     # nothing outside the track buffer

    def test_track_read_with_a_bad_sector_times_out_with_a_partial_result(self):
        secs = mt.iso_sectors(5, 1, spt=3)
        secs[1]["bad_data_crc"] = True                                  # sector 2
        out, mem = read_sector(secs, 5, 1, 0, block=0x20, off=0, track_read=True, nsec=3, timeout_ms=40, gap4a=4, gap1=2, repeat=2, extra_idle=20000)
        st = status_fields(out["status"])
        self.assertEqual((st["done"], st["data_ok"], st["timeout"], st["data_crc"]), (1, 0, 1, 1), st)
        self.assertEqual(out["mask"], 0b101)                            # sectors 1 and 3 are good
        base = self.word_base(0x20, 0)
        self.assertEqual(mem_bytes(mem, base), secs[0]["data"])
        self.assertEqual(mem_bytes(mem, base + 2 * 128), secs[2]["data"])

    def test_track_buffer_beyond_the_ram_is_refused(self):
        out, mem = read_sector([], 0, 0, 0, block=0xEC, off=0, track_read=True, nsec=18, repeat=0)     # 18 sectors do not fit below block $EE
        st = status_fields(out["status"])
        self.assertEqual((st["bad_dma"], st["done"], st["busy"]), (1, 1, 0), st)

    def test_dd_rate(self):
        secs = self.sectors(cyl=0, head=0, spt=2)
        out, mem = read_sector(secs, 0, 0, 1, hd=False, gap4a=4, gap1=2)
        st = status_fields(out["status"])
        self.assertEqual((st["data_ok"], st["data_crc"]), (1, 0), st)
        self.assertEqual(mem_bytes(mem, self.word_base(0x20, 1)), secs[0]["data"])

    def test_jitter(self):
        secs = self.sectors(spt=2)
        out, mem = read_sector(secs, 5, 1, 1, jitter=0.1, gap4a=4, gap1=2)      # (0.2 as in the decoder test is the edge of the window at 5 clocks per half cell)
        self.assertEqual(status_fields(out["status"])["data_ok"], 1)
        self.assertEqual(mem_bytes(mem, self.word_base(0x20, 1)), secs[0]["data"])

    def test_bad_data_crc_is_reported(self):
        secs = self.sectors(spt=2)
        secs[1]["bad_data_crc"] = True
        out, mem = read_sector(secs, 5, 1, 2, gap4a=4, gap1=2)
        st = status_fields(out["status"])
        self.assertEqual((st["done"], st["data_ok"], st["data_crc"], st["hdr_seen"]), (1, 0, 1, 1), st)

    def test_deleted_mark(self):
        secs = self.sectors(spt=1)
        secs[0]["deleted"] = True
        out, mem = read_sector(secs, 5, 1, 1, gap4a=4, gap1=2)
        st = status_fields(out["status"])
        self.assertEqual((st["data_ok"], st["deleted"]), (1, 1), st)

    def test_wrong_track_times_out_and_tells_where_the_head_is(self):
        secs = self.sectors(cyl=7, spt=2)
        out, mem = read_sector(secs, 3, 1, 1, timeout_ms=3, repeat=3, gap4a=4, gap1=2, extra_idle=40000)
        st = status_fields(out["status"])
        self.assertEqual((st["timeout"], st["data_ok"], st["hdr_seen"]), (1, 0, 0), st)
        self.assertEqual(out["seen"] & 0xFF, 7)
        self.assertEqual(mem, {})

    def test_bad_header_crc(self):
        secs = self.sectors(spt=2)
        secs[0]["bad_header_crc"] = True
        out, mem = read_sector(secs, 5, 1, 1, timeout_ms=3, repeat=3, gap4a=4, gap1=2, extra_idle=40000)
        st = status_fields(out["status"])
        self.assertEqual((st["timeout"], st["hdr_crc"], st["hdr_seen"]), (1, 1, 0), st)

    def test_no_signal_times_out(self):
        out, mem = read_sector([], 0, 0, 1, timeout_ms=1, repeat=0, extra_idle=20000)
        st = status_fields(out["status"])
        self.assertEqual((st["done"], st["timeout"], st["busy"]), (1, 1, 0), st)

    def test_dma_block_outside_ram_is_refused(self):
        for block in (0x05, 0xEE, 0xFF):
            out, mem = read_sector([], 0, 0, 1, block=block, repeat=0)
            st = status_fields(out["status"])
            self.assertEqual((st["bad_dma"], st["done"], st["busy"]), (1, 1, 0), (block, st))


class StepperBench(Module):
    def __init__(self):
        self.submodules.st = Stepper(1e6, max_steps=12)        # pulse 4 clocks
        self.pulses = 0


class TestStepper(unittest.TestCase):
    def run_cmds(self, cmds):
        dut = StepperBench()
        st = dut.st
        log = []

        def stim():
            yield st.rate_ms.eq(2)
            yield st.settle_ms.eq(3)
            for cmd, arg in cmds:
                if cmd == "recal":
                    yield st.recal.eq(1)
                else:
                    yield st.target.eq(arg)
                    yield st.seek.eq(1)
                yield
                yield st.recal.eq(0)
                yield st.seek.eq(0)
                pulses, dirs, prev = 0, [], 1
                for _ in range(40000):
                    yield
                    step = yield st.step_n
                    if prev and not step:
                        pulses += 1
                        dirs.append((yield st.dir_n))
                    prev = step
                    if not (yield st.busy):
                        break
                log.append((cmd, pulses, dirs, (yield st.pos), (yield st.pos_valid)))
                for _ in range(10):
                    yield

        @passive
        def ms():
            n = 0
            while True:
                n += 1
                yield st.ms_tick.eq(1 if n % 50 == 0 else 0)
                yield

        run_simulation(dut, [stim(), ms()])
        return log

    def test_recal_seek_and_back(self):
        log = self.run_cmds([("seek", 3), ("recal", 0), ("seek", 4), ("seek", 4), ("seek", 1)])
        # a seek before the first recal is ignored (position unknown)
        self.assertEqual(log[0][1:], (0, [], 0, 0))
        # recal: max_steps pulses outwards (direction line high), position 0
        self.assertEqual(log[1][1], 12)
        self.assertTrue(all(d == 1 for d in log[1][2]))
        self.assertEqual(log[1][3:], (0, 1))
        # seek 4: four steps inwards (direction line low)
        self.assertEqual((log[2][1], log[2][2], log[2][3]), (4, [0, 0, 0, 0], 4))
        # seek to the same track: nothing
        self.assertEqual((log[3][1], log[3][3]), (0, 4))
        # seek 1: three steps outwards
        self.assertEqual((log[4][1], log[4][2], log[4][3]), (3, [1, 1, 1], 1))


if __name__ == "__main__":
    unittest.main()
