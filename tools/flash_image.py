#!/usr/bin/env python3
#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# Build the flash data image: everything from flash offset 0x200000 on (the bitstream area is never part of it), ready for
# tools/flash_jtag.py or tools/spiflash.py.
#
#   tools/flash_image.py --images build/os_hw/gecko.load --fat build/os_hw/disk.img -o build/flash_data.bin
#
# --images takes the gecko.load file of os/ (`--load file@addr` pairs): each file is stored at a 4 KB aligned offset in the boot
# area with its load (physical) address in the table; the one at $E200 (the kernel, it carries the reset vector) is flagged.
# --fat is stored at flash offset 0x240000 (flash window 36). Writes a .json map and an xa include (FLASH_FAT_WINDOW0) next to it.

import argparse
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from flash_layout import *

def parse_load_file(path):
    items = []
    for m in re.finditer(r"--load\s+(\S+)@(\d+)", open(path).read()):
        items.append((m.group(1), int(m.group(2))))
    return items

def build(images, fat=None, fat_phys=0, bios=None):
    """images: list of (path or bytes, name, phys). Returns (data, entries) with data starting at flash offset BOOT_OFFSET."""
    entries, body, pos = [], bytearray(), HEADER_SIZE
    for src, name, phys in images:
        blob = open(src, "rb").read() if isinstance(src, str) else src
        pos = align(pos, SECTOR)
        entries.append({"name": name, "offset": BOOT_OFFSET + pos, "length": len(blob), "phys": phys,
                        "flags": FLAG_BOOT_ENTRY if phys == 0xE200 else 0})
        body += b"\xff" * (pos - HEADER_SIZE - len(body)) + blob
        pos += len(blob)
    if HEADER_SIZE + len(body) > BOOT_SIZE:
        raise ValueError(f"the images need {HEADER_SIZE + len(body)} bytes, the boot area has {BOOT_SIZE}")
    data = bytearray(pack_header(entries) + bytes(body))
    data = data.ljust(BOOT_SIZE, b"\xff")
    if bios is not None:
        # the BIOS record for the boot ROM at a fixed position inside the boot area (it is not an entry of the table: the boot firmware would copy it)
        rec_off = BIOS_OFFSET - BOOT_OFFSET
        if HEADER_SIZE + len(body) > rec_off:
            raise ValueError("the images run into the BIOS record")
        if rec_off + len(bios) > BOOT_SIZE:
            raise ValueError("the BIOS record does not fit the boot area")
        data[rec_off:rec_off + len(bios)] = bios
    if fat is not None:
        blob = open(fat, "rb").read() if isinstance(fat, str) else fat
        if len(blob) % 512:
            raise ValueError("a FAT image is a multiple of 512 bytes")
        if FAT_OFFSET + len(blob) > FLASH_SIZE:
            raise ValueError("the FAT image does not fit the flash")
        data += blob
        entries.append({"name": "fat", "offset": FAT_OFFSET, "length": len(blob), "phys": fat_phys, "flags": 0})
        # the table has to know the FAT image too
        data[:HEADER_SIZE] = pack_header(entries)
    return bytes(data), entries

def main():
    p = argparse.ArgumentParser(description="Build the flash data image (everything from flash offset 0x200000).")
    p.add_argument("--images", help="gecko.load file of os/ (--load file@address ...)")
    p.add_argument("--image", action="append", default=[], metavar="FILE@ADDR", help="one more image, address decimal or 0x..")
    p.add_argument("--bios", metavar="BOOT.LOAD", help="the boot.load file of firmware/boot (--load boot.bin@512 --load vectors.bin@65528): put that boot firmware into the flash as the BIOS record the boot ROM loads after every reset")
    p.add_argument("--fat", help="FAT disk image (os/ disk.img)")
    p.add_argument("--fat-phys", type=lambda x: int(x, 0), default=0,
                   help="physical address the boot firmware copies the FAT image to (0x50000 = LX_DISK_BLOCK of os/; 0 = it stays in the flash for the flash window driver)")
    p.add_argument("-o", "--output", required=True)
    args = p.parse_args()
    imgs = []
    if args.images:
        imgs += [(path, os.path.basename(path), phys) for path, phys in parse_load_file(args.images) if not path.endswith("disk.img")]
    for spec in args.image:
        path, _, addr = spec.rpartition("@")
        imgs.append((path, os.path.basename(path), int(addr, 0)))
    bios = None
    if args.bios:
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "gateware"))
        import bootrom
        parts = {phys: path for path, phys in parse_load_file(args.bios)}
        if bootrom.BIOS_LOAD not in parts or 0xFFF8 not in parts:
            raise SystemExit("flash_image: %s must load the firmware at %d and the vectors at 65528" % (args.bios, bootrom.BIOS_LOAD))
        bios = bootrom.bios_record(open(parts[bootrom.BIOS_LOAD], "rb").read(), open(parts[0xFFF8], "rb").read())
    data, entries = build(imgs, args.fat, args.fat_phys, bios)
    open(args.output, "wb").write(data)
    base = os.path.splitext(args.output)[0]
    json.dump({"flash_data_offset": BOOT_OFFSET, "entries": entries, "fat_window0": FAT_WINDOW0, "bios_record": None if bios is None else {"offset": BIOS_OFFSET, "length": len(bios)}}, open(base + ".json", "w"), indent=1)
    open(base + ".i65", "w").write(f"/* generated by tools/flash_image.py */\n#define FLASH_FAT_WINDOW0 {FAT_WINDOW0}\n")
    print(f"{args.output}: {len(data)} bytes, to be written at flash offset {BOOT_OFFSET:#x}")
    if bios is not None:
        print(f"  {'bios record':12s} flash {BIOS_OFFSET:#08x}  {len(bios):8d} bytes  (boot ROM, gateware/bootrom.py)")
    for e in entries:
        print(f"  {e['name']:12s} flash {e['offset']:#08x}  {e['length']:8d} bytes  load ${e['phys']:05x}{'  (boot)' if e['flags'] else ''}")

if __name__ == "__main__":
    main()
