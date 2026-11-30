#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# Test firmware for the reboot CSR (cpu_ctrl_reboot, CSR slot 3): prints "R" on the UART, waits a little and asks for a reboot; the 6502 then starts again from the reset vector, so the output is a series of
# "R". Reset vector -> $F000. Built with tools/asm6502.py (LiteX CSRs are 32 bits wide: byte 0 first, byte 3 commits).

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "tools"))

from asm6502 import Asm

UART_RXTX, UART_TXFULL = 0xE800, 0xE804
CPU_CTRL_REBOOT = 0xE800 + 3 * 0x80 + 0x0C      # csr.csv: cpu_ctrl_reboot at CSR page 3 + 0x0c

def build():
    a = Asm()
    a.org(0xF000)
    a.label("start")
    a.label("wait")
    a.op("ldy", UART_TXFULL, "abs")
    a.op("bne", "wait")
    a.op("lda", ord("R"), "imm")
    a.op("sta", UART_RXTX, "abs")
    a.op("sta", UART_RXTX + 3, "abs")
    a.op("ldx", 0, "imm")                       # a short delay so that the character leaves
    a.label("d1")
    a.op("ldy", 0, "imm")
    a.label("d2")
    a.op("dey")
    a.op("bne", "d2")
    a.op("dex")
    a.op("bne", "d1")
    a.op("lda", 1, "imm")
    a.op("sta", CPU_CTRL_REBOOT, "abs")
    a.op("sta", CPU_CTRL_REBOOT + 3, "abs")
    a.label("hang")
    a.op("jmp", "hang")
    a.org(0xFFFC)
    a.word("start")
    return a.image()
