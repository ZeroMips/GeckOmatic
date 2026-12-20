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

    def test_write_protect_drops_writes_to_the_block(self):
        # the kernel block $0F is protected: a write through the identity map ($F123) and one through another CPU page mapped to $0F ($3123)
        # are dropped and reported; reads and writes to other blocks are not affected
        hits = []
        def test(dut, bram, mem, log):
            yield dut.wp_block.eq(0x0F)
            yield from cycle(dut, 0xF123, 1, 0x11)                    # protect off: written
            yield dut.wp_enable.eq(1)
            yield from cycle(dut, 0xF124, 1, 0x22)                    # dropped
            yield from cycle(dut, 0xEFF3, 1, 0x0F)                    # MMU[3] = $0F
            yield from cycle(dut, 0x3125, 1, 0x33)                    # dropped (same block, other CPU page)
            yield from cycle(dut, 0x0126, 1, 0x44)                    # block 0: written
            self.assertEqual((yield from cycle(dut, 0xF123)), 0x11)
            self.assertEqual((yield from cycle(dut, 0x3124)), 0xA5)  # the protected bytes kept their contents
            self.assertEqual((yield from cycle(dut, 0x3125)), 0xA5)
            self.assertEqual((yield from cycle(dut, 0x0126)), 0x44)
        @passive
        def watch(dut):
            while True:
                if (yield dut.wp_hit):
                    hits.append(((yield dut.wp_adr), (yield dut.wp_data)))
                yield
        bram = Memory(32, 1 << 14, init=[0xA5A5A5A5] * (1 << 14))
        port = bram.get_port(write_capable=True, we_granularity=8)
        dut = CPUBridge(csr_base=CSR_BASE, bram_base=BRAM_BASE, ram_base=RAM_BASE, flash_base=FLASH_BASE, bram_port=port)
        dut.specials += bram
        mem, log = {}, []
        def local_model():
            while True:
                yield dut.local_dout.eq(0)
                yield
        run_simulation(dut, [test(dut, bram, mem, log), wb_slave(dut, mem, log), passive(local_model)(), watch(dut)])
        self.assertEqual(hits, [(0xF124, 0x22), (0x3125, 0x33)])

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


CACHE_WORDS = 2048

