#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# PC floppy drive (3.5", 720 KB DD and 1.44 MB HD, IBM MFM) behind the ZeroMips `pmod-floppy` Pmod: MFM decoder, sector reader, stepper and
# drive control with CSRs, read only (docs/FLOPPY.md). The decoder follows ZeroMips/floppy-fun (mfm_quantize -> mfm_sync -> mfm_bit_fifo ->
# sector_header/sector_data) redone in Migen, with the half cell length (1 us HD, 2 us DD) taken from a register instead of fixed thresholds.
# Reference model and track generator for the tests: tools/mfmtrack.py.
#
#   flux strobe --MFMDecoder--> bytes (+ "this A1 had the missing clock") --SectorParser--> header / data records --FloppyReader--> sector in main RAM
#
# MFMDecoder   intervals between flux transitions, in clocks, are quantized with the half cell length T (clocks): < 1.5 T error, < 2.5 T S (2 half cells),
#              < 3.5 T M (3), < 4.5 T L (4), else error. The sequence L M L M can only come from the A1 mark (0x4489, a clock bit is missing): it
#              aligns the byte boundary, so a byte is a sync A1 or the 16 half cells after the previous byte. An error loses the alignment.
# SectorParser three marks (sync A1) then FE (header: C H R N CRC16) or FB/F8 (data, 128 << N bytes, CRC16); the CRC16-CCITT over marks and record
#              ends in 0 when it is right.
# FloppyReader the CSR interface: drive lines (motor, side), stepper (seek/recal with step rate and settle time), index counter and period,
#              "read sector": waits for the header of the wanted C/H/R, copies the 512 bytes of the following data record by Wishbone writes into
#              main RAM (physical block of the 6502's memory map) and reports header/data CRC, timeout and so on.
# Drive lines at the connector are active low; the Pmod ties drive select 1 to GND, motor on is the only select (drive jumper DS1), track 0, write protect and
# disk change are not connected: `recal` steps outwards blindly, media shows only as index pulses.

from migen import *
from migen.genlib.cdc import MultiReg

from litex.gen import *

from litex.soc.interconnect import wishbone
from litex.soc.interconnect.csr import *


def crc16_ccitt_byte(crc, data):
    """Migen expression: the CRC-16/CCITT-FALSE (poly 0x1021, MSB first) after one more byte."""
    c = [crc[i] for i in range(16)]
    d = [data[i] for i in range(8)]
    for i in range(7, -1, -1):          # MSB of the byte first
        fb = c[15] ^ d[i]
        c = [fb] + [c[j - 1] if j not in (5, 12) else (c[j - 1] ^ fb) for j in range(1, 16)]
    return Cat(*c)


# Quantizer, sync detection, bit alignment -----------------------------------------------------------------------------------------------------

