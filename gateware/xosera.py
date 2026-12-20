#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# Xosera video (XarkLabs/Xosera bbae403, third_party/xosera) for the 6502 SoC: the original RTL `xosera_main` in the pixel clock domain `pix`,
# its host bus on the 6502 bridge's device port ($EFA0-$EFBF, gateware/xosera_host.py), the scanout (4-bit RGB, hsync, vsync, display enable)
# and the interrupt strobe as signals for the SoC target (VGA pins, scanout capture).
#
# The SoC provides the pixel clock domain (`cd_pix`, default "pix"; 25.125 MHz in the RTL, the Versa uses its 25 MHz `init` clock) and the
# gateware directory of the build.

from migen import *
from migen.genlib.cdc import PulseSynchronizer, MultiReg

from litex.gen import *

from xosera_host import XoseraHost
from xosera_rtl  import prepare_rtl

class Xosera(LiteXModule):
    def __init__(self, platform, bridge, gateware_dir, vram_bits=15, cd_pix="pix", dump_vram_cycles=None, dump_vram_every=None):
        # Scanout (pixel clock domain).
        self.red   = Signal(4)
        self.green = Signal(4)
        self.blue  = Signal(4)
        self.hsync = Signal()
        self.vsync = Signal()
        self.de    = Signal()
        # Interrupt strobe from Xosera, one sys clock wide.
        self.intr  = Signal()
        # Interrupt level (sys domain): an enabled Xosera interrupt is pending (XM_SYS_CTRL mask, cleared by a write to XM_TIMER); an IRQ source of the 6502.
        self.irq   = Signal()

        # # #

        files, include = prepare_rtl(gateware_dir, vram_bits=vram_bits, dump_vram_cycles=dump_vram_cycles, dump_vram_every=dump_vram_every)
        platform.add_verilog_include_path(include)
        for f in files:
            platform.add_source(f)

        self.host = host = XoseraHost(cd_pix=cd_pix)
        self.comb += [
            host.stb.eq(bridge.dev_stb),
            host.adr.eq(bridge.dev_adr),
            host.we.eq(bridge.dev_we),
            host.din.eq(bridge.dev_din),
            bridge.dev_dout.eq(host.dout),
            bridge.dev_ack.eq(host.ack),
        ]

        # Xosera needs a reset pulse (its registers, e.g. the VRAM write mask, are set by reset, not by initial values): a power-up reset
        # of 32 pixel clocks, besides the reset of the clock domain.
        por = Signal(5)
        sync_pix = getattr(self.sync, cd_pix)
        sync_pix += If(por != 31, por.eq(por + 1))
        reset = Signal()
        self.comb += [
            reset.eq(ResetSignal(cd_pix) | (por != 31)),
            host.ready.eq(~reset),      # no bus cycle while Xosera is in reset (the host holds the request)
        ]

        intr_pix = Signal()
        irq_pix  = Signal()
        self.specials += Instance("xosera_main",
            i_bus_cs_n_i     = host.bus_cs_n,
            i_bus_rd_nwr_i   = host.bus_rd_nwr,
            i_bus_reg_num_i  = host.bus_reg_num,
            i_bus_bytesel_i  = host.bus_bytesel,
            i_bus_data_i     = host.bus_data_i,
            o_bus_data_o     = host.bus_data_o,
            o_bus_intr_o     = intr_pix,
            o_bus_intr_level_o = irq_pix,
            o_red_o          = self.red,
            o_green_o        = self.green,
            o_blue_o         = self.blue,
            o_hsync_o        = self.hsync,
            o_vsync_o        = self.vsync,
            o_dv_de_o        = self.de,
            o_audio_l_o      = Signal(),
            o_audio_r_o      = Signal(),
            o_reconfig_o     = Signal(),
            o_boot_select_o  = Signal(2),
            i_reset_i        = reset,
            i_clk            = ClockSignal(cd_pix),
        )

        self.specials += MultiReg(irq_pix, self.irq, "sys")
        self.submodules.intr_sync = ps = PulseSynchronizer(cd_pix, "sys")
        self.comb += [
            ps.i.eq(intr_pix),
            self.intr.eq(ps.o),
        ]
