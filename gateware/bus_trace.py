#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# Logic analyzer for the 6502 bus: a trace buffer with one record per 6502 bus cycle (not per clock: a cycle takes ~12 sys
# clocks, so this stores ~12x more history than sampling every clock). Works for the soft core and for the real W65C02S: the
# input is the `done` strobe of the CPUBridge with the cycle's address, data, direction, MMU output and the CPU lines.
#
# Record format: gateware/bus_trace_fmt.py. The records live in a memory the host reads over the bus (region `bustrace`,
# UARTBone / Etherbone, and PCIe BAR0 when the region is inside its window); control is through the `bustrace` CSRs.
#
# Use: set the trigger (address/data/flags value and mask, write enable filter), `post_count` (records after the trigger), write
# `arm`; the ring keeps the newest `depth` records. When the trigger fired and `post_count` more records were stored, the state
# becomes DONE (or `stop` was written): read status, read the memory, order it with bus_trace_fmt.order().

from migen import *

from litex.gen import *

from litex.soc.interconnect import wishbone
from litex.soc.interconnect.csr import *

from bus_trace_fmt import *

# BusTrace -----------------------------------------------------------------------------------------

class BusTrace(LiteXModule):
    autocsr_exclude = {"mem"}      # the trace memory is a bus region, not CSR memory (same as wishbone.SRAM)

    def __init__(self, depth=1024):
        assert depth >= 4
        # Cycle strobe and the signals of that cycle (valid while `valid` is high).
        self.valid = Signal()
        self.adr   = Signal(16)
        self.data  = Signal(8)
        self.we    = Signal()
        self.sync_in = Signal()     # SYNC pin (opcode fetch) of the real W65C02S; the soft core has none
        self.irq   = Signal()
        self.nmi   = Signal()
        self.rst   = Signal()
        self.io    = Signal()
        self.phys  = Signal(20)

        # Control / status CSRs.
        self.arm        = CSR()     # write: clear the trace and arm the trigger
        self.stop       = CSR()     # write: stop the capture (state DONE)
        self.status     = CSRStatus(fields=[
            CSRField("state", size=2, offset=0, description="0 idle, 1 armed, 2 post-trigger, 3 done."),
        ])
        self.depth      = CSRStatus(32, reset=depth, description="Records the ring holds.")
        self.count      = CSRStatus(32, description="Records stored since arm (capped at depth).")
        self.wr_ptr     = CSRStatus(32, description="Index of the next record to write (ring).")
        self.trig_ptr   = CSRStatus(32, description="Ring index of the record that fired the trigger.")
        self.lost       = CSRStatus(32, description="Cycles that came while a record was still being written.")
        self.timestamp  = CSRStatus(32, description="Current sys clock counter.")
        self.adr_mask   = CSRStorage(16, description="Trigger: CPU address bits to compare.")
        self.adr_value  = CSRStorage(16)
        self.data_mask  = CSRStorage(8,  description="Trigger: data bits to compare.")
        self.data_value = CSRStorage(8)
        self.flags_mask  = CSRStorage(6, description="Trigger: flag bits to compare (we, sync, irq, nmi, rst, io).")
        self.flags_value = CSRStorage(6)
        self.post_count = CSRStorage(32, description="Records to store after the trigger.")
        self.control    = CSRStorage(fields=[
            CSRField("halt_on_done", size=1, offset=0, description="Halt the 6502 (hardware breakpoint) while the state is DONE: "
                                                                  "the trigger fires, `post_count` more cycles are stored, then the CPU stops."),
            CSRField("free_run", size=1, offset=1, description="Ignore the trigger: while armed the ring keeps the newest cycles; `stop` freezes it "
                                                              "(\"what was the CPU just doing?\")."),
        ])
        # (added last so that no existing CSR address moves) physical address compare: 0 = mask off, e.g. mask $FF000 / value $0F000 with the `we` flag:
        # the first write into physical block $0F, whatever CPU page maps it.
        self.phys_mask  = CSRStorage(20, description="Trigger: physical address bits to compare.")
        self.phys_value = CSRStorage(20)
        self.halt_req   = Signal()      # to cpu_ctrl.external_halt

        # Memory: 3 words per record, depth rounded up to a power of two for the bus.
        words = 1
        while words < WORDS_PER_RECORD*depth:
            words *= 2
        self.mem  = mem = Memory(32, words)
        self.sram = wishbone.SRAM(mem, read_only=True)     # the host reads through this port
        self.specials += mem
        wp = mem.get_port(write_capable=True)
        self.specials += wp
        self.size = 4*words                                # bytes of the bus region

        # # #

        state     = Signal(2)
        wr_ptr    = Signal(32)
        trig_ptr  = Signal(32)
        count     = Signal(32)
        lost      = Signal(32)
        post_left = Signal(32)
        ts        = Signal(32)
        dt        = Signal(8)
        busy      = Signal()
        wstep     = Signal(2)
        waddr     = Signal(32)
        rec       = Array(Signal(32, name=f"rec{i}") for i in range(WORDS_PER_RECORD))

        self.comb += [
            self.status.fields.state.eq(state),
            self.count.status.eq(count),
            self.wr_ptr.status.eq(wr_ptr),
            self.trig_ptr.status.eq(trig_ptr),
            self.lost.status.eq(lost),
            self.timestamp.status.eq(ts),
        ]

        flags = Signal(6)
        self.comb += flags.eq(Cat(self.we, self.sync_in, self.irq, self.nmi, self.rst, self.io))

        match = Signal()
        self.comb += match.eq(~self.control.fields.free_run &
            (((self.adr   ^ self.adr_value.storage)   & self.adr_mask.storage)   == 0) &
            (((self.data  ^ self.data_value.storage)  & self.data_mask.storage)  == 0) &
            (((flags      ^ self.flags_value.storage) & self.flags_mask.storage) == 0) &
            (((self.phys  ^ self.phys_value.storage)  & self.phys_mask.storage)  == 0)
        )

        self.comb += self.halt_req.eq(self.control.fields.halt_on_done & (state == S_DONE))

        recording = Signal()
        self.comb += recording.eq((state == S_ARMED) | (state == S_POST))

        # Counters.
        self.sync += [
            ts.eq(ts + 1),
            If(dt != 255, dt.eq(dt + 1)),
        ]

        # Write sequencer: 3 words per record, one per clock.
        self.comb += [
            wp.adr.eq(waddr),
            wp.dat_w.eq(rec[wstep]),
            wp.we.eq(busy),
        ]
        self.sync += [
            If(busy,
                waddr.eq(Mux(waddr == 3*depth - 1, 0, waddr + 1)),
                If(wstep == WORDS_PER_RECORD - 1,
                    busy.eq(0),
                    wstep.eq(0),
                    wr_ptr.eq(Mux(wr_ptr == depth - 1, 0, wr_ptr + 1)),
                    If(count != depth, count.eq(count + 1)),
                ).Else(
                    wstep.eq(wstep + 1),
                ),
            ),
        ]

        # A cycle completes.
        self.sync += [
            If(self.valid,
                dt.eq(1),      # so that at the next strobe dt = sys clocks elapsed since this one
                If(recording,
                    If(busy,
                        lost.eq(lost + 1),
                        If((state == S_ARMED) & match,      # the record is lost, the trigger still fires (a breakpoint must not slip through)
                            trig_ptr.eq(wr_ptr),
                            If(self.post_count.storage == 0,
                                state.eq(S_DONE),
                            ).Else(
                                post_left.eq(self.post_count.storage),
                                state.eq(S_POST),
                            ),
                        ),
                    ).Else(
                        rec[0].eq(ts),
                        rec[1].eq(Cat(self.adr, self.data, flags, Constant(0, 2))),
                        rec[2].eq(Cat(self.phys, dt, Constant(0, 4))),
                        busy.eq(1),
                        If(state == S_ARMED,
                            If(match,
                                trig_ptr.eq(wr_ptr),
                                If(self.post_count.storage == 0,
                                    state.eq(S_DONE),
                                ).Else(
                                    post_left.eq(self.post_count.storage),
                                    state.eq(S_POST),
                                ),
                            ),
                        ).Else(   # S_POST
                            post_left.eq(post_left - 1),
                            If(post_left == 1,
                                state.eq(S_DONE),
                            ),
                        ),
                    ),
                ),
            ),
        ]

        # arm / stop.
        self.sync += [
            If(self.arm.re,
                state.eq(S_ARMED),
                wr_ptr.eq(0),
                waddr.eq(0),
                count.eq(0),
                trig_ptr.eq(0),
                lost.eq(0),
                busy.eq(0),
                wstep.eq(0),
            ),
            If(self.stop.re & recording,
                state.eq(S_DONE),
            ),
        ]
