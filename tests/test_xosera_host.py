#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# Unit test of the Xosera host adapter (gateware/xosera_host.py) against a model of Xosera's host bus (the synchronizers and the CS-edge
# strobes of bus_interface.sv, and the byte-pair register rules of reg_interface.sv): write the high byte first (held), the low byte commits;
# read data comes combinationally from the synchronized register number / byte select; a read of the odd byte of a register has a side effect
# (here: the register is incremented by 1) a few clocks after the strobe, like the pre-read of the next VRAM word. Sys clock 10 ns, pixel clock 24 ns.

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "gateware"))

from migen import *

from xosera_host import XoseraHost

BUSY_CLOCKS = 40   # pixel clocks the model stays busy after a strobe (like a pending VRAM/XR operation)

class BusModel(Module):
    def __init__(self, host):
        self.reads  = Signal(16)   # strobe counters
        self.writes = Signal(16)
        self.busy   = Signal(8)    # mem_wait model: set by every strobe except a read of register 8, counts down
        self.dropped = Signal(16)  # strobes that arrived while busy
        regs  = Array(Signal(16, name=f"reg{i}") for i in range(16))
        hi    = Array(Signal(8, name=f"hi{i}") for i in range(16))
        self.regs = regs

        cs0, cs1, cs, cs_last = (Signal() for _ in range(4))
        rnw0, rnw = Signal(), Signal()
        bs0, bs = Signal(), Signal()
        reg0, reg = Signal(4), Signal(4)
        d0, d = Signal(8), Signal(8)
        wstb, rstb = Signal(), Signal()
        rg_o, bs_o, d_o = Signal(4), Signal(), Signal(8)
        self.rg_o, self.bs_o = rg_o, bs_o
        self.sync.pix += [
            cs0.eq(host.bus_cs_n), cs1.eq(cs0), cs.eq(cs1), cs_last.eq(cs),
            rnw0.eq(host.bus_rd_nwr), rnw.eq(rnw0),
            bs0.eq(host.bus_bytesel), bs.eq(bs0),
            reg0.eq(host.bus_reg_num), reg.eq(reg0),
            d0.eq(host.bus_data_i), d.eq(d0),
            rg_o.eq(reg), bs_o.eq(bs), d_o.eq(d),
            wstb.eq(0), rstb.eq(0),
            If((cs_last == 1) & (cs == 0),
                If(rnw == 0, wstb.eq(1)).Else(rstb.eq(1))
            ),
        ]
        # The register file works on the strobe outputs (one clock later, like reg_interface).
        self.sync.pix += [
            If(self.busy != 0, self.busy.eq(self.busy - 1)),
            If(wstb | rstb,
                If((self.busy != 0) & ((rg_o != 8) | wstb), self.dropped.eq(self.dropped + 1)),
                If((rg_o != 8) | wstb, self.busy.eq(BUSY_CLOCKS))
            ),
            If(wstb,
                self.writes.eq(self.writes + 1),
                If(bs_o == 0, hi[rg_o].eq(d_o)).Else(regs[rg_o].eq(Cat(d_o, hi[rg_o])))
            ),
            If(rstb,
                If(rg_o != 8, self.reads.eq(self.reads + 1)),
                # side effect of an odd byte read: late enough to be seen by a sample taken after the strobe has propagated
                If(bs_o, regs[rg_o].eq(regs[rg_o] + 1))
            ),
        ]
        # register 8 = XM_SYS_CTRL: the low byte shows the busy flag (mem_wait) in bit 7
        self.comb += host.bus_data_o.eq(Mux(bs_o == 0, regs[rg_o][8:16],
            Mux(rg_o == 8, Cat(regs[8][0:7], self.busy != 0), regs[rg_o][0:8])))

class Bench(Module):
    def __init__(self, poll=True):
        self.clock_domains.cd_sys = ClockDomain("sys")
        self.clock_domains.cd_pix = ClockDomain("pix")
        self.submodules.host  = XoseraHost(poll=poll)
        self.submodules.model = BusModel(self.host)

def access(dut, adr, we=0, din=0):
    h = dut.host
    yield h.adr.eq(adr)
    yield h.we.eq(we)
    yield h.din.eq(din)
    yield h.stb.eq(1)
    n = 0
    while True:
        yield
        n += 1
        if (yield h.ack):
            break
        assert n < 200, "no ack"
    yield h.stb.eq(0)
    data = yield h.dout
    yield  # the bridge needs a cycle before the next request
    return data, n

REGS = [r for r in range(16) if r != 8]   # register 8 (XM_SYS_CTRL) is the flow control flag in the model

