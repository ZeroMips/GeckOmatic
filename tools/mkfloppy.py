#!/usr/bin/env python3
#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# Makes a FAT12 floppy image (720 KB double density or 1.44 MB high density, mtools) with the GeckOS programs and a few test files whose contents say where they are, for the
# floppy drive support (docs/FLOPPY.md). Writing the image to a real disk is up to you (needs root, destroys the disk):
#
#   tools/mkfloppy.py --format 1440 -o build/floppy/geckos_1440.img            # the programs of build/gkdev/os/bin (tools/gkrun.py builds them) and the test files
#   sudo dd if=build/floppy/geckos_1440.img of=/dev/sdX bs=18k conv=fsync      # 720 KB: bs=9k
#   tools/mkfloppy.py --format 720 -o build/floppy/geckos_720.img --files a b  # your own files instead of the programs

import argparse
import os
import subprocess
import sys

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
GEOMETRY = {720: (80, 2, 9), 1440: (80, 2, 18)}       # tracks, sides, sectors per track


def test_files(fmt, workdir):
    """Files that make a read test obvious: a text, and a big file whose every 512 byte block starts with its own number."""
    tracks, sides, spt = GEOMETRY[fmt]
    os.makedirs(workdir, exist_ok=True)
    readme = os.path.join(workdir, "README.TXT")
    open(readme, "w").write("GeckOS floppy test disk, %d KB: %d tracks, %d sides, %d sectors of 512 bytes per track.\r\n" % (fmt, tracks, sides, spt))
    blocks = os.path.join(workdir, "BLOCKS.BIN")
    with open(blocks, "wb") as f:
        for n in range(fmt * 2 // 4):                  # a quarter of the disk
            head = b"BLOCK %05d\r\n" % n
            f.write(head + bytes((n + i) & 0xff for i in range(512 - len(head))))
    return [readme, blocks]


def main():
    ap = argparse.ArgumentParser(description="FAT12 floppy image with GeckOS programs and test files.")
    ap.add_argument("--format", type=int, choices=sorted(GEOMETRY), default=1440, help="720 (DD) or 1440 (HD) KB")
    ap.add_argument("-o", "--output", required=True)
    ap.add_argument("--files", nargs="*", help="files for the disk (default: the programs of build/gkdev/os/bin)")
    ap.add_argument("--label", default="GECKOS")
    args = ap.parse_args()
    files = args.files
    if files is None:
        bindir = os.path.join(ROOT, "build", "gkdev", "os", "bin")
        if not os.path.isdir(bindir):
            sys.exit("mkfloppy: no programs in %s (run tools/gkrun.py once) and no --files given" % bindir)
        files = [os.path.join(bindir, f) for f in sorted(os.listdir(bindir))]
    work = os.path.join(os.path.dirname(os.path.abspath(args.output)), "mkfloppy_tmp")
    files += test_files(args.format, work)
    os.makedirs(os.path.dirname(os.path.abspath(args.output)), exist_ok=True)
    if os.path.exists(args.output):
        os.remove(args.output)
    subprocess.run(["mformat", "-C", "-i", args.output, "-f", str(args.format), "-v", args.label, "::"], check=True)
    subprocess.run(["mcopy", "-i", args.output, *files, "::"], check=True)
    size = os.path.getsize(args.output)
    tracks, sides, spt = GEOMETRY[args.format]
    assert size == tracks * sides * spt * 512, size
    print("%s: %d bytes (%d tracks x %d sides x %d sectors), %d files" % (args.output, size, tracks, sides, spt, len(files)))
    subprocess.run(["mdir", "-i", args.output, "::"])


if __name__ == "__main__":
    main()
