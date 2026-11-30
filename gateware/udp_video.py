#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# UDP video streamer (docs/PLAN-udp-video.md): watches the final pixel stream of Xosera (4-bit R, G, B + display enable in the pixel clock domain) and produces UDP payloads for a LiteEth UDP
# port, one packet per video line, in the packet format of tools/udpvideo.py (the reference the tests compare with, byte for byte). It never applies back pressure to the video: a line that
# cannot be sent (the transmitter is still busy with the previous one) is dropped and counted; the pixel stream, the scanout capture and the frame DMA are not affected.
#
#   pixel domain: sof / end-of-line marks -> async FIFO (12 bit pixel, sof, eol) -> sys
#   sys:          pairs of pixels are packed to 3 bytes (R0G0 B0R1 G1B1) into a two-bank line memory, a CRC-32 of the packed line is built on the way. At the end of a line the CRC is
#                 compared with the one the same line had when it was last sent (hash table, one entry per line): the line is sent if it changed (dirty mode), always (full mode), or if it is
#                 due for a refresh ((frame + line) mod 2**refresh_log2 == 0), so that a lost packet heals within refresh_log2 frames and a static screen costs only the refresh. The hash is
#                 updated only when a line is really queued, so a dropped line is tried again next frame.
#   transmitter:  header (8 bytes) + the packed line (3 bytes per 2 pixels) from the bank that was just filled, 32 bits per clock (200 MB/s at 50 MHz: the gigabit PHY needs 125 MB/s, a
#                 slower stream would run dry in the middle of a frame: LiteEth has no packet FIFO in front of the PHY for it), then a programmable gap (pacing); an announce packet once
#                 a second (width, height, fps, format, refresh, mode) lets a receiver start without configuration. The line memory holds the packed bytes as 32-bit words, first byte of the
#                 packet in the most significant lane (the byte order of LiteEth's 32 bit streams).
#
# The frame start is found like in the scanout capture: the first display-enable pixel after a blank of at least `blank_threshold` pixel clocks. The last line is the one with number height - 1.
# The source is a 32 bit LiteEth UDP user port source (data, last, be, error + src_port, dst_port, ip_address, length); `length` is the UDP payload length (a multiple of 4: 968 for a line, 20 for
# the announce packet, so no byte enables are needed).

from migen import *
from migen.genlib.cdc import MultiReg

from litex.gen import *

from litex.soc.interconnect import stream
from litex.soc.interconnect.csr import *

from liteeth.common import eth_udp_user_description

MAGIC_HI, MAGIC_LO = 0x47, 0x56
FLAG_LAST, FLAG_REFRESH, FLAG_ANNOUNCE = 0x01, 0x02, 0x80
CRC_POLY = 0xEDB88320          # reflected CRC-32 (zlib / Ethernet)
ANNOUNCE_LEN = 12
FPS = 60                       # what the announce packet says (Xosera's 640x480 timing)


def crc32_byte(crc, byte):
    """One byte of the reflected CRC-32 as a combinational expression."""
    for i in range(8):
        crc = Mux(crc[0] ^ byte[i], (crc >> 1) ^ CRC_POLY, crc >> 1)
    return crc


