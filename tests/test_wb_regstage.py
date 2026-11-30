#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# Unit test of gateware/wb_regstage.py: single and back-to-back accesses (the PCIe master changes address and data in the cycle after the ack and keeps
# cyc/stb asserted), wait states on the bus side, errors, and that `m.ack` never depends combinationally on `s.ack`.

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "gateware"))

from migen import *
from migen.sim import passive

from litex.soc.interconnect import wishbone

from wb_regstage import WishboneRegStage

class Bench(Module):
    def __init__(self):
        self.m = wishbone.Interface(data_width=32, address_width=32, addressing="word")
        self.s = wishbone.Interface(data_width=32, address_width=32, addressing="word")
        self.submodules.dut = WishboneRegStage(self.m, self.s)

@passive
def slave_model(bench, mem, log, wait=2, err_at=None):
    s = bench.s
    while True:
        if (yield s.cyc) and (yield s.stb):
            for _ in range(wait):
                yield
            adr = (yield s.adr)
            if (yield s.we):
                mem[adr] = (yield s.dat_w)
                log.append(("w", adr, mem[adr], (yield s.sel)))
            else:
                log.append(("r", adr, None, (yield s.sel)))
            if err_at is not None and adr == err_at:
                yield s.err.eq(1)
            else:
                yield s.ack.eq(1)
                yield s.dat_r.eq(mem.get(adr, 0xc0de0000 | adr))
            yield
            yield s.ack.eq(0)
            yield s.err.eq(0)
        yield

def access(m, adr, we, dat=0, sel=0xf, keep=False):
    yield m.adr.eq(adr)
    yield m.dat_w.eq(dat)
    yield m.sel.eq(sel)
    yield m.we.eq(we)
    yield m.cyc.eq(1)
    yield m.stb.eq(1)
    yield
    n = 0
    while not ((yield m.ack) or (yield m.err)):
        yield
        n += 1
        assert n < 100, "no ack"
    res = ((yield m.dat_r), (yield m.ack), (yield m.err))
    if not keep:
        yield m.cyc.eq(0)
        yield m.stb.eq(0)
        yield
    return res

def run(test, **kw):
    bench = Bench()
    mem, log = {}, []
    run_simulation(bench, [test(bench.m, mem, log), slave_model(bench, mem, log, **kw)])
    return mem, log

class TestRegStage(unittest.TestCase):
    def test_write_then_read(self):
        def test(m, mem, log):
            yield from access(m, 0x10, 1, 0xdeadbeef, sel=0xf)
            dat, ack, err = yield from access(m, 0x10, 0)
            self.assertEqual((dat, ack, err), (0xdeadbeef, 1, 0))
            dat, _, _ = yield from access(m, 0x77, 0)
            self.assertEqual(dat, 0xc0de0077)
        mem, log = run(test)
        self.assertEqual(log, [("w", 0x10, 0xdeadbeef, 0xf), ("r", 0x10, None, 0xf), ("r", 0x77, None, 0xf)])

    def test_back_to_back_with_changing_address(self):
        # cyc/stb stay asserted; address and data change in the cycle after the ack (the PCIe master's DO-WRITE does this).
        def test(m, mem, log):
            for i in range(6):
                yield from access(m, 0x20 + i, 1, 0x1000 + i, sel=0xf if i % 2 else 0x3, keep=True)
            yield m.cyc.eq(0)
            yield m.stb.eq(0)
            yield
        mem, log = run(test)
        self.assertEqual(log, [("w", 0x20 + i, 0x1000 + i, 0xf if i % 2 else 0x3) for i in range(6)])

    def test_wait_states(self):
        for wait in (0, 1, 5):
            def test(m, mem, log):
                dat, _, _ = yield from access(m, 5, 0)
                self.assertEqual(dat, 0xc0de0005)
            run(test, wait=wait)

    def test_error(self):
        def test(m, mem, log):
            dat, ack, err = yield from access(m, 0x40, 0)
            self.assertEqual((ack, err), (0, 1))
            dat, ack, err = yield from access(m, 0x41, 0)
            self.assertEqual((ack, err), (1, 0))
        run(test, err_at=0x40)

    def test_ack_is_not_combinational(self):
        # The cycle `s.ack` is raised, `m.ack` must still be low.
        bench = Bench()
        seen = []
        def test():
            yield bench.m.adr.eq(1)
            yield bench.m.cyc.eq(1)
            yield bench.m.stb.eq(1)
            for _ in range(12):
                yield
                seen.append(((yield bench.s.ack), (yield bench.m.ack)))
        mem, log = {}, []
        run_simulation(bench, [test(), slave_model(bench, mem, log, wait=1)])
        for s_ack, m_ack in seen:
            self.assertFalse(s_ack and m_ack)
        self.assertTrue(any(m for _, m in seen))

if __name__ == "__main__":
    unittest.main()
