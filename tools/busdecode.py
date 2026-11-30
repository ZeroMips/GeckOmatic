#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# Decoder for the 6502 bus trace (gateware/bus_trace.py): records -> readable events. Pure Python, used by tools/busscope.py
# (web UI) and the tests. What it does:
#
#   - classifies every cycle: BRAM / main RAM / flash window / Ethernet buffers / CSR slot / local register / MMU register / vector
#   - names the LiteX CSRs (from csr.csv) and assembles the 32-bit accesses the bridge makes from 6502 byte accesses: a read of
#     byte 0 reads the word, a write of byte 3 commits the bytes written before (gateware/csr_window.py)
#   - tracks the MMU registers and reconstructs the UART output
#   - follows the instruction stream and disassembles it (NMOS 6502, CMOS with cmos=True). With the SYNC bit of the W65C02S the
#     instruction boundaries are exact; the soft core has no SYNC: then the follower syncs on the reset/interrupt vector reads and
#     follows operand fetches (a heuristic: marked `exact: false`)

import bisect
import os
import re
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "gateware"))

from bus_trace_fmt import unpack, order

IO_BASE, SLOT, PAGE, N_SLOTS = 0xE800, 0x80, 0x800, 15

# 6502 opcode table ---------------------------------------------------------------------------------

MODES = {  # mode: (length, format)
    "imp": (1, ""),        "acc": (1, "A"),         "imm": (2, "#${0:02X}"),   "zp": (2, "${0:02X}"),
    "zpx": (2, "${0:02X},X"), "zpy": (2, "${0:02X},Y"), "abs": (3, "${1:02X}{0:02X}"),
    "abx": (3, "${1:02X}{0:02X},X"), "aby": (3, "${1:02X}{0:02X},Y"), "ind": (3, "(${1:02X}{0:02X})"),
    "izx": (2, "(${0:02X},X)"), "izy": (2, "(${0:02X}),Y"), "rel": (2, "{rel}"),
    "izp": (2, "(${0:02X})"), "iax": (3, "(${1:02X}{0:02X},X)"), "zpr": (3, "${0:02X},{rel2}"),
}

