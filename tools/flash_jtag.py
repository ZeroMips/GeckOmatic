#!/usr/bin/env python3
#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# Program the SPI flash of the Versa over JTAG with openFPGALoader (fast, for the bulk data), with the safety rules of
# third_party/ecp5-pcie-core/docs/runbook.md section 4 built in:
#
#   - DRY RUN by default: the commands are printed and checked, nothing runs without --execute
#   - every command that touches the FPGA (all but `plan`) needs --host-halted: reconfiguring the FPGA under a live PCIe link
#     froze the host (halt it with `systemctl halt`, not poweroff: the board is powered from the slot)
#   - the data area (flash offset >= 0x200000) is separate from the bitstream (0x000000-0x1FFFFF): writes below 0x200000 need
#     `write-bitstream`, which also needs a verified backup of the original flash (`backup`) and --i-have-a-backup
#   - writes are verified (--verify) and bounded by the flash size
#
#   tools/flash_jtag.py detect --host-halted --execute
#   tools/flash_jtag.py backup  --dir flash-backup  --host-halted --execute            # flash_A.bin + flash_B.bin, compared
#   tools/flash_jtag.py write-data build/flash_data.bin --host-halted --execute         # at 0x200000 (tools/flash_image.py)
#   tools/flash_jtag.py write-bitstream build/geckos_step2/gateware/lattice_versa_ecp5.bit --dir flash-backup --i-have-a-backup \
#                       --host-halted --execute
#   tools/flash_jtag.py dump out.bin --offset 0x200000 --size 0x1000 --host-halted --execute
#
# After a write the tool reloads the FPGA from the flash; cold boot the host afterwards (runbook section 5).

import argparse
import filecmp
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from flash_layout import BOOT_OFFSET, FLASH_SIZE, BITSTREAM_SIZE

BOARD = "ecp5_evn"

class FlashError(Exception):
    pass

def tool(*args):
    return ["openFPGALoader", "-b", BOARD, *[str(a) for a in args]]

def plan(args):
    """The list of (description, argv or callable) for the command, after all checks. Raises FlashError."""
    cmd = args.command
    if cmd != "plan" and not args.host_halted and cmd != "detect-dry":
        raise FlashError("refusing: --host-halted is required. Reconfiguring the FPGA while Linux has the card enumerated froze the host: "
                         "`systemctl halt` it first (runbook section 4).")
    if cmd == "detect":
        return [("read the idcode and the flash", tool("--detect", "-f"))]
    if cmd == "backup":
        d = args.dir
        return [("dump the flash (A)", tool("--dump-flash", "--file-size", FLASH_SIZE, "-o", 0, os.path.join(d, "flash_A.bin"))),
                ("dump the flash (B)", tool("--dump-flash", "--file-size", FLASH_SIZE, "-o", 0, os.path.join(d, "flash_B.bin"))),
                ("compare A and B", lambda: compare_backup(d))]
    if cmd == "dump":
        off, size = parse_int(args.offset), parse_int(args.size)
        check_range(off, size)
        return [(f"dump {size:#x} bytes from {off:#x}", tool("--dump-flash", "--file-size", size, "-o", off, args.file))]
    if cmd == "write-data":
        off = parse_int(args.offset)
        size = os.path.getsize(args.file)
        if off < BOOT_OFFSET:
            raise FlashError(f"refusing: offset {off:#x} is inside the bitstream area (below {BOOT_OFFSET:#x}); use write-bitstream")
        check_range(off, size)
        return [(f"write {size} bytes at {off:#x} and verify", tool("-f", "--file-type", "raw", "-o", off, "--verify", args.file))]
    if cmd == "write-bitstream":
        if not args.i_have_a_backup:
            raise FlashError("refusing: writing the bitstream area needs --i-have-a-backup (and a verified backup in --dir)")
        if not backup_ok(args.dir):
            raise FlashError(f"refusing: no verified backup in {args.dir!r} (flash_A.bin and flash_B.bin, same content, "
                             f"{FLASH_SIZE} bytes): run `backup` first")
        size = os.path.getsize(args.file)
        if size > BITSTREAM_SIZE:
            raise FlashError(f"refusing: {size} bytes do not fit the bitstream area ({BITSTREAM_SIZE:#x})")
        ftype = ["--file-type", "raw"] if args.raw else []
        return [(f"write the bitstream ({size} bytes) at 0 and verify", tool("-f", *ftype, "--verify", args.file))]
    raise FlashError(f"unknown command {cmd!r}")

def parse_int(v):
    return int(v, 0) if isinstance(v, str) else int(v)

def check_range(off, size):
    if off < 0 or size <= 0 or off + size > FLASH_SIZE:
        raise FlashError(f"refusing: {off:#x}+{size:#x} is outside the {FLASH_SIZE:#x} byte flash")

def backup_ok(d):
    a, b = os.path.join(d, "flash_A.bin"), os.path.join(d, "flash_B.bin")
    return (os.path.exists(a) and os.path.exists(b) and os.path.getsize(a) == FLASH_SIZE and os.path.getsize(b) == FLASH_SIZE
            and filecmp.cmp(a, b, shallow=False))

def compare_backup(d):
    if not backup_ok(d):
        raise FlashError(f"the two dumps in {d!r} differ or are incomplete: do not rely on this backup; repeat `backup`")
    print(f"backup verified: {d}/flash_A.bin == flash_B.bin ({FLASH_SIZE} bytes). Keep it: it is the vendor design.")

def run(steps, execute):
    for desc, what in steps:
        if callable(what):
            print(f"# {desc}")
            if execute:
                what()
            else:
                print("  (dry run)")
            continue
        print(f"# {desc}\n  {' '.join(what)}")
        if execute:
            if subprocess.run(what).returncode != 0:
                raise FlashError(f"{what[0]} failed; stop here and check the board before trying again")

def main():
    p = argparse.ArgumentParser(description="SPI flash programming over JTAG with safety checks (dry run unless --execute).")
    sub = p.add_subparsers(dest="command", required=True)
    for name in ("detect", "backup", "dump", "write-data", "write-bitstream"):
        s = sub.add_parser(name)
        s.add_argument("--execute", action="store_true", help="really run the commands (default: print them)")
        s.add_argument("--host-halted", action="store_true", help="confirm that the host is halted (required)")
        if name in ("backup", "write-bitstream"):
            s.add_argument("--dir", default="flash-backup", help="directory of the verified backup (flash_A.bin, flash_B.bin)")
        if name in ("dump", "write-data", "write-bitstream"):
            s.add_argument("file")
        if name in ("dump", "write-data"):
            s.add_argument("--offset", default=hex(BOOT_OFFSET))
        if name == "dump":
            s.add_argument("--size", default="0x1000")
        if name == "write-bitstream":
            s.add_argument("--i-have-a-backup", action="store_true")
            s.add_argument("--raw", action="store_true", help="the file is a raw flash image (e.g. flash_A.bin to restore), not a .bit")
    args = p.parse_args()
    try:
        if args.command == "backup":
            os.makedirs(args.dir, exist_ok=True)
        run(plan(args), args.execute)
    except FlashError as e:
        print(f"flash_jtag: {e}", file=sys.stderr)
        sys.exit(2)
    if not args.execute:
        print("\n(dry run: nothing was executed; add --execute)")

if __name__ == "__main__":
    main()
