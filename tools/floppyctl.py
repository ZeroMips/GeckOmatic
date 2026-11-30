#!/usr/bin/env python3
#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# Host tool for the floppy reader of the FPGA (gateware/floppy.py, docs/FLOPPY.md) through litex_server: spin up, recalibrate, seek, read sectors (the gateware writes them into the SDRAM, the host
# reads them from there) and dump a whole disk to an image file, optionally compared with a reference image (tools/mkfloppy.py makes the test disk).
#
#   litex_server --uart --uart-port /dev/ttyUSB1 --uart-baudrate 1000000                  # once (the i9: the DAPLink serial port)
#   tools/floppyctl.py --csr-csv build/i9f/csr.csv status                                    # motor off, index counter, position
#   tools/floppyctl.py --csr-csv build/i9f/csr.csv read 0 0 1                                # one sector: hex dump and status
#   tools/floppyctl.py --csr-csv build/i9f/csr.csv dump /tmp/disk.img --compare build/floppy/geckos_1440.img
#   tools/floppyctl.py ... --dd dump ...                                                     # 720 KB disks: 250 kbit/s, 80 tracks x 2 sides x 9 sectors (--spt 9)
#
# The SDRAM must be initialized (the 6502 boot firmware does it; start it once). The sector buffer is the physical block --block ($D0 by default, 6502 memory map) of the SDRAM, 4 KB = 8 sectors; the
# 6502 should not be using it (a GeckOS system does not touch $D0000).

import argparse
import sys
import time

FIELDS_STATUS = dict(busy=0, done=1, data_ok=2, hdr_seen=3, data_crc=4, hdr_crc=5, timeout=6, overrun=7, deleted=8, aborted=9, bad_dma=10)


class FloppyError(Exception):
    pass


def status_fields(v):
    d = {k: (v >> o) & 1 for k, o in FIELDS_STATUS.items()}
    d["decode_errors"] = (v >> 16) & 0xFF
    return d


