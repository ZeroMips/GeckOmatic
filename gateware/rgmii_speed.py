#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# An RGMII PHY (LiteEth, ECP5) for a PHY that sends no in-band status, with the link speed taken from the frequency of the PHY's receive clock.
#
# LiteEthPHYRGMII selects its 10/100/1000 datapath from the in-band status the PHY puts on RXD between frames. The Colorlight i9's Broadcom B50612D sends none (found on the
# board: `rx_inband_status` stays 0 while frames arrive), so the FPGA does not know the speed. The receive clock tells it: 125, 25 or 2.5 MHz (0 or irregular: no link).
# `RGMIISpeedDetect` counts receive clock cycles in a window of `2**window_bits` sys cycles; `LiteEthPHYRGMIIAutoSpeed` is LiteEthPHYRGMII built from the same parts
# (liteeth/phy/parallel/rgmii/ecp5.py) with its `link_state` driven by the detector instead of by the in-band decode, and a CSR `rx_inband_status` with the same layout
# (bit 0 link, bits 2:1 speed 0/1/2 = 10/100/1000, bit 3 full duplex: always 1, a half-duplex 10/100 link would need the MDIO) so that the firmware reads it like the real one.

from migen import *
from migen.genlib.cdc import MultiReg, PulseSynchronizer

from litex.gen import *
from litex.soc.interconnect.csr import CSRStatus, CSRStorage, CSRField

from liteeth.common import *
from liteeth.phy.common import *
from liteeth.phy.parallel.rgmii.ecp5 import (LiteEthRGMIILinkState, LiteEthPHYRGMIICRG, LiteEthPHYRGMIITX, LiteEthPHYRGMIIRX)

class RGMIISpeedDetect(LiteXModule):
    """Counts `eth_rx` clock cycles per window of 2**window_bits sys cycles. `speed` (sys domain): 0 = 10 Mbit/s, 1 = 100, 2 = 1000; `link` = a clock of at least 2 MHz is there.
    The thresholds are in cycles per window for the sys clock `sys_clk_freq`: 125 MHz, 25 MHz and 2.5 MHz are 100x, 20x and 2x apart, so the boundaries sit at the geometric means."""
    def __init__(self, sys_clk_freq, window_bits=16):
        self.link  = Signal()
        self.speed = Signal(2)

        # # #

        window = 2**window_bits / sys_clk_freq            # seconds
        n_1g, n_100m, n_10m = 125e6 * window, 25e6 * window, 2.5e6 * window
        t_1g   = int((n_1g * n_100m) ** 0.5)               # above: 1000 Mbit/s
        t_100m = int((n_100m * n_10m) ** 0.5)              # above: 100 Mbit/s
        t_10m  = int(n_10m / 3)                            # above: 10 Mbit/s; below: no clock

        # window pulse in sys, carried to eth_rx
        count_w = Signal(window_bits)
        tick    = Signal()
        self.sync += count_w.eq(count_w + 1)
        self.comb += tick.eq(count_w == 0)
        ps = PulseSynchronizer("sys", "eth_rx")
        self.submodules += ps
        self.comb += ps.i.eq(tick)

        # eth_rx: count, latch at the pulse (the latched value is stable for a whole window)
        width   = len(Signal(max=int(n_1g * 2)))
        counter = Signal(width)
        latched = Signal(width)
        self.sync.eth_rx += [
            counter.eq(counter + 1),
            If(ps.o, latched.eq(counter), counter.eq(0)),
        ]

        # sys: sample the latched value twice, accept it when both samples agree (it changes once per window only)
        a, b = Signal(width), Signal(width)
        self.specials += MultiReg(latched, a, "sys")
        self.sync += b.eq(a)
        stable = Signal()
        self.sync += [
            stable.eq(a == b),
            If(a == b,
                If(a > t_1g,   self.link.eq(1), self.speed.eq(2)).
                Elif(a > t_100m, self.link.eq(1), self.speed.eq(1)).
                Elif(a > t_10m,  self.link.eq(1), self.speed.eq(0)).
                Else(self.link.eq(0)),
            ),
        ]


