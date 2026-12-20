#!/usr/bin/env python3
#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# In-system access to the SPI flash (Micron N25Q128A13, 16 MB) through litex_server, without touching the FPGA configuration:
#   - reads and verification through the memory mapped window (`spiflash` region, fast: bursts of 255 words),
#   - ID, status, erase and page program through the LiteSPI master CSRs (spiflash_master_*), the same protocol as
#     litex/soc/software/liblitespi/spiflash.c.
# Writes are slow over UARTBone (every CSR access costs a USB round trip of 16 ms, about 250 bytes/s with the default FTDI latency timer);
# use the 6502 boot firmware's flash commands for large images (docs/BIOS-on-6502.md).
#
#   tools/spiflash.py --csr-csv build/geckos_step5/csr.csv id
#   tools/spiflash.py ... read 0x200000 256 [-o file]          hex dump, or a file
#   tools/spiflash.py ... verify build/flash_data.bin --offset 0x200000
#   tools/spiflash.py ... erase 0x200000 0x10000               64 KB sectors (offset and length must be aligned)
#   tools/spiflash.py ... write build/flash_data.bin --offset 0x200000 [--no-erase]
#   tools/spiflash.py ... upload build/flash_data.bin --phys 0x10000   file -> main RAM (6502 physical address), prints its CRC-32
#
# The first 2 MB hold the FPGA bitstream (tools/flash_layout.py): erase and write refuse to touch them unless --bitstream-area is given.
# Stop the 6502 first (cpu_ctrl_control.reset = 1): it reads the flash through the same window.

import argparse
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from flash_layout import BITSTREAM_SIZE, FLASH_SIZE

SECTOR = 64 * 1024                        # erase size of the N25Q128A (opcode 0xD8)
PAGE   = 256
CMD_WREN, CMD_RDSR, CMD_RDID, CMD_PP, CMD_SE = 0x06, 0x05, 0x9F, 0x02, 0xD8
CMD_WRSR = 0x01
SR_PROTECT_MASK  = 0x7C        # SEC, TB, BP2, BP1, BP0
SR_PROTECT_LOWER = 0x34        # TB=1, BP=101: the lower 2 MB (the bitstream area) is protected, the data area from 0x200000 is writable (W25Q64)

