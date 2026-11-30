#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# Scanout capture: grabs one frame of the final pixel stream of Xosera (4-bit R, G, B + display enable, pixel clock domain) into DDR3, for the
# host to read through PCIe (BAR0 window, later) and stream to a viewer (the Futro is headless).
#
# Xosera's VRAM is no linear framebuffer (tiles, two playfields, palettes, copper), so the host gets what the monitor gets: this module taps the
# output after blending and writes it to a frame buffer in DDR3 as 16-bit pixels, little-endian, row after row, first pixel of the frame first:
#       pixel = 0x0RGB   (bits 11:8 red, 7:4 green, 3:0 blue, 15:12 zero)
#
# One-shot capture so that a slow reader sees no tearing (the host needs about a quarter of a second per frame through BAR0, Xosera makes 60):
#   control.grab (write 1)  -> wait for the next frame start, write that frame, stop at the start of the frame after it (status.done)
#   control.clear (write 2) -> clear done/bad
# The frame start is found without knowing the video mode: the first display-enable pixel after a blank of at least `blank_threshold` pixel
# clocks (a line's blanking is a few hundred, the vertical blanking tens of thousands). `pixels` is the number of pixels of the last frame,
# `line_pixels` the length of its first line (the width).
#
# Continuous mode with two frame buffers (for the frame DMA at 60 fps): `mode.run` (write 1 to the CSR `mode`) captures frame after frame into alternating
# buffers A and B (`fb_words` apart). The first pixel of a frame, which ends the previous one, is the first pixel of the next one: no frame is skipped. After
# every completed frame (`frame` counts up) `last_addr` is the bus address of the buffer holding it; the host reads that buffer (the frame DMA) while the capture
# writes the other one. `dma_busy`/`dma_buf` (inputs from the frame sender) lock the buffer being read: if the capture's next buffer is locked, that frame is
# dropped (the capture waits for the next frame start and tries again), so a reader never sees a frame that is being overwritten. One-shot grabs (`control`)
# keep working and always use buffer A.
#
# Data path: pixel clock domain -> async FIFO (with a start-of-frame flag) -> sys -> 16 -> port width converter -> LiteDRAM DMA writer (native
# port, writes only, to `fb_word` .. `fb_word` + `fb_words`). Overflow of the FIFO (the DRAM stalls for longer than the FIFO holds) or a frame longer than
# the buffer marks the frame `bad`; the host grabs again.

from migen import *
from migen.genlib.cdc import MultiReg, PulseSynchronizer

from litex.gen import *

from litex.soc.interconnect import stream
from litex.soc.interconnect.csr import *

from litedram.frontend.dma import LiteDRAMDMAWriter

SETTLE = 256   # sys clocks after the last pixel before `done` (the DMA writer's FIFO drains, the data is in the controller)

