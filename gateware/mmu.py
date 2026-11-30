#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# CS/A65-compatible MMU for the 6502 bridge.
#
# 16 CPU blocks of 4 KB, each mapped to any of 256 blocks of a 1 MB physical address space. The registers live
# at $EFF0-$EFFF (GeckOS csa65: MMU = $eff0, BLKSIZ = $1000), are readable and reset to the identity map.
# $E800-$EFFF is the fixed I/O window, decoded on the CPU address BEFORE the MMU.

from migen import *

from litex.gen import *

# Constants ----------------------------------------------------------------------------------------

IO_BASE  = 0xE800
IO_END   = 0xEFFF
MMU_BASE = 0xEFF0

# MMU6502 ------------------------------------------------------------------------------------------

class MMU6502(LiteXModule):
    """Combinatorial translation, registered write.

    cpu_adr  : 16-bit CPU address.
    phys_adr : 20-bit physical address (valid when is_io is 0).
    is_io    : $E800-$EFFF, bypasses the MMU (CSR slots, local registers, MMU registers).
    is_mmu   : $EFF0-$EFFF, access to the MMU registers.
    we       : one strobe per 6502 write cycle.
    din/dout : register write data / read data.
    rst      : 6502 reset (identity map), in addition to the system reset.
    """
    def __init__(self):
        self.cpu_adr  = Signal(16)
        self.phys_adr = Signal(20)
        self.is_io    = Signal()
        self.is_mmu   = Signal()
        self.we       = Signal()
        self.din      = Signal(8)
        self.dout     = Signal(8)
        self.rst      = Signal()

        # # #

        regs = Array(Signal(8, reset=i, name=f"mmu{i}") for i in range(16))
        self.regs = regs

        self.comb += [
            self.is_io.eq(self.cpu_adr[11:16] == (IO_BASE >> 11)),
            self.is_mmu.eq(self.cpu_adr[4:16] == (MMU_BASE >> 4)),
            self.phys_adr.eq(Cat(self.cpu_adr[:12], regs[self.cpu_adr[12:16]])),
            self.dout.eq(regs[self.cpu_adr[:4]]),
        ]
        self.sync += [
            If(self.we & self.is_mmu,
                regs[self.cpu_adr[:4]].eq(self.din)
            ),
            If(self.rst,
                *[regs[i].eq(i) for i in range(16)]
            ),
        ]