class Floppy:
    """`regs`: object with the CSRs as attributes with .read()/.write() (litex RemoteClient's `regs`); `read_words(bus_addr, n)` -> list of 32 bit words; `ram_base` of the SoC bus."""
    def __init__(self, regs, read_words, ram_base=0x40000000, block=0xD0, hd=True, sys_clk_freq=50e6, log=lambda *a: None, sleep=time.sleep, clock=time.time):
        self.r, self.read_words, self.ram_base, self.block, self.hd, self.sysclk = regs, read_words, ram_base, block, hd, sys_clk_freq
        self.log, self.sleep, self.clock = log, sleep, clock
        self.side = 0
        self.motor = False

    def _drive(self):
        self.r.floppy_drive.write(int(self.motor) | (self.side << 1) | (int(self.hd) << 2))

    def set_motor(self, on):
        self.motor = on
        self._drive()

    def set_side(self, side):
        self.side = side
        self._drive()

    def step_status(self):
        v = self.r.floppy_stepstatus.read()
        return dict(busy=v & 1, valid=(v >> 1) & 1, pos=(v >> 8) & 0xFF)

    def wait_step(self, timeout=10.0):
        t0 = self.clock()
        while self.step_status()["busy"]:
            if self.clock() - t0 > timeout:
                raise FloppyError("the stepper does not finish")
            self.sleep(0.005)

    def spin_up(self, timeout=3.0, pulses=2):
        """Motor on, wait for `pulses` index pulses; -> revolution time in seconds (about 0.2 at 300 rpm)."""
        self.set_motor(True)
        first = self.r.floppy_index_count.read()
        t0 = self.clock()
        seen = 0
        last = first
        while True:
            c = self.r.floppy_index_count.read()
            if c != last:
                seen += (c - last) & 0xFF
                last = c
                if seen >= pulses:
                    break
            if self.clock() - t0 > timeout:
                raise FloppyError("no index pulses: no disk in the drive, the drive is not powered, or the cable/Pmod is wrong")
            self.sleep(0.01)
        return self.r.floppy_index_period.read() / self.sysclk

    def recal(self):
        self.r.floppy_recal.write(1)
        self.sleep(0.001)
        self.wait_step(timeout=15)
        s = self.step_status()
        if not s["valid"] or s["pos"] != 0:
            raise FloppyError("recalibration failed: %s" % s)

    def seek(self, track):
        if self.step_status()["pos"] == track and self.step_status()["valid"]:
            return
        self.r.floppy_seek.write(track)
        self.sleep(0.001)
        self.wait_step()
        s = self.step_status()
        if not s["valid"] or s["pos"] != track:
            raise FloppyError("seek to %d failed: %s" % (track, s))

    def read_sector(self, track, head, sector, slot=0, timeout_ms=700):
        """One try. -> (status fields dict, data bytes or None)."""
        if head != self.side:
            self.set_side(head)
        self.r.floppy_target.write(track | (head << 8) | (sector << 16))
        self.r.floppy_dma.write(self.block | (slot << 8))
        self.r.floppy_timeout.write(timeout_ms)
        self.r.floppy_read.write(1)
        t0 = self.clock()
        while True:
            st = status_fields(self.r.floppy_status.read())
            if st["done"] and not st["busy"]:
                break
            if self.clock() - t0 > timeout_ms / 1000 + 2:
                raise FloppyError("the reader does not finish (status %s)" % st)
            self.sleep(0.005)
        data = None
        if st["data_ok"]:
            addr = self.ram_base - 0x10000 + (self.block << 12) + (slot << 9)
            words = self.read_words(addr, 128)
            data = b"".join(w.to_bytes(4, "little") for w in words)
        return st, data

    def read_track(self, track, head, nsec=18, timeout_ms=1200):
        """Whole track/head in one go (the gateware collects the sectors as they pass the head). -> (status fields, {sector number: 512 bytes} of the sectors that arrived with a good CRC);
        the buffer is `nsec` * 512 bytes from the physical block `self.block` (up to 3 blocks)."""
        if head != self.side:
            self.set_side(head)
        self.r.floppy_nsec.write(nsec)
        self.r.floppy_target.write(track | (head << 8))
        self.r.floppy_dma.write(self.block)
        self.r.floppy_timeout.write(timeout_ms)
        self.r.floppy_read.write(2)
        t0 = self.clock()
        while True:
            st = status_fields(self.r.floppy_status.read())
            if st["done"] and not st["busy"]:
                break
            if self.clock() - t0 > timeout_ms / 1000 + 2:
                raise FloppyError("the track read does not finish (status %s)" % st)
            self.sleep(0.005)
        mask = self.r.floppy_trackmask.read()
        got = {}
        if mask:
            addr = self.ram_base - 0x10000 + (self.block << 12)
            words = self.read_words(addr, nsec * 128)
            data = b"".join(w.to_bytes(4, "little") for w in words)
            for s in range(1, nsec + 1):
                if mask & (1 << (s - 1)):
                    got[s] = data[(s - 1) * 512:s * 512]
        return st, got

    def dump(self, tracks=80, sides=2, spt=18, retries=5, progress=None, by_track=True):
        """-> (image bytes, list of (track, side, sector, last status) of the sectors that could not be read; their 512 bytes are 0xE5)."""
        img = bytearray()
        bad = []
        for t in range(tracks):
            self.seek(t)
            for h in range(sides):
                have = {}
                if by_track:
                    for attempt in range(2):                       # a whole track at a time; the sectors that are missing are read one by one below
                        st, got = self.read_track(t, h, spt)
                        have.update(got)
                        if len(have) == spt:
                            break
                for s in range(1, spt + 1):
                    data = have.get(s)
                    for attempt in range(retries if data is None else 0):
                        st, data = self.read_sector(t, h, s)
                        if data is not None:
                            break
                        if attempt >= 2 and not st["hdr_seen"]:           # the head may be on the wrong track (a missed step): find track 0 again
                            self.recal()
                            self.seek(t)
                    if data is None:
                        bad.append((t, h, s, st))
                        data = bytes([0xE5]) * 512
                    img += data
                if progress:
                    progress(t, h, len(bad))
        return bytes(img), bad


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[5] if __doc__ else "", formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--csr-csv", required=True)
    ap.add_argument("--host", default="localhost")
    ap.add_argument("--port", type=int, default=1234)
    ap.add_argument("--dd", action="store_true", help="720 KB media: 250 kbit/s")
    ap.add_argument("--block", type=lambda x: int(x, 0), default=0xD0, help="physical block (6502 map) used as the sector buffer in the SDRAM")
    ap.add_argument("--spt", type=int, default=None, help="sectors per track (18 for HD, 9 for DD)")
    ap.add_argument("--tracks", type=int, default=80)
    ap.add_argument("--sides", type=int, default=2)
    ap.add_argument("--retries", type=int, default=5)
    ap.add_argument("--cell", type=lambda x: int(x, 0), default=None, help="override the clocks per half cell (HD)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status")
    sub.add_parser("motor").add_argument("state", choices=["on", "off"])
    sub.add_parser("recal")
    sk = sub.add_parser("seek")
    sk.add_argument("track", type=int)
    rd = sub.add_parser("read")
    rd.add_argument("track", type=int)
    rd.add_argument("head", type=int)
    rd.add_argument("sector", type=int)
    dp = sub.add_parser("dump")
    dp.add_argument("output")
    dp.add_argument("--compare", help="reference image (e.g. build/floppy/geckos_1440.img)")
    a = ap.parse_args()
    spt = a.spt or (9 if a.dd else 18)

    from litex.tools.litex_client import RemoteClient
    bus = RemoteClient(host=a.host, port=a.port, csr_csv=a.csr_csv)
    bus.open()
    try:
        ram_base = bus.mems.main_ram.base
        sysclk = bus.constants.config_clock_frequency
        fl = Floppy(bus.regs, lambda addr, n: bus.read(addr, n), ram_base=ram_base, block=a.block, hd=not a.dd, sys_clk_freq=sysclk, log=print)
        if a.cell:
            bus.regs.floppy_cell.write(a.cell)
        if a.cmd == "status":
            print("index count %d, index period %.1f ms, stepper %s" % (bus.regs.floppy_index_count.read(), 1000 * bus.regs.floppy_index_period.read() / sysclk, fl.step_status()))
            return
        if a.cmd == "motor":
            fl.set_motor(a.state == "on")
            return
        try:
            if a.cmd == "recal":
                fl.spin_up()
                fl.recal()
            elif a.cmd == "seek":
                fl.spin_up()
                fl.seek(a.track)
            elif a.cmd == "read":
                rev = fl.spin_up()
                print("revolution %.1f ms" % (rev * 1000))
                if not fl.step_status()["valid"]:
                    fl.recal()
                fl.seek(a.track)
                st, data = fl.read_sector(a.track, a.head, a.sector)
                print({k: v for k, v in st.items() if v})
                seen = bus.regs.floppy_seen.read()
                print("last header seen: track %d head %d sector %d, %d good headers" % (seen & 0xFF, (seen >> 8) & 0xFF, (seen >> 16) & 0xFF, seen >> 24))
                if data:
                    for i in range(0, 512, 16):
                        print("%03x  %s  |%s|" % (i, data[i:i + 16].hex(" "), "".join(chr(b) if 32 <= b < 127 else "." for b in data[i:i + 16])))
            elif a.cmd == "dump":
                rev = fl.spin_up()
                print("motor running, revolution %.1f ms (%.0f rpm)" % (rev * 1000, 60 / rev))
                fl.recal()
                t0 = time.time()
                img, bad = fl.dump(a.tracks, a.sides, spt, a.retries, progress=lambda t, h, nb: print("\rtrack %2d side %d, %d bad sectors, %.0f s" % (t, h, nb, time.time() - t0), end="", flush=True))
                print()
                open(a.output, "wb").write(img)
                print("%d bytes -> %s, %d sectors unreadable" % (len(img), a.output, len(bad)))
                for t, h, s, st in bad[:20]:
                    print("  track %d side %d sector %d: %s" % (t, h, s, {k: v for k, v in st.items() if v}))
                if a.compare:
                    ref = open(a.compare, "rb").read()
                    diff = [i for i in range(min(len(ref), len(img))) if ref[i] != img[i]]
                    print("compare with %s: %s" % (a.compare, "IDENTICAL" if not diff and len(ref) == len(img) else "%d differing bytes, first at %d (track %d)" % (len(diff), diff[0] if diff else -1, (diff[0] // (512 * spt * a.sides)) if diff else -1)))
                    sys.exit(0 if not diff and len(ref) == len(img) and not bad else 1)
                sys.exit(1 if bad else 0)
        finally:
            fl.set_motor(False)
    finally:
        bus.close()


if __name__ == "__main__":
    main()