def build_table(cmos=False):
    t = {}
    # cc = 01: ORA AND EOR ADC STA LDA CMP SBC
    ops1 = ("ORA", "AND", "EOR", "ADC", "STA", "LDA", "CMP", "SBC")
    m1   = ("izx", "zp", "imm", "abs", "izy", "zpx", "aby", "abx")
    for a, op in enumerate(ops1):
        for b, m in enumerate(m1):
            if op == "STA" and m == "imm":
                continue
            t[(a << 5) | (b << 2) | 1] = (op, m)
    # cc = 10: ASL ROL LSR ROR STX LDX DEC INC
    ops2 = ("ASL", "ROL", "LSR", "ROR", "STX", "LDX", "DEC", "INC")
    for a, op in enumerate(ops2):
        for b, m in enumerate(("imm", "zp", "acc", "abs", None, "zpx", None, "abx")):
            if m is None:
                continue
            code = (a << 5) | (b << 2) | 2
            if op in ("STX", "LDX"):
                m = {"zpx": "zpy", "abx": "aby"}.get(m, m)
                if b == 2 or (op == "STX" and b in (0, 7)):
                    continue            # TXA/TAX handled below; STX has no immediate and no abs,Y
                if op == "LDX" and b == 0:
                    m = "imm"
            elif op in ("DEC", "INC"):
                if b in (0, 2):
                    continue            # DEX/NOP below
            elif b == 0:
                continue                # no immediate for the shifts
            t[code] = (op, m)
    # cc = 00: BIT JMP JMP(ind) STY LDY CPY CPX
    for code, op, m in ((0x24, "BIT", "zp"), (0x2C, "BIT", "abs"), (0x4C, "JMP", "abs"), (0x6C, "JMP", "ind"),
                        (0x84, "STY", "zp"), (0x8C, "STY", "abs"), (0x94, "STY", "zpx"),
                        (0xA0, "LDY", "imm"), (0xA4, "LDY", "zp"), (0xAC, "LDY", "abs"), (0xB4, "LDY", "zpx"), (0xBC, "LDY", "abx"),
                        (0xC0, "CPY", "imm"), (0xC4, "CPY", "zp"), (0xCC, "CPY", "abs"),
                        (0xE0, "CPX", "imm"), (0xE4, "CPX", "zp"), (0xEC, "CPX", "abs")):
        t[code] = (op, m)
    for i, op in enumerate(("BPL", "BMI", "BVC", "BVS", "BCC", "BCS", "BNE", "BEQ")):
        t[(i << 5) | 0x10] = (op, "rel")
    for code, op, m in ((0x00, "BRK", "imp"), (0x20, "JSR", "abs"), (0x40, "RTI", "imp"), (0x60, "RTS", "imp"),
                        (0x08, "PHP", "imp"), (0x28, "PLP", "imp"), (0x48, "PHA", "imp"), (0x68, "PLA", "imp"),
                        (0x88, "DEY", "imp"), (0xA8, "TAY", "imp"), (0xC8, "INY", "imp"), (0xE8, "INX", "imp"),
                        (0x18, "CLC", "imp"), (0x38, "SEC", "imp"), (0x58, "CLI", "imp"), (0x78, "SEI", "imp"),
                        (0x98, "TYA", "imp"), (0xB8, "CLV", "imp"), (0xD8, "CLD", "imp"), (0xF8, "SED", "imp"),
                        (0x8A, "TXA", "imp"), (0x9A, "TXS", "imp"), (0xAA, "TAX", "imp"), (0xBA, "TSX", "imp"),
                        (0xCA, "DEX", "imp"), (0xEA, "NOP", "imp")):
        t[code] = (op, m)
    if cmos:
        for code, op, m in ((0x80, "BRA", "rel"), (0x64, "STZ", "zp"), (0x74, "STZ", "zpx"), (0x9C, "STZ", "abs"), (0x9E, "STZ", "abx"),
                            (0xDA, "PHX", "imp"), (0x5A, "PHY", "imp"), (0xFA, "PLX", "imp"), (0x7A, "PLY", "imp"),
                            (0x1A, "INC", "acc"), (0x3A, "DEC", "acc"), (0x04, "TSB", "zp"), (0x0C, "TSB", "abs"),
                            (0x14, "TRB", "zp"), (0x1C, "TRB", "abs"), (0x7C, "JMP", "iax"), (0x89, "BIT", "imm"),
                            (0x34, "BIT", "zpx"), (0x3C, "BIT", "abx"), (0xCB, "WAI", "imp"), (0xDB, "STP", "imp")):
            t[code] = (op, m)
        for hi, op in ((0x1, "ORA"), (0x3, "AND"), (0x5, "EOR"), (0x7, "ADC"), (0x9, "STA"), (0xB, "LDA"), (0xD, "CMP"), (0xF, "SBC")):
            t[(hi << 4) | 0x2] = (op, "izp")
        for n in range(8):
            t[(n << 4) | 0x07] = (f"RMB{n}", "zp")
            t[0x80 | (n << 4) | 0x07] = (f"SMB{n}", "zp")
            t[(n << 4) | 0x0F] = (f"BBR{n}", "zpr")
            t[0x80 | (n << 4) | 0x0F] = (f"BBS{n}", "zpr")
    return t

def op_length(mode):
    return MODES[mode][0]

def disassemble(table, pc, b):
    """b = the instruction bytes (opcode first). Returns the text, or '.byte' for unknown opcodes."""
    ent = table.get(b[0])
    if ent is None:
        return f".byte ${b[0]:02X}"
    op, mode = ent
    n, fmt = MODES[mode]
    args = list(b[1:]) + [0] * 2
    rel = f"${(pc + 2 + (args[0] - 256 if args[0] > 127 else args[0])) & 0xFFFF:04X}"
    rel2 = f"${(pc + 3 + (args[1] - 256 if args[1] > 127 else args[1])) & 0xFFFF:04X}"
    return (op + " " + fmt.format(*args, rel=rel, rel2=rel2)).strip()

# Labels --------------------------------------------------------------------------------------------

def load_labels(path, lo=0x0000, hi=0x10000):
    """xa label file (-l): `name, 0xADDR, ...` lines. Returns a sorted list of (address, name)."""
    out = []
    for line in open(path, errors="replace"):
        p = [x.strip() for x in line.split(",")]
        if len(p) >= 2 and p[1].lower().startswith("0x"):
            try:
                a = int(p[1], 16)
            except ValueError:
                continue
            if lo <= a < hi and not re.match(r"^[0-9]", p[0]):
                out.append((a, p[0]))
    return sorted(out)