class MFMDecoder(Module):
    """Flux transitions -> bytes. `cell` = clocks per half cell (>= 4)."""
    def __init__(self, cell_bits=12):
        self.flux   = Signal()              # in: one clock strobe per flux transition (falling edge of the read data)
        self.cell   = Signal(cell_bits)     # in: clocks per half cell
        self.stb    = Signal()              # out: a byte
        self.data   = Signal(8)
        self.is_sync = Signal()             # out: the byte is an A1 with the missing clock
        self.err    = Signal()              # out: strobe, interval out of range (alignment lost)

        w = cell_bits + 3
        t15, t25, t35, t45 = [Signal(w) for _ in range(4)]
        self.comb += [
            t15.eq((self.cell * 3) >> 1),
            t25.eq((self.cell * 5) >> 1),
            t35.eq((self.cell * 7) >> 1),
            t45.eq((self.cell * 9) >> 1),
        ]

        # Interval counter (saturates at 4.5 T) and quantizer.
        ctr     = Signal(w)
        sym_stb = Signal()
        sym     = Signal(2)                 # 0 S, 1 M, 2 L, 3 error
        self.sync += [
            sym_stb.eq(0),
            If(self.flux,
                ctr.eq(1),
                sym_stb.eq(1),
                If(ctr < t15,   sym.eq(3)
                ).Elif(ctr < t25, sym.eq(0)
                ).Elif(ctr < t35, sym.eq(1)
                ).Elif(ctr < t45, sym.eq(2)
                ).Else(sym.eq(3))
            ).Elif(ctr < t45,
                ctr.eq(ctr + 1)
            )
        ]

        # The last four symbols; L M L M (2, 1, 2, 1) is the sync.
        hist      = Signal(8)
        hist_next = Signal(8)
        sync_hit  = Signal()
        self.comb += [
            hist_next.eq(Cat(sym, hist[:6])),
            sync_hit.eq((hist_next == 0b10_01_10_01) & (sym != 3)),
        ]
        self.sync += If(sym_stb, hist.eq(Mux(sym == 3, 0, hist_next)))

        # Shifter: a symbol of n half cells is n - 1 zeros and a one, shifted in one half cell per clock; a byte after 16 half cells.
        sr        = Signal(16)
        sr_next   = Signal(16)
        todo      = Signal(3)
        cnt       = Signal(4)
        aligned   = Signal()
        sync_pend = Signal()
        byte_next = Signal(8)
        self.comb += [
            sr_next.eq(Cat(todo == 1, sr[:15])),
            byte_next.eq(Cat(*[sr_next[2 * i] for i in range(8)])),    # data bits are the odd half cells; bit 0 is the newest
        ]
        self.sync += [
            self.stb.eq(0),
            self.err.eq(0),
            If(sym_stb,
                If(sym == 3,
                    aligned.eq(0),
                    self.err.eq(1)
                ).Else(
                    todo.eq(sym + 2),
                    sync_pend.eq(sync_hit)
                )
            ),
            If(todo != 0,
                sr.eq(sr_next),
                todo.eq(todo - 1),
                cnt.eq(cnt + 1),
                If((todo == 1) & sync_pend,
                    self.stb.eq(1),
                    self.data.eq(byte_next),
                    self.is_sync.eq(1),
                    cnt.eq(0),
                    aligned.eq(1),
                    sync_pend.eq(0),
                ).Elif(aligned & (cnt == 15),
                    self.stb.eq(1),
                    self.data.eq(byte_next),
                    self.is_sync.eq(0),
                )
            ),
        ]


# Header and data records ----------------------------------------------------------------------------------------------------------------------

