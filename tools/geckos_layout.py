#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# Address math shared by the host tools: the generated csr.csv, the 6502's view of the CSRs ($E800 + slot*$80) and its
# physical memory (1 MB: blocks $00-$0F BRAM, $10-$EF main RAM/DDR3, $F0-$FF SPI flash window).

import csv

IO_BASE   = 0xE800   # 6502 CPU address of CSR slot 0
SLOT_SIZE = 0x80     # bytes per 6502 CSR slot
PAGE_SIZE = 0x800    # bytes per LiteX CSR page
N_SLOTS   = 15       # slots 0-14 ($E800-$EF7F); slot 15 is the local bridge registers

BLOCK     = 0x1000
BRAM_END  = 0x10000      # physical $00000-$0FFFF  : BRAM
RAM_END   = 0xF0000      # physical $10000-$EFFFF  : main RAM (DDR3)
PHYS_END  = 0x100000     # physical $F0000-$FFFFF  : SPI flash window (read only)

class LayoutError(Exception):
    pass

class Layout:
    def __init__(self, csv_path):
        self.regions   = {}   # name -> (origin, size)
        self.registers = {}   # name -> (addr, nwords, mode)
        self.constants = {}   # name -> value (int or str)
        self.banks     = {}   # name -> addr
        with open(csv_path) as f:
            for row in csv.reader(f):
                if not row or row[0].startswith("#"):
                    continue
                kind = row[0]
                if kind == "memory_region":
                    self.regions[row[1]] = (int(row[2], 0), int(row[3], 0))
                elif kind == "csr_register":
                    self.registers[row[1]] = (int(row[2], 0), int(row[3]), row[4])
                elif kind == "csr_base":
                    self.banks[row[1]] = int(row[2], 0)
                elif kind == "constant":
                    try:
                        self.constants[row[1]] = int(row[2], 0)
                    except ValueError:
                        self.constants[row[1]] = row[2]
        if "csr" not in self.regions:
            raise LayoutError(f"{csv_path}: no csr memory region")
        self.csr_origin = self.regions["csr"][0]

    # CSRs as the 6502 sees them -------------------------------------------------------------------
    def cpu_addr(self, name):
        """6502 CPU address of a CSR (its first 32-bit word), or None if it is outside slots 0-14 or past byte 127."""
        addr, nwords, _ = self.registers[name]
        page, off = divmod(addr - self.csr_origin, PAGE_SIZE)
        if page >= N_SLOTS or off + 4*nwords > SLOT_SIZE:
            return None
        return IO_BASE + page*SLOT_SIZE + off

    # Physical memory -----------------------------------------------------------------------------
    def phys_to_bus(self, phys, length=1):
        """Bus address for a 6502 physical address; the range [phys, phys+length) must stay in one region."""
        if not 0 <= phys or phys + length > PHYS_END:
            raise LayoutError(f"physical range ${phys:05x}+{length} outside the 1 MB space")
        if phys + length <= BRAM_END:
            origin, size = self.regions["bram6502"]
            return origin + phys
        if BRAM_END <= phys and phys + length <= RAM_END:
            origin, size = self.regions["main_ram"]
            off = phys - BRAM_END
            if off + length > size:
                raise LayoutError(f"physical ${phys:05x}+{length} beyond the {size} bytes of main RAM")
            return origin + off
        if phys >= RAM_END:
            raise LayoutError(f"physical ${phys:05x} is in the SPI flash window (read only)")
        raise LayoutError(f"physical range ${phys:05x}+{length} crosses a region boundary")
