#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# Unit test of gateware/frame_dma.py against a model of a LiteDRAM read port (commands accepted with wait states, read data as strobes some cycles later in
# order) and a stream sink with random backpressure: words in order, exactly fb_words per start, `last` on the final word, busy/done/frames, a start while busy ignored.

import os
import random
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "gateware"))

from migen import *
from migen.sim import passive

from litex.soc.interconnect import stream

from litedram.common import LiteDRAMNativePort

from frame_dma import FrameDMA

FB_WORD, FB_WORDS = 0x100, 20

def word(addr): return 0xD00D000000000000 | addr

class Bench(Module):
    def __init__(self, with_buf=False):
        self.port = LiteDRAMNativePort("read", address_width=24, data_width=64)
        self.sink = stream.Endpoint([("data", 64)])
        self.buf = Signal()
        self.submodules.dut = FrameDMA(self.port, self.sink, FB_WORD, FB_WORDS, buf=self.buf if with_buf else None)

@passive
def dram_model(bench, latency=4, ready_wait=1):
    port = bench.port
    queue, cycle, wait = [], 0, 0
    while True:
        valid = (yield port.cmd.valid)
        yield port.cmd.ready.eq(0)
        accepted = False
        if valid:
            wait += 1
            if wait > ready_wait:
                yield port.cmd.ready.eq(1)
                accepted = True
        else:
            wait = 0
        addr = (yield port.cmd.addr)
        yield port.rdata.valid.eq(0)
        due = [q for q in queue if q[0] == cycle]
        if due:
            queue.remove(due[0])
            yield port.rdata.data.eq(word(due[0][1]))
            yield port.rdata.valid.eq(1)
        if accepted:
            queue.append((cycle + latency, addr))
            wait = 0
        yield
        cycle += 1

@passive
def sink_model(bench, got, rnd, stall):
    s = bench.sink
    while True:
        yield s.ready.eq(0 if (stall and rnd.random() < 0.5) else 1)
        yield
        if (yield s.valid) and (yield s.ready):
            got.append(((yield s.data), (yield s.last)))

def start(dut):
    yield dut.start.re.eq(1)
    yield dut.start.r.eq(1)
    yield
    yield dut.start.re.eq(0)
    yield dut.start.r.eq(0)

def wait_idle(dut, limit=2000):
    for _ in range(limit):
        yield
        if not ((yield dut.status.status) & 1):
            return
    raise AssertionError("frame never finished")

def run(test, stall=False):
    bench = Bench()
    got = []
    run_simulation(bench, [test(bench.dut, got), dram_model(bench), sink_model(bench, got, random.Random(3), stall)])
    return got

class TestFrameDMA(unittest.TestCase):
    def test_one_frame_in_order(self):
        for stall in (False, True):
            def test(dut, got):
                yield from start(dut)
                yield from wait_idle(dut)
                for _ in range(20): yield                                   # nothing more arrives
                self.assertEqual((yield dut.status.status), 0b10)
                self.assertEqual((yield dut.frames.status), 1)
                self.assertEqual((yield dut.words.status), FB_WORDS)
            got = run(test, stall)
            self.assertEqual([d for d, l in got], [word(FB_WORD + i) for i in range(FB_WORDS)], stall)
            self.assertEqual([l for d, l in got], [0] * (FB_WORDS - 1) + [1], stall)

    def test_two_frames_and_start_while_busy(self):
        def test(dut, got):
            yield from start(dut)
            for _ in range(3): yield
            yield from start(dut)                                           # ignored: busy
            yield from wait_idle(dut)
            yield from start(dut)
            yield
            self.assertEqual((yield dut.status.status) & 2, 0)              # done is cleared by a start
            yield from wait_idle(dut)
            for _ in range(20): yield
            self.assertEqual((yield dut.frames.status), 2)
        got = run(test, stall=True)
        self.assertEqual(len(got), 2 * FB_WORDS)
        self.assertEqual([d for d, l in got], [word(FB_WORD + i) for i in range(FB_WORDS)] * 2)

    def test_second_buffer_is_read_when_selected_and_the_lock_outputs_follow(self):
        res = {}
        def test(dut, got):
            yield bench_holder[0].buf.eq(1)
            yield
            yield from start(dut)
            yield
            yield
            res["busy"], res["buf"] = (yield dut.busy_out), (yield dut.buf_out)
            yield bench_holder[0].buf.eq(0)                              # changing the input mid-frame does not change the buffer being read
            yield from wait_idle(dut)
            for _ in range(10): yield
            res["busy_after"] = (yield dut.busy_out)
        bench_holder = []
        bench = Bench(with_buf=True)
        bench_holder.append(bench)
        got = []
        run_simulation(bench, [test(bench.dut, got), dram_model(bench), sink_model(bench, got, random.Random(3), True)])
        self.assertEqual(res, {"busy": 1, "buf": 1, "busy_after": 0})
        self.assertEqual([d for d, l in got], [word(FB_WORD + FB_WORDS + i) for i in range(FB_WORDS)])

    def test_idle_without_start(self):
        def test(dut, got):
            for _ in range(50): yield
            self.assertEqual((yield dut.status.status), 0)
        self.assertEqual(run(test), [])

if __name__ == "__main__":
    unittest.main()
