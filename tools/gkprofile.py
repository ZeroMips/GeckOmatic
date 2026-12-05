#!/usr/bin/env python3
#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# Statistical profile of a GeckOS run in the Verilator simulation: which routines the 6502 spends its cycles in.
#
#   tools/gkrun.py examples/rdtest.c examples/ged.c --trace-sample 18 --cmd "rdtest c:ged" --log /tmp/sample.log
#   tools/gkprofile.py /tmp/sample.log                      (labels from build/gkdev/os_sample18)
#
# --trace-sample K logs 256 consecutive 6502 accesses out of every 2**K (K=18: about 300 windows for an 80 M cycle run). Accesses in the ROM modules, lib6502 and the kernel are attributed to the nearest
# label below them in the xa label files; the rest (zero page, stack, task memory) is listed by page. Only the windows after the command (the "CMD" marker gkrun writes) are counted.

import argparse
import bisect
import collections
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from symtrace import load_labels

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
LABELS = (("lxkernel.lab", 0xE200, 0x10000), ("lxlib.lab", 0xC800, 0xE200), ("lx_devices.lab", 0x8000, 0xC800), ("lx_fsfat.lab", 0x8000, 0xC800),
          ("lx_fsdev.lab", 0x8000, 0xC800), ("lx_lsh.lab", 0x8000, 0xC800))


def main():
    ap = argparse.ArgumentParser(description="Statistical profile of a GeckOS run from a gkrun --trace-sample log")
    ap.add_argument("log", help="the --log file of tools/gkrun.py --trace-sample")
    ap.add_argument("--labels", default=os.path.join(ROOT, "build", "gkdev", "os_sample18"), help="directory with the xa .lab files of the OS build")
    ap.add_argument("--top", type=int, default=25)
    args = ap.parse_args()
    areas = []
    for f, lo, hi in LABELS:
        try:
            labels = load_labels(os.path.join(args.labels, f), lo, hi)
        except OSError:
            continue
        areas.append((lo, hi, [l[0] for l in labels], [l[1] for l in labels], f.split(".")[0]))

    def sym(a):
        for lo, hi, addrs, names, tag in areas:
            if lo <= a < hi and addrs:
                i = bisect.bisect_right(addrs, a) - 1
                return "%s:%s" % (tag, names[i] if i >= 0 else "?")
        return None

    start, wins, cur = None, [], None
    for l in open(args.log, errors="replace").read().split("\n"):
        if l.startswith("CMD "):
            start = len(wins)
        elif l.startswith("S6502 "):
            cur = []
            wins.append(cur)
        elif l.startswith("A6502 ") and cur is not None:
            cur.append(int(l.split()[1], 16))
    sel = wins[start:] if start is not None else wins
    total, syms, pages = 0, collections.Counter(), collections.Counter()
    for w in sel:
        for a in w:
            total += 1
            s = sym(a)
            if s:
                syms[s] += 1
            else:
                pages[a >> 8] += 1
    print("windows: %d (%d after the command), sampled accesses: %d, in labelled code: %.1f %%" % (len(wins), len(sel), total, 100 * sum(syms.values()) / max(total, 1)))
    for s, n in syms.most_common(args.top):
        print("  %5.1f %%  %s" % (100 * n / total, s))
    print("other (data, stack, task code) by page:")
    for pg, n in pages.most_common(12):
        print("  %5.1f %%  page $%02X" % (100 * n / total, pg))


if __name__ == "__main__":
    main()
