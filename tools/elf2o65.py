#!/usr/bin/env python3
#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# Turns the ELF that llvm-mos links for GeckOS (sdk/gk.ld, linked with --emit-relocs) into an o65 file (third_party/GeckOS-V2/doc/fileformat.html), the relocatable program format of
# lib6502: header, text, data, the undefined references, the relocation tables of text and data (xa's `-R` output has the same structure; tests/test_elf2o65.py compares them).
#
#   segments   text = .text + .rodata (read only), data = .data, bss = .bss + .noinit + .stack (not stored), zero = the zero page up to the highest register or variable used
#   relocation every R_MOS_ADDR16 / _LO / _HI against an address of one of these segments becomes a WORD / LOW / HIGH entry (HIGH carries the low byte of the unrelocated address);
#              R_MOS_ADDR8 (zero page operands: the imaginary registers) becomes LOW against the zero segment, a 16-bit use of a zero page address (`jmp (rc4)`) WORD against it, as xa does;
#              references to the library (`LIB6502 + offset`, an absolute symbol of the linker script) become undefined references, bound by the loader at load time;
#              other absolute symbols (constants such as __bss_size) and branches need no entry.
#   limits     the code must not need initialized zero-page data; 16 bit addresses only (6502).

import argparse
import struct
import sys

SHN_ABS = 0xfff1
SHT_PROGBITS, SHT_RELA, SHT_NOBITS = 1, 4, 8
SHF_WRITE, SHF_ALLOC = 1, 2

R_MOS_NONE, R_MOS_IMM8, R_MOS_ADDR8, R_MOS_ADDR16, R_MOS_ADDR16_LO, R_MOS_ADDR16_HI, R_MOS_PCREL_8 = 0, 1, 2, 3, 4, 5, 6
IGNORED = {R_MOS_NONE, R_MOS_IMM8, R_MOS_PCREL_8}

# o65 relocation type bits and segment ids
T_WORD, T_HIGH, T_LOW = 0x80, 0x40, 0x20
SEG_UNDEF, SEG_ABS, SEG_TEXT, SEG_DATA, SEG_BSS, SEG_ZERO = 0, 1, 2, 3, 4, 5

IMPORTS = ("LIB6502", "OSA2KERNEL")   # symbols of the linker script that stand for the library and the kernel (undefined references, lib6502's loader binds both)


class ConvertError(Exception):
    pass


