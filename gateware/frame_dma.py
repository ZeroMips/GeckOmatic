#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# Feeds one frame of the scanout capture from the DDR3 frame buffer into a stream sink, one 64-bit word per beat: the sink is the stream input of a LitePCIe DMA
# writer (a scatter-gather DMA into host memory), so a captured frame reaches the host at PCIe speed (about 200 MB/s measured with the driver's loopback, against
# 2 MB/s for single-dword reads through the BAR0 window) instead of word by word. The writer's descriptors (host address, length) are set by the host through the
# writer's own CSRs; this module only sequences the frame: a `start` CSR write reads `fb_words` words from DDR3 (its own LiteDRAM read port, a LiteDRAMDMAReader
# with a small FIFO: the DRAM stalls, the writer's backpressure stops the reader) and pushes them in order, no more than `fb_words` per start.
#
#     CSR start (write 1)      one frame
#     CSR status               bit 0 busy; bit 1 done (a frame was sent since the last start; cleared by start)
#     CSR frames               frames sent since the reset
#     CSR words                words pushed to the sink in the current/last frame
#
# With two frame buffers (`buf` given: a signal that says which buffer holds the frame to send, from the capture's `last_buf`) the buffer is latched at the
# start and `busy_out` / `buf_out` tell the capture which buffer is being read, so it never overwrites it. Without `buf` the frame buffer is single: start the sender
# after the scanout capture reported `done` and do not grab again before `busy` is clear.

from migen import *

from litex.gen import *

from litex.soc.interconnect.csr import *

from litedram.frontend.dma import LiteDRAMDMAReader

class FrameDMA(LiteXModule):
    def __init__(self, port, sink, fb_word, fb_words, fifo_depth=16, buf=None):
        self.start  = CSR(1)   # write 1: send one frame (fb_words 64-bit words from DDR3) into the DMA stream
        self.status = CSRStatus(2, description="bit 0: busy, bit 1: done (a frame was sent since the last start).")
        self.frames = CSRStatus(32, description="Frames sent since the reset.")
        self.words  = CSRStatus(32, description="Words pushed to the stream in the current or last frame.")
        self.busy_out = Signal()   # a frame is being read ...
        self.buf_out  = Signal()   # ... from this buffer (latched at the start)

        # # #

        reader = self.reader = LiteDRAMDMAReader(port, fifo_depth=fifo_depth)

        issued = Signal(max=fb_words + 1)     # addresses given to the reader
        pushed = Signal(max=fb_words + 1)     # words taken out of the reader
        busy   = Signal()
        done   = Signal()
        frames = Signal(32)

        self.comb += [
            self.status.status.eq(Cat(busy, done)),
            self.frames.status.eq(frames),
            self.words.status.eq(pushed),
        ]

        # Addresses.
        buf_l = Signal()
        self.comb += [
            self.busy_out.eq(busy),
            self.buf_out.eq(buf_l),
            reader.sink.valid.eq(busy & (issued != fb_words)),
            reader.sink.address.eq(fb_word + Mux(buf_l, fb_words, 0) + issued),
        ]
        # Data: the reader's output into the sink; `last` on the final word if the sink has one.
        self.comb += [
            sink.valid.eq(reader.source.valid & busy),
            sink.data.eq(reader.source.data),
            reader.source.ready.eq(sink.ready & busy),
        ]
        if hasattr(sink, "last"):
            self.comb += sink.last.eq(pushed == fb_words - 1)

        self.sync += [
            If(self.start.re & self.start.r[0] & ~busy,
                busy.eq(1),
                done.eq(0),
                issued.eq(0),
                pushed.eq(0),
                buf_l.eq(buf if buf is not None else 0)
            ),
            If(busy,
                If(reader.sink.valid & reader.sink.ready,
                    issued.eq(issued + 1)
                ),
                If(sink.valid & sink.ready,
                    pushed.eq(pushed + 1),
                    If(pushed == fb_words - 1,
                        busy.eq(0),
                        done.eq(1),
                        frames.eq(frames + 1)
                    )
                )
            )
        ]
