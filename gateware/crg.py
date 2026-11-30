#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# Derived from litex-boards targets/lattice_versa_ecp5.py (Copyright (c) 2018-2019 Florent Kermarrec,
# David Shah, BSD-2-Clause), 1:2 SDRAM rate only. Copied instead of imported so that the dependency on LiteEth
# (imported by that target for its Ethernet PHY) is not needed.

from migen import *
from migen.genlib.resetsync import AsyncResetSynchronizer

from litex.gen import *

from litex.soc.cores.clock import ECP5PLL

# CRG ----------------------------------------------------------------------------------------------

class VersaCRG(LiteXModule):
    """sys = sys2x/2 with sys2x the DDR edge clock (ECLKSYNCB), init 25 MHz, power-on reset.

    `stop` and `reset` come from the ECP5 DDR PHY init sequence (ddrphy.init.stop / .reset).
    """
    def __init__(self, platform, sys_clk_freq, with_por=True):
        self.rst        = Signal()
        self.cd_init    = ClockDomain()
        self.cd_por     = ClockDomain()
        self.cd_sys     = ClockDomain()
        self.cd_sys2x   = ClockDomain()
        self.cd_sys2x_i = ClockDomain()

        # # #

        self.stop  = Signal()
        self.reset = Signal()

        # Clk / Rst
        clk100 = platform.request("clk100")
        rst_n  = platform.request("rst_n")

        # Power on reset
        # (with_por=False: no counter on clk100, so that clk100 feeds only the PLL and needs no global clock buffer)
        por_count = Signal(16, reset=2**16-1)
        por_done  = Signal()
        if with_por:
            self.comb += self.cd_por.clk.eq(clk100)
            self.comb += por_done.eq(por_count == 0)
            self.sync.por += If(~por_done, por_count.eq(por_count - 1))
        else:
            self.comb += por_done.eq(1)

        # PLL
        self.pll = pll = ECP5PLL()
        self.comb += pll.reset.eq(~por_done | ~rst_n | self.rst)
        self.rst_n, self.por_done, self.clk100 = rst_n, por_done, clk100      # for diagnostic designs (mini_clock.py)
        pll.register_clkin(clk100, 100e6)
        # sys2x: DDR edge clock (ECLKSYNCB), sys = sys2x/2 (CLKDIVF).
        pll.create_clkout(self.cd_sys2x_i, 2*sys_clk_freq)
        pll.create_clkout(self.cd_init, 25e6)
        self.specials += [
            Instance("ECLKSYNCB",
                i_ECLKI = self.cd_sys2x_i.clk,
                i_STOP  = self.stop,
                o_ECLKO = self.cd_sys2x.clk),
            Instance("CLKDIVF",
                p_DIV     = "2.0",
                i_ALIGNWD = 0,
                i_CLKI    = self.cd_sys2x.clk,
                i_RST     = self.reset,
                o_CDIVX   = self.cd_sys.clk),
            AsyncResetSynchronizer(self.cd_sys, ~pll.locked | self.reset),
        ]
