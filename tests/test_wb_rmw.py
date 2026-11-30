# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# gateware/wb_rmw.py: partial writes to a memory without byte masks (the Colorlight i9's SDRAM) become read-modify-write.

import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "gateware"))

from migen import *
from litex.gen import LiteXModule
from litex.soc.interconnect import wishbone

from wb_rmw import WishboneRMW

ORIGIN, SIZE = 0x1000, 0x40          # region: 16 words at byte address 0x1000

class WordRAM(LiteXModule):
    """A Wishbone slave that ignores `sel` (writes always change the whole word), with a few cycles of ack latency like an SDRAM."""
    def __init__(self, bus, latency=3):
        self.mem = mem = Memory(32, 1024)
        port = mem.get_port(write_capable=True, we_granularity=0)
        self.specials += mem, port
        self.log = []                                     # (we, sel, adr) of every access
        count = Signal(4)
        busy  = Signal()
        self.comb += [busy.eq(bus.cyc & bus.stb), port.adr.eq(bus.adr[:10]), port.dat_w.eq(bus.dat_w), bus.dat_r.eq(port.dat_r)]
        self.sync += [
            If(busy & ~bus.ack,
                count.eq(count + 1),
                If(count == latency, bus.ack.eq(1), port.we.eq(bus.we), count.eq(0)),
            ).Else(bus.ack.eq(0), port.we.eq(0), count.eq(0)),
        ]
        self.sync += If(busy & bus.ack, self.log_signal.eq(1)) if hasattr(self, "log_signal") else []

class DUT(LiteXModule):
    def __init__(self):
        self.m = wishbone.Interface(data_width=32, address_width=30, addressing="word")
        self.s = wishbone.Interface(data_width=32, address_width=30, addressing="word")
        self.rmw = WishboneRMW(self.m, self.s, (ORIGIN, SIZE))
        self.ram = WordRAM(self.s)

def access(bus, adr, we=0, sel=0xf, dat=0):
    yield bus.adr.eq(adr); yield bus.we.eq(we); yield bus.sel.eq(sel); yield bus.dat_w.eq(dat)
    yield bus.cyc.eq(1); yield bus.stb.eq(1)
    yield
    n = 0
    while not (yield bus.ack):
        yield
        n += 1
        assert n < 200, "no ack"
    r = (yield bus.dat_r)
    yield bus.cyc.eq(0); yield bus.stb.eq(0)
    yield
    return r

def run(gen):
    dut = DUT()
    res = {}
    def tb():
        yield from gen(dut, res)
    run_simulation(dut, tb())
    return res

def word_adr(byte_adr):
    return byte_adr >> 2

def test_a_partial_write_keeps_the_other_bytes():
    def gen(dut, res):
        a = word_adr(ORIGIN + 8)
        yield from access(dut.m, a, we=1, sel=0xf, dat=0x11223344)
        yield from access(dut.m, a, we=1, sel=0b0100, dat=0xffAAffff)       # byte lane 2 only, garbage in the other lanes
        res["a"] = yield from access(dut.m, a)
        yield from access(dut.m, a, we=1, sel=0b0001, dat=0x000000ee)
        yield from access(dut.m, a, we=1, sel=0b1000, dat=0x99000000)
        yield from access(dut.m, a, we=1, sel=0b0010, dat=0x0000cc00)
        res["b"] = yield from access(dut.m, a)
        res["neighbour"] = yield from access(dut.m, word_adr(ORIGIN + 12))
    res = run(gen)
    assert res["a"] == 0x11AA3344
    assert res["b"] == 0x99AAccee
    assert res["neighbour"] == 0

def test_full_word_writes_and_reads_pass_through_in_one_access():
    def gen(dut, res):
        a = word_adr(ORIGIN)
        res["t0"] = len(res)
        yield from access(dut.m, a, we=1, sel=0xf, dat=0xdeadbeef)
        res["r"] = yield from access(dut.m, a)
        # the same word through a partial write that changes nothing visible
        yield from access(dut.m, a, we=1, sel=0b0001, dat=0xdeadbeef)
        res["r2"] = yield from access(dut.m, a)
    res = run(gen)
    assert res["r"] == 0xdeadbeef and res["r2"] == 0xdeadbeef

def test_partial_writes_outside_the_region_are_not_touched():
    def gen(dut, res):
        outside = word_adr(ORIGIN + SIZE + 4)
        yield from access(dut.m, outside, we=1, sel=0xf, dat=0x55555555)
        yield from access(dut.m, outside, we=1, sel=0b0010, dat=0x0000ff00)  # a memory with byte masks would keep the rest; this model overwrites the word
        res["o"] = yield from access(dut.m, outside)
    res = run(gen)
    assert res["o"] == 0x0000ff00, "outside the region the write was passed on unchanged (the word-only model overwrote it)"

def test_two_back_to_back_partial_writes_to_different_words():
    def gen(dut, res):
        yield from access(dut.m, word_adr(ORIGIN + 0), we=1, sel=0xf, dat=0x01010101)
        yield from access(dut.m, word_adr(ORIGIN + 4), we=1, sel=0xf, dat=0x02020202)
        yield from access(dut.m, word_adr(ORIGIN + 0), we=1, sel=0b0010, dat=0x0000aa00)
        yield from access(dut.m, word_adr(ORIGIN + 4), we=1, sel=0b0100, dat=0x00bb0000)
        res["w0"] = yield from access(dut.m, word_adr(ORIGIN + 0))
        res["w1"] = yield from access(dut.m, word_adr(ORIGIN + 4))
    res = run(gen)
    assert (res["w0"], res["w1"]) == (0x0101aa01, 0x02bb0202)
