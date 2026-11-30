#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# Unit test of the scanout capture (gateware/scanout_capture.py): a synthetic pixel stream (frames of W x H pixels with line and frame blanking,
# unique pixel values) in the pixel clock domain, a model of the DRAM native write port in sys. Sys 10 ns, pixel 40 ns.

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "gateware"))

from migen import *
from migen.sim import passive

from litedram.common import LiteDRAMNativePort

from scanout_capture import ScanoutCapture, SETTLE

W, H, HBLANK, VBLANK = 12, 6, 5, 60       # a frame: H lines of W pixels, HBLANK clocks between lines, VBLANK clocks between frames
THRESHOLD = 30                            # > HBLANK, < VBLANK
FB_WORD = 100                             # word address of the buffer in the port
FB_WORDS = W * H // 4                     # 64-bit words per frame

def pixel(frame, y, x):
    return ((frame * 3 + y) * 16 + x) & 0xfff

class Bench(Module):
    def __init__(self, fb_words=FB_WORDS):
        self.clock_domains.cd_sys = ClockDomain("sys")
        self.clock_domains.cd_pix = ClockDomain("pix")
        self.port = LiteDRAMNativePort("write", address_width=24, data_width=64)
        self.submodules.dut = ScanoutCapture(self.port, cd_pix="pix", fb_word=FB_WORD, fb_words=fb_words, blank_threshold=THRESHOLD, fifo_depth=64)

@passive
def source(dut, nframes, start_frame=0):
    """Pixel stream generator (pixel clock): frames with blanking, forever after `nframes` it only blanks."""
    for f in range(start_frame, start_frame + nframes):
        for y in range(H):
            for x in range(W):
                p = pixel(f, y, x)
                yield dut.dut.de.eq(1)
                yield dut.dut.red.eq((p >> 8) & 0xf)
                yield dut.dut.green.eq((p >> 4) & 0xf)
                yield dut.dut.blue.eq(p & 0xf)
                yield
            yield dut.dut.de.eq(0)
            for _ in range(HBLANK):
                yield
        for _ in range(VBLANK):
            yield
    while True:
        yield dut.dut.de.eq(0)
        yield

@passive
def dram(dut, mem, stall=lambda t: False):
    """Native write port model: commands and data in order, optional stalls."""
    port = dut.port
    addrs, t = [], 0
    while True:
        st = stall(t)
        yield port.cmd.ready.eq(0 if st else 1)
        yield port.wdata.ready.eq(0 if st else 1)
        if (yield port.cmd.valid) and not st:
            addrs.append((yield port.cmd.addr))
        if (yield port.wdata.valid) and not st:
            mem[addrs.pop(0)] = (yield port.wdata.data)
        yield
        t += 1

def csr_write(dut, csr, value):
    yield csr.storage.eq(value)
    yield csr.re.eq(1)
    yield
    yield csr.re.eq(0)
    yield

def wait_done(dut, limit=6000):
    for _ in range(limit):
        if (yield dut.status.status) & 0b10:
            return
        yield
    raise AssertionError("capture did not finish")

