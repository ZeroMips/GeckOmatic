#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# A registered Wishbone stage: a slave interface `m` towards a master (here the PCIe core's LitePCIeWishboneMaster) and a master interface `s` towards the SoC
# bus. The request is latched, issued on `s` from registers, the reply (`dat_r`, `err`) is latched when `s.ack` comes and `m.ack` is raised from a state register
# one cycle later. Cost: two cycles per access, none of which matters for host accesses over PCIe (about 1 us each anyway).
#
# Why: the PCIe master's FSM and its `sink.ready` into the depacketizer / RX datapath depend combinationally on `bus.ack`, which comes through the bus
# arbiter, the decoder and the slave of the access. That chain was the critical path of `sys` on the Versa SoC (12 of 14 ns routing, docs/measurements.md).
# With the stage the only thing that sees the bus ack is a flop.

from migen import *

from litex.gen import *

from litex.soc.interconnect import wishbone

class WishboneRegStage(LiteXModule):
    def __init__(self, m, s):
        self.m = m
        self.s = s

        # # #

        adr   = Signal(len(s.adr))
        dat_w = Signal(len(s.dat_w))
        sel   = Signal(len(s.sel))
        we    = Signal()
        dat_r = Signal(len(s.dat_r))
        err   = Signal()

        self.comb += [
            s.adr.eq(adr),
            s.dat_w.eq(dat_w),
            s.sel.eq(sel),
            s.we.eq(we),
            m.dat_r.eq(dat_r),
        ]

        self.fsm = fsm = FSM(reset_state="IDLE")
        fsm.act("IDLE",
            If(m.cyc & m.stb,
                NextValue(adr,   m.adr),
                NextValue(dat_w, m.dat_w),
                NextValue(sel,   m.sel),
                NextValue(we,    m.we),
                NextState("ISSUE")
            )
        )
        fsm.act("ISSUE",
            s.cyc.eq(1),
            s.stb.eq(1),
            If(s.ack | s.err,
                NextValue(dat_r, s.dat_r),
                NextValue(err,   s.err),
                NextState("ACK")
            )
        )
        fsm.act("ACK",
            m.ack.eq(~err),
            m.err.eq(err),
            NextState("IDLE")
        )