class Elf:
    def __init__(self, data):
        if data[:4] != b"\x7fELF" or data[4] != 1 or data[5] != 1:
            raise ConvertError("not a 32-bit little endian ELF file")
        (self.e_type, self.e_machine, _, self.e_entry, _, self.e_shoff, _, _, _, _, self.e_shentsize, self.e_shnum, self.e_shstrndx) = struct.unpack_from("<HHIIIIIHHHHHH", data, 16)
        self.data = data
        self.sections = []
        for i in range(self.e_shnum):
            name, typ, flags, addr, off, size, link, info, align, entsize = struct.unpack_from("<IIIIIIIIII", data, self.e_shoff + i * self.e_shentsize)
            self.sections.append(dict(name_off=name, type=typ, flags=flags, addr=addr, off=off, size=size, link=link, info=info, entsize=entsize))
        shstr = self.sections[self.e_shstrndx]
        for s in self.sections:
            s["name"] = self.cstr(shstr["off"] + s["name_off"])
        self.symbols = []
        for s in self.sections:
            if s["type"] == 2:                      # SHT_SYMTAB
                strtab = self.sections[s["link"]]
                for k in range(s["size"] // 16):
                    n, value, size, info, other, shndx = struct.unpack_from("<IIIBBH", data, s["off"] + 16 * k)
                    self.symbols.append(dict(name=self.cstr(strtab["off"] + n), value=value, size=size, shndx=shndx, type=info & 15))
                break

    def cstr(self, off):
        end = self.data.index(b"\0", off)
        return self.data[off:end].decode()

    def contents(self, s):
        return self.data[s["off"]:s["off"] + s["size"]]


def segment_of_section(s):
    if not s["flags"] & SHF_ALLOC:
        return None
    if s["addr"] < 0x100 and s["name"].startswith(".zp"):
        return SEG_ZERO
    if s["type"] == SHT_NOBITS:
        return SEG_BSS
    return SEG_DATA if s["flags"] & SHF_WRITE else SEG_TEXT


def convert(elf_bytes, stack=0):
    elf = Elf(elf_bytes)
    segs = {SEG_TEXT: [], SEG_DATA: [], SEG_BSS: [], SEG_ZERO: []}
    for s in elf.sections:
        seg = segment_of_section(s)
        if seg is not None and s["size"]:
            segs[seg].append(s)
    if any(s["type"] != SHT_NOBITS for s in segs[SEG_ZERO]):
        raise ConvertError("initialized zero-page data cannot be stored in an o65 file")

    def span(lst):
        if not lst:
            return None, 0
        lo, hi = min(s["addr"] for s in lst), max(s["addr"] + s["size"] for s in lst)
        return lo, hi - lo

    def image(lst, base, length):
        img = bytearray(length)
        for s in lst:
            if s["type"] != SHT_NOBITS:
                img[s["addr"] - base:s["addr"] - base + s["size"]] = elf.contents(s)
        return bytes(img)

    tbase, tlen = span(segs[SEG_TEXT])
    dbase, dlen = span(segs[SEG_DATA])
    bbase, blen = span(segs[SEG_BSS])
    if tbase is None:
        raise ConvertError("no code")
    for name, lst in (("text", segs[SEG_TEXT]), ("data", segs[SEG_DATA]), ("bss", segs[SEG_BSS])):
        if lst and sum(s["size"] for s in lst) > span(lst)[1]:
            raise ConvertError(f"{name} sections overlap")
    if dbase is None:
        dbase = tbase + tlen
    if bbase is None:
        bbase = dbase + dlen
    text, data = image(segs[SEG_TEXT], tbase, tlen), image(segs[SEG_DATA], dbase, dlen)

    # relocations: (segment of the location, address, type byte, undefined index or None, low byte or None)
    undef = []
    entries = {SEG_TEXT: [], SEG_DATA: []}
    zmax = max([s["addr"] + s["size"] for s in segs[SEG_ZERO]] + [0])
    loc_seg = {}
    for s in elf.sections:
        if s["type"] == SHT_RELA:
            target = elf.sections[s["info"]]
            seg = segment_of_section(target)
            if seg not in entries:
                continue                              # relocations of sections that are not loaded (debug info, sympart)
            for k in range(s["size"] // 12):
                off, info, addend = struct.unpack_from("<IIi", elf.data, s["off"] + 12 * k)
                typ, symi = info & 255, info >> 8
                if typ in IGNORED:
                    continue
                if typ not in (R_MOS_ADDR8, R_MOS_ADDR16, R_MOS_ADDR16_LO, R_MOS_ADDR16_HI):
                    raise ConvertError(f"relocation type {typ} at {off:#06x} is not supported")
                sym = elf.symbols[symi]
                value = (sym["value"] + addend) & 0xffff
                if sym["name"] in IMPORTS:
                    tseg = SEG_UNDEF
                    if sym["name"] not in undef:
                        undef.append(sym["name"])
                elif sym["shndx"] == SHN_ABS:
                    if sym["name"].startswith("__rc") and sym["name"][4:].isdigit():
                        tseg = SEG_ZERO                   # an imaginary register: a zero page address, whatever instruction form refers to it (zp operand, `jmp (rc)`, `lda #<rc`)
                    else:
                        continue                          # an absolute constant: nothing to relocate
                else:
                    tseg = segment_of_section(elf.sections[sym["shndx"]])
                    if tseg is None:
                        raise ConvertError(f"relocation at {off:#06x} refers to {sym['name']}, which is not in a loaded section")
                if tseg == SEG_ZERO:
                    zmax = max(zmax, value + 1)
                    if typ == R_MOS_ADDR16_HI:
                        continue                          # the high byte of a zero page address is 0, whatever the zero segment moves to
                if typ == R_MOS_ADDR8:
                    if tseg != SEG_ZERO:
                        raise ConvertError(f"8-bit address of {sym['name']} (not zero page) at {off:#06x}")
                    tbyte = T_LOW | SEG_ZERO
                else:
                    tbyte = {R_MOS_ADDR16: T_WORD, R_MOS_ADDR16_LO: T_LOW, R_MOS_ADDR16_HI: T_HIGH}[typ] | tseg
                idx = undef.index(sym["name"]) if tseg == SEG_UNDEF else None
                low = value & 0xff if typ == R_MOS_ADDR16_HI else None
                entries[seg].append((off, tbyte, idx, low))

    def table(seg, base):
        out, prev = bytearray(), base - 1
        for off, tbyte, idx, low in sorted(entries[seg]):
            delta = off - prev
            while delta > 254:
                out.append(255)
                delta -= 254
            out.append(delta)
            out.append(tbyte)
            if idx is not None:
                out += struct.pack("<H", idx)
            if low is not None:
                out.append(low)
            prev = off
        out.append(0)
        return bytes(out)

    zbase, zlen = 0, zmax
    out = bytearray()
    out += b"\x01\x00o65\x00" + struct.pack("<H", 0)                        # marker, magic, version, mode: 16 bit, byte relocation, 6502
    out += struct.pack("<HHHHHHHHH", tbase, tlen, dbase, dlen, bbase, blen, zbase, zlen, stack)
    out += b"\x00"                                                         # no header options
    out += text + data
    out += struct.pack("<H", len(undef)) + b"".join(n.encode() + b"\0" for n in undef)
    out += table(SEG_TEXT, tbase) + table(SEG_DATA, dbase)
    out += struct.pack("<H", 0)                                            # no exported globals
    return bytes(out), dict(tbase=tbase, tlen=tlen, dbase=dbase, dlen=dlen, bbase=bbase, blen=blen, zbase=zbase, zlen=zlen, undefined=undef,
                            text_relocs=len(entries[SEG_TEXT]), data_relocs=len(entries[SEG_DATA]))


def decode(o65):
    """Parses an o65 file (as made here or by xa): header fields, segments, undefined list and the relocation entries as (segment offset, type byte, index or None, low byte or None, extra)."""
    if o65[:6] != b"\x01\x00o65\x00":
        raise ConvertError("not an o65 file")
    mode, = struct.unpack_from("<H", o65, 6)
    if mode & 0x2000:
        raise ConvertError("32-bit o65 files are not supported")
    tbase, tlen, dbase, dlen, bbase, blen, zbase, zlen, stack = struct.unpack_from("<HHHHHHHHH", o65, 8)
    pos = 26
    while o65[pos]:
        pos += o65[pos]
    pos += 1
    text, data = o65[pos:pos + tlen], o65[pos + tlen:pos + tlen + dlen]
    pos += tlen + dlen
    n, = struct.unpack_from("<H", o65, pos)
    pos += 2
    undef = []
    for _ in range(n):
        end = o65.index(b"\0", pos)
        undef.append(o65[pos:end].decode())
        pos = end + 1

    def reloc(pos, base):
        out, addr = [], base - 1
        while True:
            d = o65[pos]
            pos += 1
            if d == 0:
                return out, pos
            if d == 255:
                addr += 254
                continue
            addr += d
            tbyte = o65[pos]
            pos += 1
            idx = low = None
            if tbyte & 7 == SEG_UNDEF:
                idx, = struct.unpack_from("<H", o65, pos)
                pos += 2
            if tbyte & 0xe0 == T_HIGH:
                low = o65[pos]
                pos += 1
            out.append((addr - base, tbyte, idx, low))

    trel, pos = reloc(pos, tbase)
    drel, pos = reloc(pos, dbase)
    return dict(mode=mode, tbase=tbase, tlen=tlen, dbase=dbase, dlen=dlen, bbase=bbase, blen=blen, zbase=zbase, zlen=zlen, stack=stack, text=text, data=data,
                undefined=undef, text_relocs=trel, data_relocs=drel)


def main():
    ap = argparse.ArgumentParser(description="ELF (llvm-mos, sdk/gk.ld, --emit-relocs) to o65 for GeckOS.")
    ap.add_argument("elf")
    ap.add_argument("-o", "--output", required=True)
    ap.add_argument("--stack", type=int, default=0, help="minimum hardware stack size for the header (0: unknown)")
    args = ap.parse_args()
    try:
        out, info = convert(open(args.elf, "rb").read(), args.stack)
    except ConvertError as e:
        sys.exit(f"elf2o65: {e}")
    open(args.output, "wb").write(out)
    print("%s: text %d, data %d, bss %d bytes, zero page %d bytes, %d relocations, imports %s" % (
        args.output, info["tlen"], info["dlen"], info["blen"], info["zlen"], info["text_relocs"] + info["data_relocs"], ",".join(info["undefined"]) or "-"))


if __name__ == "__main__":
    main()
