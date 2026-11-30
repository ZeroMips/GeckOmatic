#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# Fast host reads of the DDR3 through the BAR0 window of the PCIe core (gateware/bar_window.py): the sysfs resource0 of the card is mapped and the
# window is read with 32-bit loads (one PCIe read of one dword each: the endpoint handles single-dword reads only, a wider access could hang the
# CPU, so no slice copies of the mapping). About 2 us per word: 2 MB/s, against 50 KB/s for litex_server --pcie (Python and TCP per word).
#
#   BAR0 offset $18000 + o  ->  DDR3 byte  page * 32 KB + o       (page register: the CSR `barwin_page`, a 32-bit store into the BAR)
#
# Runs on the machine that has the card (the Futro), as root. The page store and the loads go through the same mapping, so they stay in order.

import mmap
import os
import struct

WINDOW = 0x18000
SIZE   = 0x8000
BAR    = 0x20000

class Bar0:
    def __init__(self, mm, page_csr, ram_origin, ram_size, page_hook=None):
        """mm: a buffer of the BAR (mmap of resource0, or a bytearray in tests); page_csr: bus address of `barwin_page`;
        page_hook(page): called after the page store (tests use it to play the hardware)."""
        self.mm = mm
        self.mv = memoryview(mm).cast("I")
        self.page_word = page_csr // 4
        self.ram_origin, self.ram_size = ram_origin, ram_size
        self.page = None
        self.page_hook = page_hook

    @classmethod
    def open(cls, bdf, layout):
        """Maps /sys/bus/pci/devices/<bdf>/resource0 (bdf like '01:00.0' or '0000:01:00.0')."""
        if bdf.count(":") == 1:
            bdf = "0000:" + bdf
        fd = os.open(f"/sys/bus/pci/devices/{bdf}/resource0", os.O_RDWR | os.O_SYNC)
        mm = mmap.mmap(fd, BAR, mmap.MAP_SHARED, mmap.PROT_READ | mmap.PROT_WRITE)
        origin, size = layout.regions["main_ram"]
        return cls(mm, layout.registers["barwin_page"][0], origin, size)

    def covers(self, addr, n):
        return self.ram_origin <= addr and addr + n <= self.ram_origin + self.ram_size

    def _set_page(self, page):
        if page != self.page:
            self.mv[self.page_word] = page
            self.page = page
            if self.page_hook:
                self.page_hook(page)

    def read_words(self, byte_off, nwords):
        """32-bit words at DDR3 byte offset `byte_off` (word aligned)."""
        out = []
        pos = byte_off
        end = byte_off + 4 * nwords
        while pos < end:
            page, off = divmod(pos, SIZE)
            n = min((SIZE - off) // 4, (end - pos) // 4)
            self._set_page(page)
            first = (WINDOW + off) // 4
            out += self.mv[first:first + n].tolist()       # element by element: one 32-bit load each
            pos += 4 * n
        return out

    def read(self, addr, n):
        """n bytes at bus address addr (inside the main RAM)."""
        if not self.covers(addr, n):
            raise ValueError(f"{addr:#x}+{n} is not in the main RAM")
        off = addr - self.ram_origin
        start = off & ~3
        words = self.read_words(start, (off + n - start + 3) // 4)
        raw = struct.pack("<%dI" % len(words), *words)
        return raw[off - start:off - start + n]

    def close(self):
        self.mv.release()
        self.mm.close()
