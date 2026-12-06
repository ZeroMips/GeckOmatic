# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# A small o65 reader for the tests of gkasm / gkld (the layout xa and ldo65 write: 16 bit, byte relocation tables).
# decode(bytes) -> dict with the header, the segment bytes, the undefined labels, the relocation entries (by segment,
# undefined labels by name) and the globals, in a form that compares equal when two files mean the same.

SEGNAMES = {0: "undef", 1: "abs", 2: "text", 3: "data", 4: "bss", 5: "zero"}


def decode(b):
    assert b[0] == 1 and b[1] == 0 and b[2:5] == b"o65", "not an o65 file"
    mode = b[6] | b[7] << 8
    w = [b[8 + 2 * i] | b[9 + 2 * i] << 8 for i in range(9)]
    tbase, tlen, dbase, dlen, bbase, blen, zbase, zlen, stack = w
    pos = 8 + 18
    opts = []
    while b[pos]:
        n = b[pos]
        opts.append(bytes(b[pos + 1:pos + n]))
        pos += n
    pos += 1
    text = bytes(b[pos:pos + tlen]); pos += tlen
    data = bytes(b[pos:pos + dlen]); pos += dlen
    nund = b[pos] | b[pos + 1] << 8; pos += 2
    und = []
    for _ in range(nund):
        e = b.index(0, pos)
        und.append(bytes(b[pos:e]).decode()); pos = e + 1

    def relocs(pos, base):
        addr = base - 1
        out = []
        while True:
            d = b[pos]; pos += 1
            if d == 0:
                break
            if d == 255:
                addr += 254
                continue
            addr += d
            t = b[pos]; pos += 1
            seg = t & 15
            typ = t & 0xe0
            name = None
            if seg == 0:
                name = und[b[pos] | b[pos + 1] << 8]; pos += 2
            extra = None
            if typ == 0x40:
                extra = b[pos]; pos += 1
            out.append((addr, typ, seg, name, extra))
        return out, pos

    rt, pos = relocs(pos, tbase)
    rd, pos = relocs(pos, dbase)
    ng = b[pos] | b[pos + 1] << 8; pos += 2
    glob = {}
    for _ in range(ng):
        e = b.index(0, pos)
        name = bytes(b[pos:e]).decode(); pos = e + 1
        seg = b[pos]; val = b[pos + 1] | b[pos + 2] << 8; pos += 3
        glob[name] = (seg, val)
    assert pos == len(b), "trailing bytes in the o65 file (%d of %d)" % (pos, len(b))
    return {"mode": mode, "bases": (tbase, dbase, bbase, zbase), "lens": (tlen, dlen, blen, zlen), "stack": stack, "opts": opts,
            "text": text, "data": data, "undef": sorted(set(und)), "rt": rt, "rd": rd, "globals": glob}


def normalized(b, drop_globals=False):
    d = decode(b)
    if drop_globals:
        d["globals"] = {}
    return d