class LiteEthPHYRGMIIAutoSpeed(LiteXModule):
    dw          = 8
    tx_clk_freq = 125e6
    rx_clk_freq = 125e6

    def __init__(self, clock_pads, pads, sys_clk_freq, with_hw_init_reset=True, tx_delay=0e-9, rx_delay=2e-9, window_bits=16, with_diag=False):
        self.link_state_rx = link_state_rx = LiteEthRGMIILinkState()
        self.link_state_tx = link_state_tx = LiteEthRGMIILinkState()
        self.specials += link_state_rx.synchronize(link_state_tx, "eth_tx")

        self.crg = LiteEthPHYRGMIICRG(clock_pads, pads, with_hw_init_reset, tx_delay, None, link_state=link_state_tx)
        self.tx  = ClockDomainsRenamer("eth_tx")(LiteEthPHYRGMIITX(pads, link_state=link_state_tx, tx_enable=self.crg.tx_enable))
        self.rx  = ClockDomainsRenamer("eth_rx")(LiteEthPHYRGMIIRX(pads, rx_delay, False, link_state=link_state_rx))
        self.sink, self.source = self.tx.sink, self.rx.source
        self.tx_gap_cycles = self.crg.tx_gap_cycles

        # speed from the receive clock; the status CSR has the layout of the in-band status
        self.speed_detect = det = RGMIISpeedDetect(sys_clk_freq, window_bits)
        self.rx_inband_status = CSRStatus(fields=[
            CSRField("link_status",   size=1, description="Link up (a receive clock is there)."),
            CSRField("clock_speed",   size=2, description="0b00 2.5 MHz (10 Mbit/s), 0b01 25 MHz (100 Mbit/s), 0b10 125 MHz (1000 Mbit/s): measured, not signalled by the PHY."),
            CSRField("duplex_status", size=1, description="Full duplex (assumed)."),
        ], description="Link status measured from the receive clock frequency (the PHY has no in-band status).")
        self.comb += [
            self.rx_inband_status.fields.link_status.eq(det.link),
            self.rx_inband_status.fields.clock_speed.eq(det.speed),
            self.rx_inband_status.fields.duplex_status.eq(1),
        ]
        # drive the datapath's link state (eth_rx domain) from the detector (sys domain)
        self.specials += [
            MultiReg(det.link,           link_state_rx.link_up,   "eth_rx"),
            MultiReg(det.link & (det.speed == 0), link_state_rx.link_10M,  "eth_rx"),
            MultiReg(det.link & (det.speed == 1), link_state_rx.link_100M, "eth_rx"),
            MultiReg(det.link & (det.speed == 2), link_state_rx.link_1G,   "eth_rx"),
        ]

        # MDIO (the MDC/MDIO pins are shared by both PHYs on the i9; addresses 0 and 1) and, with `with_diag`, wire-level counters for bring-up (they put a 32 bit counter behind rx_data and cost eth_rx timing, so they are off by default): how many cycles the PHY asserted RX_CTL (and how many frames
        # started, and how many preamble bytes 0x55 came with them), and the same for the TX_CTL the FPGA drives. They count in the eth_rx / eth_tx domains and are read from sys (a read
        # can be torn by one count; read twice). `diag_clear` zeroes them.
        from liteeth.phy.common import LiteEthPHYMDIO
        if hasattr(pads, "mdc"):
            self.mdio = LiteEthPHYMDIO(pads)
        if with_diag:
            rxd, txd = self.rx.datapath, self.tx.datapath
            self._diag_clear = CSRStorage(1, description="Write 1 then 0: clear the diagnostic counters.")
            names = ["rx_dv_cycles", "rx_starts", "rx_pre55", "rx_err_cycles", "tx_ctl_cycles", "tx_starts"]
            for n in names:
                setattr(self, "_" + n, CSRStatus(32, name="diag_" + n))
            clear_rx, clear_tx = Signal(), Signal()
            self.specials += [MultiReg(self._diag_clear.storage, clear_rx, "eth_rx"), MultiReg(self._diag_clear.storage, clear_tx, "eth_tx")]
            c = {n: Signal(32) for n in names}
            dv_d, txd_d = Signal(), Signal()
            self.sync.eth_rx += [
                dv_d.eq(rxd.rx_ctl[0]),
                If(clear_rx, *[c[n].eq(0) for n in ("rx_dv_cycles", "rx_starts", "rx_pre55", "rx_err_cycles")]).Else(
                    If(rxd.rx_ctl[0], c["rx_dv_cycles"].eq(c["rx_dv_cycles"] + 1)),
                    If(rxd.rx_ctl[0] & ~dv_d, c["rx_starts"].eq(c["rx_starts"] + 1)),
                    If(rxd.rx_ctl[0] & (rxd.rx_data == 0x55), c["rx_pre55"].eq(c["rx_pre55"] + 1)),
                    If(rxd.rx_ctl[0] ^ rxd.rx_ctl[1], c["rx_err_cycles"].eq(c["rx_err_cycles"] + 1)),
                ),
            ]
            self.sync.eth_tx += [
                txd_d.eq(txd.tx_ctl[0]),
                If(clear_tx, c["tx_ctl_cycles"].eq(0), c["tx_starts"].eq(0)).Else(
                    If(txd.tx_ctl[0], c["tx_ctl_cycles"].eq(c["tx_ctl_cycles"] + 1)),
                    If(txd.tx_ctl[0] & ~txd_d, c["tx_starts"].eq(c["tx_starts"] + 1)),
                ),
            ]
            for n in names:
                self.comb += getattr(self, "_" + n).status.eq(c[n])
