#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "gateware"))

from migen import *
from migen.sim import passive

from cpu_bridge import CPUBridge

CSR_BASE   = 0xf0000000
BRAM_BASE  = 0x10000000
RAM_BASE   = 0x40000000
FLASH_BASE = 0x80000000


@passive
def wb_slave(dut, mem, log, wait=0):
    """Word-addressed Wishbone slave with byte-lane writes; logs every access."""
    wb = dut.wishbone
    while True:
        if (yield wb.cyc) and (yield wb.stb):
            adr = (yield wb.adr)
            if (yield wb.we):
                sel, dat = (yield wb.sel), (yield wb.dat_w)
                old = mem.get(adr, 0)
                for i in range(4):
                    if sel & (1 << i):
                        old = (old & ~(0xff << 8*i)) | (dat & (0xff << 8*i))
                mem[adr] = old
                log.append(("w", adr, sel, dat))
            else:
                log.append(("r", adr, (yield wb.sel)))
            for _ in range(wait):
                yield
            yield wb.dat_r.eq(mem.get(adr, 0))
            yield wb.ack.eq(1)
            yield
            yield wb.ack.eq(0)
        yield


def cycle(dut, adr, we=0, dout=0):
    """One 6502 cycle through the req/done handshake. Returns the read data."""
    yield dut.adr.eq(adr)
    yield dut.we.eq(we)
    yield dut.dout.eq(dout)
    yield dut.req.eq(1)
    yield
    n = 0
    while not (yield dut.done):
        yield
        n += 1
        assert n < 200, "no done"
    data = (yield dut.din)
    yield dut.req.eq(0)
    yield
    return data


@passive
def dev_model(dut, devlog, wait=5):
    """Device port with `wait` cycles of wait states: a 32-byte register file."""
    regs = {}
    while True:
        if (yield dut.dev_stb):
            adr, we = (yield dut.dev_adr), (yield dut.dev_we)
            if we:
                regs[adr] = (yield dut.dev_din)
            devlog.append((adr, we))
            for _ in range(wait):
                yield
            yield dut.dev_dout.eq(regs.get(adr, 0xEE))
            yield dut.dev_ack.eq(1)
            yield
            yield dut.dev_ack.eq(0)
        yield


ETH_BASE = 0x00020000

def make(test, wait=0, local=None, eth=False, dev=False, bootrom=None):
    dut = CPUBridge(csr_base=CSR_BASE, bram_base=BRAM_BASE, ram_base=RAM_BASE, flash_base=FLASH_BASE,
                    eth_base=ETH_BASE if eth else None, with_dev=dev, bootrom=bootrom)
    mem, log, devlog = {}, [], []
    local = {} if local is None else local
    def local_model():
        # Zero-wait local register file model.
        while True:
            if (yield dut.local_stb):
                if (yield dut.local_we):
                    local[(yield dut.local_adr)] = (yield dut.local_din)
            yield dut.local_dout.eq(local.get((yield dut.local_adr), 0))
            yield
    local_model = passive(local_model)
    gens = [test(dut, mem, log), wb_slave(dut, mem, log, wait), local_model()]
    if dev:
        gens.append(dev_model(dut, devlog))
    run_simulation(dut, gens)
    if dev:
        return mem, log, local, devlog
    return mem, log, local


