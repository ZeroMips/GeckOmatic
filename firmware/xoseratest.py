#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# Xosera self-test as seen by the 6502 (simulation with --with-xosera, later hardware), over the UART. The Xosera host registers are at
# $EFA0: register n at +2n (high byte) and +2n+1 (low byte), the layout of the xoboing demo (third_party/xosera 502393a).
#   T1 VRAM: write three words through XM_WR_ADDR/XM_DATA (auto increment), read them back through XM_RD_ADDR/XM_DATA
#   T2 XR memory: colour memory A through XM_XR_ADDR/XM_XR_DATA
#   T3 the vertical blank flag of XR_SCANLINE goes high and low again (the video timing runs)
#   T4 the vertical blank interrupt (bit 3 of the XM_SYS_CTRL mask) raises IRQ source 3 (gateware/geckos6502.py XOSERA_IRQ), a write of
#      the bit to XM_TIMER clears it; then as a real IRQ: the handler acknowledges and counts, three of them arrive
# Prints "T1 ok" ... "XOSERA PASS", or "FAIL <n>" and stops.

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "tools"))

from asm6502 import Asm

XOSERA   = 0xEFA0
XM_XR_ADDR, XM_XR_DATA, XM_RD_INCR, XM_RD_ADDR, XM_WR_INCR, XM_WR_ADDR, XM_DATA, XM_DATA_2, XM_SYS_CTRL, XM_TIMER = 0, 1, 2, 3, 4, 5, 6, 7, 8, 9
XR_COLOR_A_ADDR = 0x8000
XR_SCANLINE     = 0x08
RXTX     = 0xE800
TXFULL   = 0xE804
COUNT    = 0x0300       # 16-bit loop counter in BRAM
IRQS     = 0x0304       # interrupts taken by the handler (COUNT is up to 3 bytes)
IRQ_PENDING = 0xE900    # irq_ctrl (CSR page 2): pending (live level of the sources), mask at +4
IRQ_MASK    = 0xE904
VBLANK_BIT  = 0x08      # Xosera interrupt 3 = vertical blank; IRQ source 3 = bit 3 as well