class UdpVideo(LiteXModule):
    def __init__(self, cd_pix="init", width=640, height=480, blank_threshold=2048, fifo_depth=64, sys_clk_freq=50e6, src_port_default=5004, dst_port_default=5004, endianness="little"):
        assert endianness in ("little", "big")
        assert width % 8 == 0, "a line must be a whole number of 32-bit words and of 4 pixel pairs"
        self.width, self.height = width, height
        line_bytes = width * 3 // 2
        nwords = line_bytes // 4                 # 32-bit words per line (240 for 640 pixels)
        wbits = max(1, (nwords - 1).bit_length())
        lbits = max(1, (height - 1).bit_length())

        def word(b0, b1, b2, b3):
            """Four bytes in packet order as a 32 bit word: the first byte in the low lane for a little endian core (the i9 SoC's hybrid core: its endianness is the CPU's), in the high lane for a big endian one."""
            return Cat(b0, b1, b2, b3) if endianness == "little" else Cat(b3, b2, b1, b0)

        # Pixel domain inputs.
        self.red   = Signal(4)
        self.green = Signal(4)
        self.blue  = Signal(4)
        self.de    = Signal()

        # UDP user port source.
        self.source = source = stream.Endpoint(eth_udp_user_description(32))

        # CSRs.
        self.control  = CSRStorage(3, description="bit 0: enable, bit 1: full mode (every line every frame; default: dirty lines + refresh), bit 2: send an announce packet now (write 1).")
        self.dst_ip   = CSRStorage(32, description="Destination IP address (the UDP core resolves the MAC with ARP).")
        self.dst_port = CSRStorage(16, reset=dst_port_default)
        self.src_port = CSRStorage(16, reset=src_port_default)
        self.gap      = CSRStorage(16, reset=0, description="Pacing: sys clocks between the end of a packet and the start of the next one.")
        self.refresh  = CSRStorage(4, reset=5, description="Refresh period log2 (in frames): a line is sent at least every 2**refresh frames even if unchanged.")
        self.height_r = CSRStorage(16, reset=height, name="height", description="Frame height in lines (the last-line flag is set on line height - 1).")
        self.status   = CSRStatus(4, description="bit 0: transmitter busy, bit 1: synced to a frame start, bit 2: pixel FIFO overflow (sticky), bit 3: enabled.")
        self.frames   = CSRStatus(32, description="Frame starts seen.")
        self.lines_sent = CSRStatus(32)
        self.lines_dropped = CSRStatus(32, description="Lines that had to be sent but found the transmitter busy.")
        self.packets  = CSRStatus(32, description="Packets handed to the UDP port (lines and announces).")
        self.bytes    = CSRStatus(32, description="UDP payload bytes handed to the UDP port.")

        # # #

        enable = self.control.storage[0]
        full   = self.control.storage[1]

        # Pixel domain: pixel, start-of-frame, end-of-line -------------------------------------------------------------------------------
        sync_pix  = getattr(self.sync, cd_pix)
        pix       = Signal(12)
        pix_d     = Signal(12)
        de_d      = Signal()
        sof_d     = Signal()
        blank_cnt = Signal(16, reset=0xffff)
        sof       = Signal()
        ovf       = Signal()
        self.comb += [
            pix.eq(Cat(self.blue, self.green, self.red)),
            sof.eq(self.de & (blank_cnt >= blank_threshold)),
        ]
        sync_pix += [
            If(self.de, blank_cnt.eq(0)).Elif(blank_cnt != 0xffff, blank_cnt.eq(blank_cnt + 1)),
            pix_d.eq(pix), de_d.eq(self.de), sof_d.eq(sof),
        ]
        fifo = stream.AsyncFIFO([("data", 12), ("sof", 1), ("eol", 1)], depth=fifo_depth)
        self.fifo = fifo = ClockDomainsRenamer({"write": cd_pix, "read": "sys"})(fifo)
        self.comb += [
            fifo.sink.valid.eq(de_d),            # the pixel one clock ago, so that we know whether it was the last of its line
            fifo.sink.data.eq(pix_d),
            fifo.sink.sof.eq(sof_d),
            fifo.sink.eol.eq(~self.de),
        ]
        sync_pix += If(fifo.sink.valid & ~fifo.sink.ready, ovf.eq(1))
        ovf_s = Signal()
        self.specials += MultiReg(ovf, ovf_s, "sys")

        # sys: line memory (two banks of 32-bit words of the packed line), hash table ---------------------------------------------
        lmem = Memory(32, 2 * (1 << wbits))
        self.specials += lmem
        lwr = lmem.get_port(write_capable=True)
        lrd = lmem.get_port(async_read=False)
        hmem = Memory(32, 1 << lbits)
        self.specials += hmem
        hwr = hmem.get_port(write_capable=True)
        hrd = hmem.get_port(async_read=False)
        self.specials += lwr, lrd, hwr, hrd      # the ports are specials too (LiteX's converter names their signals from them)

        frame      = Signal(16, reset=0xffff)
        line       = Signal(16)
        x          = Signal(16)                # pixel index in the line
        synced     = Signal()
        px_even    = Signal(12)
        crc        = Signal(32, reset=0xffffffff)
        crc_word   = Signal(24)
        prev       = Signal(24)                # the previous pair (B0 B1 B2), for the words that straddle two pairs
        wptr       = Signal(16)                # next word of the line memory
        wword      = Signal(32)
        crc_cnt    = Signal(2)
        crc_busy   = Signal()
        fill_bank  = Signal()
        c_frames, c_sent, c_dropped, c_packets, c_bytes = (Signal(32) for _ in range(5))

        # transmitter request (registered: the values are stable when the transmitter sees `tx_req`)
        tx_idle    = Signal()
        tx_req     = Signal()
        tx_bank    = Signal()
        tx_line    = Signal(16)
        tx_frame   = Signal(16)
        tx_flags   = Signal(8)
        ann_start  = Signal()

        self.comb += [
            self.status.status.eq(Cat(~tx_idle, synced, ovf_s, enable)),
            self.frames.status.eq(c_frames), self.lines_sent.status.eq(c_sent), self.lines_dropped.status.eq(c_dropped),
            self.packets.status.eq(c_packets), self.bytes.status.eq(c_bytes),
            crc_busy.eq(crc_cnt != 0),
        ]

        # CRC unit: the 3 bytes of the pair that was just packed, one per clock (the same order they are sent in).
        cbyte = Signal(8)
        self.comb += Case(crc_cnt, {1: cbyte.eq(crc_word[0:8]), 2: cbyte.eq(crc_word[8:16]), 3: cbyte.eq(crc_word[16:24]), "default": cbyte.eq(0)})
        self.sync += If(crc_cnt != 0,
            crc.eq(crc32_byte(crc, cbyte)),
            If(crc_cnt == 3, crc_cnt.eq(0)).Else(crc_cnt.eq(crc_cnt + 1)),
        )

        # Ingest ---------------------------------------------------------------------------------------------------------------------------
        w = fifo.source
        r0, g0, b0 = px_even[8:12], px_even[4:8], px_even[0:4]
        r1, g1, b1 = w.data[8:12], w.data[4:8], w.data[0:4]
        pair = Signal(24)
        self.comb += pair.eq(Cat(Cat(g0, r0), Cat(r1, b0), Cat(b1, g1)))        # bytes B0 B1 B2 of the pair, B0 in the low byte
        # Packing into 32-bit words (lane order: see `word`). Four pairs are 12 bytes = 3 words:
        #   word 0 = p0.B0 p0.B1 p0.B2 p1.B0    word 1 = p1.B1 p1.B2 p2.B0 p2.B1    word 2 = p2.B2 p3.B0 p3.B1 p3.B2
        # written when the pair 1, 2, 3 of each group of four completes (`prev` is the pair before).
        ph = x[1:3]
        self.comb += Case(ph, {
            1: wword.eq(word(prev[0:8], prev[8:16], prev[16:24], pair[0:8])),
            2: wword.eq(word(prev[8:16], prev[16:24], pair[0:8], pair[8:16])),
            3: wword.eq(word(prev[16:24], pair[0:8], pair[8:16], pair[16:24])),
            "default": wword.eq(0)})
        refresh_mask = Signal(16)
        self.comb += refresh_mask.eq((1 << self.refresh.storage) - 1)
        h_final = Signal(32)
        self.comb += h_final.eq(~crc)
        changed = Signal()
        due     = Signal()
        want    = Signal()
        self.comb += [
            hrd.adr.eq(line[:lbits]),
            changed.eq(h_final != hrd.dat_r),
            due.eq(((frame + line) & refresh_mask) == 0),
            want.eq(synced & enable & (full | changed | due) & (line < self.height_r.storage)),
            lwr.adr.eq(Cat(wptr[:wbits], fill_bank)),
            lwr.dat_w.eq(wword),
            hwr.adr.eq(line[:lbits]),
            hwr.dat_w.eq(h_final),
        ]

        self.submodules.ing = ing = FSM(reset_state="POP")
        ing.act("POP",
            w.ready.eq(~crc_busy | ~x[0]),       # a pixel that completes a pair needs the CRC unit free (it is, by a margin, as long as sys is at least twice the pixel clock)
            If(w.valid & w.ready,
                If(w.sof,
                    NextValue(frame, frame + 1),
                    NextValue(c_frames, c_frames + 1),
                    NextValue(line, 0),
                    NextValue(synced, 1),
                    NextValue(crc, 0xffffffff),
                    NextValue(wptr, 0),
                    NextValue(x, 1),
                    NextValue(px_even, w.data),
                ).Elif(~x[0],
                    NextValue(px_even, w.data),
                    NextValue(x, x + 1),
                ).Else(
                    lwr.we.eq(ph != 0),
                    NextValue(prev, pair),
                    If(ph != 0, NextValue(wptr, wptr + 1)),
                    NextValue(crc_word, pair),
                    NextValue(crc_cnt, 1),
                    NextValue(x, x + 1),
                ),
                If(w.eol, NextState("PRE")),
            ),
        )
        ing.act("PRE",
            If(~crc_busy, NextState("DEC0")),
        )
        ing.act("DEC0",
            NextState("DEC1"),                    # the hash table is read at `line`
        )
        ing.act("DEC1",
            If(want,
                If(tx_idle & ~tx_req,
                    hwr.we.eq(1),
                    NextValue(tx_req, 1),
                    NextValue(tx_bank, fill_bank), NextValue(tx_line, line), NextValue(tx_frame, frame),
                    NextValue(tx_flags, Mux(line == (self.height_r.storage - 1), FLAG_LAST, 0) | Mux(due & ~changed & ~full, FLAG_REFRESH, 0)),
                    NextValue(fill_bank, ~fill_bank),
                    NextValue(c_sent, c_sent + 1),
                ).Else(
                    NextValue(c_dropped, c_dropped + 1),
                ),
            ),
            NextValue(line, line + 1),
            NextValue(x, 0),
            NextValue(wptr, 0),
            NextValue(crc, 0xffffffff),
            NextState("POP"),
        )

        # Transmitter ----------------------------------------------------------------------------------------------------------------------
        ann_timer = Signal(max=int(sys_clk_freq) + 1)
        ann_req   = Signal()
        self.sync += [
            If(ann_timer == int(sys_clk_freq) - 1, ann_timer.eq(0), ann_req.eq(1)).Else(ann_timer.eq(ann_timer + 1)),
            If(self.control.re & self.control.storage[2], ann_req.eq(1)),
            If(ann_start, ann_req.eq(0)),
        ]
        hdr_idx   = Signal(2)
        grp       = Signal(wbits + 1)          # data word being sent
        gap_cnt   = Signal(16)
        is_ann    = Signal()
        in_hdr    = Signal()
        tx_bank_l = Signal()
        hdr_word, ann_word = Signal(32), Signal(32)
        l_frame, l_line, l_flags = Signal(16), Signal(16), Signal(8)
        advance   = Signal()                   # the data word on the output is taken in this cycle
        self.comb += [
            # header: 47 56 flags format(0) | frame u16 line u16
            Case(hdr_idx, {0: hdr_word.eq(word(Constant(MAGIC_HI, 8), Constant(MAGIC_LO, 8), l_flags, Constant(0, 8))),
                           1: hdr_word.eq(word(l_frame[8:16], l_frame[0:8], l_line[8:16], l_line[0:8])),
                           "default": hdr_word.eq(0)}),
            # announce payload: width u16 height u16 | fps u8 format u8 refresh u8 mode u8 | spare u32
            Case(hdr_idx, {0: ann_word.eq(word(Constant(width >> 8, 8), Constant(width & 0xff, 8), self.height_r.storage[8:16], self.height_r.storage[0:8])),
                           1: ann_word.eq(word(Constant(FPS, 8), Constant(0, 8), Cat(self.refresh.storage, Constant(0, 4)), Cat(full, Constant(0, 7)))),
                           "default": ann_word.eq(0)}),
            # the line memory is read one word ahead: the address is the word that is on the output in the next cycle
            lrd.adr.eq(Cat(Mux(in_hdr, 0, (grp + advance)[:wbits]), tx_bank_l)),
            source.src_port.eq(self.src_port.storage),
            source.dst_port.eq(self.dst_port.storage),
            source.ip_address.eq(self.dst_ip.storage),
            source.be.eq(0xf), source.error.eq(0),
            source.length.eq(Mux(is_ann, 8 + ANNOUNCE_LEN, 8 + line_bytes)),
        ]
        self.submodules.tx = tx = FSM(reset_state="IDLE")
        tx.act("IDLE",
            tx_idle.eq(1),
            in_hdr.eq(1),
            If(ann_req & enable,
                ann_start.eq(1),
                NextValue(is_ann, 1),
                NextValue(l_flags, FLAG_ANNOUNCE), NextValue(l_frame, 0), NextValue(l_line, 0),
                NextValue(hdr_idx, 0),
                NextState("HDR"),
            ).Elif(tx_req,
                NextValue(tx_req, 0),
                NextValue(is_ann, 0),
                NextValue(l_flags, tx_flags), NextValue(l_frame, tx_frame), NextValue(l_line, tx_line),
                NextValue(tx_bank_l, tx_bank),
                NextValue(hdr_idx, 0),
                NextState("HDR"),
            ),
        )
        tx.act("HDR",
            in_hdr.eq(1),
            source.valid.eq(1),
            source.data.eq(hdr_word),
            If(source.ready,
                NextValue(hdr_idx, hdr_idx + 1),
                NextValue(c_bytes, c_bytes + 4),
                If(hdr_idx == 1,
                    NextValue(hdr_idx, 0),
                    NextValue(grp, 0),
                    If(is_ann, NextState("ANN")).Else(NextState("DATA")),
                ),
            ),
        )
        tx.act("ANN",
            source.valid.eq(1),
            source.data.eq(ann_word),
            source.last.eq(hdr_idx == ANNOUNCE_LEN // 4 - 1),
            If(source.ready,
                NextValue(hdr_idx, hdr_idx + 1),
                NextValue(c_bytes, c_bytes + 4),
                If(hdr_idx == ANNOUNCE_LEN // 4 - 1,
                    NextValue(c_packets, c_packets + 1),
                    NextValue(gap_cnt, self.gap.storage),
                    NextState("GAP"),
                ),
            ),
        )
        tx.act("DATA",
            source.valid.eq(1),
            source.data.eq(lrd.dat_r),
            source.last.eq(grp == nwords - 1),
            advance.eq(source.ready),
            If(source.ready,
                NextValue(grp, grp + 1),
                NextValue(c_bytes, c_bytes + 4),
                If(grp == nwords - 1,
                    NextValue(c_packets, c_packets + 1),
                    NextValue(gap_cnt, self.gap.storage),
                    NextState("GAP"),
                ),
            ),
        )
        tx.act("GAP",
            If(gap_cnt == 0, NextState("IDLE")).Else(NextValue(gap_cnt, gap_cnt - 1)),
        )