class TestCPUBridge(unittest.TestCase):
    def test_bram_identity_write_read(self):
        def test(dut, mem, log):
            yield from cycle(dut, 0x0123, 1, 0xAB)      # lane 3 of word 0x48
            self.assertEqual((yield from cycle(dut, 0x0123)), 0xAB)
        mem, log, _ = make(test)
        self.assertEqual(log[0], ("w", (BRAM_BASE + 0x120) >> 2, 1 << 3, 0xABABABAB))
        self.assertEqual(log[1], ("r", (BRAM_BASE + 0x120) >> 2, 1 << 3))
        self.assertEqual(len(log), 2)  # exactly one bus access per CPU cycle

    def test_remap_into_main_ram(self):
        def test(dut, mem, log):
            yield from cycle(dut, 0xEFF3, 1, 0x42)       # MMU[3] = $42
            self.assertEqual((yield from cycle(dut, 0xEFF3)), 0x42)
            yield from cycle(dut, 0x3ABC, 1, 0x5A)
        mem, log, _ = make(test)
        # Phys block $42, offset $ABC -> main RAM offset (phys - $10000).
        phys = 0x42ABC
        self.assertEqual(log, [("w", (RAM_BASE + phys - 0x10000) >> 2, 1 << (phys & 3), 0x5A5A5A5A)])

    def test_flash_window(self):
        def test(dut, mem, log):
            yield dut.flash_window.eq(3)
            yield from cycle(dut, 0xEFF5, 1, 0xF5)       # MMU[5] = $F5
            yield from cycle(dut, 0x5123)                # CPU $5123 -> flash 64K window 3, offset $5123
        mem, log, _ = make(test)
        self.assertEqual(log, [("r", (FLASH_BASE + (3 << 16) + 0x5123) >> 2, 1 << 3)])

    def test_csr_slot_goes_through_window(self):
        def test(dut, mem, log):
            mem[(CSR_BASE >> 2) + 2*0x200 + 5] = 0x04030201
            self.assertEqual((yield from cycle(dut, 0xE800 + 2*0x80 + 0x14)), 0x01)
            self.assertEqual((yield from cycle(dut, 0xE800 + 2*0x80 + 0x15)), 0x02)
        mem, log, _ = make(test)
        self.assertEqual(log, [("r", (CSR_BASE >> 2) + 2*0x200 + 5, 0xf)])

    def test_ethernet_buffers_window(self):
        def test(dut, mem, log):
            yield from cycle(dut, 0xEFF4, 1, 0xEE)       # MMU[4] = $EE: first packet buffer block
            yield from cycle(dut, 0xEFF6, 1, 0xEF)       # MMU[6] = $EF: second block (tx slots)
            yield from cycle(dut, 0x4123, 1, 0x77)
            yield from cycle(dut, 0x6004, 1, 0x88)
            yield from cycle(dut, 0xEFF8, 1, 0xED)       # MMU[8] = $ED: still main RAM
            yield from cycle(dut, 0x8000, 1, 0x99)
        mem, log, _ = make(test, eth=True)
        self.assertEqual(log[0], ("w", (ETH_BASE + 0x123) >> 2, 1 << 3, 0x77777777))
        self.assertEqual(log[1], ("w", (ETH_BASE + 0x1004) >> 2, 1 << 0, 0x88888888))
        self.assertEqual(log[2], ("w", (RAM_BASE + 0xED000 - 0x10000) >> 2, 1 << 0, 0x99999999))

    def test_local_registers(self):
        def test(dut, mem, log):
            yield from cycle(dut, 0xEF80 + 0x10, 1, 0x77)
            self.assertEqual((yield from cycle(dut, 0xEF80 + 0x10)), 0x77)
        mem, log, local = make(test)
        self.assertEqual(local[0x10], 0x77)
        self.assertEqual(log, [])  # no bus access

    def test_wait_states_stall_cpu(self):
        def test(dut, mem, log):
            mem[(BRAM_BASE >> 2)] = 0x000000C3
            self.assertEqual((yield from cycle(dut, 0x0000)), 0xC3)
        mem, log, _ = make(test, wait=8)
        self.assertEqual(len(log), 1)

    def test_device_port(self):
        def test(dut, mem, log):
            yield from cycle(dut, 0xEFA0 + 7, 1, 0x3C)       # inside $EFA0-$EFBF: the device port, with wait states
            self.assertEqual((yield from cycle(dut, 0xEFA0 + 7)), 0x3C)
            self.assertEqual((yield from cycle(dut, 0xEFBF)), 0xEE)
            yield from cycle(dut, 0xEF80 + 0x10, 1, 0x77)    # the neighbours stay local registers
            yield from cycle(dut, 0xEFC0, 1, 0x66)
        mem, log, local, devlog = make(test, dev=True)
        self.assertEqual(devlog, [(7, 1), (7, 0), (0x1F, 0)])   # exactly one device access per CPU cycle
        self.assertEqual(local[0x10], 0x77)
        self.assertEqual(local[0x40], 0x66)
        self.assertEqual(len(log), 0)                       # nothing reached the SoC bus

    def test_no_device_port_reads_local(self):
        def test(dut, mem, log):
            yield from cycle(dut, 0xEFA0 + 7, 1, 0x3C)       # without with_dev: an ordinary local register
            self.assertEqual((yield from cycle(dut, 0xEFA0 + 7)), 0x3C)
        mem, log, local = make(test)
        self.assertEqual(local[0x27], 0x3C)

    def test_reset_restores_identity(self):
        def test(dut, mem, log):
            yield from cycle(dut, 0xEFF1, 1, 0x20)
            yield dut.rst.eq(1)
            yield
            yield dut.rst.eq(0)
            yield
            self.assertEqual((yield from cycle(dut, 0xEFF1)), 0x01)
        make(test)


