#!/usr/bin/env python3
#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# Golden outputs of tools/busdecode.py for the Rust port (host/geckos-view/src/busdecode.rs, test host/geckos-view/tests/busdecode_golden.rs):
# hand-built and random bus traces, decoded by the Python decoder, written to tests/golden/busdecode.json. Rerun it when the decoder's behaviour changes on purpose:
#
#   python3 tests/gen_busdecode_golden.py
#
# The random traces are seeded: the file is the same on every run.

import json
import os
import random
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "tools"))
sys.path.insert(0, os.path.join(HERE, "..", "gateware"))

from bus_trace_fmt import pack, order, unpack
from busdecode import Decoder, build_table
from geckos_layout import Layout

CSV = os.path.join(HERE, "golden", "busdecode_csr.csv")
LABELS = [(0x8000, "start"), (0x8010, "loop"), (0x8100, "putc"), (0x9000, "irq"), (0xE200, "kernel")]

class Builder:
    """Builds a trace cycle by cycle: fetch(pc, bytes...) with the data a 6502 would read, plus data accesses."""
    def __init__(self, sync=False):
        self.recs, self.ts, self.sync = [], 1000, sync
    def cyc(self, adr, data, we=0, sync=0, io=0, phys=None, irq=0):
        self.ts += 1 + (len(self.recs) % 3)
        if phys is None:
            phys = adr if adr < 0x8000 else 0x10000 + adr
        self.recs.append(pack(self.ts, adr, data, we=we, sync=sync if self.sync else 0, io=io, phys=phys, dt=1, irq=irq))
    def insn(self, pc, *b):
        for k, v in enumerate(b):
            self.cyc(pc + k, v, sync=1 if k == 0 else 0)
    def vector(self, lo, hi, base=0xFFFC):
        self.cyc(base, lo); self.cyc(base + 1, hi)
    def csr_write(self, slot, word, value):
        for lane in range(4):
            self.cyc(0xE800 + slot * 0x80 + word + lane, (value >> (8 * lane)) & 0xFF, we=1, io=1)
    def csr_read(self, slot, word, value):
        for lane in range(4):
            self.cyc(0xE800 + slot * 0x80 + word + lane, (value >> (8 * lane)) & 0xFF, io=1)
    def mmu(self, n, v):
        self.cyc(0xEFF0 + n, v, we=1, io=1)
    def words(self):
        return [w for r in self.recs for w in r]

def boot_like(sync):
    b = Builder(sync)
    b.vector(0x00, 0x80)                                    # RESET -> $8000
    b.insn(0x8000, 0xA9, 0x41)                              # LDA #$41
    b.insn(0x8002, 0x8D, 0x00, 0xE8)                        # STA $E800 (a CSR slot 0 byte: uart rxtx)
    b.cyc(0xE800, 0x41, we=1, io=1)
    b.insn(0x8005, 0xA2, 0x03)                              # LDX #3
    b.insn(0x8007, 0xCA); b.cyc(0x8008, 0xD0) if False else None
    b.insn(0x8008, 0xD0, 0xFD)                              # BNE $8007 (taken)
    b.insn(0x8007, 0xCA)
    b.insn(0x8008, 0xD0, 0xFD)
    b.insn(0x800A, 0x20, 0x00, 0x81)                        # JSR $8100
    b.cyc(0x01FF, 0x80, we=1, phys=0x1FF); b.cyc(0x01FE, 0x0C, we=1, phys=0x1FE)
    b.insn(0x8100, 0xEA)                                    # NOP
    b.cyc(0x8101, 0xEA)                                     # dummy read of an implied instruction
    b.insn(0x8101, 0x60)                                    # RTS
    b.cyc(0x0102, 0x0C); b.cyc(0x0103, 0x80)
    b.insn(0x800D, 0x8D, 0x10, 0xEF)                        # STA $EF10 (a MMU-ish range: LOCAL regs)
    b.cyc(0xEF10, 0x00, we=1, io=1)
    b.mmu(3, 0x12)
    b.csr_write(0, 0x00, 0x00000041)
    b.csr_write(2, 0x08, 0xDEADBEEF)
    b.csr_read(1, 0x04, 0x12345678)
    b.csr_read(1, 0x04, 0x0)
    b.cyc(0xE800 + 5 * 0x80, 0x55, io=1)                     # a read of an unnamed slot byte 0
    b.cyc(0xFFFA, 0x00, irq=1); b.cyc(0xFFFB, 0x90, irq=1)  # NMI vector -> $9000
    b.insn(0x9000, 0x40)                                    # RTI
    b.cyc(0x0101, 1); b.cyc(0x0102, 2); b.cyc(0x0103, 3)
    return b

def mid_run(sync=False):
    """No vector read in the trace: the follower has to find the alignment itself."""
    b = Builder(sync)
    pc = 0x8400
    for _ in range(6):
        b.insn(pc, 0xAD, 0x34, 0x12); pc += 3               # LDA $1234
        b.cyc(0x1234, 0x77)
        b.insn(pc, 0x18); b.cyc(pc + 1, 0x69); pc += 1      # CLC (+ dummy read of the next byte)
        b.insn(pc, 0x69, 0x01); pc += 2                      # ADC #1
        b.insn(pc, 0x8D, 0x00, 0x30); pc += 3                # STA $3000
        b.cyc(0x3000, 0x78, we=1)
        b.insn(pc, 0x4C, 0x00, 0x84); pc = 0x8400           # JMP $8400
    return b

