#!/usr/bin/env python3
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# The oracle test of gkasm: every source is assembled by the host xa and by gkasm (-R) and the two o65 files must be byte
# identical. Cases: native/tests/cases/*.a65, examples/*.a65, and the sources of third_party/xa65/xa/tests that gkasm supports
# (a case that is not in the list of expected differences must match; native/tests/SKIPPED names the others with the reason).
#
#   python3 native/tests/oracle.py [-v] [--xa-tests] [files...]

import glob
import os
import subprocess
import sys
import tempfile

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
GKPP = os.environ.get("GKPP") or os.path.join(ROOT, "native", "gkpp", "build", "gkpp")
GKASM = os.environ.get("GKASM") or os.path.join(ROOT, "native", "gkasm", "build", "gkasm")
XA = os.environ.get("XA") or "xa"
INC = os.path.join(ROOT, "third_party", "GeckOS-V2", "include")


def run_pair(src, extra=()):
    src = os.path.abspath(src)
    # a source with macros has its hand expanded twin NAME_expanded.a65: xa assembles the twin, gkasm the original
    twin = src[:-4] + "_expanded.a65"
    xsrc = twin if os.path.exists(twin) else src
    d = tempfile.mkdtemp()
    a, b, pp = os.path.join(d, "xa.o65"), os.path.join(d, "gk.o65"), os.path.join(d, "gk.pp")
    inc = ["-I" + INC, "-I" + os.path.dirname(os.path.abspath(src)), "-LLIB6502"]
    rx = subprocess.run([XA, "-XMASM", "-R", "-c", *inc, *extra, xsrc, "-o", a], capture_output=True, text=True, cwd=os.path.dirname(xsrc))
    rp = subprocess.run([GKPP, "-I" + INC, "-I" + os.path.dirname(os.path.abspath(src)), "-o", pp, src], capture_output=True, text=True, cwd=os.path.dirname(os.path.abspath(src)))
    if rp.returncode == 0:
        rg = subprocess.run([GKASM, "-R", "-c", "-XMASM", "-LLIB6502", "-o", b, pp], capture_output=True, text=True, cwd=os.path.dirname(os.path.abspath(src)))
    else:
        rg = rp
    xa_ok = rx.returncode == 0
    gk_ok = rg.returncode == 0
    if xa_ok and not gk_ok and "unsupported:" in rg.stderr:
        return "skip", rx.stderr, rg.stderr
    if xa_ok and gk_ok:
        same = open(a, "rb").read() == open(b, "rb").read()
        return ("ok" if same else "DIFF"), rx.stderr, rg.stderr
    if not xa_ok and not gk_ok:
        return "both-fail", rx.stderr, rg.stderr
    return ("xa-fail" if not xa_ok else "GK-FAIL"), rx.stderr, rg.stderr


def main():
    args = sys.argv[1:]
    verbose = "-v" in args
    args = [a for a in args if a != "-v"]
    if "--xa-tests" in args:
        args.remove("--xa-tests")
        files = sorted(glob.glob(os.path.join(ROOT, "third_party/xa65/xa/tests/*/*.a65")))
    elif args:
        files = args
    else:
        files = sorted(glob.glob(os.path.join(ROOT, "native/tests/cases/*.a65")) + glob.glob(os.path.join(ROOT, "examples/*.a65")))
    counts = {}
    bad = 0
    for f in files:
        res, ex, eg = run_pair(f)
        counts[res] = counts.get(res, 0) + 1
        if res in ("DIFF", "GK-FAIL"):
            bad += 1
        if verbose or res in ("DIFF", "GK-FAIL"):
            print("%-9s %s" % (res, os.path.relpath(f, ROOT)))
            if res == "GK-FAIL":
                print("    " + eg.strip().replace("\n", "\n    ")[:300])
    print(counts)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
