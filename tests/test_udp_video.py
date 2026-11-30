#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# Simulation test of the UDP video streamer (gateware/udp_video.py): a synthetic pixel stream (small frames, pixel clock 40 ns, sys 10 ns) in, the UDP user port stream out; every packet is
# compared byte for byte with the reference tools/udpvideo.py. Covers full and dirty mode, the refresh schedule, dropped lines (transmitter stalled) and the announce packet.

import os
import random
import sys
import unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.join(ROOT, "gateware"))
sys.path.insert(0, os.path.join(ROOT, "tools"))

from migen import *
from migen.sim import passive

from udp_video import UdpVideo, FLAG_LAST, FLAG_REFRESH, FLAG_ANNOUNCE, crc32_byte
import udpvideo as uv

W, H, HBLANK, VBLANK = 16, 4, 12, 80
LINE_BYTES = W * 3 // 2


ENDIAN = "little"


class Bench(Module):
    def __init__(self, **kw):
        self.clock_domains.cd_sys = ClockDomain("sys")
        self.clock_domains.cd_pix = ClockDomain("pix")
        self.submodules.dut = UdpVideo(cd_pix="pix", width=W, height=H, blank_threshold=40, fifo_depth=64, sys_clk_freq=10**9, endianness=ENDIAN, **kw)


def rand_picture(seed):
    rng = random.Random(seed)
    return [[rng.randrange(4096) for _ in range(W)] for _ in range(H)]


@passive
def video(dut, pictures):
    """Pixel clock: one picture (list of rows) per frame, in order; then blank forever."""
    for pic in pictures:
        for row in pic:
            for p in row:
                yield dut.red.eq((p >> 8) & 15)
                yield dut.green.eq((p >> 4) & 15)
                yield dut.blue.eq(p & 15)
                yield dut.de.eq(1)
                yield
            yield dut.de.eq(0)
            for _ in range(HBLANK):
                yield
        for _ in range(VBLANK):
            yield
    while True:
        yield dut.de.eq(0)
        yield


@passive
def sink(dut, packets, stall=lambda t: False):
    """UDP port model (32 bit user port): collects the packets (bytes, length field, addressing)."""
    cur, t = [], 0
    while True:
        # a transfer happens in a cycle where valid and ready (the value written in the previous step) are both high
        if (yield dut.source.valid) and (yield dut.source.ready):
            cur.extend((yield dut.source.data).to_bytes(4, ENDIAN))       # 32 bit stream; "little": first byte of the packet in the low lane
            if (yield dut.source.last):
                packets.append(dict(data=bytes(cur), length=(yield dut.source.length), src=(yield dut.source.src_port),
                                    dst=(yield dut.source.dst_port), ip=(yield dut.source.ip_address), t=t))
                cur = []
        yield dut.source.ready.eq(0 if stall(t + 1) else 1)
        yield
        t += 1


def csr(dut, reg, value):
    yield reg.storage.eq(value)
    yield reg.re.eq(1)
    yield
    yield reg.re.eq(0)
    yield


def expected(frame, line, row, flags=0):
    return uv.pack_packet(flags | (FLAG_LAST if line == H - 1 else 0), frame, line, uv.pack_pixels(row))


