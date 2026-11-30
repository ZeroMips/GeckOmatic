#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# Two LiteDRAM native ports (one write only, one read only) on one crossbar port. The LiteDRAM crossbar arbitrates per bank between its masters, so every
# additional master costs logic in the controller's request path; on the Versa SoC a third master (the BAR0 window next to the main bus and the scanout
# capture) pushed `sys` from 76 to 65-73 MHz. The capture writes one frame and the window reads it afterwards (or the host reads other DDR3 areas), so the two
# can take turns on one port.
#
#     wport (writer)  \
#                      >--  owner register  --  `port` (mode "both", a crossbar master)
#     rport (reader)  /
#
# One side owns the port at a time. It keeps it while it has a command pending (`cmd.valid`) or transfers outstanding: the controller returns the write data
# request (`wdata.ready`, a strobe) and the read data (`rdata.valid`, a strobe) some cycles after the command, so the owner is only changed when the count of
# accepted commands equals the count of returned data beats. The reader has priority (its latency is seen by the PCIe host; the writer has a FIFO in front).
# The owner register is registered: the data path through the mux is one 2:1 mux per signal, no arbitration logic in the path.

from migen import *

from litex.gen import *

from litedram.common import LiteDRAMNativePort

FREE, WRITER, READER = 0, 1, 2

class DRAMPortMux(LiteXModule):
    def __init__(self, port):
        kw = dict(address_width=len(port.cmd.addr), data_width=port.data_width, clock_domain=port.clock_domain)
        self.wport = wport = LiteDRAMNativePort("write", **kw)
        self.rport = rport = LiteDRAMNativePort("read",  **kw)

        # # #

        owner   = Signal(2)
        pending = Signal(8)     # commands accepted by the controller whose data beat has not returned yet
        w_own   = Signal()
        r_own   = Signal()
        accept  = Signal()
        done    = Signal()
        self.comb += [
            w_own.eq(owner == WRITER),
            r_own.eq(owner == READER),
            accept.eq(port.cmd.valid & port.cmd.ready),
            done.eq((w_own & port.wdata.ready) | (r_own & port.rdata.valid)),
        ]

        # Command channel.
        self.comb += [
            port.cmd.valid.eq((w_own & wport.cmd.valid) | (r_own & rport.cmd.valid)),
            If(r_own,
                port.cmd.addr.eq(rport.cmd.addr),
                port.cmd.we.eq(0),
                port.cmd.last.eq(rport.cmd.last),
            ).Else(
                port.cmd.addr.eq(wport.cmd.addr),
                port.cmd.we.eq(1),
                port.cmd.last.eq(wport.cmd.last),
            ),
            wport.cmd.ready.eq(w_own & port.cmd.ready),
            rport.cmd.ready.eq(r_own & port.cmd.ready),
        ]

        # Write data: only the writer has any; the strobe `ready` goes to the owner.
        self.comb += [
            port.wdata.valid.eq(w_own & wport.wdata.valid),
            port.wdata.data.eq(wport.wdata.data),
            port.wdata.we.eq(wport.wdata.we),
            wport.wdata.ready.eq(w_own & port.wdata.ready),
            rport.wdata.ready.eq(0),
        ]

        # Read data: broadcast, valid to the owner. `ready` is not used by the controller (the reader must be able to take the beat when it comes).
        self.comb += [
            rport.rdata.valid.eq(r_own & port.rdata.valid),
            rport.rdata.data.eq(port.rdata.data),
            wport.rdata.valid.eq(0),
            wport.rdata.data.eq(port.rdata.data),
            port.rdata.ready.eq(Mux(r_own, rport.rdata.ready, 1)),
        ]

        # Ownership. A side that stays idle and has nothing outstanding gives the port up; a free port goes to a requesting side (reader first).
        busy = Signal()
        self.comb += busy.eq((w_own & wport.cmd.valid) | (r_own & rport.cmd.valid) | (pending != 0))
        self.sync += [
            If(accept & ~done, pending.eq(pending + 1)).Elif(~accept & done & (pending != 0), pending.eq(pending - 1)),
            If(owner == FREE,
                If(rport.cmd.valid,
                    owner.eq(READER)
                ).Elif(wport.cmd.valid,
                    owner.eq(WRITER)
                )
            ).Elif(~busy,
                owner.eq(FREE)
            )
        ]
