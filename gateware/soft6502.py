#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# Soft 6502 (Arlet Ottens' verilog-6502, third_party/verilog-6502) behind the CPUBridge request/done handshake.
#
# The core is a pipelined design for synchronous memory: AB/WE/DO are combinatorial from the current state (and
# from DI), and the data of the address presented in cycle n arrives on DI in cycle n+1. RDY=0 freezes the state but
# switches DIMUX to a hold register, so a core cycle must NOT be stretched across several clocks. The adapter
# therefore pulses RDY for exactly one clock per 6502 cycle, with DI already holding the previous access's data:
#
#   RUN    (RDY=1)  : AB/WE/DO are valid combinatorially, sampled; the core advances at the clock edge.
#   ACCESS (RDY=0)  : the bridge performs the one access for the sampled cycle; the core is frozen.
#                     The read data becomes DI of the next RUN cycle. When the access is done the next RUN follows at once if the CPU
#                     control allows it (`may_run`), else the adapter waits in IDLE (halt, step).
#
# One 6502 cycle = one bridge access; the CPU is stalled for as long as the bus takes (clock stretching).

import os

from migen import *

from litex.gen import *

THIRD_PARTY = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "third_party", "verilog-6502")

# Soft6502 -----------------------------------------------------------------------------------------

class Soft6502(LiteXModule):
    def __init__(self, platform, bridge, ctrl, irq=None, nmi=None):
        self.irq = Signal() if irq is None else irq
        self.nmi = Signal() if nmi is None else nmi

        # # #

        platform.add_source(os.path.join(THIRD_PARTY, "cpu.v"))
        platform.add_source(os.path.join(THIRD_PARTY, "ALU.v"))

        ab  = Signal(16)
        di  = Signal(8)
        do  = Signal(8)
        we  = Signal()
        rdy = Signal()

        self.specials += Instance("cpu",
            i_clk   = ClockSignal("sys"),
            i_reset = ctrl.cpu_rst,
            o_AB    = ab,
            i_DI    = di,
            o_DO    = do,
            o_WE    = we,
            i_IRQ   = self.irq,
            i_NMI   = self.nmi,
            i_RDY   = rdy,
        )

        adr_r = Signal(16)
        we_r  = Signal()
        do_r  = Signal(8)

        self.comb += [
            bridge.adr.eq(adr_r),
            bridge.we.eq(we_r),
            bridge.dout.eq(do_r),
            bridge.rst.eq(ctrl.cpu_rst),
        ]

        self.fsm = fsm = ResetInserter()(FSM(reset_state="IDLE"))
        fsm.act("IDLE",
            If(ctrl.may_run,
                ctrl.cycle_start.eq(1),
                NextState("RUN")
            )
        )
        fsm.act("RUN",
            rdy.eq(1),
            ctrl.busy.eq(1),
            NextValue(adr_r, ab),
            NextValue(we_r,  we),
            NextValue(do_r,  do),
            NextState("ACCESS")
        )
        fsm.act("ACCESS",
            ctrl.busy.eq(1),
            bridge.req.eq(1),
            If(bridge.done,
                NextValue(di, bridge.din),
                If(ctrl.may_run & bridge.chain,
                    # the next cycle starts at once (no IDLE clock in between): the handshake with the CPU control is the same as in IDLE
                    ctrl.cycle_start.eq(1),
                    NextState("RUN")
                ).Else(
                    NextState("IDLE")
                )
            )
        )
        # 6502 reset forces the adapter idle (the core itself resets asynchronously).
        self.comb += fsm.reset.eq(ctrl.cpu_rst)
