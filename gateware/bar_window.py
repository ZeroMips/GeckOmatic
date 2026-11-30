#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# A read-only paged window onto the DDR3 inside the 128 KB BAR0 of the PCIe core. BAR0 maps the bus addresses 0-$1FFFF to the host: the CSRs,
# the bus trace memory and, here, a window of `size` bytes (default 32 KB at $18000) onto the main RAM, so that the host can read the frame buffer
# of the scanout capture (and anything else in DDR3) with plain 32-bit loads, without the 6502 or a DMA:
#
#     host offset $18000 + o  ->  DDR3 byte  page * size + o          (page: CSR `barwin_page`, in units of the window size)
#
# The window is a Wishbone slave (the PCIe bridge, UARTBone or the 6502 can read it) and has a LiteDRAM native read port of its own. It must not go through
# the shared SoC bus: the PCIe master holds the bus while it waits for the window, a second bus cycle for the same access would deadlock. A first version used
# LiteDRAM's generic Wishbone bridge on a read/write port and cost 14 MHz of `sys` (62 MHz, 75 needed); this one is a small FSM: one request, one DRAM
# command, the right 32-bit lane of the returned word. Read only: a write to the window is acknowledged and ignored, so a stray host store cannot damage the
# 6502's task memory (the host has the bus (UARTBone) and `write_bus` for deliberate writes).

from migen import *

from litex.gen import *

from litex.soc.interconnect import wishbone
from litex.soc.interconnect.csr import *

class BarWindow(LiteXModule):
    def __init__(self, port, size=0x8000):
        self.slave = wishbone.Interface(data_width=32)
        self.page  = CSRStorage(16, description="Window page: the window shows the DDR3 bytes page*size .. page*size+size-1 (size = 32 KB).")

        # # #

        slave   = self.slave
        pbytes  = port.data_width // 8
        lanes   = pbytes // 4                       # 32-bit lanes per DRAM word
        nbits   = log2_int(size // 4)               # word address bits inside the window
        lbits   = log2_int(lanes)
        offset  = Signal(len(port.cmd.addr) + log2_int(pbytes))   # DDR3 byte offset
        lane    = Signal(max(lbits, 1))
        data    = Signal(32)

        self.comb += [
            offset.eq(Cat(Constant(0, 2), slave.adr[:nbits], self.page.storage)),     # page * size + word * 4
            port.cmd.addr.eq(offset[log2_int(pbytes):]),
            port.cmd.we.eq(0),
            port.cmd.last.eq(1),
        ]
        if lbits:
            self.comb += lane.eq(offset[2:2 + lbits])
        rdata_lanes = [port.rdata.data[32 * i:32 * (i + 1)] for i in range(lanes)]

        self.fsm = fsm = FSM(reset_state="IDLE")
        fsm.act("IDLE",
            If(slave.cyc & slave.stb,
                If(slave.we,
                    NextState("ACK")                # writes: acknowledged, ignored (like reads from a register: the ack is never combinational)
                ).Else(
                    NextState("CMD")
                )
            )
        )
        fsm.act("CMD",
            port.cmd.valid.eq(1),
            If(port.cmd.ready, NextState("DATA"))
        )
        # The lane select is a Case on the returned word; kept as a separate small mux so that the data register is loaded in one step.
        lane_mux = Signal(32)
        self.comb += Case(lane, {i: lane_mux.eq(rdata_lanes[i]) for i in range(lanes)}) if lbits else lane_mux.eq(rdata_lanes[0])
        fsm.act("DATA",
            port.rdata.ready.eq(1),
            If(port.rdata.valid,
                NextValue(data, lane_mux),
                NextState("ACK")
            )
        )
        fsm.act("ACK",
            slave.ack.eq(1),                        # a registered ack: the shared bus ack is on the critical path of the PCIe master
            NextState("IDLE")
        )
        self.comb += slave.dat_r.eq(data)
