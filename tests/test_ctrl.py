#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "gateware"))

from migen import *
from migen.sim import passive

from litex.soc.interconnect import csr_bus
from litex.soc.interconnect.csr_bus import CSRBank

from irq_ctrl import IRQController
from cpu_ctrl import CPUControl


class Harness(Module):
    """DUT behind a CSRBank, so that CSRs are finalized and reachable over a CSR bus like on the SoC."""
    def __init__(self, dut):
        self.dut = dut
        csrs     = dut.get_csrs()
        self.adr = {c.name: i for i, c in enumerate(csrs)}
        self.submodules.dut  = dut
        self.submodules.bank = CSRBank(csrs, bus=csr_bus.Interface(data_width=32))   # 32-bit CSR bus like the SoC

    def write(self, name, value):
        bus = self.bank.bus
        yield bus.adr.eq(self.adr[name])
        yield bus.dat_w.eq(value)
        yield bus.we.eq(1)
        yield
        yield bus.we.eq(0)
        yield
        yield  # CSR write strobe and storage are registered, and may_run follows one cycle later.
        yield

    def read(self, name):
        bus = self.bank.bus
        yield bus.adr.eq(self.adr[name])
        yield
        yield
        return (yield bus.dat_r)


class TestIRQController(unittest.TestCase):
    def test_mask_and_sources(self):
        h = Harness(IRQController(n_sources=4))
        dut = h.dut
        def gen():
            yield dut.sources.eq(0b0101)
            yield
            self.assertEqual((yield dut.irq), 0)                  # nothing enabled
            self.assertEqual((yield from h.read("pending")), 0b0101)  # pending is the live level
            yield from h.write("mask", 0b0010)
            self.assertEqual((yield dut.irq), 0)                  # enabled source is low
            yield from h.write("mask", 0b0100)
            self.assertEqual((yield dut.irq), 1)
            yield dut.sources.eq(0b0001)
            yield
            self.assertEqual((yield dut.irq), 0)                  # level dropped: acked at the peripheral
        run_simulation(h, gen())


class TestCPUControl(unittest.TestCase):
    def test_cache_flushed_on_every_enable_write(self):
        """Lines go stale while the cache is off, so switching it off or on again must invalidate it."""
        class FakeBridge:
            cache_enable = Signal(); cache_flush = Signal(); cache_hits = Signal(32); cache_misses = Signal(32)
        c = CPUControl()
        c.add_cache(FakeBridge)
        h = Harness(c)
        flushes = []
        @passive
        def watch():
            while True:
                if (yield FakeBridge.cache_flush):
                    flushes.append((yield FakeBridge.cache_enable))
                yield
        def gen():
            for _ in range(20):
                yield
            yield from h.write("control", 0b00)
            self.assertEqual((yield FakeBridge.cache_enable), 1)
            self.assertEqual(flushes, [])
            yield from h.write("cache_enable", 0)
            self.assertEqual(len(flushes), 1)                     # switched off: flush
            yield from h.write("cache_enable", 1)
            self.assertEqual(len(flushes), 2)                     # switched on again: flush
            self.assertEqual(flushes[-1], 1)
        run_simulation(h, [gen(), watch()])

    def test_reset_hold_is_default(self):
        h = Harness(CPUControl())
        dut = h.dut
        def gen():
            self.assertEqual((yield dut.cpu_rst), 1)       # power-up reset
            for _ in range(20):
                yield
            self.assertEqual((yield dut.cpu_rst), 1)       # control.reset holds it
            self.assertEqual((yield dut.may_run), 0)
            self.assertEqual((yield from h.read("status")) & 1, 1)
            yield from h.write("control", 0b00)                   # release reset, run
            self.assertEqual((yield dut.cpu_rst), 0)
            self.assertEqual((yield dut.may_run), 1)
        run_simulation(h, gen())

    def test_halt_and_single_step(self):
        h = Harness(CPUControl())
        dut = h.dut
        def gen():
            for _ in range(20):
                yield                                             # power-up reset done
            yield from h.write("control", 0b10)                   # out of reset, halted
            self.assertEqual((yield dut.may_run), 0)
            yield from h.write("step", 1)
            self.assertEqual((yield dut.may_run), 1)              # exactly one cycle allowed
            yield dut.cycle_start.eq(1)
            yield
            yield dut.cycle_start.eq(0)
            yield
            self.assertEqual((yield dut.may_run), 0)              # step consumed
            yield from h.write("step", 1)
            self.assertEqual((yield dut.may_run), 1)
        run_simulation(h, gen())

    def test_external_halt_from_the_trace_and_single_step(self):
        h = Harness(CPUControl())
        dut = h.dut
        def gen():
            for _ in range(20):
                yield
            yield from h.write("control", 0b00)                   # running
            self.assertEqual((yield dut.may_run), 1)
            yield dut.external_halt.eq(1)                         # the bus trace stops the CPU
            yield
            self.assertEqual((yield dut.may_run), 0)
            self.assertEqual((yield from h.read("status")) >> 3 & 1, 1)
            yield from h.write("step", 1)
            self.assertEqual((yield dut.may_run), 1)              # a single step still works while halted
            yield dut.external_halt.eq(0)

        run_simulation(h, gen())

    def test_mmu_mirror(self):
        dut = CPUControl()
        regs = [Signal(8, reset=0x10 + i) for i in range(16)]
        dut.mirror_mmu(regs)
        h = Harness(dut)
        def gen():
            yield
            self.assertEqual((yield from h.read("mmu_map0")), 0x13121110)
            self.assertEqual((yield from h.read("mmu_map3")), 0x1F1E1D1C)
        run_simulation(h, gen())


if __name__ == "__main__":
    unittest.main()