def pixels_of(mem, n):
    out = []
    for i in range(n):
        w = mem.get(FB_WORD + i // 4, 0)
        out.append((w >> (16 * (i % 4))) & 0xffff)
    return out

class TestScanoutCapture(unittest.TestCase):
    def run_bench(self, gen, nframes=6, fb_words=FB_WORDS, stall=lambda t: False):
        dut = Bench(fb_words)
        mem = {}
        run_simulation(dut, {"sys": [gen(dut.dut, mem), dram(dut, mem, stall)], "pix": [source(dut, nframes)]}, clocks={"sys": 10, "pix": 40})
        return mem

    def test_grab_one_frame(self):
        res = {}
        def gen(dut, mem):
            for _ in range(200):
                yield                       # mid-stream: the source is running
            yield from csr_write(dut, dut.control, 1)
            for _ in range(60):
                yield
            res["busy"] = (yield dut.status.status) & 1
            for _ in range(3000):
                yield
            res["status"] = (yield dut.status.status)
            res["frames"] = (yield dut.frame.status)
            res["pixels"] = (yield dut.pixels.status)
            res["width"] = (yield dut.line_pixels.status)
        mem = self.run_bench(gen)
        self.assertEqual(res["busy"], 1)
        self.assertEqual(res["status"], 0b010)         # done, not busy, not bad
        self.assertEqual(res["frames"], 1)
        self.assertEqual(res["pixels"], W * H)
        self.assertEqual(res["width"], W)
        got = pixels_of(mem, W * H)
        # which frame was grabbed is not fixed (the first complete frame after the grab), but its pixels are: find the frame number
        frame_candidates = [fr for fr in range(0, 8) if got[0] == pixel(fr, 0, 0)]
        self.assertEqual(len(frame_candidates), 1, got[:4])
        fr = frame_candidates[0]
        expect = [pixel(fr, y, x) for y in range(H) for x in range(W)]
        self.assertEqual(got, expect)
        self.assertGreater(fr, 0)                       # not the frame that was already running at the grab

    def test_second_grab_gets_a_later_frame(self):
        res = {}
        def gen(dut, mem):
            for _ in range(200):
                yield
            yield from csr_write(dut, dut.control, 1)
            yield from wait_done(dut)
            res["first"] = pixels_of(mem, 1)[0]
            yield from csr_write(dut, dut.control, 2)      # clear
            self.assertEqual((yield dut.status.status), 0)
            yield from csr_write(dut, dut.control, 1)
            yield from wait_done(dut)
            res["second"] = pixels_of(mem, 1)[0]
            res["frames"] = (yield dut.frame.status)
        self.run_bench(gen, nframes=12)
        self.assertEqual(res["frames"], 2)
        self.assertNotEqual(res["first"], res["second"])

    def test_dram_stall_marks_frame_bad(self):
        res = {}
        def gen(dut, mem):
            yield from csr_write(dut, dut.control, 1)
            for _ in range(2 * (W * H * 4 + VBLANK * 4 + SETTLE) + 800):
                yield
            res["status"] = (yield dut.status.status)
        # the DRAM does not accept data for a long time in the middle of the capture window: the 64-deep FIFO overflows
        self.run_bench(gen, nframes=8, stall=lambda t: 300 < t < 2200)
        self.assertTrue(res["status"] & 0b100, res)     # bad

    def test_frame_larger_than_buffer_is_bad_and_does_not_write_beyond(self):
        res = {}
        def gen(dut, mem):
            yield from csr_write(dut, dut.control, 1)
            for _ in range(2 * (W * H * 4 + VBLANK * 4 + SETTLE) + 400):
                yield
            res["status"] = (yield dut.status.status)
        mem = self.run_bench(gen, nframes=8, fb_words=FB_WORDS - 2)
        self.assertTrue(res["status"] & 0b100, res)
        self.assertTrue(all(FB_WORD <= a < FB_WORD + FB_WORDS - 2 for a in mem), sorted(mem))

FB_BUS = 0x47000000
FRAME_BYTES = FB_WORDS * 8

def buffer_pixels(mem, buf, n=W * H):
    base = FB_WORD + buf * FB_WORDS
    return [(mem.get(base + i // 4, 0) >> (16 * (i % 4))) & 0xffff for i in range(n)]

def frame_number(pixels):
    """Which source frame a buffer holds, from its first pixel (None if it is not a whole frame of the source)."""
    for fr in range(0, 40):
        if pixels == [pixel(fr, y, x) for y in range(H) for x in range(W)]:
            return fr
    return None

def last_buf(dut):
    return ((yield dut.last_addr.status) - FB_BUS) // FRAME_BYTES

class TestContinuous(unittest.TestCase):
    run_bench = TestScanoutCapture.run_bench

    def test_frames_come_one_after_the_other_into_alternating_buffers(self):
        seen = []
        def gen(dut, mem):
            yield from csr_write(dut, dut.mode, 1)
            last = (yield dut.frame.status)
            for _ in range(8000):
                yield
                f = (yield dut.frame.status)
                if f != last:
                    last = f
                    lb = yield from last_buf(dut)
                    seen.append((lb, frame_number(buffer_pixels(mem, lb))))
        self.run_bench(gen, nframes=14)
        self.assertGreaterEqual(len(seen), 6, seen)
        numbers = [n for b, n in seen]
        self.assertNotIn(None, numbers)                                       # every reported buffer is one whole frame
        self.assertTrue(all(b - a == 1 for a, b in zip(numbers, numbers[1:])), numbers)     # no frame is skipped
        bufs = [b for b, n in seen]
        self.assertTrue(all(a != b for a, b in zip(bufs, bufs[1:])), bufs)    # A, B, A, B ...

    def test_a_locked_buffer_is_not_overwritten_and_the_frame_is_dropped(self):
        res = {}
        def gen(dut, mem):
            yield from csr_write(dut, dut.mode, 1)
            while (yield dut.frame.status) < 2:
                yield
            held = yield from last_buf(dut)
            res["held_frame"] = frame_number(buffer_pixels(mem, held))
            yield dut.dma_buf.eq(held)
            yield dut.dma_busy.eq(1)
            f0 = (yield dut.frame.status)
            for _ in range(5 * 700):                                          # about five frame times with the buffer locked
                yield
            res["frames_while_locked"] = (yield dut.frame.status) - f0
            res["held_unchanged"] = frame_number(buffer_pixels(mem, held)) == res["held_frame"]
            yield dut.dma_busy.eq(0)
            for _ in range(3 * 700):
                yield
            res["frames_after_unlock"] = (yield dut.frame.status) - f0 - res["frames_while_locked"]
            res["held_overwritten_after_unlock"] = frame_number(buffer_pixels(mem, held)) != res["held_frame"]
        self.run_bench(gen, nframes=25)
        self.assertTrue(res["held_unchanged"], res)
        self.assertLessEqual(res["frames_while_locked"], 1, res)              # the other buffer may complete once, then the capture waits
        self.assertGreaterEqual(res["frames_after_unlock"], 1, res)
        self.assertTrue(res["held_overwritten_after_unlock"], res)

    def test_stopping_the_mode_ends_the_capture_after_the_current_frame(self):
        res = {}
        def gen(dut, mem):
            yield from csr_write(dut, dut.mode, 1)
            while (yield dut.frame.status) < 2:
                yield
            yield from csr_write(dut, dut.mode, 0)
            for _ in range(2 * 700):
                yield
            f = (yield dut.frame.status)
            for _ in range(4 * 700):
                yield
            res["still_counting"] = (yield dut.frame.status) != f
            res["busy"] = (yield dut.status.status) & 1
        self.run_bench(gen, nframes=20)
        self.assertFalse(res["still_counting"], res)
        self.assertEqual(res["busy"], 0, res)

if __name__ == "__main__":
    unittest.main()
