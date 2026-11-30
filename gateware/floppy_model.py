#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# Simulation stand-in for the floppy reader (gateware/floppy.py): the same CSRs (one definition: FloppyRegs), but the sector comes from a disk image in a bus region instead of an MFM decoder, so that the GeckOS block driver
# (os/arch/litex/devices/drv_litex.a65, drive d:) can be run in the Verilator simulation without a flux generator. The stepper is the real one; index pulses come every 200 ms of the model's time while the motor is on;
# a read gives the sector after `read_ms` ms if the head is on the right track and the data rate matches the media (else it times out like the real reader does), by copying 128 words from the image to main RAM.
# The model's millisecond is `ms_clocks` clocks (the simulation runs it much faster than 1 ms of the sys clock: a revolution of 200 model ms is then 100 k clocks, not 10 M).

from migen import *

from litex.gen import *

from litex.soc.interconnect import wishbone

from floppy import FloppyRegs, Stepper


class FloppyImageModel(FloppyRegs):
    def __init__(self, sys_clk_freq, ram_base, image_base, hd_media=True, ms_clocks=500, read_ms=10):
        self.bus = wishbone.Interface(data_width=32)
        self.declare_csrs(int(round(sys_clk_freq / 1e6)))

        drive = self._drive.fields
        st    = self._status.fields
        seen  = self._seen.fields
        tgt   = self._target.fields
        spt   = 18 if hd_media else 9

        # Time ---------------------------------------------------------------------------------------------------------------------------
        ms_ctr, ms_tick = Signal(max=ms_clocks), Signal()
        ms_count = Signal(16)
        self.sync += [
            ms_tick.eq(0),
            If(ms_ctr == ms_clocks - 1, ms_ctr.eq(0), ms_tick.eq(1)).Else(ms_ctr.eq(ms_ctr + 1)),
            If(ms_tick, ms_count.eq(ms_count + 1)),
        ]
        self.comb += self._ms.status.eq(ms_count)

        # Index pulses: one revolution = 200 ms while the motor runs ------------------------------------------------------------------------
        rev_ms = Signal(8)
        index_count = Signal(8)
        self.sync += [
            If(~drive.motor,
                rev_ms.eq(0)
            ).Elif(ms_tick,
                If(rev_ms == 199, rev_ms.eq(0), index_count.eq(index_count + 1)).Else(rev_ms.eq(rev_ms + 1))
            )
        ]
        self.comb += [
            self._index_count.status.eq(index_count),
            self._index_period.status.eq(200 * ms_clocks),
        ]

        # Stepper (the real one) -----------------------------------------------------------------------------------------------------------
        seek_go, recal_go, read_go, track_go = Signal(), Signal(), Signal(), Signal()
        self.sync += [seek_go.eq(self._seek.re), recal_go.eq(self._recal.re & self._recal.storage[0]), read_go.eq(self._read.re & self._read.storage[0]), track_go.eq(self._read.re & self._read.storage[1])]
        self.stepper = stepper = Stepper(sys_clk_freq)
        self.comb += [
            stepper.ms_tick.eq(ms_tick),
            stepper.seek.eq(seek_go),
            stepper.target.eq(self._seek.storage),
            stepper.recal.eq(recal_go),
            stepper.rate_ms.eq(self._step.fields.rate_ms),
            stepper.settle_ms.eq(self._step.fields.settle_ms),
            self._stepstatus.fields.busy.eq(stepper.busy),
            self._stepstatus.fields.pos_valid.eq(stepper.pos_valid),
            self._stepstatus.fields.pos.eq(stepper.pos),
        ]

        # status bits as plain signals (NextValue cannot target a CSRField), driven onto the fields
        s_done, s_data_ok, s_hdr_seen, s_data_crc, s_hdr_crc = Signal(), Signal(), Signal(), Signal(), Signal()
        s_timeout, s_overrun, s_deleted, s_aborted, s_bad_dma = Signal(), Signal(), Signal(), Signal(), Signal()
        s_seen_track, s_seen_head, s_seen_sector = Signal(8), Signal(8), Signal(8)
        self.comb += [
            st.done.eq(s_done), st.data_ok.eq(s_data_ok), st.hdr_seen.eq(s_hdr_seen), st.data_crc.eq(s_data_crc), st.hdr_crc.eq(s_hdr_crc),
            st.timeout.eq(s_timeout), st.overrun.eq(s_overrun), st.deleted.eq(s_deleted), st.aborted.eq(s_aborted), st.bad_dma.eq(s_bad_dma),
            seen.track.eq(s_seen_track), seen.head.eq(s_seen_head), seen.sector.eq(s_seen_sector),
        ]

        # Sector read ----------------------------------------------------------------------------------------------------------------------
        busy     = Signal()
        wait_ms  = Signal(16)
        left_ms  = Signal(16)
        lba      = Signal(20)
        k        = Signal(8)
        word     = Signal(32)
        blk      = self._dma.fields.block
        dst      = Signal(32)
        ok_media = Signal()
        track_mode = Signal()
        sec_i = Signal(5)
        mask = Signal(32)
        nsec = self._nsec.storage
        track_end = Signal(24)
        self.comb += [
            ok_media.eq(drive.motor & (drive.hd == int(hd_media)) & (stepper.pos == tgt.track) & stepper.pos_valid & ~stepper.busy
                        & (track_mode | ((tgt.sector >= 1) & (tgt.sector <= spt))) & (tgt.head <= 1)),
            track_end.eq((blk << 12) + (self._dma.fields.off << 9) + (nsec << 9)),
            self._trackmask.status.eq(mask),
            st.busy.eq(busy),
        ]
        self.submodules.fsm = fsm = FSM(reset_state="IDLE")
        fsm.act("IDLE",
            If(read_go | track_go,
                NextValue(s_done, 0), NextValue(s_data_ok, 0), NextValue(s_hdr_seen, 0), NextValue(s_data_crc, 0), NextValue(s_hdr_crc, 0),
                NextValue(s_timeout, 0), NextValue(s_overrun, 0), NextValue(s_deleted, 0), NextValue(s_aborted, 0), NextValue(s_bad_dma, 0),
                NextValue(wait_ms, 0),
                NextValue(left_ms, self._timeout.storage),
                NextValue(track_mode, track_go),
                NextValue(mask, 0),
                NextValue(sec_i, 0),
                If((blk < 0x10) | (blk >= 0xEE) | (track_go & (track_end > 0xEE000)),
                    NextValue(s_bad_dma, 1), NextValue(s_done, 1)
                ).Else(
                    NextValue(busy, 1),
                    NextState("WAIT")
                )
            )
        )
        fsm.act("WAIT",
            If(ms_tick,
                NextValue(wait_ms, wait_ms + 1),
                NextValue(left_ms, left_ms - 1),
                If(ok_media & (wait_ms + 1 >= read_ms),
                    NextValue(lba, (tgt.track * 2 + tgt.head) * spt + Mux(track_mode, 0, tgt.sector - 1)),
                    NextValue(k, 0),
                    NextValue(s_hdr_seen, 1),
                    NextValue(s_seen_track, tgt.track), NextValue(s_seen_head, tgt.head), NextValue(s_seen_sector, tgt.sector),
                    NextState("RD")
                ).Elif(left_ms == 0,
                    NextValue(s_timeout, 1), NextValue(s_done, 1), NextValue(busy, 0),
                    NextState("IDLE")
                )
            )
        )
        fsm.act("RD",
            self.bus.cyc.eq(1), self.bus.stb.eq(1), self.bus.we.eq(0), self.bus.sel.eq(0xF),
            self.bus.adr.eq((image_base >> 2) + ((lba + sec_i) << 7) + k),
            If(self.bus.ack,
                NextValue(word, self.bus.dat_r),
                NextValue(dst, ram_base - 0x10000 + (blk << 12) + (self._dma.fields.off << 9) + (sec_i << 9) + (k << 2)),
                NextState("WR")
            )
        )
        fsm.act("WR",
            self.bus.cyc.eq(1), self.bus.stb.eq(1), self.bus.we.eq(1), self.bus.sel.eq(0xF),
            self.bus.adr.eq(dst >> 2),
            self.bus.dat_w.eq(word),
            If(self.bus.ack,
                NextValue(k, k + 1),
                If(k == 127,
                    NextValue(mask, mask | (1 << sec_i)),
                    If(track_mode & (sec_i + 1 < nsec),
                        NextValue(sec_i, sec_i + 1),
                        NextValue(k, 0),
                        NextState("RD")
                    ).Else(
                        NextValue(s_data_ok, 1), NextValue(s_done, 1), NextValue(busy, 0),
                        NextState("IDLE")
                    )
                ).Else(
                    NextState("RD")
                )
            )
        )