class TestXoseraHost(unittest.TestCase):
    def run_bench(self, gen, poll=True):
        dut = Bench(poll=poll)
        run_simulation(dut, gen(dut), clocks={"sys": 10, "pix": 24})

    def test_write_read_word(self):
        res = {}
        def gen(dut):
            # register 5 = $1234: high byte (even address) first, then low byte
            yield from access(dut, 5*2 + 0, 1, 0x12)
            yield from access(dut, 5*2 + 1, 1, 0x34)
            res["w"] = (yield dut.model.regs[5])
            res["wcnt"] = (yield dut.model.writes)
            # read back: high byte has no side effect, the low byte read increments the register after sampling
            hi, _ = yield from access(dut, 5*2 + 0, 0)
            lo, _ = yield from access(dut, 5*2 + 1, 0)
            res["hi"], res["lo"] = hi, lo
            for _ in range(30):
                yield
            res["after"] = (yield dut.model.regs[5])
            res["rcnt"] = (yield dut.model.reads)
        self.run_bench(gen)
        self.assertEqual(res["w"], 0x1234)
        self.assertEqual(res["wcnt"], 2)
        self.assertEqual(res["hi"], 0x12)
        self.assertEqual(res["lo"], 0x34)          # the value before the side effect
        self.assertEqual(res["after"], 0x1235)     # side effect exactly once
        self.assertEqual(res["rcnt"], 2)

    def test_request_waits_until_xosera_is_out_of_reset(self):
        # A bus cycle during the power-up reset would be lost: the host holds the request until `ready`, then performs it and the write sticks.
        res = {}
        def gen(dut):
            yield dut.host.ready.eq(0)
            yield dut.host.adr.eq(5*2)
            yield dut.host.we.eq(1)
            yield dut.host.din.eq(0x77)
            yield dut.host.stb.eq(1)
            for _ in range(80):                      # far longer than an access takes: still no ack, no bus cycle
                yield
                assert not (yield dut.host.ack), "ack while Xosera is in reset"
            res["writes_before"] = (yield dut.model.writes)
            yield dut.host.ready.eq(1)
            n = 0
            while not (yield dut.host.ack):
                yield
                n += 1
                assert n < 200, "no ack after ready"
            yield dut.host.stb.eq(0)
            yield
            yield from access(dut, 5*2 + 1, 1, 0x88)
            res["w"] = (yield dut.model.regs[5])
            hi, _ = yield from access(dut, 5*2 + 0, 0)
            res["hi"] = hi
        self.run_bench(gen)
        self.assertEqual(res["writes_before"], 0)
        self.assertEqual(res["w"], 0x7788)
        self.assertEqual(res["hi"], 0x77)

    def test_back_to_back_and_registers_independent(self):
        res = []
        def gen(dut):
            for r in REGS:
                yield from access(dut, r*2 + 0, 1, 0xA0 + r)
                yield from access(dut, r*2 + 1, 1, 0x50 + r)
            for r in REGS:
                hi, _ = yield from access(dut, r*2 + 0, 0)
                lo, _ = yield from access(dut, r*2 + 1, 0)
                res.append((hi << 8) | lo)
        self.run_bench(gen)
        self.assertEqual(res, [((0xA0 + r) << 8) | (0x50 + r) for r in REGS])

    def test_flow_control(self):
        # With polling the access is acknowledged only after Xosera is idle again; without it the next access would hit a busy Xosera.
        for poll in (True, False):
            res = {}
            def gen(dut):
                for r in (1, 2, 3):
                    yield from access(dut, r*2 + 0, 1, 0x11)
                    res.setdefault("busy", []).append((yield dut.model.busy))
                    yield from access(dut, r*2 + 1, 1, 0x22)
                    res["busy"].append((yield dut.model.busy))
                res["dropped"] = (yield dut.model.dropped)
            self.run_bench(gen, poll=poll)
            if poll:
                self.assertEqual(res["busy"], [0] * 6)
                self.assertEqual(res["dropped"], 0)
            else:
                self.assertGreater(min(res["busy"]), 0)
                self.assertGreater(res["dropped"], 0)

    def test_access_time(self):
        # one access takes a bounded number of sys clocks (the 6502 stalls for it); the clock domain crossing adds a few clocks of jitter
        times = []
        def gen(dut):
            for _ in range(4):
                _, n = yield from access(dut, 0, 1, 0x55)
                times.append(n)
        self.run_bench(gen)
        self.assertLess(max(times) - min(times), 12, times)
        self.assertLess(max(times), 300)

if __name__ == "__main__":
    unittest.main()
