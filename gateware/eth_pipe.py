#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# A registered ready in front of the Ethernet PHY's transmit sink.
#
# The ECP5 RGMII PHY's `sink.ready` is combinational (`link_1G | tx_enable & ~sdr_phase`, liteeth/phy/parallel/rgmii/ecp5.py). The MAC's transmit pipeline is
# a chain of stream stages (gap, packet FIFO buffer, stride converter, the CDC FIFO read side) whose ready signals are combinational as well, so that ready runs
# from the PHY's phase flip-flop through eight LUT levels back to the CDC FIFO's read pointer and its memory: 9.8 ns against the 8 ns of the 125 MHz `eth_tx`
# clock, on every nextpnr seed (build/geckos_db_*: eth_rx 102-113 MHz, FAIL at 125; at 100 Mbit/s the clock is 25 MHz and nothing is wrong, the constraint is
# for gigabit). `LiteEthPHYTxBuffered` puts a stream.Buffer with registered valid and ready (pipe_valid, pipe_ready) between the MAC and the PHY and cuts that chain.
#
# The inter-frame gap stays between the buffer and the PHY (the MAC would put it in front of the PHY too): behind the buffer it would be shortened by the words
# the buffer holds. So the wrapper tells the MAC `integrated_ifg_inserter = True` and builds the gap itself, in the same position relative to the PHY.
#
# Usage (geckos_versa.py):  self.ethphy = LiteEthPHYRGMII(...);  self.add_ethernet(phy=LiteEthPHYTxBuffered(self.ethphy), ...)
# Everything the MAC reads from the PHY (dw, crg, tx_gap_cycles, rx_clk_freq, ...) is forwarded to the real PHY.

from migen import *

from litex.gen import *
from litex.soc.interconnect import stream

from liteeth.common import eth_phy_description
from liteeth.mac.gap import LiteEthMACGap
import liteeth.mac.core as _mac_core
import liteeth.mac.padding as _mac_padding


class _Ref:
    """Holds the real PHY without making it an attribute LiteX walks."""
    def __init__(self, obj):
        self.obj = obj


class LiteEthPHYTxBuffered(LiteXModule):
    integrated_ifg_inserter = True          # the gap is built here, the MAC must not add one

    def __init__(self, phy, cd="eth_tx"):
        # The PHY itself is a module of the SoC: keep it out of this module's submodules (it would be elaborated twice) and out of its attributes: LiteX collects CSRs by walking
        # the attributes (csr_bus.CSRBankArray: xdir), and a PHY found there got its CSRs renamed `ethphy__phy_*` (found on the Colorlight i9: the firmware then no longer saw
        # `ETHPHY_RX_INBAND_STATUS` and assumed a link). A plain holder object is not walked.
        self.__dict__["_phy_ref"] = _Ref(phy)

        self.sink   = stream.Endpoint(eth_phy_description(phy.dw))
        self.source = phy.source                                     # receive path unchanged

        # # #

        buf = stream.Buffer(eth_phy_description(phy.dw), pipe_valid=True, pipe_ready=True)
        gap = LiteEthMACGap(phy.dw, cycles=getattr(phy, "tx_gap_cycles", None))
        self.submodules += ClockDomainsRenamer(cd)(buf)
        self.submodules += ClockDomainsRenamer(cd)(gap)
        self.comb += [
            self.sink.connect(buf.sink),
            buf.source.connect(gap.sink),
            gap.source.connect(phy.sink),
        ]

    def __getattr__(self, name):
        # Only called for attributes this module does not have. First the Migen machinery (`submodules`, `comb`, `sync`, `specials`, `clock_domains` are created
        # on demand by Module.__getattr__: forwarding those to the PHY would add our stages to the PHY's submodules), then the real PHY (raises AttributeError
        # like getattr does).
        try:
            return super().__getattr__(name)
        except AttributeError:
            pass
        ref = self.__dict__.get("_phy_ref")
        if ref is None or name.startswith("__"):
            raise AttributeError(name)
        return getattr(ref.obj, name)


