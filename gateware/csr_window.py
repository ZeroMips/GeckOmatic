#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# 6502 window onto the LiteX CSR bus: slot mapper + 32-bit shadow latch.
#
# LiteX gives each peripheral a 2 KB CSR page (csr_paging=0x800) of 32-bit CSRs. The 6502 sees 15 slots of
# 128 bytes at $E800 + n*$80 (n = 0..14; slot 15 at $EF80 is the local bridge registers, not handled here):
#
#     $E800 + n*$80 + off   ->   CSR_BASE + n*$800 + (off & ~3),   byte lane off[1:0]
#
# Wishbone2CSR ignores `sel` for 32-bit CSRs (verified in litex/soc/interconnect/wishbone.py: with
# csr_data_width == wishbone data width, `selected` is always 0), so a byte access cannot be forwarded as is.
# Rules, all on separate read and write latches:
#   - read  byte 0: one Wishbone read; the word is latched, byte 0 returned. Bytes 1-3 come from the latch.
#   - write bytes 0-2: collected in the write latch (no bus access).
#   - write byte 3: the full word (latch + byte 3) is committed with one Wishbone write.
# 6502 software must read the low byte first and write the high byte last.

from migen import *

from litex.gen import *

from litex.soc.interconnect import wishbone

# CSRWindow ----------------------------------------------------------------------------------------

class CSRWindow(LiteXModule):
    """
    Inputs (from the 6502 bridge, valid and stable until `ack`):
      stb  : access request, one per 6502 cycle.
      we   : 1 = write, 0 = read.
      slot : 4-bit CSR slot (0..14).
      off  : 7-bit byte offset in the slot.
      din  : write data.
    Outputs:
      ack  : high for exactly one cycle when the access is complete; `dout` is valid then (reads).
      dout : read data.
    wishbone : 32-bit master towards the SoC bus.
    """
    def __init__(self, csr_base=0xf0000000, csr_paging=0x800):
        self.stb  = Signal()
        self.we   = Signal()
        self.slot = Signal(4)
        self.off  = Signal(7)
        self.din  = Signal(8)
        self.ack  = Signal()
        self.dout = Signal(8)

        self.wishbone = wb = wishbone.Interface(data_width=32)

        # # #

        lane  = self.off[:2]
        rlat  = Signal(32)  # Read latch.
        wlat  = Signal(32)  # Write latch.
        wb_adr = Signal(len(wb.adr))
        wb_dat = Signal(32)

        # Word address on the Wishbone bus (word addressing).
        adr = Signal(len(wb.adr))
        self.comb += adr.eq((csr_base >> 2) + self.slot*(csr_paging >> 2) + self.off[2:])

        # Read data from the latch (bytes 1-3), little-endian within the word.
        latch_byte = Signal(8)
        self.comb += Case(lane, {i: latch_byte.eq(rlat[8*i:8*(i + 1)]) for i in range(4)})

        self.comb += [
            wb.sel.eq(0xf),
            wb.adr.eq(wb_adr),
            wb.dat_w.eq(wb_dat),
            self.dout.eq(latch_byte),
        ]

        self.fsm = fsm = FSM(reset_state="IDLE")
        fsm.act("IDLE",
            If(self.stb,
                If(self.we,
                    If(lane == 3,
                        # Commit: latch bytes 0-2 + this byte 3.
                        NextValue(wb_adr, adr),
                        NextValue(wb_dat, Cat(wlat[:24], self.din)),
                        NextState("WRITE")
                    ).Else(
                        Case(lane, {i: NextValue(wlat[8*i:8*(i + 1)], self.din) for i in range(3)}),
                        self.ack.eq(1)
                    )
                ).Else(
                    If(lane == 0,
                        NextValue(wb_adr, adr),
                        NextState("READ")
                    ).Else(
                        self.ack.eq(1)
                    )
                )
            )
        )
        fsm.act("WRITE",
            wb.cyc.eq(1),
            wb.stb.eq(1),
            wb.we.eq(1),
            If(wb.ack,
                NextValue(wlat[24:32], wb_dat[24:32]),
                self.ack.eq(1),
                NextState("IDLE")
            )
        )
        fsm.act("READ",
            wb.cyc.eq(1),
            wb.stb.eq(1),
            wb.we.eq(0),
            self.dout.eq(wb.dat_r[:8]),
            If(wb.ack,
                NextValue(rlat, wb.dat_r),
                self.ack.eq(1),
                NextState("IDLE")
            )
        )
