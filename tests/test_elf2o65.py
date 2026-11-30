#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# tools/elf2o65.py: small programs assembled with llvm-mos (sdk/gk.ld) are converted and their relocation tables are checked; one program is also assembled with xa65 and the tables are compared.

import os
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.join(ROOT, "tools"))

import elf2o65 as e

CLANG = os.path.join(ROOT, "deps", "llvm-mos-sdk", "llvm-mos", "bin", "mos-common-clang")
HAVE_SDK = os.path.exists(CLANG)

# the same program as XA_SRC below
LLVM_SRC = '''
        .include "imag.inc"
        .section .init.000,"ax",@progbits
        .global _start
_start:
        sta     __rc4
        sty     __rc5
        lda     #<msg
        ldy     #>msg
        jsr     LIB6502+9
        lda     #>(LIB6502+300)
        sta     __rc6
        lda     tbl,x
        sta     var
        jmp     _start
        jmp     (__rc4)
        lda     #<__rc4
        rts
        .section .data,"aw",@progbits
msg:    .asciz  "hi"
ptr:    .word   msg, tbl
tbl:    .byte   1,2,3
        .section .bss,"aw",@nobits
var:    .space  1
buf:    .space  10
'''

XA_SRC = '''
main	.(
	.zero
zv	.word 0
zw	.byt 0
	.text
	sta zv
	sty zv+1
	lda #<msg
	ldy #>msg
	jsr LIB6502+9
	lda #>LIB6502+300
	sta zw
	lda tbl,x
	sta var
	jmp main
	jmp (zv)
	lda #<zv
	rts
	.data
msg	.asc "hi",0
ptr	.word msg, tbl
tbl	.byt 1,2,3
	.bss
var	.byt 0
buf	.dsb 10
	.text
	.)
'''


def build_elf(d, source):
    src = os.path.join(d, "t.s")
    open(src, "w").write(source)
    elf = os.path.join(d, "t.elf")
    r = subprocess.run([CLANG, "-mcpu=mos6502", "-nostartfiles", "-nostdlib", "-T", os.path.join(ROOT, "sdk", "gk.ld"), "-Wl,--emit-relocs", src, "-o", elf], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr[-1500:]
    return elf


@unittest.skipUnless(HAVE_SDK, "llvm-mos SDK not installed")
class TestConvert(unittest.TestCase):
    def convert(self, source):
        with tempfile.TemporaryDirectory() as d:
            out, info = e.convert(open(build_elf(d, source), "rb").read())
        return e.decode(out), info

    def test_zero_page_references_in_every_form(self):
        o, info = self.convert(LLVM_SRC)
        types = {off: t for off, t, _, _ in o["text_relocs"]}
        self.assertEqual(types[1], 0x25)          # sta rc4: zero page operand, LOW | zero
        self.assertEqual(types[3], 0x25)
        self.assertEqual(types[5], 0x23)          # lda #<msg
        self.assertIn(0x85, types.values())       # jmp (rc4): a 16-bit use of a zero page address is WORD | zero (what xa does; it was missing and broke jump tables)
        self.assertEqual(o["undefined"], ["LIB6502"])
        self.assertGreaterEqual(o["zlen"], 7)

    def test_data_pointers_are_in_the_data_table(self):
        o, _ = self.convert(LLVM_SRC)
        self.assertEqual([t for _, t, _, _ in o["data_relocs"]], [0x83, 0x83])      # ptr: .word msg, tbl
        self.assertEqual([off for off, _, _, _ in o["data_relocs"]], [3, 5])

    @unittest.skipUnless(shutil.which("xa"), "xa65 not installed")
    def test_same_relocation_table_as_xa(self):
        with tempfile.TemporaryDirectory() as d:
            src = os.path.join(d, "t.a65")
            open(src, "w").write(XA_SRC)
            ref = os.path.join(d, "t")
            subprocess.run(["xa", "-R", "-LLIB6502", src, "-o", ref], check=True, capture_output=True)
            x = e.decode(open(ref, "rb").read())
        o, _ = self.convert(LLVM_SRC)
        strip = lambda rel: [(off, t, idx) for off, t, idx, _ in rel]            # the low byte of a HIGH entry depends on where the segments sit
        self.assertEqual(strip(o["text_relocs"]), strip(x["text_relocs"]))
        self.assertEqual(strip(o["data_relocs"]), strip(x["data_relocs"]))
        self.assertEqual(o["undefined"], x["undefined"])
        self.assertEqual((o["tlen"], o["dlen"]), (x["tlen"], x["dlen"]))
        self.assertGreaterEqual(o["blen"], x["blen"] + 1024)                    # our bss also holds the 1 KB soft stack of C programs

    def test_initialized_zero_page_data_is_refused(self):
        src = LLVM_SRC.replace("        rts\n", "        lda     zd\n        rts\n", 1) + '\n        .zeropage zd\n        .section .zp.data,"awz",@progbits\n        .global zd\nzd:     .byte 1\n'
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "t.s")
            open(path, "w").write(src)
            r = subprocess.run([CLANG, "-mcpu=mos6502", "-nostartfiles", "-nostdlib", "-T", os.path.join(ROOT, "sdk", "gk.ld"), "-Wl,--emit-relocs", path, "-o", os.path.join(d, "t.elf")],
                               capture_output=True, text=True)
            self.assertNotEqual(r.returncode, 0)
            self.assertIn("initialized zero-page data", r.stderr + r.stdout)


class TestEncoding(unittest.TestCase):
    def test_long_gaps_use_the_255_escape(self):
        # decode() is the inverse of the table writer: check it on a hand made table (a gap of 600 bytes = 255, 255, 92)
        base = 0x1000
        blob = bytearray(b"\x01\x00o65\x00" + b"\x00\x00")
        import struct
        blob += struct.pack("<HHHHHHHHH", base, 700, base + 700, 0, base + 700, 0, 0, 0, 0) + b"\x00"
        blob += bytes(700) + struct.pack("<H", 0)
        blob += bytes([255, 255, 92 + 0, 0x82, 0]) + bytes([0]) + struct.pack("<H", 0)
        o = e.decode(bytes(blob))
        self.assertEqual(o["text_relocs"], [(254 + 254 + 92 - 1, 0x82, None, None)])


if __name__ == "__main__":
    unittest.main()
