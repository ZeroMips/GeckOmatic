#!/usr/bin/env python3
#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# Builds a GeckOS program (an o65 file for lib6502) from C or assembly, see docs/GECKOS-DEV.md:
#
#   tools/gkcc.py examples/hello.c -o build/gkdev/bin/hello               C (llvm-mos clang, sdk/gk.h, sdk/crt0.s, libc of the SDK), several files allowed, also .s (llvm-mos assembly)
#   tools/gkcc.py examples/hello.a65 -o build/gkdev/bin/hello             6502 assembly in xa65 syntax (include/lib6502.i65, `main` is the entry, A/Y = arguments), one file
#   tools/gkcc.py ... --elf                                               also keep the ELF (map, symbols: llvm-readelf, llvm-objdump -d)
#
# Needs the llvm-mos SDK (deps/llvm-mos-sdk, setup/setup.sh) for C and the xa65 tools (make -C third_party/xa65/xa) for .a65; `source env.sh` puts xa on the PATH.

import argparse
import os
import subprocess
import sys

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import elf2o65

SDK = os.path.join(ROOT, "deps", "llvm-mos-sdk", "llvm-mos")
SDK_DIR = os.path.join(ROOT, "sdk")
GECKOS_INCLUDE = os.path.join(ROOT, "third_party", "GeckOS-V2", "include")


def build_c(sources, out, cflags, keep_elf, stack):
    clang = os.path.join(SDK, "bin", "mos-common-clang")
    if not os.path.exists(clang):
        sys.exit("gkcc: the llvm-mos SDK is not installed (run setup/setup.sh): %s" % clang)
    elf = out + ".elf"
    cmd = [clang, "-Os", "-mcpu=mos6502", "-Wall", "-I" + SDK_DIR, "-nostartfiles", "-T", os.path.join(SDK_DIR, "gk.ld"), "-Wl,--emit-relocs",
           os.path.join(SDK_DIR, "crt0.S"), os.path.join(SDK_DIR, "libgk.s"), os.path.join(SDK_DIR, "libgk.c"), *cflags, *sources, "-o", elf]
    r = subprocess.run(cmd)
    if r.returncode:
        sys.exit(r.returncode)
    try:
        data, info = elf2o65.convert(open(elf, "rb").read(), stack)
    except elf2o65.ConvertError as e:
        sys.exit("gkcc: " + str(e))
    open(out, "wb").write(data)
    if not keep_elf:
        os.remove(elf)
    return info


def build_asm(source, out, aflags):
    cmd = ["xa", "-XMASM", "-I" + GECKOS_INCLUDE, "-I" + os.path.dirname(os.path.abspath(source)), "-R", "-LLIB6502", *aflags, source, "-o", out]
    r = subprocess.run(cmd)
    if r.returncode:
        sys.exit(r.returncode)


def main():
    ap = argparse.ArgumentParser(description="Build a GeckOS program from C or assembly.")
    ap.add_argument("sources", nargs="+", help=".c / .s files (C, llvm-mos assembly) or one .a65 (xa assembly)")
    ap.add_argument("-o", "--output", required=True, help="the o65 file (the name the program gets on the GeckOS disk)")
    ap.add_argument("--elf", action="store_true", help="keep the ELF next to the output (<output>.elf)")
    ap.add_argument("--stack", type=int, default=0, help="stack size for the o65 header (0 = unknown)")
    ap.add_argument("-X", dest="extra", action="append", default=[], help="extra argument for the compiler or assembler (repeatable)")
    args = ap.parse_args()
    os.makedirs(os.path.dirname(os.path.abspath(args.output)), exist_ok=True)
    if all(s.endswith(".a65") for s in args.sources):
        if len(args.sources) != 1:
            sys.exit("gkcc: one .a65 file at a time (#include the others)")
        build_asm(args.sources[0], args.output, args.extra)
    elif any(s.endswith(".a65") for s in args.sources):
        sys.exit("gkcc: .a65 (xa) cannot be mixed with C or llvm-mos assembly")
    else:
        info = build_c(args.sources, args.output, args.extra, args.elf, args.stack)
        print("%s: text %d, data %d, bss %d bytes, zero page %d bytes, %d relocations" % (
            args.output, info["tlen"], info["dlen"], info["blen"], info["zlen"], info["text_relocs"] + info["data_relocs"]))


if __name__ == "__main__":
    main()
