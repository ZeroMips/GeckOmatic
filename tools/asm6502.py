#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# Minimal 6502 assembler for test firmware (a handful of opcodes, labels, org). Real code is built with xa65.

import struct

OPS = {
    # name: {mode: opcode}
    "lda": {"imm": 0xA9, "abs": 0xAD, "absx": 0xBD},
    "ldx": {"imm": 0xA2, "abs": 0xAE},
    "ldy": {"imm": 0xA0, "abs": 0xAC},
    "sta": {"abs": 0x8D, "absx": 0x9D},
    "stx": {"abs": 0x8E},
    "sty": {"abs": 0x8C},
    "jmp": {"abs": 0x4C},
    "jsr": {"abs": 0x20},
    "cmp": {"imm": 0xC9, "abs": 0xCD},
    "cpx": {"imm": 0xE0},
    "adc": {"imm": 0x69},
    "and": {"imm": 0x29},
    "inc": {"abs": 0xEE},
    "dec": {"abs": 0xCE},
    "bne": {"rel": 0xD0}, "beq": {"rel": 0xF0}, "bcc": {"rel": 0x90}, "bcs": {"rel": 0xB0},
    "bpl": {"rel": 0x10}, "bmi": {"rel": 0x30},
    "inx": {"imp": 0xE8}, "iny": {"imp": 0xC8}, "dex": {"imp": 0xCA}, "dey": {"imp": 0x88},
    "tax": {"imp": 0xAA}, "txs": {"imp": 0x9A}, "tsx": {"imp": 0xBA}, "cld": {"imp": 0xD8}, "tay": {"imp": 0xA8}, "txa": {"imp": 0x8A}, "tya": {"imp": 0x98},
    "clc": {"imp": 0x18}, "sec": {"imp": 0x38}, "sei": {"imp": 0x78}, "cli": {"imp": 0x58},
    "rts": {"imp": 0x60}, "rti": {"imp": 0x40}, "nop": {"imp": 0xEA},
    "pha": {"imp": 0x48}, "pla": {"imp": 0x68}, "lsr": {"imp": 0x4A},
}

class Asm:
    """Usage: a = Asm(); a.org(0xF000); a.label("start"); a.op("lda", 0x10, "imm"); a.op("jmp", "start"); img = a.image()"""
    def __init__(self, size=0x10000, base=0x0000):
        self.mem    = bytearray(size)
        self.base   = base
        self.pc     = base
        self.labels = {}
        self.fixups = []  # (kind, at, label, instruction_end)

    def org(self, pc):
        self.pc = pc

    def label(self, name):
        assert name not in self.labels, name
        self.labels[name] = self.pc

    def byte(self, *values):
        for v in values:
            self.mem[self.pc - self.base] = v & 0xFF
            self.pc += 1

    def ascii(self, text, zero=True):
        self.byte(*text.encode(), *([0] if zero else []))

    def word(self, value_or_label):
        if isinstance(value_or_label, str):
            self.fixups.append(("abs", self.pc, value_or_label, None))
            self.pc += 2
        else:
            self.byte(value_or_label, value_or_label >> 8)

    def op(self, name, operand=None, mode=None):
        modes = OPS[name]
        if mode is None:
            mode = "imp" if operand is None else ("rel" if "rel" in modes else "abs")
        self.byte(modes[mode])
        if mode == "imp":
            return
        if mode == "imm":
            self.byte(operand)
        elif mode == "rel":
            self.fixups.append(("rel", self.pc, operand, self.pc + 1))
            self.pc += 1
        else:  # abs, absx: operand is an address or a label
            if isinstance(operand, str):
                self.fixups.append(("abs", self.pc, operand, None))
                self.pc += 2
            else:
                self.byte(operand, operand >> 8)

    def image(self):
        for kind, at, label, end in self.fixups:
            target = self.labels[label]
            if kind == "abs":
                self.mem[at - self.base:at - self.base + 2] = struct.pack("<H", target)
            else:
                off = target - end
                assert -128 <= off <= 127, f"branch to {label} out of range ({off})"
                self.mem[at - self.base] = off & 0xFF
        self.fixups = []
        return bytes(self.mem)

def to_words(image, endian="little"):
    """32-bit words for LiteX RAM contents (little-endian lanes, as the bridge uses)."""
    image = bytes(image) + b"\x00" * (-len(image) % 4)
    return [int.from_bytes(image[i:i + 4], endian) for i in range(0, len(image), 4)]
