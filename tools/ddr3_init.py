#!/usr/bin/env python3
#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# DDR3 initialization and read leveling of the LiteX ECP5 DDR3 PHY from the host, through litex_server (UARTBone or PCIe). A port of the path
# of litex/soc/software/liblitedram/sdram.c (sdram_init -> init_sequence, sdram_leveling -> sdram_read_leveling, non-"fast" variant) that
# this SoC's PHY needs: ECP5DDRPHY, 2 modules, 8 delays, 4 bitslips, 2 phases (read phase 0, write phase 1), READ_LEVELING_CAPABLE only (no write
# leveling, no write latency calibration, no MPR). The numbers come from build/<dir>/software/include/generated/sdram_phy.h; if the memory
# module or the clocks change, check init_sequence() against that header again [VERIFY].
#
# Later the 6502 boot firmware does the same (docs/PLAN.md); this script is the reference for it and proves the DDR3 hardware first.
#
#   tools/ddr3_init.py --csr-csv build/geckos_step5/csr.csv [--port 1234] [--memtest-kb 16]
#
# Do not run it while the 6502 uses main RAM: the DFII control is taken over during the init.

import argparse
import sys
import time

CTRL_SEL, CTRL_CKE, CTRL_ODT, CTRL_RESET_N = 0x01, 0x02, 0x04, 0x08
CMD_CS, CMD_WE, CMD_CAS, CMD_RAS, CMD_WRDATA, CMD_RDDATA = 0x01, 0x02, 0x04, 0x08, 0x10, 0x20
SOFTWARE = CTRL_CKE | CTRL_ODT | CTRL_RESET_N       # DFII_CONTROL_SOFTWARE
HARDWARE = CTRL_SEL                                  # DFII_CONTROL_HARDWARE

SEEDS = (42, 84, 36)                                 # _seed_array of sdram.c

def lfsr32(prev):
    """lfsr(32, prev) of libbase/lfsr.h (taps 0x80200003)."""
    lsb = prev & 1
    prev >>= 1
    prev ^= (-lsb) & 0x80200003
    return prev & 0xffffffff

def popcount(x):
    return bin(x).count("1")

