#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# Board I/O of the ECP5 Versa for the 6502 and the host: the 8 DIP switches and the alphanumeric (14 segment + dot) LED display.
#
#   6502 (local registers, plain bytes, see local_regs.py)          host (CSRs "board_*", page 15)
#   $EF81 BOARD_DIP       R   DIP switches (after the polarity)     dip, dip_raw        status
#   $EF82 BOARD_ALNUM_LO  RW  segments a b c d e f g h (bits 0-7)   alnum / alnum_now   write loads, status reads
#   $EF83 BOARD_ALNUM_HI  RW  segments j k l m n p dp (bits 0-6)
#   $EF84 BOARD_CTRL      RW  bit 0: alnum is active low, bit 1: DIP is active low     ctrl / ctrl_now
#
# The segment bit order is the pin order of the platform's `alnum_led`: a b c d e f g h j k l m n p dp (bit 0 ... bit 14).
# [VERIFY] the polarity of the display and the DIP switches and the position of the segments h ... p on the board: both polarities
# are a run time setting (BOARD_CTRL, reset 3 = both active low, as the Versa user guide says: DIP ON = 0, LED on = pin low), `tools/versa_board.py walk` lights the segments one by one.

from migen import *

from litex.gen import *
from litex.soc.interconnect.csr import *

ALNUM_SEGMENTS = ["a", "b", "c", "d", "e", "f", "g", "h", "j", "k", "l", "m", "n", "p", "dp"]

class BoardIO(LiteXModule):
    def __init__(self):
        # Pin side (connected by the SoC target).
        self.dip_pins   = Signal(8)    # the DIP switch pins, already synchronized to sys
        self.alnum_pins = Signal(15)   # to the display pins, in ALNUM_SEGMENTS order

        # State shared by the 6502 (local_regs.py writes it) and the host (CSRs below).
        self.alnum = Signal(15)
        self.ctrl  = Signal(2, reset=3)   # reset 3: display and DIP switches are active low on the Versa (ON = 0, LED lit by a low pin)
        self.dip   = Signal(8)         # DIP after the polarity

        # Host CSRs.
        self.host_dip_raw   = CSRStatus(8,  name="dip_raw",   description="DIP switch pins as they are.")
        self.host_dip       = CSRStatus(8,  name="dip",       description="DIP switches after BOARD_CTRL bit 1 (active low).")
        self.host_alnum     = CSRStorage(15, name="alnum",    description="Write: load the display (bits: a b c d e f g h j k l m n p dp).")
        self.host_alnum_now = CSRStatus(15, name="alnum_now", description="The display register (written by the 6502 or the host).")
        self.host_ctrl      = CSRStorage(2, name="ctrl",      description="Write: load BOARD_CTRL (bit 0 alnum active low, bit 1 DIP active low).")
        self.host_ctrl_now  = CSRStatus(2,  name="ctrl_now",  description="BOARD_CTRL.")

        # # #

        self.comb += [
            self.alnum_pins.eq(self.alnum ^ Replicate(self.ctrl[0], 15)),
            self.dip.eq(self.dip_pins ^ Replicate(self.ctrl[1], 8)),
            self.host_dip_raw.status.eq(self.dip_pins),
            self.host_dip.status.eq(self.dip),
            self.host_alnum_now.status.eq(self.alnum),
            self.host_ctrl_now.status.eq(self.ctrl),
        ]
        self.sync += [
            If(self.host_alnum.re, self.alnum.eq(self.host_alnum.storage)),
            If(self.host_ctrl.re,  self.ctrl.eq(self.host_ctrl.storage)),
        ]
