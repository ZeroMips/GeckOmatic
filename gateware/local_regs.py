#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# Local bridge registers at $EF80-$EFEF (the CPUBridge `local_*` port), zero wait states:
#
#   $EF80  FLASH_WINDOW  RW  64 KB unit of the SPI flash seen through physical blocks $F0-$FF.
#   $EF81  BOARD_DIP     R   the DIP switches        (with a `board`, see board_io.py: also the display)
#   $EF82  BOARD_ALNUM_LO RW alphanumeric display segments a-h (bit 0-7)
#   $EF83  BOARD_ALNUM_HI RW segments j k l m n p dp (bit 0-6)
#   $EF84  BOARD_CTRL    RW  bit 0: display active low, bit 1: DIP active low
#   $EF85  ROMCTL        RW  bit 0: the boot ROM overlay on $FF00-$FFFF is active (read); write 0 switches it off (gateware/bootrom.py)
#   $EFE0-$EFEF  reserved (GeckOS csa65 `SYSPORT = $efe0`): the LiteX port of GeckOS does not use SYSPORT, reads 0.
#
# Everything else reads 0 and ignores writes.

from migen import *

from litex.gen import *

FLASH_WINDOW   = 0x00
BOARD_DIP      = 0x01
BOARD_ALNUM_LO = 0x02
BOARD_ALNUM_HI = 0x03
BOARD_CTRL     = 0x04
ROMCTL         = 0x05
SYSPORT        = 0x60

# LocalRegs ----------------------------------------------------------------------------------------

class LocalRegs(LiteXModule):
    def __init__(self, bridge, board=None):
        self.flash_window = Signal(8)  # Reset value: window 0.

        # # #

        cases = {
            FLASH_WINDOW : bridge.local_dout.eq(self.flash_window),
            "default"    : bridge.local_dout.eq(0),
        }
        wr = bridge.local_stb & bridge.local_we
        if board is not None:
            cases[BOARD_DIP]      = bridge.local_dout.eq(board.dip)
            cases[BOARD_ALNUM_LO] = bridge.local_dout.eq(board.alnum[:8])
            cases[BOARD_ALNUM_HI] = bridge.local_dout.eq(board.alnum[8:])
            cases[BOARD_CTRL]     = bridge.local_dout.eq(board.ctrl)
            self.sync += [
                If(wr & (bridge.local_adr == BOARD_ALNUM_LO), board.alnum[:8].eq(bridge.local_din)),
                If(wr & (bridge.local_adr == BOARD_ALNUM_HI), board.alnum[8:].eq(bridge.local_din[:7])),
                If(wr & (bridge.local_adr == BOARD_CTRL),     board.ctrl.eq(bridge.local_din[:2])),
            ]
        cases[ROMCTL] = bridge.local_dout.eq(bridge.rom_active)
        self.comb += [
            bridge.flash_window.eq(self.flash_window),
            bridge.rom_off.eq(wr & (bridge.local_adr == ROMCTL) & ~bridge.local_din[0]),
            Case(bridge.local_adr, cases),
        ]
        self.sync += If(wr & (bridge.local_adr == FLASH_WINDOW), self.flash_window.eq(bridge.local_din))
