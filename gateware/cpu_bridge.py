#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# CPU-agnostic 6502 bus bridge: one 6502 cycle -> one access on the LiteX Wishbone bus.
#
# The CPU adapter (soft core clock enable, or the PHI2 generator for the real W65C02S) turns a 6502 cycle into
#   req  : level, address/we/dout valid, held until `done`;
#   done : one-cycle pulse, `din` valid, the adapter then advances the CPU (or lets PHI2 continue).
# The bridge performs exactly one access per request (essential for CSRs with read side effects) and stalls the
# CPU for as long as the bus takes (clock stretching).
#
# BRAM fast path (`bram_port`, a second port of the BRAM `Memory`: 32 bit wide, byte write enables, synchronous read): an access to a physical block below $10 is decoded in the
# clock in which `req` rises, straight from `adr` (the MMU translation is combinatorial). A write goes to the port in that clock and `done` is asserted in it; a read presents the word
# address in that clock and `done` follows in the next one, with the byte lane selected from the port's output. So the CPU needs 1 (write) or 2 (read) clocks per BRAM access instead of 5.
# Every other region (main RAM, flash window, CSRs, ethernet buffers, local registers, device port, boot ROM overlay) keeps the slow path through DECODE. `adr` must be stable while `req` is high.
#
# Main RAM cache (`cache_words` > 0, direct mapped, one 32 bit word per line, tags and data in one Memory; write-through): reads of physical blocks `cache_first` .. `cache_end`-1 look
# the word up in the clock after `req` rose; a hit completes in that clock like a BRAM read (2 clocks per access), a miss takes the slow path and fills the line on the way back.
# A byte write that hits merges the byte into the cached word and writes the whole 32 bit word to the bus (no read-modify-write on the SDRAM); a write that misses is a plain partial
# write and allocates nothing. Blocks outside the range (the floppy DMA buffer, the Ethernet buffers, the flash window) are never cached. The cache is invalidated (2^n clocks, the CPU runs
# uncached meanwhile) by a 6502 reset, by `cache_flush` (host resume / step, CSR), and by a write to one of the CSR slots in `cache_flush_slots` (the SDRAM controller: whatever was read
# before its initialisation is garbage). `cache_enable` switches it off at run time; `cache_hits` / `cache_misses` count the lookups.
#
# CPU address map (see docs/DESIGN.md sections 6 and 7):
#   $E800-$EF7F  15 CSR slots of 128 bytes   -> CSRWindow (before the MMU)
#   $EF80-$EFEF  local bridge registers      -> `local_*` port (IRQ controller, CPU control, SYSPORT shim, ...)
#   $EFA0-$EFBF  device port (with_dev)      -> `dev_*` port: 32 bytes with wait states (the Xosera host bus, gateware/xosera_host.py);
#                                               without with_dev this range belongs to the local registers (reads 0)
#   $EFF0-$EFFF  MMU registers               -> MMU6502
#   rest         MMU-translated, 20-bit physical address, 4 KB blocks:
#                $00-$0F BRAM, $10-$EF main RAM (DDR3), $F0-$FF 64 KB SPI flash window (base: flash_window)

from migen import *

from litex.gen import *

from litex.soc.interconnect import wishbone

from mmu        import MMU6502
from csr_window import CSRWindow

# CPUBridge ----------------------------------------------------------------------------------------