class SectorParser(Module):
    def __init__(self):
        self.stb     = Signal()             # in: byte
        self.data    = Signal(8)
        self.is_sync = Signal()
        self.err     = Signal()             # in: the decoder lost the alignment

        self.hdr_stb  = Signal()            # out (strobes): a header record is complete
        self.hdr_c    = Signal(8)
        self.hdr_h    = Signal(8)
        self.hdr_r    = Signal(8)
        self.hdr_n    = Signal(8)
        self.hdr_ok   = Signal()
        self.dam_stb  = Signal()            # the mark of a data record (the data follows)
        self.dam_deleted = Signal()
        self.dat_stb  = Signal()            # one byte of the data record
        self.dat      = Signal(8)
        self.end_stb  = Signal()            # the data record is complete (CRC checked)
        self.end_ok   = Signal()
        self.abort_stb = Signal()           # a record was cut off (new sync or error)

        IDLE, MARK, HDR, DATA, CRC = range(5)
        state  = Signal(3)
        marks  = Signal(2)
        idx    = Signal(11)
        crc    = Signal(16)
        crc_nx = Signal(16)
        in_hdr = Signal()                   # the CRC state belongs to a header (else to data)
        last_n = Signal(8, reset=2)         # N of the last good header: the length of the data record
        size   = Signal(11)
        self.comb += [
            crc_nx.eq(crc16_ccitt_byte(crc, self.data)),
            size.eq(Mux(last_n > 3, 128 << 3, 128 << last_n[:2])),
        ]
        c = 0xFFFF ^ (0xA1 << 8)            # the CRC after the first A1 mark, from the initial 0xFFFF
        for _ in range(8):
            c = ((c << 1) ^ 0x1021) & 0xFFFF if c & 0x8000 else (c << 1) & 0xFFFF
        a1_crc = c

        rec_open = Signal()                 # a header or data record is being received
        self.comb += rec_open.eq((state == HDR) | (state == DATA) | (state == CRC))

        self.sync += [
            self.hdr_stb.eq(0),
            self.dam_stb.eq(0),
            self.dat_stb.eq(0),
            self.end_stb.eq(0),
            self.abort_stb.eq(0),
            If(self.err,
                If(rec_open, self.abort_stb.eq(1)),
                state.eq(IDLE)
            ).Elif(self.stb,
                If(self.is_sync & ~((state == MARK) & (marks < 3)),
                    # A new record starts (or a damaged one is cut off).
                    If(rec_open, self.abort_stb.eq(1)),
                    If(self.data == 0xA1,
                        crc.eq(a1_crc),
                        marks.eq(1),
                        state.eq(MARK)
                    ).Else(
                        state.eq(IDLE)
                    )
                ).Elif(self.is_sync,
                    If(self.data == 0xA1,
                        crc.eq(crc_nx),
                        marks.eq(marks + 1)
                    ).Else(
                        state.eq(IDLE)
                    )
                ).Else(
                    Case(state, {
                        MARK: [
                            If(marks == 3,
                                crc.eq(crc_nx),
                                idx.eq(0),
                                If(self.data == 0xFE,
                                    in_hdr.eq(1),
                                    state.eq(HDR)
                                ).Elif((self.data == 0xFB) | (self.data == 0xF8),
                                    in_hdr.eq(0),
                                    self.dam_stb.eq(1),
                                    self.dam_deleted.eq(self.data == 0xF8),
                                    state.eq(DATA)
                                ).Else(
                                    state.eq(IDLE)
                                )
                            ).Else(
                                state.eq(IDLE)
                            )
                        ],
                        HDR: [
                            crc.eq(crc_nx),
                            idx.eq(idx + 1),
                            Case(idx[:2], {
                                0: self.hdr_c.eq(self.data),
                                1: self.hdr_h.eq(self.data),
                                2: self.hdr_r.eq(self.data),
                                3: self.hdr_n.eq(self.data),
                            }),
                            If(idx == 3,
                                idx.eq(0),
                                state.eq(CRC)
                            )
                        ],
                        DATA: [
                            crc.eq(crc_nx),
                            self.dat_stb.eq(1),
                            self.dat.eq(self.data),
                            idx.eq(idx + 1),
                            If(idx == size - 1,
                                idx.eq(0),
                                state.eq(CRC)
                            )
                        ],
                        CRC: [
                            crc.eq(crc_nx),
                            idx.eq(idx + 1),
                            If(idx == 1,
                                state.eq(IDLE),
                                If(in_hdr,
                                    self.hdr_stb.eq(1),
                                    self.hdr_ok.eq(crc_nx == 0),
                                    If(crc_nx == 0, last_n.eq(self.hdr_n))
                                ).Else(
                                    self.end_stb.eq(1),
                                    self.end_ok.eq(crc_nx == 0)
                                )
                            )
                        ],
                    })
                )
            )
        ]


# Stepper ----------------------------------------------------------------------------------------------------------------------------------------

