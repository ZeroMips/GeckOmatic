#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "gateware"))

from migen import *
from litex.soc.interconnect import csr_bus
from litex.soc.interconnect.csr_bus import CSRBank

from bus_trace import BusTrace
from bus_trace_fmt import *


class Harness(Module):
    """BusTrace behind a CSRBank, so that its CSRs are finalized and reachable like on the SoC."""
    def __init__(self, depth):
        self.dut = BusTrace(depth=depth)
        csrs = self.dut.get_csrs()
        self.adr = {c.name: i for i, c in enumerate(csrs)}
        self.submodules.dut  = self.dut
        self.submodules.bank = CSRBank(csrs, bus=csr_bus.Interface(data_width=32))   # 32-bit CSR bus like the SoC

    def write(self, name, value=0):
        bus = self.bank.bus
        yield bus.adr.eq(self.adr[name])
        yield bus.dat_w.eq(value)
        yield bus.we.eq(1)
        yield
        yield bus.we.eq(0)
        yield
        yield
        yield

    def read(self, name):
        bus = self.bank.bus
        yield bus.adr.eq(self.adr[name])
        yield
        yield
        return (yield bus.dat_r)


def cycle(dut, adr, data, we=0, io=0, irq=0, phys=0, gap=8):
    """One 6502 bus cycle: a strobe, `gap` clocks apart (the real minimum is ~6)."""
    yield dut.adr.eq(adr)
    yield dut.data.eq(data)
    yield dut.we.eq(we)
    yield dut.io.eq(io)
    yield dut.irq.eq(irq)
    yield dut.phys.eq(phys)
    yield dut.valid.eq(1)
    yield
    yield dut.valid.eq(0)
    for _ in range(gap - 1):
        yield


def read_mem(dut, depth):
    words = []
    for i in range(WORDS_PER_RECORD*depth):
        words.append((yield dut.mem[i]))
    return words


