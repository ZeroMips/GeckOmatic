#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# Self-test of the bridge as seen by the 6502, over the UART (simulation, later hardware):
#   T1 BRAM write/read                       T2 MMU remap into main RAM (DDR3 in hardware), MMU register readback
#   T3 32-bit CSR latch (ctrl_scratch)       T4 SPI flash window (read only, "FLSH" at its start)
# Prints "T1 ok" ... "SELFTEST PASS", or "FAIL <n>" and stops.

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "tools"))

from asm6502 import Asm

IO_BASE = 0xE800
def slot(n): return IO_BASE + n * 0x80
RXTX     = slot(0) + 0x00      # uart_rxtx
TXFULL   = slot(0) + 0x04      # uart_txfull
SCRATCH  = slot(7) + 0x04      # ctrl_scratch (reset value 0x12345678)
MMU      = 0xEFF0

FLASH_TEXT = b"FLSH"

def flash_image():
    return FLASH_TEXT

def build():
    a = Asm()
    a.org(0xF000)
    a.label("start")
    a.op("cld")
    a.op("ldx", 0xFF, "imm")
    a.op("txs")                        # the core does not initialize S

    def putc(ch):
        a.op("lda", ord(ch), "imm")
        a.op("jsr", "putc")

    def say(text):
        for ch in text:
            putc(ch)

    n = [0]
    def check(value, fail_n):
        n[0] += 1
        skip = f"skip{n[0]}"
        a.op("cmp", value, "imm")
        a.op("beq", skip)
        a.op("jmp", f"fail{fail_n}")
        a.label(skip)

    # T1: BRAM
    a.op("lda", 0x5A, "imm"); a.op("sta", 0x0300, "abs")
    a.op("lda", 0x00, "imm"); a.op("lda", 0x0300, "abs")
    check(0x5A, 1)
    say("T1 ok\r\n")

    # T2: MMU remap CPU block 5 ($5000-$5FFF) to physical blocks $20 and $21 (main RAM) and back.
    a.op("lda", 0x20, "imm"); a.op("sta", MMU + 5, "abs")
    a.op("lda", 0xA5, "imm"); a.op("sta", 0x5000, "abs")
    a.op("lda", 0x21, "imm"); a.op("sta", MMU + 5, "abs")
    a.op("lda", 0x3C, "imm"); a.op("sta", 0x5000, "abs")
    a.op("lda", MMU + 5, "abs")
    check(0x21, 2)                      # MMU register readback
    a.op("lda", 0x20, "imm"); a.op("sta", MMU + 5, "abs")
    a.op("lda", 0x5000, "abs")
    check(0xA5, 2)                      # block $20 kept its own data
    a.op("lda", 0x21, "imm"); a.op("sta", MMU + 5, "abs")
    a.op("lda", 0x5000, "abs")
    check(0x3C, 2)
    a.op("lda", 0x05, "imm"); a.op("sta", MMU + 5, "abs")   # back to identity
    say("T2 ok\r\n")

    # T3: 32-bit CSR latch. Read byte 0 first (one bus read), the other bytes come from the latch.
    for i, expected in enumerate((0x78, 0x56, 0x34, 0x12)):
        a.op("lda", SCRATCH + i, "abs")
        check(expected, 3)
    # Write 0xA1B2C3D4: bytes 0-2 into the latch, byte 3 commits.
    for i, v in enumerate((0xD4, 0xC3, 0xB2, 0xA1)):
        a.op("lda", v, "imm"); a.op("sta", SCRATCH + i, "abs")
    for i, expected in enumerate((0xD4, 0xC3, 0xB2, 0xA1)):
        a.op("lda", SCRATCH + i, "abs")
        check(expected, 3)
    say("T3 ok\r\n")

    # T4: flash window: physical block $F0 at CPU block 6 ($6000), read "FLSH".
    a.op("lda", 0xF0, "imm"); a.op("sta", MMU + 6, "abs")
    for i, ch in enumerate(FLASH_TEXT):
        a.op("lda", 0x6000 + i, "abs")
        check(ch, 4)
    a.op("lda", 0x06, "imm"); a.op("sta", MMU + 6, "abs")
    say("T4 ok\r\n")

    say("SELFTEST PASS\r\n")
    a.label("halt"); a.op("jmp", "halt")

    for fail_n in (1, 2, 3, 4):
        a.label(f"fail{fail_n}")
        say(f"FAIL {fail_n}\r\n")
        a.op("jmp", "halt")

    # putc: A = character.
    a.label("putc")
    a.op("tay")
    a.label("putc_wait")
    a.op("lda", TXFULL, "abs")
    a.op("bne", "putc_wait")
    a.op("tya")
    a.op("sta", RXTX + 0, "abs")
    a.op("sta", RXTX + 3, "abs")
    a.op("rts")

    assert a.pc < 0xFFFA, hex(a.pc)
    a.org(0xFFFA)
    a.word(0xF000)
    a.word("start")
    a.word(0xF000)
    return a.image()

if __name__ == "__main__":
    img = build()
    print(f"{len(img)} bytes")