class Flash:
    def __init__(self, bus):
        self.bus = bus
        self.r = bus.regs
        self.base = bus.mems.spiflash.base

    # -- LiteSPI master ------------------------------------------------------------------------------------------------------------
    def _xfer(self, value, bits):
        """One transfer of `bits` (<= 32) bits, single line, MSB first; the value is right aligned. Returns the received value."""
        self.r.spiflash_master_phyconfig.write(bits | (1 << 8) | (1 << 16))        # len, width 1, mask 1 (DQ0 output)
        self.r.spiflash_master_rxtx.write(value)
        return self.r.spiflash_master_rxtx.read()

    def _cmd(self, tx, rx_bytes=0):
        """CS low, one command byte plus optional bytes, CS high; returns the bytes received after the command."""
        while self.r.spiflash_master_status.read() & 2:                            # drain a stale RX word
            self.r.spiflash_master_rxtx.read()
        self.r.spiflash_master_cs.write(1)
        out = []
        try:
            for b in tx:
                self._xfer(b, 8)
            for _ in range(rx_bytes):
                out.append(self._xfer(0, 8) & 0xff)
        finally:
            self.r.spiflash_master_cs.write(0)
        return out

    def id(self):
        return bytes(self._cmd([CMD_RDID], 3))

    def status(self):
        return self._cmd([CMD_RDSR], 1)[0]

    def wait_ready(self, timeout=30.0):
        t0 = time.time()
        while self.status() & 1:
            if time.time() - t0 > timeout:
                raise RuntimeError("flash busy timeout")
            time.sleep(0.01)

    def set_protection(self, value):
        """Status register 1: the block protect bits (SEC, TB, BP2..0) = value, the other bits kept. The part ignores erase and program commands in protected blocks (a new i9 comes with BP = 111: everything protected)."""
        new = (self.status() & ~SR_PROTECT_MASK & 0xff) | value
        self.write_enable()
        self._cmd([CMD_WRSR, new])
        self.wait_ready()
        return self.status()

    def write_enable(self):
        self._cmd([CMD_WREN])
        if not self.status() & 2:
            raise RuntimeError("write enable did not set WEL")

    def erase_sector(self, addr):
        self.write_enable()
        self._cmd([CMD_SE, addr >> 16 & 0xff, addr >> 8 & 0xff, addr & 0xff])
        self.wait_ready()

    def program_page(self, addr, data):
        assert len(data) <= PAGE and addr % PAGE + len(data) <= PAGE and len(data) % 4 == 0
        self.write_enable()
        while self.r.spiflash_master_status.read() & 2:
            self.r.spiflash_master_rxtx.read()
        self.r.spiflash_master_cs.write(1)
        try:
            self._xfer(CMD_PP, 8)
            self._xfer(addr, 24)
            for i in range(0, len(data), 4):
                self._xfer(int.from_bytes(data[i:i + 4], "big"), 32)
        finally:
            self.r.spiflash_master_cs.write(0)
        self.wait_ready()

    # -- memory mapped window ------------------------------------------------------------------------------------------------------
    def read(self, offset, length):
        """Bytes of the flash through the window (the window returns 32-bit words, little endian on the bus)."""
        start = offset & ~3
        end = (offset + length + 3) & ~3
        words = []
        pos = start
        while pos < end:
            n = min(255, (end - pos) // 4)
            words += self.bus.read(self.base + pos, length=n)
            pos += 4 * n
        raw = b"".join(w.to_bytes(4, "little") for w in words)
        return raw[offset - start: offset - start + length]

def hexdump(data, base):
    for i in range(0, len(data), 16):
        chunk = data[i:i + 16]
        print("%08x  %-47s  |%s|" % (base + i, " ".join("%02x" % b for b in chunk), "".join(chr(b) if 32 <= b < 127 else "." for b in chunk)))

def check_range(offset, length, allow_bitstream):
    if offset < 0 or length < 0 or offset + length > FLASH_SIZE:
        sys.exit("range %#x+%#x is outside the 16 MB flash" % (offset, length))
    if offset < BITSTREAM_SIZE and not allow_bitstream:
        sys.exit("refusing to touch %#x..%#x: it overlaps the FPGA bitstream area (first %#x bytes). --bitstream-area overrides." % (
            offset, offset + length, BITSTREAM_SIZE))

def main():
    from litex.tools.litex_client import RemoteClient
    ap = argparse.ArgumentParser(description="SPI flash access through litex_server.")
    ap.add_argument("--csr-csv", required=True)
    ap.add_argument("--host", default="localhost")
    ap.add_argument("--port", type=int, default=1234)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("id")
    sub.add_parser("status")
    sub.add_parser("protect", help="block protect: only the lower 2 MB (bitstream area) protected, data area writable (needed once on a new i9: it comes with everything protected)")
    sub.add_parser("unprotect", help="clear the block protect bits, so that openFPGALoader -f can write the bitstream (its --unprotect-flash failed on the i9 2026-12-20); run protect afterwards")
    p = sub.add_parser("read"); p.add_argument("offset", type=lambda x: int(x, 0)); p.add_argument("length", type=lambda x: int(x, 0)); p.add_argument("-o", "--output")
    p = sub.add_parser("verify"); p.add_argument("file"); p.add_argument("--offset", type=lambda x: int(x, 0), default=0)
    p = sub.add_parser("erase"); p.add_argument("offset", type=lambda x: int(x, 0)); p.add_argument("length", type=lambda x: int(x, 0)); p.add_argument("--bitstream-area", action="store_true")
    p = sub.add_parser("upload"); p.add_argument("file"); p.add_argument("--phys", type=lambda x: int(x, 0), required=True)
    p = sub.add_parser("write"); p.add_argument("file"); p.add_argument("--offset", type=lambda x: int(x, 0), required=True)
    p.add_argument("--no-erase", action="store_true"); p.add_argument("--bitstream-area", action="store_true")
    args = ap.parse_args()

    bus = RemoteClient(host=args.host, port=args.port, csr_csv=args.csr_csv)
    bus.open()
    try:
        f = Flash(bus)
        if args.cmd == "id":
            i = f.id()
            print("JEDEC ID %s (manufacturer %02x, type %02x, capacity %02x)%s" % (i.hex(), i[0], i[1], i[2],
                  "  = Micron N25Q128A" if i == bytes([0x20, 0xba, 0x18]) else ""))
        elif args.cmd == "status":
            print("status register %#04x (WIP=%d WEL=%d)" % (f.status(), f.status() & 1, f.status() >> 1 & 1))
        elif args.cmd == "read":
            data = f.read(args.offset, args.length)
            if args.output:
                open(args.output, "wb").write(data)
                print("%d bytes from %#x -> %s" % (len(data), args.offset, args.output))
            else:
                hexdump(data, args.offset)
        elif args.cmd == "verify":
            ref = open(args.file, "rb").read()
            data = f.read(args.offset, len(ref))
            bad = [i for i in range(len(ref)) if data[i] != ref[i]]
            if bad:
                print("verify FAILED: %d bytes differ, first at %#x (flash %02x, file %02x)" % (len(bad), args.offset + bad[0], data[bad[0]], ref[bad[0]]))
                return 1
            print("verify OK: %d bytes at %#x equal %s" % (len(ref), args.offset, args.file))
        elif args.cmd == "protect":
            st = f.set_protection(SR_PROTECT_LOWER)
            print("status register %#04x: lower 2 MB protected, %#x and up writable" % (st, 0x200000))
        elif args.cmd == "unprotect":
            st = f.set_protection(0)
            print("status register %#04x: %s" % (st, "nothing protected" if not st & SR_PROTECT_MASK else "STILL PROTECTED"))
            if st & SR_PROTECT_MASK:
                return 1
        elif args.cmd == "erase":
            check_range(args.offset, args.length, args.bitstream_area)
            if args.offset % SECTOR or args.length % SECTOR:
                sys.exit("offset and length must be multiples of %#x" % SECTOR)
            for a in range(args.offset, args.offset + args.length, SECTOR):
                f.erase_sector(a)
                print("erased %#08x" % a, flush=True)
        elif args.cmd == "upload":
            import zlib
            data = open(args.file, "rb").read()
            data += b"\0" * (-len(data) % 4)
            if args.phys < 0x10000 or args.phys + len(data) > 0xF0000:
                sys.exit("main RAM is physical 0x10000-0xEFFFF")
            base = bus.mems.main_ram.base + (args.phys - 0x10000)
            words = [int.from_bytes(data[i:i + 4], "little") for i in range(0, len(data), 4)]
            t0 = time.time()
            for i in range(0, len(words), 255):
                bus.write(base + 4 * i, words[i:i + 255])
            bus.read(base, 1)                                  # UARTBone writes are not acknowledged: a read flushes them
            print("uploaded %d bytes to physical %#x in %.1fs, CRC-32 %08x" % (len(data), args.phys, time.time() - t0, zlib.crc32(data)))
        elif args.cmd == "write":
            ref = open(args.file, "rb").read()
            ref += b"\xff" * (-len(ref) % 4)
            check_range(args.offset, len(ref), args.bitstream_area)
            if not args.no_erase:
                first = args.offset // SECTOR * SECTOR
                last = (args.offset + len(ref) + SECTOR - 1) // SECTOR * SECTOR
                for a in range(first, last, SECTOR):
                    f.erase_sector(a)
                    print("erased %#08x" % a, flush=True)
            addr, t0 = args.offset, time.time()
            while addr < args.offset + len(ref):
                n = min(PAGE - addr % PAGE, args.offset + len(ref) - addr)
                f.program_page(addr, ref[addr - args.offset: addr - args.offset + n])
                addr += n
                if (addr - args.offset) % 4096 == 0:
                    print("programmed %d/%d bytes (%.0f B/s)" % (addr - args.offset, len(ref), (addr - args.offset) / (time.time() - t0)), flush=True)
            data = f.read(args.offset, len(ref))
            print("verify %s" % ("OK" if data == ref else "FAILED"))
            return 0 if data == ref else 1
    finally:
        bus.close()
    return 0

if __name__ == "__main__":
    sys.exit(main())
