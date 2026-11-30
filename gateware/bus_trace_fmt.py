#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# Record format of the 6502 bus trace buffer (gateware/bus_trace.py) and its decoding on the host (tools/busdecode.py). Pure
# Python, no Migen, so that the host tools can import it. One record per 6502 bus cycle, three 32-bit words, stored at
# word index 3*r .. 3*r+2 of the trace memory (little-endian words):
#
#   word 0  timestamp   sys clock counter when the cycle completed (32 bit, wraps)
#   word 1  [15:0]  adr      CPU address
#           [23:16] data     data written by the CPU (write) or read data returned to the CPU (read)
#           [24] we          1 = write cycle
#           [25] sync        opcode fetch (SYNC pin of the real W65C02S; the soft core has none: always 0)
#           [26] irq         IRQ line (level) at the end of the cycle
#           [27] nmi         NMI line
#           [28] rst         CPU in reset
#           [29] io          the address is in the I/O window $E800-$EFFF (CSR slots, local registers, MMU): `phys` is not valid
#   word 2  [19:0]  phys     20-bit physical address (MMU output), valid when io = 0
#           [27:20] dt       sys clocks since the previous record (saturates at 255)
#           [31:28] reserved (0)

WORDS_PER_RECORD = 3

# word 1 flag bit positions (also the order of the flags_mask/flags_value trigger fields: bit n of the flags value)
F_WE, F_SYNC, F_IRQ, F_NMI, F_RST, F_IO = range(6)
FLAG_NAMES = ("we", "sync", "irq", "nmi", "rst", "io")

# Trigger states (bustrace status register, bits 1:0)
S_IDLE, S_ARMED, S_POST, S_DONE = range(4)
STATE_NAMES = ("idle", "armed", "post-trigger", "done")

# Write enable filter of the trigger (bustrace trigger_we)
WE_ANY, WE_READ, WE_WRITE = range(3)

def pack(ts, adr, data, we=0, sync=0, irq=0, nmi=0, rst=0, io=0, phys=0, dt=0):
    """Three words of a record (used by tests and by the replay of saved traces)."""
    w0 = ts & 0xFFFFFFFF
    w1 = (adr & 0xFFFF) | ((data & 0xFF) << 16) | (we << 24) | (sync << 25) | (irq << 26) | (nmi << 27) | (rst << 28) | (io << 29)
    w2 = (phys & 0xFFFFF) | ((min(dt, 255)) << 20)
    return w0, w1, w2

def unpack(w0, w1, w2):
    return {
        "ts"  : w0,
        "adr" : w1 & 0xFFFF,
        "data": (w1 >> 16) & 0xFF,
        "we"  : (w1 >> 24) & 1,
        "sync": (w1 >> 25) & 1,
        "irq" : (w1 >> 26) & 1,
        "nmi" : (w1 >> 27) & 1,
        "rst" : (w1 >> 28) & 1,
        "io"  : (w1 >> 29) & 1,
        "phys": w2 & 0xFFFFF,
        "dt"  : (w2 >> 20) & 0xFF,
    }

def order(words, count, wr_ptr, depth):
    """Records oldest first from a ring of `depth` records: `count` valid records were written, `wr_ptr` is the next index."""
    n = min(count, depth)
    start = (wr_ptr - n) % depth
    out = []
    for k in range(n):
        r = (start + k) % depth
        out.append(unpack(*words[WORDS_PER_RECORD*r:WORDS_PER_RECORD*r + 3]))
    return out