class Stepper(Module):
    """seek/recal: step pulses with the step rate, then the head settling time. All times from the sys clock."""
    def __init__(self, sys_clk_freq, max_steps=85):
        self.ms_tick = Signal()             # in: 1 ms strobe
        self.rate_ms   = Signal(8, reset=6)  # step rate (ms between steps); 3 ms is the minimum of HD drives
        self.settle_ms = Signal(8, reset=15)
        self.seek    = Signal()             # in strobes
        self.recal   = Signal()
        self.target  = Signal(8)
        self.busy    = Signal()
        self.pos     = Signal(8)
        self.pos_valid = Signal()
        self.step_n  = Signal(reset=1)      # pins, active low
        self.dir_n   = Signal(reset=1)

        us2 = max(1, int(round(2e-6 * sys_clk_freq)))
        pulse = max(2, int(round(4e-6 * sys_clk_freq)))
        timer  = Signal(max=pulse + 1)
        wait   = Signal(9)
        left   = Signal(8)
        going_in = Signal()
        recalling = Signal()

        self.submodules.fsm = fsm = FSM(reset_state="IDLE")
        fsm.act("IDLE",
            If(self.recal,
                NextValue(left, max_steps),
                NextValue(going_in, 0),
                NextValue(recalling, 1),
                NextValue(timer, 0),
                NextState("SETUP")
            ).Elif(self.seek & self.pos_valid & (self.target != self.pos),
                If(self.target > self.pos,
                    NextValue(left, self.target - self.pos),
                    NextValue(going_in, 1)
                ).Else(
                    NextValue(left, self.pos - self.target),
                    NextValue(going_in, 0)
                ),
                NextValue(recalling, 0),
                NextValue(timer, 0),
                NextState("SETUP")
            )
        )
        # The direction line is stable before the pulse.
        fsm.act("SETUP",
            self.dir_n.eq(~going_in),
            If(timer == us2,
                NextValue(timer, 0),
                NextState("PULSE")
            ).Else(
                NextValue(timer, timer + 1)
            )
        )
        fsm.act("PULSE",
            self.dir_n.eq(~going_in),
            self.step_n.eq(0),
            If(timer == pulse,
                NextValue(timer, 0),
                NextValue(left, left - 1),
                If(~recalling,
                    NextValue(self.pos, Mux(going_in, self.pos + 1, self.pos - 1))
                ),
                NextValue(wait, self.rate_ms),
                NextState("GAP")
            ).Else(
                NextValue(timer, timer + 1)
            )
        )
        fsm.act("GAP",
            self.dir_n.eq(~going_in),
            If(wait == 0,
                If(left == 0,
                    NextValue(wait, self.settle_ms),
                    NextState("SETTLE")
                ).Else(
                    NextState("SETUP")
                )
            ).Elif(self.ms_tick,
                NextValue(wait, wait - 1)
            )
        )
        fsm.act("SETTLE",
            self.dir_n.eq(~going_in),
            If(wait == 0,
                If(recalling,
                    NextValue(self.pos, 0),
                    NextValue(self.pos_valid, 1)
                ),
                NextState("IDLE")
            ).Elif(self.ms_tick,
                NextValue(wait, wait - 1)
            )
        )
        self.comb += self.busy.eq(~fsm.ongoing("IDLE"))


# The controller with CSRs -----------------------------------------------------------------------------------------------------------------------

