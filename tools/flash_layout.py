#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# Layout of the 16 MB SPI flash (Micron N25Q128A, docs/DESIGN.md section 10) and the boot table at the start of the data area.
#
#   0x000000  2 MB  FPGA bitstream (the FPGA reads it at power-up: never write here by accident)
#   0x200000  256 KB boot area: a table (header), then the GeckOS images at 4 KB aligned offsets
#             0x220000  BIOS record for the boot ROM (gateware/bootrom.py: "GKBI", length, checksum, vectors, the boot firmware): not in the table, the ROM finds it by its position
#   0x240000  rest   FAT disk image for the `fsfat` flash block driver (64 KB aligned: it is seen through the flash window)
#
# The 6502 sees the flash through the physical blocks $F0-$FF (64 KB) at the position given by the local register `flash_window`
# (64 KB units from the start of the flash): the FAT image starts at window FAT_WINDOW0.

import os
import struct

# 16 MB on the Versa (N25Q128A); GECKOS_FLASH_SIZE=0x800000 for the Colorlight i9 (W25Q64JV, 8 MB). The boot firmware's limit is its own FLASH_SIZE (firmware/boot/Makefile).
FLASH_SIZE   = int(os.environ.get("GECKOS_FLASH_SIZE", str(16 * 1024 * 1024)), 0)
SECTOR       = 4096
BLOCK64      = 64 * 1024

BITSTREAM_OFFSET = 0x000000
BITSTREAM_SIZE   = 0x200000
BOOT_OFFSET      = 0x200000
BOOT_SIZE        = 0x040000
FAT_OFFSET       = 0x240000
BIOS_OFFSET      = 0x220000           # BIOS record (gateware/bootrom.py BIOS_FLASH_OFFSET): 64 KB window 0x22
FAT_WINDOW0      = FAT_OFFSET // BLOCK64           # 36

MAGIC   = b"GKFL"
VERSION = 1
HEADER_SIZE   = 0x1000
ENTRY_SIZE    = 32
MAX_ENTRIES   = (HEADER_SIZE - 8) // ENTRY_SIZE     # 127

FLAG_BOOT_ENTRY = 1       # the image with the reset vector (the kernel)

def align(n, a):
    return (n + a - 1) // a * a

def pack_header(entries):
    """entries: list of dicts name, offset (absolute flash offset), length, phys (load address), flags. Returns 4096 bytes."""
    if len(entries) > MAX_ENTRIES:
        raise ValueError("too many entries")
    out = struct.pack("<4sHH", MAGIC, VERSION, len(entries))
    for e in entries:
        out += struct.pack("<12sIIII", e["name"].encode()[:12], e["offset"], e["length"], e["phys"], e.get("flags", 0)) + b"\0" * 4
    return out.ljust(HEADER_SIZE, b"\xff")

def unpack_header(data):
    magic, version, count = struct.unpack_from("<4sHH", data, 0)
    if magic != MAGIC or version != VERSION:
        raise ValueError(f"no boot table (magic {magic!r}, version {version})")
    entries = []
    for k in range(count):
        name, off, length, phys, flags = struct.unpack_from("<12sIIII", data, 8 + ENTRY_SIZE*k)
        entries.append({"name": name.rstrip(b"\0").decode(), "offset": off, "length": length, "phys": phys, "flags": flags})
    return entries