class CPUBridge(LiteXModule):
    def __init__(self, csr_base, bram_base, ram_base, flash_base, eth_base=None, with_dev=False, bootrom=None, bram_port=None,
                 cache_words=0, cache_first=0x10, cache_end=0xEB, cache_flush_slots=()):
        # CPU adapter side.
        self.req   = Signal()
        self.adr   = Signal(16)
        self.we    = Signal()
        self.dout  = Signal(8)   # Write data from the CPU.
        self.din   = Signal(8)   # Read data to the CPU.
        self.done  = Signal()
        self.chain = Signal()    # with `done`: the access was a BRAM fast path access, the adapter may start the next cycle in the clock after `done` (see cpu_bridge BRAM fast path).
        self.rst   = Signal()    # 6502 reset: MMU back to the identity map.
        self.cache_flush  = Signal()           # strobe: invalidate the main RAM cache
        self.cache_enable = Signal(reset=1)
        self.cache_hits   = Signal(32)
        self.cache_misses = Signal(32)
        # Write protect (debugging, cpu_ctrl.add_wprot): while `wp_enable` a CPU write to physical block `wp_block` (BRAM only) is dropped; `wp_hit` is a
        # strobe for each dropped write, `wp_adr` / `wp_data` / `wp_blk` describe it (valid with the strobe).
        self.wp_enable = Signal()
        self.wp_block  = Signal(8)
        self.wp_hit    = Signal()
        self.wp_adr    = Signal(16)
        self.wp_data   = Signal(8)

        # Local registers ($EF80-$EFEF): zero-wait byte port.
        self.local_stb  = Signal()
        self.local_adr  = Signal(7)
        self.local_we   = Signal()
        self.local_din  = Signal(8)
        self.local_dout = Signal(8)

        # Device port ($EFA0-$EFBF, only with `with_dev`): request level `dev_stb` held until the one-cycle pulse `dev_ack`.
        self.dev_stb  = Signal()
        self.dev_adr  = Signal(5)
        self.dev_we   = Signal()
        self.dev_din  = Signal(8)
        self.dev_dout = Signal(8)
        self.dev_ack  = Signal()

        # 64 KB flash window select (64 KB units of the flash).
        self.flash_window = Signal(8)

        # Boot ROM overlay (gateware/bootrom.py): while `rom_active` the CPU addresses $FF00-$FFFF read as `bootrom` (256 bytes); writes still go to the BRAM. Active from every reset if `rom_enable`
        # (cpu_ctrl.bootrom), switched off by `rom_off` (local register ROMCTL).
        self.rom_enable = Signal(reset=1)
        self.rom_off    = Signal()
        self.rom_active = Signal()

        # SoC bus master.
        self.wishbone = wishbone.Interface(data_width=32)

        # # #

        rom_dat = Signal(8)
        if bootrom is not None:
            assert len(bootrom) == 256
            self.specials.rom = rom = Memory(8, 256, init=list(bootrom))
            self.specials.rom_port = rom_port = rom.get_port(async_read=True)
            self.sync += If(self.rst, self.rom_active.eq(self.rom_enable)).Elif(self.rom_off, self.rom_active.eq(0))
            self.comb += rom_dat.eq(rom_port.dat_r)

        self.mmu = mmu = MMU6502()
        self.csr = csr = CSRWindow(csr_base=csr_base)
        mem = wishbone.Interface(data_width=32)
        self.submodules.arbiter = wishbone.Arbiter([mem, csr.wishbone], self.wishbone)

        adr_r  = Signal(16)
        we_r   = Signal()
        din_r  = Signal(8)
        rdata  = Signal(8)
        lane_r = Signal(2)
        mem_adr = Signal(len(mem.adr))

        wr_full_r = Signal()         # a write that hit the cache: the whole word goes to the bus
        wr_word   = Signal(32)
        self.fsm = fsm = FSM(reset_state="IDLE")
        idle = fsm.ongoing("IDLE")
        cur_adr = Signal(16)
        self.comb += cur_adr.eq(Mux(idle, self.adr, adr_r))     # the fast path decodes the live address, everything else the latched one

        self.comb += [
            mmu.cpu_adr.eq(cur_adr),
            mmu.din.eq(din_r),
            mmu.rst.eq(self.rst),
            # CSR window.
            csr.we.eq(we_r),
            csr.slot.eq(adr_r[7:11]),
            csr.off.eq(adr_r[:7]),
            csr.din.eq(din_r),
            # Local registers.
            self.local_adr.eq(adr_r[:7]),
            self.local_we.eq(we_r),
            self.local_din.eq(din_r),
            # Device port.
            self.dev_adr.eq(adr_r[:5]),
            self.dev_we.eq(we_r),
            self.dev_din.eq(din_r),
            # Memory master: byte lane select, data replicated on all lanes.
            mem.sel.eq(Mux(wr_full_r, 0xF, 1 << lane_r)),
            mem.adr.eq(mem_adr),
            mem.dat_w.eq(Mux(wr_full_r, wr_word, Cat(din_r, din_r, din_r, din_r))),
        ]

        # Physical address to bus address.
        phys    = mmu.phys_adr
        blk     = phys[12:20]
        self.comb += [self.wp_adr.eq(self.adr), self.wp_data.eq(self.dout)]
        byte_off = Signal(32)
        base     = Signal(32)
        chain = If(blk < 0x10,
            base.eq(bram_base),
            byte_off.eq(phys),
        )
        if eth_base is not None:
            # Packet buffers of the LiteEth MAC (rx slots, then tx slots; 8 KB): physical blocks $EE-$EF, taken from the main RAM.
            chain = chain.Elif((blk >= 0xee) & (blk < 0xf0),
                base.eq(eth_base),
                byte_off.eq(phys - 0xee000),
            )
        chain = chain.Elif(blk < 0xf0,
            base.eq(ram_base),
            byte_off.eq(phys - 0x10000),
        ).Else(
            base.eq(flash_base),
            byte_off.eq(Cat(phys[:16], self.flash_window)),
        )
        self.comb += chain

        # Rdata lane select.
        lane_dat = Signal(8)
        self.comb += Case(lane_r, {i: lane_dat.eq(mem.dat_r[8*i:8*(i + 1)]) for i in range(4)})

        if bootrom is not None:
            self.comb += rom_port.adr.eq(adr_r[:8])

        # BRAM fast path.
        fast_rd_dat = Signal(8)
        if bram_port is not None:
            bram_adr_bits = len(bram_port.adr)
            bram_hit = Signal()
            self.comb += bram_hit.eq(~mmu.is_io & (blk < 0x10) &
                ~(self.rom_active & ~self.we & (self.adr[8:16] == 0xFF)))     # the boot ROM overlay reads take the slow path
            fast_lane = Signal(2)
            self.comb += fast_lane.eq(phys[:2])
            self.comb += Case(lane_r, {i: fast_rd_dat.eq(bram_port.dat_r[8*i:8*(i + 1)]) for i in range(4)})
            self.comb += bram_port.dat_w.eq(Cat(self.dout, self.dout, self.dout, self.dout))


        # Main RAM cache.
        cache_rd_dat = Signal(8)
        if cache_words:
            assert cache_words & (cache_words - 1) == 0 and cache_words >= 2048, "the tag (18 - index bits) plus the valid bit must fit one byte lane"
            idx_bits = cache_words.bit_length() - 1
            tag_bits = 18 - idx_bits
            # (plain specials, no attributes: LiteX's AutoCSR would otherwise export a Memory as a CSR memory region)
            cmem  = Memory(40, cache_words)                           # bytes 0-3: the word, byte 4: {valid, tag}
            cport = cmem.get_port(write_capable=True, we_granularity=8)
            self.specials += cmem, cport
            c_index   = Signal(idx_bits)
            c_tag     = Signal(tag_bits)
            cacheable = Signal()
            self.comb += [
                c_index.eq(phys[2:2 + idx_bits]),
                c_tag.eq(phys[2 + idx_bits:20]),
                cacheable.eq(~mmu.is_io & (blk >= cache_first) & (blk < cache_end) &
                    ~(self.rom_active & ~self.we & (self.adr[8:16] == 0xFF))),
            ]
            # Invalidate: a counter walks over all entries and clears the valid bit.
            flushing      = Signal()
            flush_pending = Signal(reset=1)
            flush_cnt     = Signal(idx_bits)
            flush_ev      = Signal()
            self.sync += [
                If(flush_ev | self.cache_flush | self.rst, flush_pending.eq(1)),
                If(flush_pending & idle & ~self.req & ~flushing,
                    flush_pending.eq(0),
                    flushing.eq(1),
                    flush_cnt.eq(0),
                ).Elif(flushing,
                    flush_cnt.eq(flush_cnt + 1),
                    If(flush_cnt == cache_words - 1, flushing.eq(0)),
                ),
            ]
            self.comb += [
                cport.adr.eq(Mux(flushing, flush_cnt, c_index)),
                If(flushing,
                    cport.we.eq(1 << 4),
                    cport.dat_w.eq(0),
                ),
            ]
            cache_on = Signal()
            self.comb += cache_on.eq(self.cache_enable & ~flushing)
            entry   = cport.dat_r
            c_hit   = Signal()
            self.comb += c_hit.eq(entry[39] & (entry[32:32 + tag_bits] == c_tag))
            merged  = Signal(32)
            self.comb += merged.eq(Cat(*[Mux(lane_r == i, din_r, entry[8*i:8*(i + 1)]) for i in range(4)]))
            self.comb += Case(lane_r, {i: cache_rd_dat.eq(entry[8*i:8*(i + 1)]) for i in range(4)})
            fill_r = Signal()
            tag_byte = Cat(c_tag, *([Constant(0, 7 - tag_bits)] if tag_bits < 7 else []), Constant(1, 1))      # {valid, 0.., tag}
            ev_hit, ev_miss = Signal(), Signal()
            self.sync += [
                If(ev_hit,  self.cache_hits.eq(self.cache_hits + 1)),
                If(ev_miss, self.cache_misses.eq(self.cache_misses + 1)),
            ]

        fsm.act("IDLE",
            If(self.req,
                NextValue(adr_r, self.adr),
                NextValue(we_r,  self.we),
                NextValue(din_r, self.dout),
                NextValue(wr_full_r, 0),
                *([NextValue(fill_r, 0)] if cache_words else []),
                *([If(bram_hit,
                    bram_port.adr.eq(phys[2:2 + bram_adr_bits]),
                    If(self.we,
                        If(self.wp_enable & (blk == self.wp_block),
                            self.wp_hit.eq(1),
                        ).Else(
                            bram_port.we.eq(1 << fast_lane),
                        ),
                        self.done.eq(1),
                        self.chain.eq(1),
                        NextState("RELEASE")
                    ).Else(
                        NextValue(lane_r, fast_lane),
                        NextState("FASTRD")
                    )
                ).Else(
                    *([If(cacheable & cache_on,
                        NextValue(lane_r, phys[:2]),
                        NextState("CLOOK")
                    ).Else(
                        NextState("DECODE")
                    )] if cache_words else [NextState("DECODE")])
                )] if bram_port is not None else
                [*([If(cacheable & cache_on,
                    NextValue(lane_r, phys[:2]),
                    NextState("CLOOK")
                ).Else(
                    NextState("DECODE")
                )] if cache_words else [NextState("DECODE")])])
            )
        )
        if cache_words:
            fsm.act("CLOOK",
                If(c_hit,
                    ev_hit.eq(1),
                    If(we_r,
                        cport.we.eq(1 << lane_r),
                        cport.dat_w.eq(Cat(din_r, din_r, din_r, din_r, din_r)),
                        NextValue(wr_word, merged),
                        NextValue(wr_full_r, 1),
                        NextState("DECODE")
                    ).Else(
                        self.done.eq(1),
                        self.chain.eq(1),
                        NextState("RELEASE")
                    )
                ).Else(
                    ev_miss.eq(1),
                    NextValue(fill_r, ~we_r),
                    NextState("DECODE")
                )
            )
        fsm.act("FASTRD",
            self.done.eq(1),
            self.chain.eq(1),
            NextState("RELEASE")
        )
        fsm.act("DECODE",
            If(mmu.is_io,
                If(mmu.is_mmu,
                    mmu.we.eq(we_r),
                    NextValue(rdata, mmu.dout),
                    NextState("DONE")
                ).Elif((adr_r[7:11] == 0xf) & (with_dev & (adr_r[5:7] == 1)),
                    NextState("DEV")
                ).Elif(adr_r[7:11] == 0xf,
                    NextState("LOCAL")
                ).Else(
                    NextState("CSR")
                )
            ).Elif(self.rom_active & ~we_r & (adr_r[8:16] == 0xFF),
                # boot ROM overlay: $FF00-$FFFF read from the ROM (a one cycle access, no bus)
                NextValue(rdata, rom_dat),
                NextState("DONE")
            ).Else(
                NextValue(lane_r,  phys[:2]),
                NextValue(mem_adr, (base + byte_off) >> 2),
                NextState("MEM")
            )
        )
        fsm.act("LOCAL",
            self.local_stb.eq(1),
            NextValue(rdata, self.local_dout),
            NextState("DONE")
        )
        fsm.act("DEV",
            self.dev_stb.eq(1),
            If(self.dev_ack,
                NextValue(rdata, self.dev_dout),
                NextState("DONE")
            )
        )
        fsm.act("CSR",
            csr.stb.eq(1),
            *([If(we_r & Cat(*[adr_r[7:11] == slot for slot in cache_flush_slots]) != 0, flush_ev.eq(1))] if cache_words and cache_flush_slots else []),
            If(csr.ack,
                NextValue(rdata, csr.dout),
                NextState("DONE")
            )
        )
        fsm.act("MEM",
            mem.cyc.eq(1),
            mem.stb.eq(1),
            mem.we.eq(we_r),
            If(mem.ack,
                NextValue(rdata, lane_dat),
                *([If(fill_r & ~flushing,
                    cport.we.eq(0b11111),
                    cport.dat_w.eq(Cat(mem.dat_r, tag_byte)),
                )] if cache_words else []),
                NextState("DONE")
            )
        )
        fsm.act("DONE",
            self.done.eq(1),
            NextState("RELEASE")
        )
        # The request must drop before the next access can start: exactly one access per request.
        fsm.act("RELEASE",
            If(~self.req,
                NextState("IDLE")
            )
        )
        din_src = rdata
        if cache_words:
            din_src = Mux(fsm.ongoing("CLOOK"), cache_rd_dat, din_src)
        if bram_port is not None:
            din_src = Mux(fsm.ongoing("FASTRD"), fast_rd_dat, din_src)
        self.comb += self.din.eq(din_src)
