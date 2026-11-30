# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "gateware"))

from migen import *
from litex.gen import LiteXModule
from litex.soc.interconnect import stream
from liteeth.common import eth_phy_description

from eth_pipe import LiteEthPHYTxBuffered

GAP = 6

class FakePHY(LiteXModule):
    """The parts of LiteEthPHYRGMII the wrapper uses; ready is high every second cycle (a 100 Mbit/s link) or always (gigabit)."""
    dw = 8
    rx_clk_freq = 125e6
    tx_gap_cycles = GAP

    def __init__(self, every_second):
        self.sink, self.source = stream.Endpoint(eth_phy_description(8)), stream.Endpoint(eth_phy_description(8))
        self.crg = "the crg"
        phase = Signal()
        self.sync += phase.eq(~phase)
        self.comb += self.sink.ready.eq(~phase if every_second else 1)


class DUT(LiteXModule):
    def __init__(self, every_second):
        self.phy  = FakePHY(every_second)
        self.wrap = LiteEthPHYTxBuffered(self.phy, cd="sys")


def run(frames, every_second, ready_gaps=0):
    dut = DUT(every_second)
    seen = []                                               # (cycle, data, last) as accepted by the PHY
    state = {"cycle": 0}

    def source():
        for n, frame in enumerate(frames):
            for i, b in enumerate(frame):
                yield dut.wrap.sink.data.eq(b)
                yield dut.wrap.sink.last.eq(i == len(frame) - 1)
                yield dut.wrap.sink.valid.eq(1)
                yield
                while not (yield dut.wrap.sink.ready):
                    yield
            yield dut.wrap.sink.valid.eq(0)
            for _ in range(ready_gaps):
                yield

    def monitor():
        for _ in range(400):
            if (yield dut.phy.sink.valid) and (yield dut.phy.sink.ready):
                seen.append((state["cycle"], (yield dut.phy.sink.data), (yield dut.phy.sink.last)))
            state["cycle"] += 1
            yield

    run_simulation(dut, [source(), monitor()])
    return seen


def split(seen):
    frames, cur, ends = [], [], []
    for cyc, d, last in seen:
        cur.append(d)
        if last:
            frames.append(bytes(cur)); ends.append(cyc); cur = []
    starts = [seen[0][0]] + [seen[i + 1][0] for i, (_, _, l) in enumerate(seen[:-1]) if l]
    return frames, starts, ends


def test_frames_pass_unchanged_with_a_slow_phy():
    frames = [bytes(range(1, 8)), bytes([0xaa, 0x55, 0x11]), bytes([9])]
    for every_second in (True, False):
        got, _, _ = split(run(frames, every_second))
        assert got == frames


def test_inter_frame_gap_is_kept_at_the_phy():
    frames = [bytes(range(1, 6)), bytes(range(10, 14))]
    for every_second in (True, False):
        got, starts, ends = split(run(frames, every_second))
        assert got == frames
        assert starts[1] - ends[0] >= GAP                   # cycles between the last word of a frame and the first of the next, as accepted by the PHY


def test_attributes_come_from_the_real_phy():
    dut = DUT(False)
    assert dut.wrap.dw == 8 and dut.wrap.crg == "the crg" and dut.wrap.rx_clk_freq == 125e6
    assert dut.wrap.integrated_ifg_inserter is True
    assert dut.wrap.source is dut.phy.source
    assert not hasattr(dut.wrap, "no_such_attribute")
    assert dut.phy not in [m for m, _ in dut.wrap._submodules]   # the PHY must not become a submodule of the wrapper
    assert len(dut.wrap._submodules) == 2                          # our own buffer and gap, not the PHY's


# The registered stage behind the transmit CDC FIFO -------------------------------------------------------------------------------------

import random

import liteeth.mac.core as mac_core
from eth_pipe import install_registered_tx_cdc


class CDCDut(LiteXModule):
    def __init__(self, cd_to):
        self.clock_domains.cd_eth_tx = ClockDomain("eth_tx")
        self.clock_domains.cd_other  = ClockDomain("other")
        self.cdc = mac_core.LiteEthMACCDC(eth_phy_description(32), cd_from="sys", cd_to=cd_to, depth=8, buffered=False)