class Ddr3:
    def __init__(self, regs, modules=2, delays=8, bitslips=4, phases=2, data_bytes=8, wrphase=1, rdphase=0, ratio=8, xdr=2,
                 log=print, pause=lambda s: None):
        self.r, self.log, self.pause = regs, log, pause
        self.modules, self.delays, self.bitslips, self.phases = modules, delays, bitslips, phases
        self.nbytes, self.wrphase, self.rdphase, self.ratio, self.xdr = data_bytes, wrphase, rdphase, ratio, xdr
        self.mask = (1 << ratio) - 1

    # -- DFII access ---------------------------------------------------------------------------------------------------------------------
    def csr(self, name):
        return getattr(self.r, name)

    def command(self, phase, cmd):
        self.csr("sdram_dfii_pi%d_command" % phase).write(cmd)
        self.csr("sdram_dfii_pi%d_command_issue" % phase).write(1)

    def address(self, phase, address, bank):
        self.csr("sdram_dfii_pi%d_address" % phase).write(address)
        self.csr("sdram_dfii_pi%d_baddress" % phase).write(bank)

    def control(self, value):
        self.csr("sdram_dfii_control").write(value)

    def mrs(self, reg, value):
        self.address(0, value, reg)
        self.command(0, CMD_RAS | CMD_CAS | CMD_WE | CMD_CS)

    # -- init_sequence() of sdram_phy.h (MT41K64M16, CL=6, CWL=5, BL=8) -----------------------------------------------------------------
    def init_sequence(self):
        self.address(0, 0, 0)
        self.control(CTRL_ODT | CTRL_RESET_N)                     # release reset
        self.pause(0.002)
        self.address(0, 0, 0)
        self.control(CTRL_CKE | CTRL_ODT | CTRL_RESET_N)          # CKE high
        self.pause(0.002)
        self.mrs(2, 0x200)                                        # MR2, CWL=5
        self.mrs(3, 0x0)                                          # MR3
        self.mrs(1, 0x6)                                          # MR1
        self.mrs(0, 0x320)                                        # MR0, CL=6, BL=8
        self.pause(0.001)
        self.address(0, 0x400, 0)                                 # ZQ calibration
        self.command(0, CMD_WE | CMD_CS)
        self.pause(0.001)

    # -- PHY delay/bitslip actions ----------------------------------------------------------------------------------------------------
    def action(self, module, csr_name):
        r = self.r
        r.ddrphy_dly_sel.write(1 << module)                       # sdram_select
        self.csr(csr_name).write(1)
        r.ddrphy_dly_sel.write(0)                                 # sdram_deselect: sync all DQSBUFMs (toggle all PAUSE lines)
        r.ddrphy_dly_sel.write(0xff)
        r.ddrphy_dly_sel.write(0)

    def rst_delay(self, m):   self.action(m, "ddrphy_rdly_dq_rst")
    def inc_delay(self, m):   self.action(m, "ddrphy_rdly_dq_inc")
    def rst_bitslip(self, m): self.action(m, "ddrphy_rdly_dq_bitslip_rst")
    def inc_bitslip(self, m): self.action(m, "ddrphy_rdly_dq_bitslip")

    # -- test pattern (sdram_write_read_check_test_pattern) ---------------------------------------------------------------------------
    def test_pattern(self, module, seed):
        prv = seed
        prs = []
        for p in range(self.phases):
            row = []
            for i in range(self.nbytes):
                value = 0
                for bit in range(8):
                    prv = lfsr32(prv)
                    value |= (prv & 1) << bit
                row.append(value)
            prs.append(row)

        self.address(0, 0, 0)                                     # activate row 0, bank 0
        self.command(0, CMD_RAS | CMD_CS)
        for p in range(self.phases):                              # write the sequence (little endian bytes -> CSR value)
            self.csr("sdram_dfii_pi%d_wrdata" % p).write(int.from_bytes(bytes(prs[p]), "little"))
        self.address(self.wrphase, 0, 0)
        self.command(self.wrphase, CMD_CAS | CMD_WE | CMD_CS | CMD_WRDATA)
        self.r.ddrphy_burstdet_clr.write(1)
        self.address(self.rdphase, 0, 0)                          # read it back
        self.command(self.rdphase, CMD_CAS | CMD_CS | CMD_RDDATA)
        self.address(0, 0, 0)                                     # precharge
        self.command(0, CMD_RAS | CMD_WE | CMD_CS)

        errors = 0
        pebo = (module * self.ratio) // 8
        nebo = pebo + self.nbytes // self.xdr
        ibo = (module * self.ratio) % 8
        for p in range(self.phases):
            tst = self.csr("sdram_dfii_pi%d_rddata" % p).read().to_bytes(self.nbytes, "little")
            errors += popcount(((prs[p][pebo] >> ibo) & self.mask) ^ ((tst[pebo] >> ibo) & self.mask))
            errors += popcount(((prs[p][nebo] >> ibo) & self.mask) ^ ((tst[nebo] >> ibo) & self.mask))
        if ((self.r.ddrphy_burstdet_seen.read() >> module) & 1) != 1:
            errors += 1
        return errors

    def run_test_pattern(self, module):
        return sum(self.test_pattern(module, s) for s in SEEDS)

    # -- read leveling (sdram_read_leveling_scan_module / sdram_leveling_center_module / sdram_read_leveling) --------------------------
    def scan_module(self, module):
        max_errors = len(SEEDS) * (8 * self.phases * self.nbytes // self.modules)
        score = 0
        line = ""
        self.rst_delay(module)
        for i in range(self.delays):
            errors = self.run_test_pattern(module)
            working = errors == 0
            score += working * max_errors * self.delays + (max_errors - errors)
            line += "0" if working else ("1" if errors < 10 else "x")
            self.inc_delay(module)
        return score, line

    def center_module(self, module):
        """Delay window search and centering; returns (ok, delay_mid, delay_range, scan string)."""
        delay = 0
        working = 0
        delay_min = delay_max = cur_delay_min = -1
        scan = ""
        self.rst_delay(module)
        while True:                                               # smallest working delay
            errors = self.run_test_pattern(module)
            last_working, working = working, errors == 0
            scan += "0" if working else "x"
            if working and last_working and delay_min < 0:
                delay_min = delay - 1                             # delay on edges can be spotty
                break
            delay += 1
            if delay >= self.delays:
                break
            self.inc_delay(module)
        delay_max = delay_min
        cur_delay_min = delay_min
        while True:                                               # largest working delay range
            errors = self.run_test_pattern(module)
            working = errors == 0
            if working:
                if delay - cur_delay_min > delay_max - delay_min:
                    delay_min, delay_max = cur_delay_min, delay
            else:
                cur_delay_min = delay + 1
            delay += 1
            if delay >= self.delays:
                break
            self.inc_delay(module)
        if delay_max < 0:
            delay_max = delay
        delay_mid = ((delay_min + delay_max) // 2) % self.delays
        delay_range = (delay_max - delay_min) // 2
        errors = 1
        if delay_min >= 0:
            for _ in range(8):                                    # set the delay and check, give up after 8 tries
                self.rst_delay(module)
                for _ in range(delay_mid):
                    self.inc_delay(module)
                errors = self.run_test_pattern(module)
                if errors == 0:
                    break
        return delay_min >= 0 and errors == 0, delay_mid, delay_range, scan

    def read_leveling(self):
        result = {}
        for module in range(self.modules):
            best_score, best_bitslip = 0, 0
            self.rst_bitslip(module)
            for bitslip in range(self.bitslips):
                score, line = self.scan_module(module)
                ok, mid, rng, _ = self.center_module(module)
                self.log("  m%d, b%02d: |%s| %s" % (module, bitslip, line, ("delays: %02d+-%02d" % (mid, rng)) if ok else "delays: -"))
                if score > best_score:
                    best_bitslip, best_score = bitslip, score
                if bitslip == self.bitslips - 1:
                    break
                self.inc_bitslip(module)
            self.rst_bitslip(module)
            for _ in range(best_bitslip):
                self.inc_bitslip(module)
            ok, mid, rng, _ = self.center_module(module)
            self.log("  best: m%d, b%02d %s" % (module, best_bitslip, ("delays: %02d+-%02d" % (mid, rng)) if ok else "delays: - (FAILED)"))
            result[module] = (best_bitslip, mid, rng, ok)
        return result

    def leveling(self):
        self.control(SOFTWARE)
        for module in range(self.modules):
            self.rst_delay(module)
            self.rst_bitslip(module)
        return self.read_leveling()

    def init(self):
        """sdram_init: software control, JEDEC init, read leveling, hardware control. Returns the leveling result."""
        self.control(SOFTWARE)
        self.init_sequence()
        result = self.leveling()
        self.control(HARDWARE)
        return result

def memtest(bus, base, size_bytes, log=print):
    """Write a LFSR sequence to main RAM through the Wishbone bridge and read it back (data bus test plus a walking address test)."""
    words = size_bytes // 4
    data = []
    seed = 1
    for _ in range(words):
        seed = lfsr32(seed)
        data.append(seed)
    bus.write(base, data)
    # UARTBone writes are not acknowledged: the first read after a long write stream can time out behind the backlog and return zeros
    # (seen on the Versa: the first 255 words read 0, a second read is correct). Flush with dummy reads, then compare; a mismatch is read
    # again, only words that are wrong twice count as DRAM errors.
    for _ in range(3):
        bus.read(base, 1)
    back = bus.read(base, words)
    first_bad = [i for i in range(words) if back[i] != data[i]]
    again = bus.read(base, words) if first_bad else back
    bad = [i for i in first_bad if again[i] != data[i]]
    log("memtest %d KB linear: %s%s" % (size_bytes // 1024, "OK" if not bad else "FAILED, %d words, first at word %d (%08x != %08x)" % (len(bad), bad[0], again[bad[0]], data[bad[0]]),
        " (%d words needed a second read: link, not DRAM)" % len(first_bad) if first_bad and not bad else ""))
    # address bus: one distinct word at every power-of-two offset
    ok = True
    offsets = [1 << n for n in range(2, 27)]
    for k, off in enumerate(offsets):
        bus.write(base + off, [0xa5000000 | k])
    bus.write(base, [0x5a5a5a5a])
    for k, off in enumerate(offsets):
        if bus.read(base + off) != 0xa5000000 | k:
            ok = False
            log("  address walk: offset %#x aliases" % off)
    log("memtest address walk: %s" % ("OK" if ok else "FAILED"))
    return not bad and ok

def main():
    from litex.tools.litex_client import RemoteClient
    ap = argparse.ArgumentParser(description="DDR3 init and read leveling from the host.")
    ap.add_argument("--csr-csv", required=True)
    ap.add_argument("--host", default="localhost")
    ap.add_argument("--port", type=int, default=1234)
    ap.add_argument("--memtest-kb", type=int, default=16)
    ap.add_argument("--main-ram", type=lambda x: int(x, 0), default=None, help="main_ram base (default: from csr.csv)")
    args = ap.parse_args()

    bus = RemoteClient(host=args.host, port=args.port, csr_csv=args.csr_csv)
    bus.open()
    try:
        base = args.main_ram if args.main_ram is not None else bus.mems.main_ram.base
        ddr = Ddr3(bus.regs, pause=time.sleep)
        print("DDR3 init and read leveling ...")
        result = ddr.init()
        good = all(ok for (_, _, _, ok) in result.values())
        print("leveling: %s" % ("OK" if good else "FAILED"))
        if args.memtest_kb:
            good = memtest(bus, base, args.memtest_kb * 1024) and good
        print("DDR3: %s" % ("PASS" if good else "FAIL"))
        return 0 if good else 1
    finally:
        bus.close()

if __name__ == "__main__":
    sys.exit(main())