class FloppyRegs(LiteXModule):
    """The CSRs of the floppy reader (one definition for the real reader and the simulation model)."""
    def declare_csrs(self, cell_hd):
        # CSRs -------------------------------------------------------------------------------------------------------------------------------
        self._drive   = CSRStorage(fields=[
            CSRField("motor", size=1, description="motor on (spin-up takes about 0.5 s: wait for index pulses)"),
            CSRField("side",  size=1, description="head 1"),
            CSRField("hd",    size=1, reset=1, description="data rate 500 kbit/s (1.44 MB); 0: 250 kbit/s (720 KB)"),
        ])
        self._cell    = CSRStorage(12, reset=cell_hd, description="clocks per half cell at 500 kbit/s (1 us); doubled for 250 kbit/s")
        self._seek    = CSRStorage(8, description="write: seek to this track (needs a recalibration first)")
        self._recal   = CSRStorage(1, description="write 1: step outwards against the stop and call that track 0")
        self._step    = CSRStorage(fields=[
            CSRField("rate_ms",   size=8, offset=0, reset=6,  description="ms between steps"),
            CSRField("settle_ms", size=8, offset=8, reset=15, description="head settling time after the last step"),
        ])
        self._stepstatus = CSRStatus(fields=[
            CSRField("busy",      size=1, offset=0),
            CSRField("pos_valid", size=1, offset=1, description="recalibrated"),
            CSRField("pos",       size=8, offset=8, description="current track"),
        ])
        self._index_count  = CSRStatus(8, description="index pulses since reset (wraps): the motor runs, a disk is in")
        self._index_period = CSRStatus(32, description="clocks between the last two index pulses (200 ms at 300 rpm)")
        self._target  = CSRStorage(fields=[
            CSRField("track",  size=8, offset=0),
            CSRField("head",   size=8, offset=8),
            CSRField("sector", size=8, offset=16),
        ])
        self._dma     = CSRStorage(fields=[
            CSRField("block", size=8, offset=0, description="physical block of the 6502 memory map ($10-$ED) that receives the sector"),
            CSRField("off",   size=3, offset=8, description="512 byte sector slot in the block"),
        ])
        self._timeout = CSRStorage(16, reset=700, description="read sector gives up after this many ms")
        self._read    = CSRStorage(2, description="write 1: read the sector described by `target` into the RAM at `dma`; write 2: read the whole track/head of `target` (all `nsec` sectors, in the order they pass the head, until all arrived or the timeout) into `dma` + (sector - 1) * 512")
        self._status  = CSRStatus(fields=[
            CSRField("busy",     size=1, offset=0),
            CSRField("done",     size=1, offset=1, description="finished (check the rest)"),
            CSRField("data_ok",  size=1, offset=2, description="the sector is in the RAM with a good data CRC"),
            CSRField("hdr_seen", size=1, offset=3, description="header of the wanted sector found (good CRC)"),
            CSRField("data_crc", size=1, offset=4, description="data CRC error"),
            CSRField("hdr_crc",  size=1, offset=5, description="header CRC errors seen"),
            CSRField("timeout",  size=1, offset=6),
            CSRField("overrun",  size=1, offset=7, description="the RAM write was too slow"),
            CSRField("deleted",  size=1, offset=8, description="deleted data mark"),
            CSRField("aborted",  size=1, offset=9, description="the data record was cut off (read errors)"),
            CSRField("bad_dma",  size=1, offset=10, description="`dma` block outside main RAM"),
            CSRField("decode_errors", size=8, offset=16, description="intervals out of range seen (saturating)"),
        ])
        self._seen    = CSRStatus(fields=[
            CSRField("track",  size=8, offset=0, description="cylinder of the last good header (where the head is)"),
            CSRField("head",   size=8, offset=8),
            CSRField("sector", size=8, offset=16),
            CSRField("headers", size=8, offset=24, description="good headers seen since the read started (saturating)"),
        ])
        self._ms      = CSRStatus(16, description="free running millisecond counter (wraps after 65 s): a time base for the driver")
        self._nsec    = CSRStorage(5, reset=18, description="sectors per track for the track read (18 for 1.44 MB, 9 for 720 KB)")
        self._trackmask = CSRStatus(32, description="track read: bit n-1 set = sector n arrived with a good data CRC")


