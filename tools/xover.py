#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# Host side of the 6502 console: the crossover UART (`uart_xover_*` CSRs) through a litex_server connection. The same console
# `litex_term crossover` shows, for scripts and tests.

import time

class Console:
    def __init__(self, bus):
        self.bus  = bus
        self.text = ""

    def poll(self, max_rounds=8):
        """Move everything the 6502 sent into self.text; returns the new text.

        Every UARTBone transaction costs a USB round trip (FTDI latency timer, 16 ms by default), so the status is read in one burst
        (txfull rxempty ev_status ev_pending ev_enable txempty rxfull are consecutive) and a full FIFO is drained with a 16 word
        fixed-address burst, like litex_term does. A byte-wise loop (rxempty, rxtx per byte) is limited to about 30 bytes/s.
        At most `max_rounds` transactions per call: a program that prints without end (BASIC `10 print x : 20 goto 10`) keeps the FIFO full for
        ever, and an unbounded loop would never return (the console hub then neither logs nor can send a key to stop the program).
        """
        regs = self.bus.regs
        base = regs.uart_xover_txfull.addr
        rxtx = regs.uart_xover_rxtx.addr
        new = ""
        for _ in range(max_rounds):
            st = self.bus.read(base, length=7)
            rxempty, rxfull = st[1] & 1, st[6] & 1
            if rxfull:
                try:
                    data = self.bus.read(rxtx, length=16, burst="fixed")    # the crossover side pops on every read
                except (AssertionError, TypeError, ValueError):             # bridges without fixed bursts (PCIe)
                    data = [self.bus.read(rxtx) for _ in range(16)]
            elif not rxempty:
                data = [self.bus.read(rxtx)]
            else:
                break
            new += "".join(chr(v & 0xff) for v in data)
        self.text += new
        return new

    def send(self, text):
        regs = self.bus.regs
        for ch in text:
            while regs.uart_xover_txfull.read():
                time.sleep(0.01)
            regs.uart_xover_rxtx.write(ord(ch))

    def wait_for(self, marker, timeout=60.0, idle=0.05):
        """Poll until `marker` is in the text (searching only what is new since the last match). Returns True/False."""
        deadline = time.time() + timeout
        while time.time() < deadline:
            self.poll()
            if marker in self.text:
                self.text = self.text[self.text.index(marker) + len(marker):]
                return True
            time.sleep(idle)
        return False