class ScanoutCapture(LiteXModule):
    def __init__(self, port, cd_pix="init", fb_bus_addr=0x47000000, fb_word=0, fb_words=640*480*2//8, blank_threshold=2048, fifo_depth=512):
        # Pixel domain inputs.
        self.red   = Signal(4)
        self.green = Signal(4)
        self.blue  = Signal(4)
        self.de    = Signal()

        # CSRs.
        self.control    = CSRStorage(2, description="bit 0: grab one frame, bit 1: clear done/bad (write 1 to the bit).")
        self.status     = CSRStatus(3, description="bit 0: busy (armed or capturing), bit 1: done, bit 2: bad (FIFO overflow or buffer overrun).")
        self.frame      = CSRStatus(32, description="Frames captured since reset.")
        self.pixels     = CSRStatus(32, description="Pixels of the last captured frame.")
        self.line_pixels = CSRStatus(16, description="Pixels in the first line of the last captured frame (the width).")
        self.fb_addr    = CSRStatus(32, description="Bus address of the frame buffer A (16-bit pixels 0x0RGB, row after row).")
        self.mode       = CSRStorage(1, description="bit 0: run continuously, frame after frame into alternating buffers A and B.")
        self.last_addr  = CSRStatus(32, description="Bus address of the buffer that holds the last completed frame.")

        # Inputs from the frame sender (sys domain): it is reading buffer `dma_buf` while `dma_busy`.
        self.dma_busy = Signal()
        self.dma_buf  = Signal()
        self.last_buf = Signal()       # the buffer of the last completed frame, to the frame sender

        # # #

        self.comb += self.fb_addr.status.eq(fb_bus_addr)
        frame_bytes = fb_words * (port.data_width // 8)
        self.comb += self.last_addr.status.eq(fb_bus_addr + Mux(self.last_buf, frame_bytes, 0))

        # Pixel clock domain: pixel word, start-of-frame, first line length ------------------------------------------------------------
        pix       = Signal(16)
        de_d      = Signal()
        blank_cnt = Signal(16, reset=0xffff)
        sof       = Signal()
        run       = Signal(16)
        line_len  = Signal(16)
        got_line  = Signal()
        ovf       = Signal()      # FIFO overflow, sticky until cleared
        clr_pix   = Signal()
        sync_pix  = getattr(self.sync, cd_pix)
        self.comb += [
            pix.eq(Cat(self.blue, self.green, self.red)),
            sof.eq(self.de & (blank_cnt >= blank_threshold)),
        ]
        sync_pix += [
            de_d.eq(self.de),
            If(self.de,
                blank_cnt.eq(0)
            ).Elif(blank_cnt != 0xffff,
                blank_cnt.eq(blank_cnt + 1)
            ),
            # Length of the first line of a frame: the run of display-enable pixels that starts with the start-of-frame pixel.
            If(sof, run.eq(1), got_line.eq(0)
            ).Elif(self.de & ~got_line, run.eq(run + 1)),
            If(~self.de & de_d & ~got_line, line_len.eq(run), got_line.eq(1)),
        ]

        fifo = stream.AsyncFIFO([("data", 16), ("sof", 1)], depth=fifo_depth)
        self.fifo = fifo = ClockDomainsRenamer({"write": cd_pix, "read": "sys"})(fifo)
        self.comb += [
            fifo.sink.valid.eq(self.de),
            fifo.sink.data.eq(pix),
            fifo.sink.sof.eq(sof),
        ]
        sync_pix += [
            If(clr_pix, ovf.eq(0)),
            If(fifo.sink.valid & ~fifo.sink.ready, ovf.eq(1)),
        ]

        # sys domain -----------------------------------------------------------------------------------------------------------------
        ovf_s = Signal()
        self.specials += MultiReg(ovf, ovf_s, "sys")
        line_len_s = Signal(16)
        self.specials += MultiReg(line_len, line_len_s, "sys")
        self.comb += self.line_pixels.status.eq(line_len_s)
        self.submodules.clr_ps = ps = PulseSynchronizer("sys", cd_pix)
        self.comb += clr_pix.eq(ps.o)

        conv = stream.Converter(16, port.data_width)
        self.conv = conv
        self.writer = writer = LiteDRAMDMAWriter(port, fifo_depth=16)
        word  = Signal(32)       # words written of this frame
        count = Signal(32)       # pixels pushed in this frame
        frames = Signal(32)
        bad   = Signal()
        done  = Signal()
        settle = Signal(10)
        pend  = Signal()         # a frame is complete, waiting for its words to be in the controller
        pend_buf = Signal()
        complete = Signal()      # pulse: a frame just ended
        grab  = Signal()
        clear = Signal()
        wbuf  = Signal()         # the buffer being written
        run   = Signal()
        self.comb += [
            grab.eq(self.control.re & self.control.storage[0]),
            clear.eq(self.control.re & self.control.storage[1]),
            run.eq(self.mode.storage[0]),
            ps.i.eq(clear | grab),
            self.frame.status.eq(frames),
        ]

        # Converter -> DMA writer with the address counter (frame buffer words beyond fb_words are dropped).
        in_buf = Signal()
        self.comb += [
            in_buf.eq(word < fb_words),
            writer.sink.valid.eq(conv.source.valid & in_buf),
            writer.sink.address.eq(fb_word + Mux(wbuf, fb_words, 0) + word),
            writer.sink.data.eq(conv.source.data),
            conv.source.ready.eq(writer.sink.ready | ~in_buf),
        ]
        self.sync += If(conv.source.valid & conv.source.ready, word.eq(word + 1))

        # A buffer the frame sender is reading must not be overwritten.
        locked_w  = Signal()     # the buffer being written is locked
        locked_n  = Signal()     # the other buffer is locked
        self.comb += [
            locked_w.eq(self.dma_busy & (self.dma_buf == wbuf)),
            locked_n.eq(self.dma_busy & (self.dma_buf != wbuf)),
        ]

        self.fsm = fsm = FSM(reset_state="IDLE")
        fsm.act("IDLE",
            fifo.source.ready.eq(1),        # discard
            If(grab,
                NextValue(done, 0),
                NextValue(bad, 0),
                NextValue(wbuf, 0),         # one-shot grabs use buffer A
                NextState("ARMED")
            ).Elif(run & ~pend,
                NextValue(done, 0),
                NextValue(bad, 0),
                NextValue(wbuf, 0),
                NextState("ARMED")
            )
        )
        fsm.act("ARMED",
            # Discard until the start of a frame; its first pixel is taken, unless it is for a locked buffer (then this frame is dropped).
            fifo.source.ready.eq(~fifo.source.sof | locked_w | conv.sink.ready),
            If(fifo.source.valid & fifo.source.sof & ~locked_w & conv.sink.ready,
                conv.sink.valid.eq(1),
                conv.sink.data.eq(fifo.source.data),
                NextValue(word, 0),
                NextValue(count, 1),
                NextState("CAPTURE")
            )
        )
        fsm.act("CAPTURE",
            If(fifo.source.valid & fifo.source.sof,
                # The next frame starts: this one is complete.
                If(~run,
                    fifo.source.ready.eq(1),
                    complete.eq(1),
                    NextValue(self.pixels.status, count),
                    NextState("IDLE")
                ).Elif(conv.sink.ready,
                    # Continuous: this first pixel is also the first pixel of the next frame, in the other buffer, unless that one is locked.
                    fifo.source.ready.eq(1),
                    complete.eq(1),
                    NextValue(self.pixels.status, count),
                    NextValue(wbuf, ~wbuf),
                    If(locked_n,
                        NextState("ARMED")      # this frame is dropped; ARMED waits for the next frame start and looks again
                    ).Else(
                        conv.sink.valid.eq(1),
                        conv.sink.data.eq(fifo.source.data),
                        NextValue(word, 0),
                        NextValue(count, 1)
                    )
                )
            ).Else(
                conv.sink.valid.eq(fifo.source.valid),
                conv.sink.data.eq(fifo.source.data),
                fifo.source.ready.eq(conv.sink.ready),
                If(fifo.source.valid & conv.sink.ready, NextValue(count, count + 1))
            )
        )
        # The words of a completed frame are in the controller SETTLE sys clocks after its last pixel: then `done` and the frame counter show it.
        self.sync += [
            If(complete,
                pend.eq(1),
                pend_buf.eq(wbuf),
                settle.eq(0)
            ).Elif(pend,
                settle.eq(settle + 1),
                If(settle == SETTLE - 1,
                    pend.eq(0),
                    done.eq(1),
                    frames.eq(frames + 1),
                    self.last_buf.eq(pend_buf)
                )
            ),
            If((fsm.ongoing("CAPTURE") & ovf_s) | (conv.source.valid & ~in_buf), bad.eq(1)),
            If(clear, done.eq(0), bad.eq(0)),
        ]
        self.comb += self.status.status.eq(Cat(~fsm.ongoing("IDLE") | pend, done, bad))
