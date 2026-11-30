#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause

# Test port for the Ethernet MAC in the simulation: the pads of LiteEthPHYModel (raw frames, no preamble/CRC) are connected to byte
# FIFOs that the host reaches through CSRs (litex_server), so a test can inject frames into the MAC and read the frames the MAC sends,
# without a TAP device.
#
#   host -> MAC (rx):  write netport_rx_push with data | 0x100 on the last byte of a frame. A frame is delivered to the MAC contiguously
#                      once its last byte has been pushed, followed by an idle cycle (the PHY model derives `last` from it).
#   MAC -> host (tx):  netport_tx_frames counts the captured frames; netport_tx_data reads (byte | 0x100 if last) of the oldest
#                      captured byte, a write of any value to netport_tx_pop removes it.

from migen import *
from migen.genlib.fifo import SyncFIFO

from litex.gen import *
from litex.soc.interconnect.csr import *

class NetPort(LiteXModule):
    def __init__(self, pads, depth=4096):
        self.rx_push   = CSRStorage(9, description="Push a byte (bit 8 = last byte of the frame) of a frame for the MAC.")
        self.rx_frames = CSRStatus(8, description="Complete frames waiting to be delivered to the MAC.")
        self.tx_data   = CSRStatus(9, description="Oldest captured byte (bit 8 = last byte of the frame).")
        self.tx_frames = CSRStatus(8, description="Complete frames captured from the MAC.")
        self.tx_level  = CSRStatus(16, description="Captured bytes.")
        self.tx_pop    = CSR(1)

        # # #

        # host -> MAC: a frame is sent once complete in the FIFO (nframes counts complete frames, the one being sent included), contiguously,
        # followed by one idle cycle (gap).
        rx = SyncFIFO(9, depth)
        self.submodules += rx
        nframes = Signal(8)
        gap     = Signal()
        inc     = Signal()
        dec     = Signal()
        self.comb += [
            rx.we.eq(self.rx_push.re),
            rx.din.eq(self.rx_push.storage),
            rx.re.eq(rx.readable & (nframes != 0) & ~gap),
            pads.sink_valid.eq(rx.re),
            pads.sink_data.eq(rx.dout[:8]),
            inc.eq(self.rx_push.re & self.rx_push.storage[8]),
            dec.eq(rx.re & rx.dout[8]),
            self.rx_frames.status.eq(nframes),
        ]
        self.sync += gap.eq(dec)

        # MAC -> host
        tx = SyncFIFO(9, depth)
        self.submodules += tx
        tx_nframes = Signal(8)
        # a byte is stored one cycle late, when it is known whether it was the last one (valid falls after it)
        held      = Signal(8)
        held_v    = Signal()
        self.sync += [
            If(pads.source_valid, held.eq(pads.source_data)),
            held_v.eq(pads.source_valid),
        ]
        # when held_v and the current cycle has no valid byte -> held was the last byte of a frame
        self.comb += [
            tx.we.eq(held_v),
            tx.din.eq(Cat(held, ~pads.source_valid)),
        ]
        txpop = Signal()
        self.comb += [
            txpop.eq(self.tx_pop.re & tx.readable),
            tx.re.eq(txpop),
            self.tx_data.status.eq(tx.dout),
            self.tx_level.status.eq(tx.level),
            self.tx_frames.status.eq(tx_nframes),
        ]
        tx_in  = Signal()
        tx_out = Signal()
        self.comb += [tx_in.eq(held_v & ~pads.source_valid), tx_out.eq(txpop & tx.dout[8])]
        self.sync += [
            If(tx_in & ~tx_out, tx_nframes.eq(tx_nframes + 1)
            ).Elif(~tx_in & tx_out, tx_nframes.eq(tx_nframes - 1)),
            If(inc & ~dec, nframes.eq(nframes + 1)
            ).Elif(~inc & dec, nframes.eq(nframes - 1)),
        ]