def cycle_timed(dut, adr, we=0, dout=0):
    """Like `cycle`, but also returns the number of clocks the access needed (0 = `done` in the clock in which `req` rose)."""
    yield dut.adr.eq(adr)
    yield dut.we.eq(we)
    yield dut.dout.eq(dout)
    yield dut.req.eq(1)
    yield
    n = 0
    while not (yield dut.done):
        yield
        n += 1
        assert n < 200, "no done"
    data = (yield dut.din)
    yield dut.req.eq(0)
    yield
    return data, n


class TestBramFastPath(unittest.TestCase):
    """The BRAM fast path (second BRAM port): same results as the Wishbone path, no bus access, 1 or 2 clocks per cycle."""
    def make(self, test, wait=0, bootrom=None, init=None):
        bram = Memory(32, 1 << 14, init=init)
        port = bram.get_port(write_capable=True, we_granularity=8)
        dut = CPUBridge(csr_base=CSR_BASE, bram_base=BRAM_BASE, ram_base=RAM_BASE, flash_base=FLASH_BASE, bootrom=bootrom, bram_port=port)
        dut.specials += bram
        mem, log = {}, []
        def local_model():
            while True:
                yield dut.local_dout.eq(0)
                yield
        run_simulation(dut, [test(dut, bram, mem, log), wb_slave(dut, mem, log, wait), passive(local_model)()])
        return bram, mem, log

    def test_write_read_all_lanes_no_bus_access(self):
        def test(dut, bram, mem, log):
            for i in range(8):
                yield from cycle(dut, 0x0120 + i, 1, 0x10 + i)
            for i in range(8):
                self.assertEqual((yield from cycle(dut, 0x0120 + i)), 0x10 + i)
            self.assertEqual((yield bram[0x48]), 0x13121110)      # little endian words: byte 0 is bits 7:0
            self.assertEqual((yield bram[0x49]), 0x17161514)
        bram, mem, log = self.make(test)
        self.assertEqual(log, [])                                  # nothing went over the SoC bus

    def test_write_takes_one_clock_read_takes_two(self):
        def test(dut, bram, mem, log):
            _, nw = yield from cycle_timed(dut, 0x0200, 1, 0x5A)
            d, nr = yield from cycle_timed(dut, 0x0200)
            self.assertEqual((nw, nr, d), (0, 1, 0x5A))          # write: done in the clock of req; read: the next one
        self.make(test)

    def test_back_to_back_accesses(self):
        def test(dut, bram, mem, log):
            for i in range(32):
                yield from cycle(dut, 0x0300 + i, 1, (i * 7) & 0xFF)
                self.assertEqual((yield from cycle(dut, 0x0300 + i)), (i * 7) & 0xFF)
        self.make(test)

    def test_mmu_remap_of_bram_blocks(self):
        def test(dut, bram, mem, log):
            yield from cycle(dut, 0xEFF3, 1, 0x05)                 # MMU[3] = $05: CPU $3000-$3FFF -> BRAM block 5
            yield from cycle(dut, 0x3ABC, 1, 0x77)
            self.assertEqual((yield bram[(0x5ABC) >> 2]), 0x77 << (8 * (0x5ABC & 3)))
            yield from cycle(dut, 0xEFF3, 1, 0x03)                 # back to the identity map
            self.assertEqual((yield from cycle(dut, 0x3ABC)), 0)    # block 3 itself is untouched
            yield from cycle(dut, 0xEFF3, 1, 0x05)
            self.assertEqual((yield from cycle(dut, 0x3ABC)), 0x77)
        self.make(test)

    def test_main_ram_and_flash_still_use_the_bus(self):
        def test(dut, bram, mem, log):
            yield from cycle(dut, 0xEFF4, 1, 0x42)                 # block $42: main RAM
            yield from cycle(dut, 0x4123, 1, 0x99)
            self.assertEqual((yield from cycle(dut, 0x4123)), 0x99)
            yield from cycle(dut, 0x0010, 1, 0x11)                 # and BRAM in between
            self.assertEqual((yield from cycle(dut, 0x0010)), 0x11)
        bram, mem, log = self.make(test)
        self.assertEqual([x[0] for x in log], ["w", "r"])           # the two main RAM accesses, nothing for the BRAM ones
        self.assertEqual(log[0][1], (RAM_BASE + 0x42123 - 0x10000) >> 2)

    def test_io_window_never_hits_the_bram(self):
        def test(dut, bram, mem, log):
            yield from cycle(dut, 0xEF80 + 5, 1, 0x33)             # local register
            yield from cycle(dut, 0xE800 + 0x80, 0)                # a CSR slot: through the Wishbone CSR window
            for a in (0x2005, 0x25, 0x1000):
                self.assertEqual((yield bram[a >> 2]), 0)
        self.make(test)

    def test_boot_rom_overlay_reads_are_not_taken_by_the_fast_path(self):
        rom = [0xA0 + (i & 0xF) for i in range(256)]
        def test(dut, bram, mem, log):
            yield dut.rom_enable.eq(1)
            yield dut.rst.eq(1)
            yield
            yield dut.rst.eq(0)
            yield
            self.assertEqual((yield from cycle(dut, 0xFF05)), 0xA5)       # the ROM, not the BRAM
            yield from cycle(dut, 0xFF05, 1, 0x3C)                        # writes still go to the BRAM
            self.assertEqual((yield bram[0xFF05 >> 2]), 0x3C << (8 * (0xFF05 & 3)))
            self.assertEqual((yield from cycle(dut, 0xFF05)), 0xA5)       # still the ROM
        self.make(test, bootrom=rom)

    def test_same_read_data_as_the_wishbone_path(self):
        # the same random access sequence through a bridge without the fast path (BRAM behind the Wishbone model) gives the same read data
        import random
        rnd = random.Random(7)
        ops = [(rnd.randrange(0, 0x1000), rnd.randrange(2), rnd.randrange(256)) for _ in range(300)]
        fast, slow = [], []
        def test_fast(dut, bram, mem, log):
            for a, w, d in ops:
                r = yield from cycle(dut, a, w, d)
                if not w:
                    fast.append(r)                                 # (the data of a write cycle means nothing)
        self.make(test_fast)
        def test_slow(dut, mem, log):
            for a, w, d in ops:
                r = yield from cycle(dut, a, w, d)
                if not w:
                    slow.append(r)
        make(test_slow)
        self.assertEqual(fast, slow)