def build():
    a = Asm()
    a.org(0xF000)
    a.label("start")
    a.op("cld")
    a.op("ldx", 0xFF, "imm")
    a.op("txs")

    def say(text):
        for ch in text:
            a.op("lda", ord(ch), "imm")
            a.op("jsr", "putc")

    n = [0]
    def check(value, fail_n):
        n[0] += 1
        skip = f"skip{n[0]}"
        a.op("cmp", value, "imm")
        a.op("beq", skip)
        a.op("jmp", f"fail{fail_n}")
        a.label(skip)

    def wr16(reg, value):            # high byte first, the low byte commits the register
        a.op("lda", (value >> 8) & 0xFF, "imm"); a.op("sta", XOSERA + 2*reg, "abs")
        a.op("lda", value & 0xFF, "imm");        a.op("sta", XOSERA + 2*reg + 1, "abs")

    def rd_expect(reg, value, fail_n):   # high byte first (no side effect), then the low byte
        a.op("lda", XOSERA + 2*reg, "abs");     check((value >> 8) & 0xFF, fail_n)
        a.op("lda", XOSERA + 2*reg + 1, "abs"); check(value & 0xFF, fail_n)

    def show(reg):                   # diagnostic: print the 16-bit register as "<reg>=hhhh " (high byte first)
        say(f"R{reg:X}=")
        a.op("lda", XOSERA + 2*reg, "abs");     a.op("jsr", "puthex")
        a.op("lda", XOSERA + 2*reg + 1, "abs"); a.op("jsr", "puthex")
        say(" ")

    # T0: plain register readback (the host bus itself).
    wr16(XM_WR_ADDR, 0x1234)
    rd_expect(XM_WR_ADDR, 0x1234, 1)
    say("T0 ok\r\n")

    # T1: VRAM through the data ports.
    words = (0x1234, 0x5678, 0x9ABC)
    wr16(XM_WR_INCR, 1)
    wr16(XM_WR_ADDR, 0x0100)
    for w in words:
        wr16(XM_DATA, w)
    show(XM_WR_ADDR)                 # expect 0103
    wr16(XM_RD_INCR, 1)
    wr16(XM_RD_ADDR, 0x0100)
    show(XM_DATA)                    # expect 1234
    show(XM_SYS_CTRL)
    a.op("jsr", "delay")
    show(XM_DATA)                    # the pre-read has had time now
    show(XM_RD_ADDR)
    wr16(XM_RD_ADDR, 0x0100)
    for w in words:
        rd_expect(XM_DATA, w, 1)
    say("T1 ok\r\n")

    # T2: colour memory A (XR $8000-$80FF), two words written with the auto-incrementing XM_XR_ADDR, read back.
    wr16(XM_XR_ADDR, XR_COLOR_A_ADDR + 3)
    wr16(XM_XR_DATA, 0x0ABC)
    wr16(XM_XR_DATA, 0x0123)
    wr16(XM_XR_ADDR, XR_COLOR_A_ADDR + 3)
    rd_expect(XM_XR_DATA, 0x0ABC, 2)
    wr16(XM_XR_ADDR, XR_COLOR_A_ADDR + 4)
    rd_expect(XM_XR_DATA, 0x0123, 2)
    say("T2 ok\r\n")

    # T3: wait for the vertical blank flag (XR_SCANLINE bit 15) to rise and fall, with a 16-bit timeout each.
    for want, name in ((0x80, "blank"), (0x00, "visible")):
        a.op("lda", 0, "imm"); a.op("sta", COUNT, "abs"); a.op("sta", COUNT + 1, "abs")
        loop = f"wait_{name}"
        a.label(loop)
        wr16(XM_XR_ADDR, XR_SCANLINE)
        a.op("lda", XOSERA + 2*XM_XR_DATA, "abs")
        a.op("and", 0x80, "imm")
        a.op("cmp", want, "imm")
        a.op("beq", f"{loop}_done")
        a.op("inc", COUNT, "abs")
        a.op("bne", loop)
        a.op("inc", COUNT + 1, "abs")
        a.op("lda", COUNT + 1, "abs")
        a.op("cmp", 0x80, "imm")             # 32K iterations
        a.op("bne", loop)
        a.op("jmp", "fail3")
        a.label(f"{loop}_done")
    say("T3 ok\r\n")

    # T4: the interrupt. Without the mask nothing is pending; with it the vertical blank sets IRQ source 3 until XM_TIMER clears it.
    def wait_pending(want, name, fail_n):
        a.op("lda", 0, "imm"); a.op("sta", COUNT, "abs"); a.op("sta", COUNT + 1, "abs")
        loop = f"irqwait_{name}"
        a.label(loop)
        a.op("lda", IRQ_PENDING, "abs")
        a.op("and", VBLANK_BIT, "imm")
        a.op("cmp", want, "imm")
        a.op("beq", f"{loop}_done")
        a.op("inc", COUNT, "abs")
        a.op("bne", loop)
        a.op("inc", COUNT + 1, "abs")
        a.op("lda", COUNT + 1, "abs")
        a.op("cmp", 0x80, "imm")
        a.op("bne", loop)
        a.op("jmp", f"fail{fail_n}")
        a.label(f"{loop}_done")
    a.op("lda", IRQ_PENDING, "abs"); a.op("and", VBLANK_BIT, "imm"); check(0, 4)     # mask off: not pending
    a.op("lda", VBLANK_BIT, "imm"); a.op("sta", XOSERA + 2*XM_SYS_CTRL, "abs")       # high byte of XM_SYS_CTRL: interrupt mask (bit 7 would reconfigure)
    wait_pending(VBLANK_BIT, "set", 4)
    a.op("lda", VBLANK_BIT, "imm"); a.op("sta", XOSERA + 2*XM_TIMER + 1, "abs")      # acknowledge
    wait_pending(0, "clear", 4)
    say("T4 level ok\r\n")
    a.op("lda", 0, "imm"); a.op("sta", IRQS, "abs")
    a.op("lda", VBLANK_BIT, "imm"); a.op("sta", IRQ_MASK, "abs"); a.op("sta", IRQ_MASK + 3, "abs")
    a.op("cli")
    a.op("lda", 0, "imm"); a.op("sta", COUNT, "abs"); a.op("sta", COUNT + 1, "abs"); a.op("sta", COUNT + 2, "abs")
    a.label("irq_count")
    a.op("lda", IRQS, "abs")
    a.op("cmp", 3, "imm")
    a.op("bcs", "irq_count_done")
    a.op("inc", COUNT, "abs")
    a.op("bne", "irq_count")
    a.op("inc", COUNT + 1, "abs")
    a.op("bne", "irq_count")
    a.op("inc", COUNT + 2, "abs")            # 8 x 64K iterations: about 20 frames of the simulation (25 ms each)
    a.op("lda", COUNT + 2, "abs")
    a.op("cmp", 8, "imm")
    a.op("bne", "irq_count")
    a.op("jmp", "fail4")
    a.label("irq_count_done")
    a.op("sei")
    a.op("lda", 0, "imm"); a.op("sta", IRQ_MASK, "abs"); a.op("sta", IRQ_MASK + 3, "abs")
    say("T4 ok\r\n")

    say("XOSERA PASS\r\n")
    a.label("halt"); a.op("jmp", "halt")

    a.label("isr")                   # vertical blank: acknowledge at Xosera, count
    a.op("pha")
    a.op("lda", VBLANK_BIT, "imm"); a.op("sta", XOSERA + 2*XM_TIMER + 1, "abs")
    a.op("inc", IRQS, "abs")
    a.op("pla")
    a.op("rti")

    for fail_n in (1, 2, 3, 4):
        a.label(f"fail{fail_n}")
        say(f"FAIL {fail_n}\r\n")
        a.op("jmp", "halt")

    a.label("delay")                 # ~2K loop iterations
    a.op("lda", 0, "imm"); a.op("sta", COUNT, "abs"); a.op("sta", COUNT + 1, "abs")
    a.label("delay_loop")
    a.op("inc", COUNT, "abs")
    a.op("bne", "delay_loop")
    a.op("inc", COUNT + 1, "abs")
    a.op("lda", COUNT + 1, "abs")
    a.op("cmp", 8, "imm")
    a.op("bne", "delay_loop")
    a.op("rts")

    a.label("puthex")                # A = byte -> two hex digits
    a.op("pha")
    for _ in range(4):
        a.op("lsr")
    a.op("jsr", "nib")
    a.op("pla")
    a.op("and", 0x0F, "imm")
    a.label("nib")
    a.op("cmp", 10, "imm")
    a.op("bcc", "nib_dec")
    a.op("adc", 6, "imm")
    a.label("nib_dec")
    a.op("adc", ord("0"), "imm")
    a.op("jmp", "putc")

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
    a.word("isr")
    return a.image()

if __name__ == "__main__":
    img = build()
    print(f"{len(img)} bytes")
