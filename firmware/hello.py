#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# Hello-world for the 6502 over the LiteX UART (milestone 5a), built with tools/asm6502.py.
# Reset vector -> $F000. The UART is CSR slot 0 at $E800; LiteX CSRs are 32 bits wide, so a write is two stores:
# the data byte to byte 0, then any byte to byte 3, which commits the word (see gateware/csr_window.py).

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "tools"))

from asm6502 import Asm

IO_BASE = 0xE800
UART    = IO_BASE + 0 * 0x80          # slot 0
RXTX    = UART + 0x00                 # uart_rxtx
TXFULL  = UART + 0x04                 # uart_txfull

def build(message="Hello from the 6502\r\n"):
    a = Asm()                          # 64 KB image of the physical blocks $00-$0F (identity map)
    a.org(0xF000)
    a.label("start")
    a.op("ldx", 0, "imm")
    a.label("next")
    a.op("lda", "msg", "absx")
    a.op("beq", "done")
    a.op("tay")
    a.label("wait")
    a.op("lda", TXFULL, "abs")
    a.op("bne", "wait")
    a.op("tya")
    a.op("sta", RXTX + 0, "abs")       # data into the write latch
    a.op("sta", RXTX + 3, "abs")       # byte 3 commits the 32-bit CSR write
    a.op("inx")
    a.op("jmp", "next")
    a.label("done")
    a.op("jmp", "done")
    a.org(0xF100)
    a.label("msg")
    a.ascii(message)
    a.org(0xFFFA)
    a.word(0xF000)                     # NMI
    a.word("start")                    # RESET
    a.word(0xF000)                     # IRQ/BRK
    return a.image()

if __name__ == "__main__":
    img = build()
    print(f"{len(img)} bytes, reset vector -> ${img[0xFFFD]:02X}{img[0xFFFC]:02X}")