class FloppyReader(FloppyRegs):
    """Drive control, stepper and sector reader. `pads`: index, motor, dir, step, wdata, wgate, rdata, side (all active low; a missing attribute is skipped).
    `ram_base`: bus address of the main RAM (physical block $10 of the 6502 map is its first byte)."""
    def __init__(self, pads, sys_clk_freq, ram_base, cell_hd=None, pins_sync=True):
        self.bus = wishbone.Interface(data_width=32)

        cell_hd = cell_hd if cell_hd is not None else int(round(sys_clk_freq / 1e6))     # half cell 1 us (HD)

        self.declare_csrs(cell_hd)

        # Pins -------------------------------------------------------------------------------------------------------------------------------
        drive = self._drive.fields
        self.comb += [
            pads.motor.eq(~drive.motor),
            pads.side.eq(~drive.side),
            pads.wdata.eq(1),
            pads.wgate.eq(1),
        ]
        rdata = Signal()
        index = Signal()
        self.specials += [MultiReg(pads.rdata, rdata, odomain="sys", reset=1), MultiReg(pads.index, index, odomain="sys", reset=1)]
        rdata_d, index_d = Signal(reset=1), Signal(reset=1)
        flux, index_pulse = Signal(), Signal()
        self.sync += [rdata_d.eq(rdata), index_d.eq(index)]
        self.comb += [flux.eq(rdata_d & ~rdata), index_pulse.eq(index_d & ~index)]

        # Time -------------------------------------------------------------------------------------------------------------------------------
        ms_div  = int(round(sys_clk_freq / 1000))
        ms_ctr  = Signal(max=ms_div)
        ms_tick = Signal()
        self.sync += [
            ms_tick.eq(0),
            If(ms_ctr == ms_div - 1, ms_ctr.eq(0), ms_tick.eq(1)).Else(ms_ctr.eq(ms_ctr + 1)),
        ]

        ms_count = Signal(16)
        self.sync += If(ms_tick, ms_count.eq(ms_count + 1))
        self.comb += self._ms.status.eq(ms_count)

        # Index ------------------------------------------------------------------------------------------------------------------------------
        since = Signal(32)
        index_count  = Signal(8)
        index_period = Signal(32)
        self.sync += [
            If(since != 0xFFFFFFFF, since.eq(since + 1)),
            If(index_pulse,
                index_count.eq(index_count + 1),
                index_period.eq(since + 1),
                since.eq(0)
            )
        ]
        self.comb += [self._index_count.status.eq(index_count), self._index_period.status.eq(index_period)]

        # Stepper ----------------------------------------------------------------------------------------------------------------------------
        # (a CSRStorage holds the written value one clock after its `re` strobe: the commands start one clock later)
        seek_go, recal_go, read_go, track_go = Signal(), Signal(), Signal(), Signal()
        self.read_go = read_go
        self.sync += [seek_go.eq(self._seek.re), recal_go.eq(self._recal.re & self._recal.storage[0]), read_go.eq(self._read.re & self._read.storage[0]), track_go.eq(self._read.re & self._read.storage[1])]
        self.stepper = stepper = Stepper(sys_clk_freq)
        self.comb += [
            stepper.ms_tick.eq(ms_tick),
            stepper.seek.eq(seek_go),
            stepper.target.eq(self._seek.storage),
            stepper.recal.eq(recal_go),
            stepper.rate_ms.eq(self._step.fields.rate_ms),
            stepper.settle_ms.eq(self._step.fields.settle_ms),
            pads.step.eq(stepper.step_n),
            pads.dir.eq(stepper.dir_n),
            self._stepstatus.fields.busy.eq(stepper.busy),
            self._stepstatus.fields.pos_valid.eq(stepper.pos_valid),
            self._stepstatus.fields.pos.eq(stepper.pos),
        ]

        # Decoder ----------------------------------------------------------------------------------------------------------------------------
        self.decoder = dec = MFMDecoder()
        self.parser  = par = SectorParser()
        self.comb += [
            dec.flux.eq(flux),
            dec.cell.eq(Mux(drive.hd, self._cell.storage, self._cell.storage << 1)),
            par.stb.eq(dec.stb),
            par.data.eq(dec.data),
            par.is_sync.eq(dec.is_sync),
            par.err.eq(dec.err),
        ]

        # Sector reader ----------------------------------------------------------------------------------------------------------------------
        tgt = self._target.fields
        st  = self._status.fields
        seen = self._seen.fields
        armed   = Signal()
        busy    = Signal()
        dma_on  = Signal()
        k       = Signal(9)
        word    = Signal(32)
        pending = Signal()
        dma_adr = Signal(32)
        base    = Signal(32)
        blk     = self._dma.fields.block
        self.comb += [
            base.eq(ram_base - 0x10000 + (blk << 12) + (self._dma.fields.off << 9)),
            self.bus.sel.eq(0xF),
            self.bus.we.eq(1),
            self.bus.cyc.eq(pending),
            self.bus.stb.eq(pending),
            self.bus.dat_w.eq(word),
            st.busy.eq(busy),
        ]
        wait_ms = Signal(16)
        self.busy_int = busy
        start   = read_go | track_go
        finish  = Signal()
        track_mode = Signal()               # the running read is a track read
        mask    = Signal(32)                # track read: sectors that arrived
        slot    = Signal(5)                 # sector slot (sector - 1) the data record in progress goes to
        ov_cur  = Signal()                  # a DMA word of the record in progress was lost
        nsec    = self._nsec.storage
        full    = Signal(32)
        mask_bit = Signal()
        track_end = Signal(24)              # end of the track buffer in the physical memory of the 6502 map
        self.comb += [
            full.eq((1 << nsec) - 1),
            mask_bit.eq((mask >> (par.hdr_r + 31)[:5])[0]),        # (sector - 1) mod 32
            track_end.eq((blk << 12) + (self._dma.fields.off << 9) + (nsec << 9)),
            self._trackmask.status.eq(mask),
        ]

        self.comb += self.bus.adr.eq(dma_adr[2:])
        self.sync += [
            If(self.bus.ack, pending.eq(0)),
            If(start & ~busy,
                busy.eq(1),
                armed.eq(0),
                dma_on.eq(0),
                pending.eq(0),
                wait_ms.eq(self._timeout.storage),
                st.done.eq(0), st.data_ok.eq(0), st.hdr_seen.eq(0), st.data_crc.eq(0), st.hdr_crc.eq(0), st.timeout.eq(0),
                st.overrun.eq(0), st.deleted.eq(0), st.aborted.eq(0), st.bad_dma.eq(0),
                seen.headers.eq(0),
                track_mode.eq(track_go),
                mask.eq(0),
                If((blk < 0x10) | (blk >= 0xEE) | (track_go & (track_end > 0xEE000)),
                    st.bad_dma.eq(1), st.done.eq(1), busy.eq(0)
                )
            ).Elif(busy,
                If(ms_tick,
                    If(wait_ms == 0,
                        st.timeout.eq(1), st.done.eq(1), busy.eq(0), armed.eq(0), dma_on.eq(0)
                    ).Else(
                        wait_ms.eq(wait_ms - 1)
                    )
                ),
                If(par.hdr_stb,
                    armed.eq(0),
                    If(~par.hdr_ok,
                        st.hdr_crc.eq(1)
                    ).Else(
                        seen.track.eq(par.hdr_c), seen.head.eq(par.hdr_h), seen.sector.eq(par.hdr_r),
                        If(seen.headers != 0xFF, seen.headers.eq(seen.headers + 1)),
                        If(track_mode,
                            If((par.hdr_c == tgt.track) & (par.hdr_h == tgt.head) & (par.hdr_n == 2) & (par.hdr_r >= 1) & (par.hdr_r <= nsec) & ~mask_bit,
                                armed.eq(1),
                                st.hdr_seen.eq(1),
                                slot.eq(par.hdr_r - 1)
                            )
                        ).Elif((par.hdr_c == tgt.track) & (par.hdr_h == tgt.head) & (par.hdr_r == tgt.sector) & (par.hdr_n == 2),
                            armed.eq(1),
                            st.hdr_seen.eq(1),
                            slot.eq(0)
                        )
                    )
                ),
                If(par.dam_stb & armed,
                    dma_on.eq(1),
                    armed.eq(0),
                    k.eq(0),
                    ov_cur.eq(0),
                    st.deleted.eq(par.dam_deleted)
                ),
                If(dma_on & par.dat_stb,
                    Case(k[:2], {i: word[8 * i:8 * (i + 1)].eq(par.dat) for i in range(4)}),
                    k.eq(k + 1),
                    If(k[:2] == 3,
                        If(pending & ~self.bus.ack,
                            st.overrun.eq(1),
                            ov_cur.eq(1)
                        ).Else(
                            dma_adr.eq(base + (slot << 9) + (k[2:] << 2)),
                            pending.eq(1)
                        )
                    )
                ),
                If(dma_on & par.end_stb,
                    dma_on.eq(0),
                    If(~par.end_ok, st.data_crc.eq(1)),
                    If(track_mode,
                        # a track read goes on (the next sectors, the failed ones again on the next revolution) until all sectors have arrived or the timeout
                        If(par.end_ok & ~ov_cur,
                            mask.eq(mask | (1 << slot)),
                            If((mask | (1 << slot)) == full,
                                st.data_ok.eq(1),
                                finish.eq(1)
                            )
                        )
                    ).Else(
                        st.data_ok.eq(par.end_ok & ~ov_cur),
                        finish.eq(1)
                    )
                ),
                If(par.abort_stb & dma_on,
                    dma_on.eq(0),
                    st.aborted.eq(1)
                ),
            ),
            If(finish & ~pending, finish.eq(0), st.done.eq(1), busy.eq(0)),
            If(dec.err & (st.decode_errors != 0xFF), st.decode_errors.eq(st.decode_errors + 1)),
            If(start & ~busy, st.decode_errors.eq(0)),
        ]