# A registered stage behind the transmit CDC FIFO ------------------------------------------------------------------------------------
#
# Cutting the chain at the PHY (above) moved the worst path, it did not remove it (build/geckos_ep_s*: eth_tx 119-126 MHz at 125 required): the ready of the
# remaining stages (padding, CRC, preamble, the packet FIFO's buffer, the stride converter) is still combinational all the way back to the read pointer of the
# CDC FIFO (a gray counter, then the FIFO memory, then the output flip-flops): 8 LUT levels and a 2 ns route between the PHY side of the chip and the FIFO.
# A stream.Buffer with registered valid and ready right behind the FIFO ends that chain at its own flip-flops.
#
# LiteEthMACCore creates its CDCs through the module attribute `liteeth.mac.core.LiteEthMACCDC`; `install_registered_tx_cdc()` replaces it with a subclass that adds
# the stage to the transmit crossing (read side in eth_tx) only. The buffer is reset together with the read side, like the FIFO.

def _make_registered_cdc(base):
    class LiteEthMACCDCRegistered(base):
        def __init__(self, layout, cd_from, cd_to, depth, buffered):
            super().__init__(layout, cd_from, cd_to, depth, buffered)
            if cd_to != "eth_tx":                  # the receive crossing (read side in sys) is not on a critical path
                return
            inner       = self.source                # what the parent wired to the FIFO's output
            self.source = stream.Endpoint(layout)
            buf = stream.Buffer(layout, pipe_valid=True, pipe_ready=True)
            buf = ResetInserter()(ClockDomainsRenamer(cd_to)(buf))
            self.submodules.registered_stage = buf
            self.comb += [
                inner.connect(buf.sink),
                buf.reset.eq(self.ext_rst_to),
                buf.source.connect(self.source),
            ]
    return LiteEthMACCDCRegistered


def install_registered_tx_cdc():
    """Call once before the MAC is created (idempotent)."""
    cur = _mac_core.LiteEthMACCDC
    if getattr(cur, "registered_tx_stage", False):
        return cur
    new = _make_registered_cdc(cur)
    new.registered_tx_stage = True
    _mac_core.LiteEthMACCDC = new
    return new


# A registered stage behind the receive padding checker ---------------------------------------------------------------------------------
#
# With the transmit path fixed, the worst eth path of the full SoC is on the receive side (build/geckos_ep2_s13: 124.9 MHz): the CRC checker's register chain, the
# padding checker's length compare (`length + length_inc < 60` decides the error flag) and the stride converter's input, all combinational in one cycle (8.0 ns).
# A buffer with registered valid/data and ready behind the padding checker cuts it. The receive pipeline's stages are renamed to eth_rx as a whole, so the buffer
# uses the default domain name here.

def _make_registered_padding_checker(base):
    class LiteEthMACPaddingCheckerRegistered(base):
        def __init__(self, dw, packet_min_length, *args, **kwargs):
            super().__init__(dw, packet_min_length, *args, **kwargs)
            inner       = self.source
            self.source = stream.Endpoint(eth_phy_description(dw))
            buf = stream.Buffer(eth_phy_description(dw), pipe_valid=True, pipe_ready=True)
            self.submodules.registered_stage = buf
            self.comb += [
                inner.connect(buf.sink),
                buf.source.connect(self.source),
            ]
    return LiteEthMACPaddingCheckerRegistered


def install_registered_rx_padding():
    """Call once before the MAC is created (idempotent)."""
    cur = _mac_padding.LiteEthMACPaddingChecker
    if getattr(cur, "registered_rx_stage", False):
        return cur
    new = _make_registered_padding_checker(cur)
    new.registered_rx_stage = True
    _mac_padding.LiteEthMACPaddingChecker = new
    return new


def install_registered_stages():
    """All registered stages of the Ethernet MAC for the 125 MHz eth clock: behind the TX CDC FIFO and behind the RX padding checker."""
    install_registered_tx_cdc()
    install_registered_rx_padding()