def cmos(sync=True):
    b = Builder(sync)
    b.vector(0x00, 0x80)
    b.insn(0x8000, 0x80, 0x02)                              # BRA $8004
    b.insn(0x8004, 0x64, 0x10)                              # STZ $10
    b.cyc(0x0010, 0x00, we=1)
    b.insn(0x8006, 0xDA)                                    # PHX
    b.cyc(0x01FD, 0x03, we=1)
    b.insn(0x8007, 0x0F, 0x20, 0x05)                        # BBR0 $20,... (zpr)
    b.cyc(0x0020, 0x01)
    b.insn(0x800A, 0x7C, 0x00, 0x90)                        # JMP ($9000,X)
    b.insn(0x800D, 0x04, 0x21)                              # TSB
    b.insn(0x800F, 0xFF)                                    # BBS7 (unknown on NMOS)
    return b

def random_trace(seed, n, sync=False):
    rnd = random.Random(seed)
    b = Builder(sync)
    table = build_table(False)
    ops = sorted(table)
    pc = 0x8000
    if rnd.random() < 0.6:
        b.vector(pc & 255, pc >> 8)
    while len(b.recs) < n:
        k = rnd.random()
        if k < 0.55:
            op = rnd.choice(ops) if rnd.random() < 0.95 else rnd.randrange(256)
            ln = {"imp": 1, "acc": 1, "imm": 2, "zp": 2, "zpx": 2, "zpy": 2, "izx": 2, "izy": 2, "rel": 2}.get(table[op][1], 3) if op in table else 1
            args = [rnd.randrange(256) for _ in range(ln - 1)]
            b.insn(pc, op, *args)
            if rnd.random() < 0.3:
                b.cyc(pc + ln, rnd.randrange(256))
            pc = (pc + ln) & 0xFFFF
            if rnd.random() < 0.2:
                pc = rnd.choice([0x8000, 0x8010, 0x8100, 0xC000, 0x0200])
        elif k < 0.7:
            b.cyc(rnd.randrange(0x10000), rnd.randrange(256), we=rnd.randrange(2))
        elif k < 0.8:
            b.cyc(0x0100 + rnd.randrange(256), rnd.randrange(256), we=rnd.randrange(2), phys=0x100 + rnd.randrange(256))
        elif k < 0.9:
            slot = rnd.randrange(15)
            (b.csr_write if rnd.random() < 0.5 else b.csr_read)(slot, rnd.choice([0, 4, 8, 12]), rnd.getrandbits(32))
        elif k < 0.95:
            b.mmu(rnd.randrange(16), rnd.randrange(256))
        else:
            b.cyc(0xFFFA + rnd.randrange(6), rnd.randrange(256))
    return b

SCENARIOS = [
    ("boot_like", dict(cmos=False, eth=False), lambda: boot_like(False)),
    ("boot_like_sync", dict(cmos=True, eth=True), lambda: boot_like(True)),
    ("mid_run", dict(cmos=False, eth=False), lambda: mid_run(False)),
    ("mid_run_sync", dict(cmos=False, eth=False), lambda: mid_run(True)),
    ("cmos", dict(cmos=True, eth=False), lambda: cmos(True)),
    ("cmos_nmos_decoder", dict(cmos=False, eth=False), lambda: cmos(False)),
] + [(f"random_{s}", dict(cmos=bool(s % 2), eth=bool(s % 3 == 0)), (lambda s=s: random_trace(s, 60 + 20 * s, sync=(s % 4 == 3)))) for s in range(1, 17)]

def compact(out):
    recs = []
    for r in out["records"]:
        recs.append({k: r.get(k) for k in ("i", "t", "region", "text", "role", "insn", "in_insn")})
    return {"records": recs,
            "instructions": [{"pc": i["pc"], "bytes": i["bytes"], "text": i["text"], "sym": i["sym"], "first": i["first"], "cycles": i["cycles"], "exact": i["exact"]} for i in out["instructions"]],
            "console": out["console"], "csr_events": out["csr_events"], "mmu_log": out["mmu_log"], "stats": out["stats"]}

def main():
    layout = Layout(CSV)
    cases = []
    for name, opts, build in SCENARIOS:
        b = build()
        words = b.words()
        depth = len(b.recs) + 4                                # a ring with room to spare, written without wrapping...
        ring = words + [0] * (3 * (depth - len(b.recs)))
        count, wr = len(b.recs), len(b.recs)
        # ... and one that wrapped: the oldest records were overwritten
        recs = order(ring, count, wr, depth)
        dec = Decoder(layout, labels=LABELS, cmos=opts["cmos"], eth=opts["eth"])
        cases.append({"name": name, **opts, "words": ring, "count": count, "wr_ptr": wr, "depth": depth, "expected": compact(dec.decode(recs))})
        if len(b.recs) > 12:
            d2 = len(b.recs) - 7                               # fewer slots than records: the ring wrapped, 7 oldest records are gone
            ring2 = [0] * (3 * d2)
            for k, rec in enumerate(b.recs):
                ring2[3 * (k % d2):3 * (k % d2) + 3] = rec
            recs2 = order(ring2, len(b.recs), len(b.recs) % d2, d2)
            cases.append({"name": name + "_wrapped", **opts, "words": ring2, "count": len(b.recs), "wr_ptr": len(b.recs) % d2, "depth": d2,
                          "expected": compact(dec.decode(recs2))})
    out = os.path.join(HERE, "golden", "busdecode.json")
    json.dump({"labels": LABELS, "cases": cases}, open(out, "w"), separators=(",", ":"))
    print(f"{len(cases)} cases, {os.path.getsize(out)} bytes -> {out}")

if __name__ == "__main__":
    main()