class TestUdpVideo(unittest.TestCase):
    def run_bench(self, pictures, setup, stall=lambda t: False, extra=None, cycles=None, **kw):
        bench = Bench(**kw)
        dut = bench.dut
        packets, res = [], {}
        per_frame = (W + HBLANK) * H * 4 + VBLANK * 4
        total = cycles or per_frame * (len(pictures) + 1)

        def ctrl():
            yield from setup(dut)
            for _ in range(total):
                yield
            res["status"] = (yield dut.status.status)
            for n in ("frames", "lines_sent", "lines_dropped", "packets", "bytes"):
                res[n] = (yield getattr(dut, n).status)
        gens = [ctrl(), sink(dut, packets, stall)]
        if extra:
            gens.append(extra(dut))
        run_simulation(bench, {"sys": gens, "pix": [video(dut, pictures)]}, clocks={"sys": 10, "pix": 40})
        return packets, res

    def test_full_mode_sends_every_line_of_every_frame(self):
        pics = [rand_picture(1), rand_picture(2)]
        def setup(dut):
            yield from csr(dut, dut.dst_ip, 0xC0A86D01)
            yield from csr(dut, dut.dst_port, 5005)
            yield from csr(dut, dut.control, 0b011)            # enable, full mode
        packets, res = self.run_bench(pics, setup)
        got = [p["data"] for p in packets]
        want = [expected(f, y, pics[f][y]) for f in range(2) for y in range(H)]
        self.assertEqual(got, want)
        self.assertTrue(all(p["length"] == 8 + LINE_BYTES for p in packets))
        self.assertTrue(all((p["ip"], p["dst"], p["src"]) == (0xC0A86D01, 5005, 5004) for p in packets))
        self.assertEqual((res["lines_sent"], res["lines_dropped"], res["packets"]), (8, 0, 8))
        self.assertEqual(res["bytes"], 8 * (8 + LINE_BYTES))
        self.assertEqual(res["status"] & 0b1110, 0b1010)       # synced, no overflow, enabled
        self.assertGreaterEqual(res["frames"], 2)

    def test_disabled_sends_nothing(self):
        packets, res = self.run_bench([rand_picture(3)] * 2, lambda dut: (yield from csr(dut, dut.control, 0)))
        self.assertEqual(packets, [])
        self.assertEqual(res["lines_sent"], 0)

    def test_dirty_mode_sends_changed_lines_and_the_refresh_schedule(self):
        a = rand_picture(4)
        b = [list(r) for r in a]
        b[2][5] ^= 0x111                                        # one pixel of line 2 changes in frame 3
        pics = [a, a, a, b, b, b, b, b, b]
        def setup(dut):
            yield from csr(dut, dut.refresh, 2)                # every 4 frames
            yield from csr(dut, dut.control, 0b001)            # enable, dirty
        packets, res = self.run_bench(pics, setup)
        got = [uv.parse_packet(p["data"]) for p in packets]
        # frame 0: everything (the hash table starts at zero); later frames: changed lines and the lines that are due, (frame + line) % 4 == 0
        want = [(0, y, 0) for y in range(H)]
        for f in range(1, len(pics)):
            for y in range(H):
                changed = pics[f][y] != pics[f - 1][y]
                due = (f + y) % 4 == 0
                if changed or due:
                    want.append((f, y, FLAG_REFRESH if (due and not changed) else 0))
        self.assertEqual([(g["frame"], g["line"], g["flags"] & FLAG_REFRESH) for g in got], want)
        for g, p in zip(got, packets):
            pic = pics[g["frame"]]
            self.assertEqual(p["data"], expected(g["frame"], g["line"], pic[g["line"]], g["flags"] & FLAG_REFRESH))
        self.assertEqual(res["lines_dropped"], 0)
        # a receiver that applies the packets ends up with the last picture
        rep = uv.Reassembler(W, H)
        for p in packets:
            rep.feed(p["data"])
        self.assertEqual(rep.pixels(), b)

    def test_busy_transmitter_drops_lines_and_the_next_frame_sends_them_again(self):
        a = rand_picture(5)
        pics = [a, a, a, a, a, a]
        def setup(dut):
            yield from csr(dut, dut.refresh, 15)               # no refresh traffic: only changes and the first frame
            yield from csr(dut, dut.control, 0b001)
        # the port is stalled for the whole first frame: line 0 is queued and stuck, the later lines of frame 0 find the transmitter busy
        first_frame = (W + HBLANK) * H * 4 + VBLANK * 4
        packets, res = self.run_bench(pics, setup, stall=lambda t: t < first_frame)
        got = [uv.parse_packet(p["data"]) for p in packets]
        self.assertGreater(res["lines_dropped"], 0)
        # every line of the picture reaches the receiver eventually (the hash of a dropped line was not updated), and nothing is sent twice once the port is free
        rep = uv.Reassembler(W, H)
        for p in packets:
            rep.feed(p["data"])
        self.assertEqual(rep.pixels(), a)
        sent = [(g["frame"], g["line"]) for g in got]
        self.assertEqual(len(sent), len(set(sent)))
        self.assertEqual(len(set(g["line"] for g in got)), H)
        self.assertEqual(res["lines_sent"], len(packets))

    def test_announce_packet(self):
        def setup(dut):
            yield from csr(dut, dut.refresh, 3)
            yield from csr(dut, dut.control, 0b001)
            yield from csr(dut, dut.control, 0b101)            # enable + announce now
        packets, res = self.run_bench([rand_picture(6)], setup, cycles=600)
        ann = [p for p in packets if uv.parse_packet(p["data"])["flags"] & FLAG_ANNOUNCE]
        self.assertEqual(len(ann), 1)
        self.assertEqual(ann[0]["data"], uv.pack_announce(W, H, 60, uv.FMT_RGB444_PACKED, 3, uv.MODE_DIRTY))
        self.assertEqual(ann[0]["length"], 8 + uv.ANNOUNCE_LEN)

    def test_pacing_gap_spaces_the_packets(self):
        pics = [rand_picture(7)]
        def setup(dut):
            yield from csr(dut, dut.gap, 40)
            yield from csr(dut, dut.control, 0b011)
        packets, res = self.run_bench(pics, setup)
        self.assertEqual(len(packets), H)
        for a, b in zip(packets, packets[1:]):
            self.assertGreaterEqual(b["t"] - a["t"], 40)

    def test_slow_sink_with_back_pressure_still_delivers_intact_packets(self):
        rng = random.Random(8)
        stalls = [rng.random() < 0.5 for _ in range(100000)]
        pics = [rand_picture(9)]
        def setup(dut):
            yield from csr(dut, dut.control, 0b011)
        packets, res = self.run_bench(pics, setup, stall=lambda t: stalls[t % len(stalls)], cycles=8000)
        rep = uv.Reassembler(W, H)
        for p in packets:
            rep.feed(p["data"])
        self.assertEqual(rep.stats["bad"], 0)
        for p in packets:
            d = uv.parse_packet(p["data"])
            self.assertEqual(p["data"], expected(d["frame"], d["line"], pics[0][d["line"]]))