if __name__ == "__main__":
    unittest.main()


class TestBootRomOverlay(unittest.TestCase):
    ROM = bytes((i * 7 + 3) & 0xFF for i in range(256))

    def test_reads_of_ff00_ffff_come_from_the_rom_until_it_is_switched_off(self):
        def test(dut, mem, log):
            yield dut.rst.eq(1)                            # a 6502 reset: the overlay becomes active (rom_enable is 1 by default)
            yield
            yield dut.rst.eq(0)
            yield
            self.assertEqual((yield dut.rom_active), 1)
            for adr in (0xFF00, 0xFF01, 0xFFFC, 0xFFFF, 0xFFA5):
                self.assertEqual((yield from cycle(dut, adr)), self.ROM[adr & 0xFF], hex(adr))
            self.assertEqual(len(log), 0)                  # the ROM needs no bus access
            self.assertEqual((yield from cycle(dut, 0xFE00)), 0)      # below $FF00: memory as before
            self.assertEqual(len(log), 1)
            yield from cycle(dut, 0xFFE0, 1, 0x6C)         # writes go to the BRAM
            self.assertEqual(len(log), 2)
            self.assertEqual((yield from cycle(dut, 0xFFE0)), self.ROM[0xE0])      # ... but the ROM still shows
            yield dut.rom_off.eq(1)                        # ROMCTL = 0 (LocalRegs pulses rom_off): off
            yield
            yield dut.rom_off.eq(0)
            yield
            self.assertEqual((yield dut.rom_active), 0)
            self.assertEqual((yield from cycle(dut, 0xFFE0)), 0x6C)               # now the BRAM shows
        make(test, bootrom=self.ROM)

    def test_a_reset_reactivates_it_unless_the_host_disabled_the_boot_rom(self):
        def test(dut, mem, log):
            yield dut.rst.eq(1)
            yield
            yield dut.rst.eq(0)
            yield
            yield dut.rom_off.eq(1)
            yield
            yield dut.rom_off.eq(0)
            yield
            self.assertEqual((yield dut.rom_active), 0)
            yield dut.rst.eq(1)
            yield
            yield dut.rst.eq(0)
            yield
            self.assertEqual((yield dut.rom_active), 1)
            yield dut.rom_enable.eq(0)                     # cpu_ctrl.bootrom = 0: the host-loaded firmware flow
            yield dut.rst.eq(1)
            yield
            yield dut.rst.eq(0)
            yield
            self.assertEqual((yield dut.rom_active), 0)
            self.assertEqual((yield from cycle(dut, 0xFFFC)), 0)     # BRAM again
        make(test, bootrom=self.ROM)

    def test_without_a_rom_nothing_changes(self):
        def test(dut, mem, log):
            yield from cycle(dut, 0xFFFC, 1, 0x12)
            self.assertEqual((yield from cycle(dut, 0xFFFC)), 0x12)
        mem, log, _ = make(test)
        self.assertEqual(len(log), 2)

