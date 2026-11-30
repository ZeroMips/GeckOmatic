#!/usr/bin/env python3
#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# Turn the simulation's 6502 access trace (sim_geckos.py --trace --trace-all N: lines "A6502 <adr> <R|W> <data>") into a
# flow of code symbols, using xa label files (-l), to see which routines a program runs and in which order.
#
#   tools/symtrace.py build/logs/gecko_all.log build/os_sim/lxkernel.lab build/os_sim/lxlib.lab build/os_sim/lx_devices.lab
#
# Label files list "name, $addr, ..." ; only labels in the code range of each file are used, consecutive accesses in the
# same symbol are merged ("name xN"). Data accesses to the same areas show up too: this is a tool for orientation.

import bisect
import re
import sys

def load_labels(path, lo, hi):
    labels = []
    for line in open(path, errors="replace"):
        p = [x.strip() for x in line.split(",")]
        if len(p) >= 2 and p[1].lower().startswith("0x"):
            try:
                a = int(p[1], 16)
            except ValueError:
                continue
            if lo <= a < hi:
                labels.append((a, p[0]))
    return sorted(labels)

def main():
    trace, files = sys.argv[1], sys.argv[2:]
    areas = []   # (lo, hi, labels, tag)
    for f in files:
        name = f.rsplit("/", 1)[-1]
        lo, hi = {"lxkernel.lab": (0xE200, 0x10000), "lxlib.lab": (0xC800, 0xE200)}.get(name, (0x8000, 0xC800))
        areas.append((lo, hi, load_labels(f, lo, hi), name.split(".")[0]))
    def sym(a):
        for lo, hi, labels, tag in areas:
            if lo <= a < hi and labels:
                i = bisect.bisect_right([x for x, _ in labels], a) - 1
                if i >= 0:
                    return f"{labels[i][1]}"
        return None
    last, count, out = None, 0, []
    for line in open(trace, errors="replace"):
        m = re.match(r"A6502 ([0-9a-f]{4}) ([RW]) ([0-9a-f]{2})", line)
        if not m:
            continue
        a = int(m.group(1), 16)
        if 0xE800 <= a < 0xF000:
            s = f"[io {m.group(1)} {m.group(2)} {m.group(3)}]"
        else:
            s = sym(a)
            if s is None:
                continue
        if s == last:
            count += 1
        else:
            if last is not None:
                out.append((last, count))
            last, count = s, 1
    if last is not None:
        out.append((last, count))
    for s, c in out:
        print(f"{s} x{c}" if c > 1 else s)

if __name__ == "__main__":
    main()
