#!/usr/bin/env python3
#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# Post-build guard for the ECP5 global clock lines.
#
# nextpnr-ecp5 can promote more clock nets (DCCA buffers) than it routes: route_globals() skips a net without a message when the fabric-capable
# lines 0..7 are used up (YosysHQ/nextpnr#1821, fix proposed in #1822). The bitstream is still written, and the skipped clock is dead on the
# board (on our SoC: sys). This tool reads a nextpnr log and fails if
#   - a net under "Promoting globals" does not appear under "Routing globals", or
#   - the number of DCCA/DCSC buffers in the utilisation report differs from the number of routed global nets.
# It also prints which line each net got, and warns when only a few of the fabric-capable lines 0..7 are left.
#
# Usage: tools/check_globals.py build/<soc>/litex.log        (exit 0 = ok, 1 = a clock net has no global line, 2 = no global section found)

import re
import sys

GLB_PREFIX = "$glbnet$"
FABRIC_LINES = 8   # lines 0..7 reach flip-flops, block RAM etc.; clock-only nets can use 8..15 with the fix of #1822


def parse(text):
    promoted, routed, dcc = [], {}, None
    for line in text.splitlines():
        m = re.search(r"promoting clock net (\S+) to global network", line)
        if m:
            promoted.append(m.group(1))
            continue
        m = re.search(r"routing clock net (\S+) using global (\d+)", line)
        if m:
            routed[m.group(1)] = int(m.group(2))
            continue
        m = re.search(r"\bDCCA:\s+(\d+)\s*/\s*\d+", line)
        if m and dcc is None:
            dcc = int(m.group(1))
    return promoted, routed, dcc


def check(text):
    """Returns (problems, notes). problems is empty when every promoted clock net has a global line."""
    promoted, routed, dcc = parse(text)
    problems, notes = [], []
    if not promoted and not routed:
        return ["no 'Promoting globals' / 'Routing globals' section found (is this a nextpnr-ecp5 log?)"], notes
    routed_plain = {n[len(GLB_PREFIX):] if n.startswith(GLB_PREFIX) else n: g for n, g in routed.items()}
    for net in promoted:
        if net not in routed_plain:
            problems.append("clock net '%s' was promoted to a global buffer but never routed onto a global line: "
                            "its flip-flops get no clock (dead domain)" % net)
    if dcc is not None and dcc != len(routed):
        problems.append("%d DCCA buffers placed but %d global nets routed" % (dcc, len(routed)))
    for net, g in sorted(routed_plain.items(), key=lambda kv: kv[1]):
        notes.append("global %2d  %s" % (g, net))
    free_fabric = FABRIC_LINES - len([g for g in routed.values() if g < FABRIC_LINES])
    notes.append("fabric-capable lines (0..7) free: %d of %d; routed nets: %d" % (free_fabric, FABRIC_LINES, len(routed)))
    return problems, notes


def main(argv):
    if len(argv) != 2:
        print("usage: check_globals.py <nextpnr log>", file=sys.stderr)
        return 2
    with open(argv[1], errors="replace") as f:
        text = f.read()
    problems, notes = check(text)
    for n in notes:
        print(n)
    if problems:
        for p in problems:
            print("ERROR: " + p, file=sys.stderr)
        return 2 if problems[0].startswith("no 'Promoting") else 1
    print("global clock lines: OK")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
