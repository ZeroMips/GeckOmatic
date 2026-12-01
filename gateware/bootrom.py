#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# Boot ROM of the GeckOS SoC: 256 bytes of 6502 code (firmware/bootrom/bootrom.a65) that the CPU bridge shows as the CPU addresses $FF00-$FFFF from every 6502 reset until the code switches the overlay off
# (local register ROMCTL $EF85). It copies the BIOS (the boot firmware, firmware/boot) from a BIOS record in the SPI flash into the BRAM and starts it, so that a reset, also one the 6502 asks for itself
# (cpu_ctrl reboot), always ends in the BIOS. Without a BIOS record in the flash it does nothing and the 6502 starts through whatever vector the BRAM holds (the host-loaded firmware flow).
# The record format and the flash position are in the header of the source and in tools/flash_image.py (`--bios`).

import os
import subprocess
import tempfile

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
SOURCE = os.path.join(ROOT, "firmware", "bootrom", "bootrom.a65")

# flash offset of the BIOS record: window 0x22 = 0x220000, inside the 256 KB boot area (0x200000-0x23FFFF) behind the table and the GeckOS images (tools/flash_layout.py)
BIOS_WINDOW = 0x22
BIOS_FLASH_OFFSET = BIOS_WINDOW * 0x10000
BIOS_MAGIC = b"GKBI"
BIOS_LOAD = 0x0200            # the body is copied here (the boot firmware links at $0200)
BIOS_MAX = 0x8000 - BIOS_LOAD  # the body must end below $8000: the ROM reads the record through the flash window in the CPU page 8 ($8000), the ROM code itself has no limit (the boot firmware's code area is $0200-$7EFF)


def build(window=BIOS_WINDOW):
    """-> the 256 bytes of the boot ROM for a BIOS record at flash window `window` (64 KB units; xa65 is needed)."""
    with tempfile.TemporaryDirectory() as d:
        out = os.path.join(d, "bootrom.bin")
        r = subprocess.run(["xa", "-XMASM", "-DBIOS_WINDOW=%d" % window, "-o", out, SOURCE], capture_output=True, text=True)
        if r.returncode:
            raise RuntimeError("xa failed on the boot ROM:\n" + r.stdout + r.stderr)
        data = open(out, "rb").read()
    if len(data) != 256:
        raise RuntimeError("the boot ROM must be exactly 256 bytes, it is %d" % len(data))
    return data


def bios_record(body, vectors):
    """The BIOS record for the flash (tools/flash_image.py): magic, length, checksum, the 8 bytes of the vector page $FFF8-$FFFF, the body."""
    if len(vectors) != 8:
        raise ValueError("the vector page is 8 bytes ($FFF8-$FFFF)")
    if len(body) > BIOS_MAX:
        raise ValueError("the BIOS is %d bytes, at most %d fit" % (len(body), BIOS_MAX))
    return BIOS_MAGIC + len(body).to_bytes(2, "little") + (sum(body) & 0xFFFF).to_bytes(2, "little") + bytes(vectors) + bytes(body)