class TestMainRamCache(unittest.TestCase):
    """The main RAM cache: hits without bus access in one clock, write-through with the merged word, no allocation on write misses, flushes, uncached blocks."""
    def make(self, test, wait=0, flush_slots=(), cache_end=0xEB, with_bram=False):
        extra = {}
        if with_bram:
            bram = Memory(32, 1 << 14)
            port = bram.get_port(write_capable=True, we_granularity=8)
            extra = dict(bram_port=port)
        dut = CPUBridge(csr_base=CSR_BASE, bram_base=BRAM_BASE, ram_base=RAM_BASE, flash_base=FLASH_BASE,
                        cache_words=CACHE_WORDS, cache_end=cache_end, cache_flush_slots=flush_slots, **extra)
        if with_bram:
            dut.specials += bram
        mem, log = {}, []
        def local_model():
            while True:
                yield dut.local_dout.eq(0)
                yield
        def wrapped(dut, mem, log):
            for _ in range(CACHE_WORDS + 40):                   # the power-up invalidation walks over the whole cache
                yield
            yield from cycle(dut, 0xEFF4, 1, 0x42)            # MMU[4] = $42: CPU $4000-$4FFF -> main RAM block $42
            del log[:]
            yield from test(dut, mem, log)
        run_simulation(dut, [wrapped(dut, mem, log), wb_slave(dut, mem, log, wait), passive(local_model)()])
        return mem, log

    @staticmethod
    def wadr(cpu_adr):
        phys = 0x42000 + (cpu_adr & 0xFFF)
        return (RAM_BASE + phys - 0x10000) >> 2

    def test_read_miss_then_hit(self):
        def test(dut, mem, log):
            mem[self.wadr(0x4abc)] = 0x44332211
            d, n_miss = yield from cycle_timed(dut, 0x4abc)
            self.assertEqual(d, (0x44332211 >> (8 * (0xabc & 3))) & 0xFF)
            self.assertEqual(len(log), 1)
            d2, n_hit = yield from cycle_timed(dut, 0x4abc)
            self.assertEqual(d2, d)
            self.assertEqual(len(log), 1)                       # no second bus access
            self.assertEqual(n_hit, 1)                          # done one clock after req rose
            self.assertGreater(n_miss, n_hit)
        self.make(test)

    def test_all_bytes_of_a_word_hit_after_one_miss(self):
        def test(dut, mem, log):
            mem[self.wadr(0x4100)] = 0xDDCCBBAA
            got = []
            for i in range(4):
                got.append((yield from cycle(dut, 0x4100 + i)))
            self.assertEqual(got, [0xAA, 0xBB, 0xCC, 0xDD])
            self.assertEqual(len(log), 1)
        self.make(test)

    def test_write_hit_updates_cache_and_writes_the_whole_word(self):
        def test(dut, mem, log):
            mem[self.wadr(0x4200)] = 0xDDCCBBAA
            yield from cycle(dut, 0x4201)                       # miss: fills the line
            yield from cycle(dut, 0x4202, 1, 0x99)              # byte write into the cached word
            self.assertEqual(log[-1], ("w", self.wadr(0x4200), 0xF, 0xDD99BBAA))      # the merged word, all lanes: no read-modify-write on the bus
            self.assertEqual([x[0] for x in log], ["r", "w"])
            self.assertEqual((yield from cycle(dut, 0x4202)), 0x99)
            self.assertEqual((yield from cycle(dut, 0x4203)), 0xDD)
            self.assertEqual((yield from cycle(dut, 0x4200)), 0xAA)
            self.assertEqual(len(log), 2)                       # all served by the cache
            self.assertEqual(mem[self.wadr(0x4200)], 0xDD99BBAA)
        self.make(test)

    def test_write_miss_is_partial_and_does_not_allocate(self):
        def test(dut, mem, log):
            mem[self.wadr(0x4300)] = 0x44332211
            yield from cycle(dut, 0x4301, 1, 0x77)              # cold: a plain byte write on the bus
            self.assertEqual(log[0], ("w", self.wadr(0x4300), 1 << 1, 0x77777777))
            self.assertEqual((yield from cycle(dut, 0x4301)), 0x77)      # a read misses (nothing was allocated) and sees the written value
            self.assertEqual([x[0] for x in log], ["w", "r"])
            self.assertEqual((yield from cycle(dut, 0x4300)), 0x11)
            self.assertEqual(len(log), 2)                       # the read filled the line
        self.make(test)

    def test_conflicting_addresses_evict_each_other(self):
        def test(dut, mem, log):
            a, b = 0x4010, 0x4010 + 0x2000                       # 8 KB apart: the same index with 2048 words, other block
            yield from cycle(dut, 0xEFF6, 1, 0x44)               # MMU[6] = $44: CPU $6000 -> block $44 (phys +$2000 from block $42)
            mem[self.wadr(a)] = 0x000000A1
            mem[(RAM_BASE + 0x44010 - 0x10000) >> 2] = 0x000000B2
            seq = []
            for _ in range(3):
                seq.append((yield from cycle(dut, 0x4010)))
                seq.append((yield from cycle(dut, 0x6010)))
            self.assertEqual(seq, [0xA1, 0xB2] * 3)
            self.assertEqual(len(log), 6)                        # every access a miss: they evict each other
        self.make(test)

    def test_uncached_block_always_uses_the_bus(self):
        def test(dut, mem, log):
            yield from cycle(dut, 0xEFF5, 1, 0xEB)               # MMU[5] = $EB: the floppy DMA buffer, not cacheable
            mem[(RAM_BASE + 0xEB000 - 0x10000) >> 2] = 0x5A
            for _ in range(3):
                self.assertEqual((yield from cycle(dut, 0x5000)), 0x5A)
            self.assertEqual(len(log), 3)
        self.make(test)

    def test_flush_strobe_invalidates(self):
        def test(dut, mem, log):
            mem[self.wadr(0x4400)] = 0x11
            yield from cycle(dut, 0x4400)
            yield from cycle(dut, 0x4400)
            self.assertEqual(len(log), 1)
            mem[self.wadr(0x4400)] = 0x22                        # somebody else changed the memory (the host while the CPU was halted)
            yield dut.cache_flush.eq(1)
            yield
            yield dut.cache_flush.eq(0)
            for _ in range(CACHE_WORDS + 40):
                yield
            self.assertEqual((yield from cycle(dut, 0x4400)), 0x22)
            self.assertEqual(len(log), 2)
        self.make(test)

    def test_cpu_reset_invalidates(self):
        def test(dut, mem, log):
            mem[self.wadr(0x4500)] = 0x31
            yield from cycle(dut, 0x4500)
            yield from cycle(dut, 0xEFF4, 1, 0x42)               # (the MMU is reset by `rst`: set the mapping again afterwards)
            yield dut.rst.eq(1)
            yield
            yield dut.rst.eq(0)
            for _ in range(CACHE_WORDS + 40):
                yield
            yield from cycle(dut, 0xEFF4, 1, 0x42)
            mem[self.wadr(0x4500)] = 0x32
            self.assertEqual((yield from cycle(dut, 0x4500)), 0x32)
        self.make(test)

    def test_write_to_the_sdram_csr_slot_invalidates(self):
        def test(dut, mem, log):
            mem[self.wadr(0x4600)] = 0x41
            yield from cycle(dut, 0x4600)
            yield from cycle(dut, 0xE800 + 5*0x80 + 4, 1, 0x01)  # a write to CSR slot 5 (the SDRAM controller in the SoC)
            for _ in range(CACHE_WORDS + 40):
                yield
            nlog = len(log)
            yield from cycle(dut, 0x4600)
            self.assertEqual(len(log), nlog + 1)                 # a miss again
        self.make(test, flush_slots=(5,))

    def test_csr_read_does_not_flush(self):
        def test(dut, mem, log):
            mem[self.wadr(0x4600)] = 0x41
            yield from cycle(dut, 0x4600)
            yield from cycle(dut, 0xE800 + 5*0x80 + 4)           # a read of the slot: no flush
            for _ in range(CACHE_WORDS + 40):
                yield
            nlog = len(log)
            yield from cycle(dut, 0x4600)
            self.assertEqual(len(log), nlog)                     # still a hit
        self.make(test, flush_slots=(5,))

    def test_disabled_cache_uses_the_bus_every_time(self):
        def test(dut, mem, log):
            yield dut.cache_enable.eq(0)
            mem[self.wadr(0x4700)] = 0x61
            for _ in range(3):
                self.assertEqual((yield from cycle(dut, 0x4700)), 0x61)
            self.assertEqual(len(log), 3)
        self.make(test)

    def test_counters(self):
        def test(dut, mem, log):
            mem[self.wadr(0x4800)] = 0x71
            for _ in range(5):
                yield from cycle(dut, 0x4800)
            yield
            self.assertEqual(((yield dut.cache_misses), (yield dut.cache_hits)), (1, 4))
        self.make(test)

    def test_bram_and_cache_side_by_side(self):
        def test(dut, mem, log):
            yield from cycle(dut, 0x0100, 1, 0x5A)               # BRAM (fast path): no bus
            self.assertEqual((yield from cycle(dut, 0x0100)), 0x5A)
            self.assertEqual(log, [])
            mem[self.wadr(0x4900)] = 0x6C
            self.assertEqual((yield from cycle(dut, 0x4900)), 0x6C)
            self.assertEqual((yield from cycle(dut, 0x4900)), 0x6C)
            self.assertEqual(len(log), 1)
        self.make(test, with_bram=True)

    def test_random_accesses_match_a_byte_memory(self):
        import random
        rnd = random.Random(11)
        def test(dut, mem, log):
            yield from cycle(dut, 0xEFF6, 1, 0x44)
            ref = {}
            addrs = [0x4000 + rnd.randrange(0, 0x40) for _ in range(12)] + [0x6000 + rnd.randrange(0, 0x40) for _ in range(12)] + [0x4010 + i for i in range(8)]
            reads = 0
            for _ in range(400):
                a = rnd.choice(addrs)
                if rnd.random() < 0.35:
                    d = rnd.randrange(256)
                    yield from cycle(dut, a, 1, d)
                    ref[a] = d
                else:
                    r = yield from cycle(dut, a)
                    self.assertEqual(r, ref.get(a, 0), "read of %04x" % a)
                    reads += 1
            yield
            self.assertEqual((yield dut.cache_hits) + (yield dut.cache_misses), 400)      # every access (read or write) is one lookup
            self.assertGreater((yield dut.cache_hits), 100)
        self.make(test)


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