class TestBigEndianCore(unittest.TestCase):
    def test_full_mode_with_a_big_endian_core(self):
        global ENDIAN
        ENDIAN = "big"
        try:
            pics = [rand_picture(21)]
            def setup(dut):
                yield from csr(dut, dut.control, 0b011)
            packets, res = TestUdpVideo().run_bench(pics, setup)
            self.assertEqual([p["data"] for p in packets], [expected(0, y, pics[0][y]) for y in range(H)])
        finally:
            ENDIAN = "little"


class CrcStep(Module):
    def __init__(self):
        self.state, self.byte, self.out = Signal(32), Signal(8), Signal(32)
        self.comb += self.out.eq(crc32_byte(self.state, self.byte))


class TestCrc(unittest.TestCase):
    def test_crc32_step_matches_zlib(self):
        import zlib
        dut = CrcStep()
        rng = random.Random(10)
        bad = []
        def gen():
            for _ in range(300):
                state, byte = rng.getrandbits(32), rng.randrange(256)
                yield dut.state.eq(state)
                yield dut.byte.eq(byte)
                yield
                got = yield dut.out
                want = ~zlib.crc32(bytes([byte]), ~state & 0xffffffff) & 0xffffffff     # the register holds the state before the final inversion
                if got != want:
                    bad.append((state, byte, got, want))
        run_simulation(dut, gen())
        self.assertEqual(bad, [])


if __name__ == "__main__":
    unittest.main()
