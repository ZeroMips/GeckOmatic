#!/usr/bin/env python3
#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# Read the registers of the Ethernet PHYs through the bit-banged MDIO CSRs (ethphy_mdio_w / ethphy_mdio_r of LiteEthPHYRGMIIAutoSpeed, docs/COLORLIGHT-I9.md) over litex_server:
#
#   tools/mdio.py --csr-csv build/i9br_s2/csr.csv            # link state of the PHYs at MDIO addresses 0 and 1 (BMSR, speed, partner abilities)
#   tools/mdio.py --csr-csv CSV --phy 0 --reg 0x10           # one register
#   tools/mdio.py --csr-csv CSV --phy 0 --max-speed 100      # advertise 10/100 only and restart autonegotiation (1000: all again);
#                                                            # lasts until the PHY is reset (power cycle)

import argparse
import time

MDC, OE, W = 1, 2, 4

class Mdio:
    def __init__(self, regs):
        self.w = regs.ethphy_mdio_w
        self.r = regs.ethphy_mdio_r

    def _bit(self, bit):
        self.w.write(OE | (W if bit else 0))
        self.w.write(OE | (W if bit else 0) | MDC)

    def _sample(self):
        self.w.write(0)
        self.w.write(MDC)
        return self.r.read() & 1

    def read(self, phy, reg):
        for _ in range(32):
            self._bit(1)
        for b in (0, 1, 1, 0):                                  # ST = 01, OP = 10 (read)
            self._bit(b)
        for i in range(4, -1, -1):
            self._bit(phy >> i & 1)
        for i in range(4, -1, -1):
            self._bit(reg >> i & 1)
        self.w.write(0); self.w.write(MDC)                      # turnaround: one clock, then the PHY drives (the data bits follow)
        v = 0
        for _ in range(16):
            self.w.write(0)
            self.w.write(MDC)
            v = v << 1 | self.r.read() & 1
        self.w.write(0)
        return v

    def write(self, phy, reg, value):
        for _ in range(32):
            self._bit(1)
        for b in (0, 1, 0, 1):                                  # ST = 01, OP = 01 (write)
            self._bit(b)
        for i in range(4, -1, -1):
            self._bit(phy >> i & 1)
        for i in range(4, -1, -1):
            self._bit(reg >> i & 1)
        self._bit(1); self._bit(0)                              # turnaround: 10, driven by us
        for i in range(15, -1, -1):
            self._bit(value >> i & 1)
        self.w.write(0)

def max_speed(m, phy, speed):
    """Advertise 1000BASE-T (register 9, bits 8 and 9) only for speed 1000, then restart autonegotiation (BMCR bit 9)."""
    gctl = m.read(phy, 9)
    gctl = gctl | 0x0300 if speed >= 1000 else gctl & ~0x0300
    m.write(phy, 9, gctl)
    m.write(phy, 0, m.read(phy, 0) | 0x1200)                    # autonegotiation on and restart
    return gctl

def describe(m, phy):
    bmsr = m.read(phy, 1)
    bmsr = m.read(phy, 1)                                       # latched: the second read is the current state
    bmcr = m.read(phy, 0)
    pid = (m.read(phy, 2) << 16) | m.read(phy, 3)
    out = "PHY %d: ID %08x BMSR %04x link %s autoneg %s, BMCR %04x" % (phy, pid, bmsr, "UP" if bmsr & 4 else "down", "done" if bmsr & 0x20 else "not done", bmcr)
    if bmsr & 4:
        aux = m.read(phy, 0x19)                                 # Broadcom auxiliary status summary: speed/duplex
        stat1000 = m.read(phy, 10)
        lpa = m.read(phy, 5)
        out += "\n        partner 10/100 abilities %04x, 1000BASE-T status %04x, aux status %04x" % (lpa, stat1000, aux)
        if stat1000 & 0x0800 or stat1000 & 0x4000:              # 1000BASE-T: which side is the clock master (the i9 loses frames as slave, docs/NETWORKING.md)
            out += "\n        1000BASE-T %s, multiport %s" % ("master" if stat1000 & 0x4000 else "SLAVE", "on" if m.read(phy, 9) & 0x0400 else "off")
    return out

def main():
    from litex.tools.litex_client import RemoteClient
    ap = argparse.ArgumentParser()
    ap.add_argument("--csr-csv", required=True)
    ap.add_argument("--host", default="localhost")
    ap.add_argument("--port", type=int, default=1234)
    ap.add_argument("--phy", type=int, default=None)
    ap.add_argument("--reg", type=lambda x: int(x, 0), default=None)
    ap.add_argument("--max-speed", type=int, choices=(100, 1000), default=None)
    a = ap.parse_args()
    bus = RemoteClient(host=a.host, port=a.port, csr_csv=a.csr_csv)
    bus.open()
    try:
        m = Mdio(bus.regs)
        if a.max_speed is not None:
            phy = a.phy or 0
            print("PHY %d: 1000BASE-T control %04x, autonegotiation restarted" % (phy, max_speed(m, phy, a.max_speed)))
            time.sleep(4)
            print(describe(m, phy))
        elif a.reg is not None:
            print("%04x" % m.read(a.phy or 0, a.reg))
        else:
            for phy in ([a.phy] if a.phy is not None else (0, 1)):
                print(describe(m, phy))
    finally:
        bus.close()

if __name__ == "__main__":
    main()
