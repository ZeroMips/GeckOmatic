#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# Unit test of gateware/dram_port_mux.py against a model of the LiteDRAM crossbar's behaviour on a native port: commands are accepted with wait states, the
# write data request (`wdata.ready`) and the read data (`rdata.valid`) come as one-cycle strobes some cycles after the command, in order.

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "gateware"))

from migen import *
from migen.sim import passive

from litedram.common import LiteDRAMNativePort

from dram_port_mux import DRAMPortMux

LATENCY = 4

class Bench(Module):
    def __init__(self):
        self.port = LiteDRAMNativePort("both", address_width=24, data_width=64)
        self.submodules.mux = DRAMPortMux(self.port)

@passive
def dram_model(bench, mem, errors, ready_wait=2):
    """Command accepted after `ready_wait` cycles of waiting; data strobes LATENCY cycles after the accept, one per command, in order."""
    port = bench.port
    queue = []                                            # (due cycle, we, addr)
    mem_pending = []                                      # strobes issued this cycle: the write data is sampled in the cycle the strobe is visible
    cycle = 0
    wait  = 0
    while True:
        valid = (yield port.cmd.valid)
        yield port.cmd.ready.eq(0)
        if valid:
            wait += 1
            if wait > ready_wait:
                yield port.cmd.ready.eq(1)
        else:
            wait = 0
        accepted = valid and wait > ready_wait
        a, w = (yield port.cmd.addr), (yield port.cmd.we)
        # strobes of this cycle
        due = [q for q in queue if q[0] == cycle]
        yield port.wdata.ready.eq(0)
        yield port.rdata.valid.eq(0)
        if due:
            _, we, addr = due[0]
            queue.remove(due[0])
            if we:
                yield port.wdata.ready.eq(1)
            else:
                yield port.rdata.data.eq(mem.get(addr, 0xdead0000 | addr))
                yield port.rdata.valid.eq(1)
            mem_pending.append((we, addr))
        if accepted:
            queue.append((cycle + LATENCY, w, a))
            wait = 0
        yield
        # a write strobe in the previous cycle takes the data now on the port
        if mem_pending:
            we, addr = mem_pending.pop(0)
            if we:
                if not (yield port.wdata.valid):
                    errors.append(("write data not valid at strobe", addr))
                mem[addr] = (yield port.wdata.data)
        cycle += 1

def writer(bench, n, base):
    """Issues n write commands back to back; supplies the data from a queue, one beat per `wdata.ready` strobe."""
    w = bench.mux.wport
    for i in range(n):
        yield w.cmd.valid.eq(1)
        yield w.cmd.addr.eq(base + i)
        yield w.cmd.we.eq(1)
        yield
        while not (yield w.cmd.ready):
            yield
    yield w.cmd.valid.eq(0)

def writer_data(bench, n, base, written):
    w = bench.mux.wport
    for i in range(n):
        yield w.wdata.valid.eq(1)
        yield w.wdata.data.eq(0x1111000000000000 | (base + i))
        yield w.wdata.we.eq(0xff)
        yield
        while not (yield w.wdata.ready):
            yield
        written.append(base + i)
    yield w.wdata.valid.eq(0)

def reader(bench, addrs, got, delay=0):
    r = bench.mux.rport
    for _ in range(delay):
        yield
    for a in addrs:
        yield r.cmd.valid.eq(1)
        yield r.cmd.addr.eq(a)
        yield r.cmd.last.eq(1)
        yield r.rdata.ready.eq(1)
        yield
        while not (yield r.cmd.ready):
            yield
        yield r.cmd.valid.eq(0)
        n = 0
        while not (yield r.rdata.valid):
            yield
            n += 1
            assert n < 50, "no read data"
        got.append(((yield r.rdata.data), a))
        yield
        yield

def run(*gens):
    bench = Bench()
    mem, errors = {}, []
    run_simulation(bench, [dram_model(bench, mem, errors)] + [g(bench) for g in gens])
    return mem, errors

class TestDRAMPortMux(unittest.TestCase):
    def test_writes_reach_the_dram(self):
        written = []
        mem, errors = run(lambda b: writer(b, 20, 0x100), lambda b: writer_data(b, 20, 0x100, written))
        self.assertEqual(errors, [])
        self.assertEqual(sorted(mem), list(range(0x100, 0x114)))
        self.assertEqual(all(mem[0x100 + i] == 0x1111000000000000 | (0x100 + i) for i in range(20)), True)

    def test_reads_return_their_own_data(self):
        got = []
        mem, errors = run(lambda b: reader(b, [5, 6, 0x77], got))
        self.assertEqual(got, [(0xdead0000 | a, a) for a in (5, 6, 0x77)])

    def test_reads_between_a_write_burst(self):
        # Writes stream continuously while the reader asks for words; both must be complete and uncorrupted whatever the interleaving.
        for delay in (0, 3, 17, 40):
            written, got = [], []
            mem, errors = run(lambda b: writer(b, 30, 0x200), lambda b: writer_data(b, 30, 0x200, written),
                lambda b: reader(b, [1, 2, 3, 4, 5, 6], got, delay=delay))
            self.assertEqual(errors, [], delay)
            self.assertEqual(sorted(k for k in mem if k >= 0x200), list(range(0x200, 0x21e)), delay)
            self.assertTrue(all(mem[0x200 + i] == 0x1111000000000000 | (0x200 + i) for i in range(30)), delay)
            self.assertEqual(got, [(0xdead0000 | a, a) for a in (1, 2, 3, 4, 5, 6)], delay)
            self.assertEqual(written, list(range(0x200, 0x21e)), delay)

    def test_read_after_write_sees_the_data(self):
        got = []
        written = []
        mem, errors = run(lambda b: writer(b, 4, 0x300), lambda b: writer_data(b, 4, 0x300, written),
            lambda b: reader(b, [0x300, 0x303], got, delay=60))
        self.assertEqual(got, [(0x1111000000000300, 0x300), (0x1111000000000303, 0x303)])

if __name__ == "__main__":
    unittest.main()