def run_cdc(cd_to, ready_pattern, n=60):
    install_registered_tx_cdc()
    dut = CDCDut(cd_to)
    rnd = random.Random(7)
    got = []

    def writer():
        for i in range(n):
            yield dut.cdc.sink.data.eq(0x1000 + i)
            yield dut.cdc.sink.last.eq(i % 7 == 6)
            yield dut.cdc.sink.valid.eq(1)
            yield
            while not (yield dut.cdc.sink.ready):
                yield
        yield dut.cdc.sink.valid.eq(0)

    def reader():
        for _ in range(6000):
            yield dut.cdc.source.ready.eq(ready_pattern(rnd))
            yield
            if (yield dut.cdc.source.valid) and (yield dut.cdc.source.ready):
                got.append(((yield dut.cdc.source.data), (yield dut.cdc.source.last)))
            if len(got) == n:
                return

    if cd_to == "sys":
        run_simulation(dut, [writer(), reader()], clocks={"sys": 10})
    else:
        run_simulation(dut, {"sys": [writer()], cd_to: [reader()]}, clocks={"sys": 10, cd_to: 8})
    return dut, got


def test_registered_tx_cdc_passes_every_word_in_order_whatever_the_ready_does():
    for pattern in (lambda r: 1, lambda r: r.randrange(2), lambda r: int(r.random() < 0.2)):
        dut, got = run_cdc("eth_tx", pattern)
        assert got == [(0x1000 + i, int(i % 7 == 6)) for i in range(60)]
        assert hasattr(dut.cdc, "registered_stage")


def test_only_the_transmit_crossing_gets_the_stage():
    install_registered_tx_cdc()
    rx = CDCDut("sys")                                       # read side in sys: the receive crossing
    assert not hasattr(rx.cdc, "registered_stage")
    tx = CDCDut("eth_tx")
    assert hasattr(tx.cdc, "registered_stage")
    assert mac_core.LiteEthMACCDC.registered_tx_stage is True
    assert install_registered_tx_cdc() is mac_core.LiteEthMACCDC     # idempotent: no second layer


# The registered stage behind the receive padding checker ------------------------------------------------------------------------------

import liteeth.mac.padding as mac_padding
from eth_pipe import install_registered_rx_padding


def run_padding(frames, ready_pattern):
    install_registered_rx_padding()
    dut = LiteXModule()
    dut.chk = mac_padding.LiteEthMACPaddingChecker(8, 60)
    rnd = random.Random(3)
    got = []
    words = [(b, i == len(f) - 1) for f in frames for i, b in enumerate(f)]

    def writer():
        for b, last in words:
            yield dut.chk.sink.data.eq(b)
            yield dut.chk.sink.last.eq(last)
            yield dut.chk.sink.be.eq(1)
            yield dut.chk.sink.valid.eq(1)
            yield
            while not (yield dut.chk.sink.ready):
                yield
        yield dut.chk.sink.valid.eq(0)

    def reader():
        for _ in range(4000):
            yield dut.chk.source.ready.eq(ready_pattern(rnd))
            yield
            if (yield dut.chk.source.valid) and (yield dut.chk.source.ready):
                got.append(((yield dut.chk.source.data), (yield dut.chk.source.last), (yield dut.chk.source.error)))
            if len(got) == len(words):
                return

    run_simulation(dut, [writer(), reader()])
    return dut, got


def test_registered_padding_checker_keeps_data_and_flags_short_frames():
    frames = [bytes(range(70)), bytes(range(20)), bytes(range(60)), bytes(range(59))]
    for pattern in (lambda r: 1, lambda r: r.randrange(2)):
        dut, got = run_padding(frames, pattern)
        assert hasattr(dut.chk, "registered_stage")
        assert [g[0] for g in got] == [b for f in frames for b in f]
        lasts = [i for i, g in enumerate(got) if g[1]]
        assert [i + 1 for i in lasts] == [70, 90, 150, 209]
        errors = [bool(got[i][2]) for i in lasts]
        assert errors == [False, True, False, True], "frames below 60 bytes are flagged, 60 and above are not"
        assert not any(g[2] for i, g in enumerate(got) if i not in lasts)


def test_installing_twice_adds_no_second_layer():
    install_registered_rx_padding()
    cls = mac_padding.LiteEthMACPaddingChecker
    assert install_registered_rx_padding() is cls
    assert cls.registered_rx_stage is True


def test_the_phy_is_not_an_attribute_litex_walks_for_csrs():
    """A PHY found by LiteX's CSR collection (xdir) gets its CSRs renamed `ethphy__phy_*`: the wrapper must not expose it."""
    from litex.soc.interconnect.csr_bus import xdir
    dut = DUT(False)
    assert all(v is not dut.phy for _, v in xdir(dut.wrap, True))
    assert dut.wrap.dw == 8                                  # forwarding still works