# Decoder -------------------------------------------------------------------------------------------

class Decoder:
    """layout: tools/geckos_layout.Layout of the csr.csv (CSR names), labels: list of (address, name) for code symbols."""
    def __init__(self, layout=None, labels=(), cmos=False, eth=False):
        self.layout, self.eth, self.cmos = layout, eth, cmos
        self.table = build_table(cmos)
        self.labels = sorted(labels)
        self.label_addrs = [a for a, _ in self.labels]
        self.csr_names = {}   # (slot, word offset) -> name
        if layout is not None:
            for name, (addr, nwords, mode) in layout.registers.items():
                page, off = divmod(addr - layout.csr_origin, PAGE)
                if page < N_SLOTS:
                    for w in range(nwords):
                        self.csr_names.setdefault((page, off + 4*w), name if nwords == 1 else f"{name}[{w}]")
            self.slot_names = {}
            for bank, addr in layout.banks.items():
                page = (addr - layout.csr_origin) // PAGE
                self.slot_names[page] = bank

    def symbol(self, adr):
        if not self.labels:
            return None
        i = bisect.bisect_right(self.label_addrs, adr) - 1
        if i < 0 or adr - self.labels[i][0] > 0x200:
            return None
        off = adr - self.labels[i][0]
        return self.labels[i][1] + (f"+{off:#x}" if off else "")

    def region(self, r):
        a = r["adr"]
        if r["io"]:
            if a >= 0xEFF0:
                return "MMU"
            if a >= 0xEF80:
                return "LOCAL"
            return f"CSR:{self.slot_names.get((a - IO_BASE) // SLOT, str((a - IO_BASE) // SLOT)) if self.layout else (a - IO_BASE) // SLOT}"
        p = r["phys"]
        blk = p >> 12
        if blk < 0x10:
            return "BRAM"
        if self.eth and 0xEE <= blk < 0xF0:
            return "ETH"
        if blk < 0xF0:
            return "RAM"
        return "FLASH"

    # ------------------------------------------------------------------------------------------------
    def decode(self, records):
        """records: list of dicts (bus_trace_fmt.unpack, oldest first). Returns a dict: records (annotated), instructions, console,
        csr_events, mmu (the 16 mapping entries after every record that wrote one), stats."""
        recs = [dict(r) for r in records]
        # time axis
        t, prev = 0, None
        for r in recs:
            if prev is not None:
                t += (r["ts"] - prev) & 0xFFFFFFFF
            prev = r["ts"]
            r["t"] = t
        mmu = list(range(16))
        mmu_known = [False] * 16
        wlat = [None, None, None]
        pending_read = None
        console, csr_events, mmu_log = [], [], []
        for i, r in enumerate(recs):
            r["i"] = i
            r["region"] = self.region(r)
            r["text"] = ""
            a, d, we = r["adr"], r["data"], r["we"]
            if r["io"] and a < 0xEF80:
                slot, off = divmod(a - IO_BASE, SLOT)
                word, lane = off & ~3, off & 3
                name = self.csr_names.get((slot, word), f"slot{slot}+{word:#04x}")
                r["csr"], r["lane"] = name, lane
                if we:
                    if lane < 3:
                        wlat[lane] = d
                    if lane == 3:
                        val = (wlat[0] or 0) | ((wlat[1] or 0) << 8) | ((wlat[2] or 0) << 16) | (d << 24)
                        r["text"] = f"{name} := {val:#010x}"
                        ev = {"i": i, "t": r["t"], "name": name, "write": True, "value": val}
                        csr_events.append(ev)
                        if name.lower().endswith("rxtx") and (name.lower().startswith("uart") and "xover" not in name.lower()):
                            console.append((i, val & 0xFF))
                            ch = val & 0xFF
                            r["text"] += f" '{chr(ch)}'" if 32 <= ch < 127 else f" (\\x{ch:02x})"
                    else:
                        r["text"] = f"{name}[{lane}] <= {d:#04x} (latch)"
                else:
                    if lane == 0:
                        pending_read = {"i": i, "t": r["t"], "name": name, "write": False, "bytes": {0: d}}
                        csr_events.append(pending_read)
                        r["text"] = f"{name} = {d:#04x}.."
                    elif pending_read and pending_read["name"] == name:
                        pending_read["bytes"][lane] = d
                        val = sum(b << (8*k) for k, b in pending_read["bytes"].items())
                        pending_read["value"] = val
                        r["text"] = f"{name}[{lane}] = {d:#04x} (latch)"
                    else:
                        r["text"] = f"{name}[{lane}] = {d:#04x}"
            elif r["io"] and a >= 0xEFF0:
                n = a & 0xF
                if we:
                    mmu[n], mmu_known[n] = d, True
                    r["text"] = f"MMU[{n}] := ${d:02X}  (CPU ${n << 12:04X}-${(n << 12) | 0xFFF:04X} -> phys ${d << 12:05X})"
                    mmu_log.append((i, n, d))
                else:
                    r["text"] = f"MMU[{n}] = ${d:02X}"
            elif r["io"]:
                r["text"] = f"LOCAL[{a - 0xEF80:#04x}] {':=' if we else '='} {d:#04x}"
            elif a >= 0xFFFA:
                r["text"] = {0xFFFA: "NMI vector lo", 0xFFFB: "NMI vector hi", 0xFFFC: "RESET vector lo", 0xFFFD: "RESET vector hi",
                             0xFFFE: "IRQ/BRK vector lo", 0xFFFF: "IRQ/BRK vector hi"}[a] + f" = ${d:02X}"
            r["mmu"] = list(mmu)
        insns = self.follow(recs)
        stats = {"cycles": len(recs), "io": sum(1 for r in recs if r["io"]), "writes": sum(r["we"] for r in recs),
                 "instructions": len(insns), "irq_cycles": sum(r["irq"] for r in recs)}
        return {"records": recs, "instructions": insns, "console": "".join(chr(c) if (c in (10, 13) or 32 <= c < 127) else "." for _, c in console),
                "csr_events": csr_events, "mmu_log": mmu_log, "stats": stats}

    # Instruction follower ------------------------------------------------------------------------
    def follow(self, recs):
        exact = any(r["sync"] for r in recs)
        insns, hits = self._follow(recs, exact)
        def score(insns, hits):
            # consistent chains score high; an unknown opcode means the alignment is wrong (the trace started inside an instruction)
            ops  = {i["pc"] for i in insns}
            args = {(i["pc"] + k) & 0xFFFF for i in insns for k in range(1, len(i["bytes"]))}
            # ... and so does an address that is an opcode in one place and an operand byte in another
            return hits - 5*sum(1 for i in insns if i["bytes"][0] not in self.table) - 5*len(ops & args)
        if not exact and len(insns) < 3 and len(recs) > 8:
            # No vector read to sync on (the capture starts mid-run): try the first plausible fetch addresses as starting points and
            # keep the one whose instruction chain is the most consistent (most instruction starts found at the predicted address).
            best, best_score, best_start = (insns, hits), score(insns, hits), None
            for start in [i for i, r in enumerate(recs[:48]) if not r["we"] and not r["io"] and r["adr"] < 0xFFFA][:48]:
                trial, h = self._follow(recs, False, start=start, expect=recs[start]["adr"])
                sc = score(trial, h)
                if sc > best_score:
                    best, best_score, best_start = (trial, h), sc, start
            if best_start is not None:
                insns, hits = self._follow(recs, False, start=best_start, expect=recs[best_start]["adr"])
            else:
                insns, hits = self._follow(recs, exact)      # the trials left their marks (role, insn) in the records: redo the first pass
        # annotate records with the instruction text at its opcode cycle
        for n, ins in enumerate(insns):
            recs[ins["first"]]["insn"] = n
            recs[ins["first"]]["text"] = (ins["sym"] + ": " if ins["sym"] else "") + ins["text"]
            for c in ins["cycles"][1:]:
                recs[c].setdefault("in_insn", n)
        return insns

    def _follow(self, recs, exact, start=0, expect=None):
        """Follows the instruction stream from record `start`; `expect` = address of the first opcode (heuristic mode), None = wait for a
        vector read. Returns (instructions, hits): hits = instruction starts found where they were predicted."""
        hits = 0
        for r in recs:
            r.pop("insn", None); r.pop("in_insn", None)
        insns = []
        cur = None
        vec = {}                 # pending vector bytes
        def close():
            nonlocal cur
            if cur is not None:
                cur["text"] = disassemble(self.table, cur["pc"], cur["bytes"])
                cur["sym"] = self.symbol(cur["pc"])
                insns.append(cur)
                cur = None
        def begin(r, exact_flag):
            nonlocal cur
            close()
            ent = self.table.get(r["data"])
            n = op_length(ent[1]) if ent else 1
            cur = {"pc": r["adr"], "bytes": [r["data"]], "need": n, "first": r["i"], "cycles": [r["i"]], "exact": exact_flag,
                   "pulls": 0, "dreads": 0}
            r["role"] = "op"
        def candidates(c):
            ent = self.table.get(c["bytes"][0])
            if ent is None:
                return {c["pc"] + 1}
            op, mode = ent
            pc = c["pc"]
            b = c["bytes"] + [0, 0]
            if mode == "rel" and op != "BRA":
                off = b[1] - 256 if b[1] > 127 else b[1]
                return {(pc + 2) & 0xFFFF, (pc + 2 + off) & 0xFFFF}
            if op == "BRA":
                off = b[1] - 256 if b[1] > 127 else b[1]
                return {(pc + 2 + off) & 0xFFFF}
            if op in ("JMP", "JSR") and mode == "abs":
                return {b[1] | (b[2] << 8)}
            if op in ("RTS", "RTI", "BRK") or (op == "JMP"):
                return None      # unknown successor
            return {(pc + c["need"]) & 0xFFFF}
        for r in recs:
            r["role"] = "data"
        for idx in range(start, len(recs)):
            r = recs[idx]
            a = r["adr"]
            nxt_r = recs[idx + 1] if idx + 1 < len(recs) else None
            # a read repeated at the same address in the next cycle: the first one is the dummy read of an implied-mode instruction
            dummy = nxt_r is not None and not nxt_r["we"] and nxt_r["adr"] == a and not r["we"]
            is_read = not r["we"]
            # vectors: a pair of reads of an interrupt vector syncs the follower to its target
            if is_read and a >= 0xFFFA and not r["io"]:
                vec[a & 1] = r["data"]
                if len(vec) == 2 and (a & 1):
                    close()
                    expect = vec[0] | (vec[1] << 8)
                    vec = {}
                r["role"] = "vec"
                continue
            if exact:
                if r["sync"] and is_read:
                    begin(r, True)
                    continue
                if cur is not None and is_read and len(cur["bytes"]) < cur["need"] and a == cur["pc"] + len(cur["bytes"]):
                    cur["bytes"].append(r["data"]); cur["cycles"].append(r["i"]); r["role"] = "arg"
                    continue
                if cur is not None:
                    cur["cycles"].append(r["i"])
                continue
            # heuristic mode
            if cur is not None and is_read and len(cur["bytes"]) < cur["need"] and a == cur["pc"] + len(cur["bytes"]):
                cur["bytes"].append(r["data"]); cur["cycles"].append(r["i"]); r["role"] = "arg"
                continue
            if is_read and not r["io"] and dummy:
                r["role"] = "dummy"
                if cur is not None:
                    cur["cycles"].append(r["i"])
                continue
            if is_read and not r["io"]:
                if cur is None:
                    if expect is not None and a == expect:
                        begin(r, False); expect = None; hits += 1
                        continue
                else:
                    done = len(cur["bytes"]) >= cur["need"]
                    if done:
                        cands = candidates(cur)
                        if cands is not None:
                            nxt = a in cands
                            # a taken branch reads the fall-through opcode once as a dummy, then fetches the target
                            if nxt and len(cands) == 2 and nxt_r is not None and not nxt_r["we"] and a == (cur["pc"] + 2) & 0xFFFF \
                                    and nxt_r["adr"] in cands and nxt_r["adr"] != a:
                                nxt = False
                                r["role"] = "dummy"
                        else:
                            # successor unknown (RTS/RTI/BRK/JMP indirect): wait for the stack pulls / pointer reads, then the next
                            # read outside zero page, stack and I/O is the new opcode
                            op = self.table[cur["bytes"][0]][0] if cur["bytes"][0] in self.table else ""
                            ready = cur["pulls"] >= {"RTS": 2, "RTI": 3}.get(op, 0) and (op != "JMP" or cur["dreads"] >= 2)
                            nxt = ready and a >= 0x200 and not (0xE800 <= a < 0xF000)
                        if nxt:
                            begin(r, False)
                            if cands is not None:
                                hits += 1
                            continue
            if cur is not None:
                cur["cycles"].append(r["i"])
                if is_read:
                    cur["dreads"] += 1
                    if 0x100 <= a < 0x200:
                        cur["pulls"] += 1
        close()
        return insns, hits