class TestBusTrace(unittest.TestCase):
    def run_test(self, depth, gen):
        h = Harness(depth)
        run_simulation(h, gen(h, h.dut))

    def test_trigger_pre_and_post(self):
        def gen(h, dut):
            yield from h.write("adr_mask", 0xFFFF)
            yield from h.write("adr_value", 0xE803)
            yield from h.write("flags_mask", 1 << F_WE)
            yield from h.write("flags_value", 1 << F_WE)
            yield from h.write("post_count", 2)
            yield from h.write("arm")
            self.assertEqual((yield from h.read("status")) & 3, S_ARMED)
            for i in range(5):                              # pre-trigger history
                yield from cycle(dut, 0x8000 + i, 0x10 + i)
            yield from cycle(dut, 0xE803, 0x48, we=1, io=1)  # trigger: write to the UART
            self.assertEqual((yield from h.read("status")) & 3, S_POST)
            yield from cycle(dut, 0xF000, 0x20)
            yield from cycle(dut, 0xF001, 0x21)
            yield from cycle(dut, 0xF002, 0x22)             # after DONE: not recorded
            self.assertEqual((yield from h.read("status")) & 3, S_DONE)
            count   = yield from h.read("count")
            wr_ptr  = yield from h.read("wr_ptr")
            trig    = yield from h.read("trig_ptr")
            words   = yield from read_mem(dut, 16)
            recs    = order(words, count, wr_ptr, 16)
            self.assertEqual(count, 8)
            self.assertEqual(trig, 5)                        # the 6th record
            self.assertEqual([r["adr"] for r in recs],
                             [0x8000, 0x8001, 0x8002, 0x8003, 0x8004, 0xE803, 0xF000, 0xF001])
            t = recs[5]
            self.assertEqual((t["we"], t["io"], t["data"]), (1, 1, 0x48))
            self.assertEqual(recs[1]["data"], 0x11)
        self.run_test(16, gen)

    def test_physical_address_trigger(self):
        # the first write into physical block $0F, whatever the CPU address: reads of it and writes elsewhere do not fire
        def gen(h, dut):
            yield from h.write("phys_mask", 0xFF000)
            yield from h.write("phys_value", 0x0F000)
            yield from h.write("flags_mask", 1 << F_WE)
            yield from h.write("flags_value", 1 << F_WE)
            yield from h.write("arm")
            yield from cycle(dut, 0xF09C, 0x20, phys=0x0F09C)          # read of the block
            yield from cycle(dut, 0x309C, 0x11, we=1, phys=0x1E09C)    # write elsewhere
            self.assertEqual((yield from h.read("status")) & 3, S_ARMED)
            yield from cycle(dut, 0x709C, 0x11, we=1, phys=0x0F09C)    # write into the block through page 7
            self.assertEqual((yield from h.read("status")) & 3, S_DONE)
            self.assertEqual((yield from h.read("trig_ptr")), 2)
        self.run_test(16, gen)

    def test_trigger_fires_while_a_record_is_being_written(self):
        # back to back cycles (1 clock apart, as with the BRAM fast path) lose records, but a matching one still stops the trace
        def gen(h, dut):
            yield from h.write("adr_mask", 0xFFFF)
            yield from h.write("adr_value", 0x1234)
            yield from h.write("arm")
            yield from cycle(dut, 0x1000, 0, gap=1)
            yield from cycle(dut, 0x1234, 0, gap=8)                    # arrives while the first record is still being written
            self.assertEqual((yield from h.read("status")) & 3, S_DONE)
            self.assertEqual((yield from h.read("lost")), 1)
        self.run_test(16, gen)

    def test_ring_keeps_newest(self):
        def gen(h, dut):
            yield from h.write("post_count", 0)
            yield from h.write("arm")                       # masks 0: any cycle triggers at once
            yield from cycle(dut, 0x1000, 1)
            self.assertEqual((yield from h.read("status")) & 3, S_DONE)   # post_count 0: done with the trigger record
            # re-arm with a trigger that never fires and overflow the ring (depth 8)
            yield from h.write("adr_mask", 0xFFFF)
            yield from h.write("adr_value", 0xDEAD)
            yield from h.write("arm")
            for i in range(20):
                yield from cycle(dut, 0x2000 + i, i)
            yield from h.write("stop")
            self.assertEqual((yield from h.read("status")) & 3, S_DONE)
            count, wr_ptr = (yield from h.read("count")), (yield from h.read("wr_ptr"))
            words = yield from read_mem(dut, 8)
            recs  = order(words, count, wr_ptr, 8)
            self.assertEqual(count, 8)
            self.assertEqual([r["adr"] for r in recs], [0x2000 + i for i in range(12, 20)])   # the newest 8, oldest first
        self.run_test(8, gen)

    def test_fields_dt_and_timestamp(self):
        def gen(h, dut):
            yield from h.write("post_count", 3)
            yield from h.write("adr_mask", 0xFFFF)
            yield from h.write("adr_value", 0x5555)
            yield from h.write("arm")
            yield from cycle(dut, 0x0100, 0xAA, irq=1, gap=10)
            yield from cycle(dut, 0x5555, 0xBB, we=1, phys=0x3F123, gap=20)
            yield from cycle(dut, 0x0102, 0xCC, gap=300)    # dt saturates
            yield from cycle(dut, 0x0103, 0xDD, gap=8)
            yield from cycle(dut, 0x0104, 0xEE, gap=8)
            words = yield from read_mem(dut, 8)
            count, wr_ptr = (yield from h.read("count")), (yield from h.read("wr_ptr"))
            recs = order(words, count, wr_ptr, 8)
            self.assertEqual(recs[0]["irq"], 1)
            self.assertEqual(recs[1]["phys"], 0x3F123)
            self.assertEqual(recs[1]["dt"], 10)             # clocks between the two strobes
            self.assertEqual(recs[2]["dt"], 20)
            self.assertEqual(recs[3]["dt"], 255)            # saturated
            self.assertGreater(recs[3]["ts"], recs[2]["ts"] + 255)
        self.run_test(8, gen)

    def test_halt_on_done_is_a_hardware_breakpoint(self):
        def gen(h, dut):
            yield from h.write("adr_mask", 0xFFFF)
            yield from h.write("adr_value", 0xF123)
            yield from h.write("post_count", 1)
            yield from h.write("control", 1)                   # halt_on_done
            yield from h.write("arm")
            yield from cycle(dut, 0x8000, 1)
            self.assertEqual((yield dut.halt_req), 0)           # armed: the CPU runs
            yield from cycle(dut, 0xF123, 2)                    # the trigger
            self.assertEqual((yield dut.halt_req), 0)           # post-trigger: still running
            yield from cycle(dut, 0xF124, 3)                    # one more cycle: DONE
            self.assertEqual((yield dut.halt_req), 1)           # the CPU is held
            yield from h.write("control", 0)                    # resume
            self.assertEqual((yield dut.halt_req), 0)
        self.run_test(8, gen)

    def test_free_run_keeps_the_newest_until_stopped(self):
        def gen(h, dut):
            yield from h.write("control", 2)                    # free_run: any trigger setting is ignored
            yield from h.write("arm")
            for i in range(20):
                yield from cycle(dut, 0x3000 + i, i)
            self.assertEqual((yield from h.read("status")) & 3, S_ARMED)      # never triggers
            yield from h.write("stop")
            self.assertEqual((yield from h.read("status")) & 3, S_DONE)
            count, wr_ptr = (yield from h.read("count")), (yield from h.read("wr_ptr"))
            recs = order((yield from read_mem(dut, 8)), count, wr_ptr, 8)
            self.assertEqual([r["adr"] for r in recs], [0x3000 + i for i in range(12, 20)])
        self.run_test(8, gen)

    def test_idle_records_nothing(self):
        def gen(h, dut):
            for i in range(4):
                yield from cycle(dut, 0x4000 + i, i)
            self.assertEqual((yield from h.read("status")) & 3, S_IDLE)
            self.assertEqual((yield from h.read("count")), 0)
        self.run_test(8, gen)

    def test_pack_unpack_roundtrip(self):
        w = pack(ts=0x12345678, adr=0xABCD, data=0x5A, we=1, sync=1, irq=1, nmi=0, rst=1, io=1, phys=0xFEDCB, dt=77)
        r = unpack(*w)
        self.assertEqual((r["ts"], r["adr"], r["data"], r["we"], r["sync"], r["irq"], r["nmi"], r["rst"], r["io"], r["phys"], r["dt"]),
                         (0x12345678, 0xABCD, 0x5A, 1, 1, 1, 0, 1, 1, 0xFEDCB, 77))


if __name__ == "__main__":
    unittest.main()
