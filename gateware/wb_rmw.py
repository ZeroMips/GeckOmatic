#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# Read-modify-write for partial writes to a memory that cannot mask bytes.
#
# The Colorlight i9's SDR SDRAM has its DQM pins tied to ground (wuxx colorlight_i9_v7.x.md), so LiteDRAM's GENSDRPHY has no byte mask and a write always changes all
# four bytes of the 32-bit word. The 6502 only writes single bytes (`sel` = one lane): the neighbouring bytes were overwritten (the boot firmware's memtest: 65535
# errors). `WishboneRMW` sits between a master (here the 6502 bridge) and the SoC bus: a write with `sel` != 0xf to the given region is done as a read of the word and a
# write of the merged word; everything else (reads, full word writes, other regions) passes through unchanged. Other masters write whole words (UARTBone, the scanout
# capture) and need nothing. Cost: a partial write takes two memory accesses.

from migen import *

from litex.gen import *

from litex.soc.interconnect import wishbone

class WishboneRMW(LiteXModule):
    """`m`: the slave interface towards the master, `s`: the master interface towards the bus. `region` = (origin, size) in bytes, size a power of two, origin aligned to it."""
    def __init__(self, m, s, region):
        self.m = m
        self.s = s
        origin, size = region
        assert size & (size - 1) == 0 and origin % size == 0, "the region must be a power of two size at an aligned origin"
        lanes = len(m.sel)
        full  = (1 << lanes) - 1
        wbits = len(m.adr) + (lanes.bit_length() - 1)          # byte address width = word address width + log2(lanes)

        # # #

        in_region = Signal()
        partial   = Signal()
        word      = Signal(len(m.dat_r))
        merged    = Signal(len(m.dat_w))
        active    = Signal()                                    # a request is being made on m

        self.comb += [
            active.eq(m.cyc & m.stb),
            # byte address = word address * lanes (word addressing): compare the bits above the region size
            in_region.eq(Cat(Constant(0, lanes.bit_length() - 1), m.adr)[size.bit_length() - 1:wbits] == (origin >> (size.bit_length() - 1))),
            partial.eq(m.we & (m.sel != full) & in_region),
        ]
        for i in range(lanes):
            self.comb += merged[8*i:8*(i + 1)].eq(Mux(m.sel[i], m.dat_w[8*i:8*(i + 1)], word[8*i:8*(i + 1)]))

        self.fsm = fsm = FSM(reset_state="IDLE")
        fsm.act("IDLE",
            # plain pass-through for everything but a partial write to the region
            If(~partial,
                s.adr.eq(m.adr), s.dat_w.eq(m.dat_w), s.sel.eq(m.sel), s.we.eq(m.we), s.cyc.eq(m.cyc), s.stb.eq(m.stb),
                s.cti.eq(m.cti), s.bte.eq(m.bte), m.ack.eq(s.ack), m.dat_r.eq(s.dat_r), m.err.eq(s.err),
            ).Elif(active,
                NextState("READ"),
            ),
        )
        fsm.act("READ",
            s.adr.eq(m.adr), s.sel.eq(full), s.we.eq(0), s.cyc.eq(1), s.stb.eq(1),
            If(s.ack,
                NextValue(word, s.dat_r),
                NextState("WRITE"),
            ),
            If(s.err, m.err.eq(1), NextState("IDLE")),
        )
        fsm.act("WRITE",
            s.adr.eq(m.adr), s.sel.eq(full), s.we.eq(1), s.cyc.eq(1), s.stb.eq(1), s.dat_w.eq(merged),
            If(s.ack,
                m.ack.eq(1),
                NextState("IDLE"),
            ),
            If(s.err, m.err.eq(1), NextState("IDLE")),
        )
