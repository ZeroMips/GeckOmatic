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
    def __init__(self, csr_base, bram_base, ram_base, flash_base, eth_base=None, with_dev=False, bootrom=None):
        # CPU adapter side.
        self.req   = Signal()
        self.adr   = Signal(16)
        self.we    = Signal()
        self.dout  = Signal(8)   # Write data from the CPU.
        self.din   = Signal(8)   # Read data to the CPU.
        self.done  = Signal()
        self.rst   = Signal()    # 6502 reset: MMU back to the identity map.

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

        self.comb += [
            mmu.cpu_adr.eq(adr_r),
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
            mem.sel.eq(1 << lane_r),
            mem.adr.eq(mem_adr),
            mem.dat_w.eq(Cat(din_r, din_r, din_r, din_r)),
        ]

        # Physical address to bus address.
        phys    = mmu.phys_adr
        blk     = phys[12:20]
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
        self.fsm = fsm = FSM(reset_state="IDLE")
        fsm.act("IDLE",
            If(self.req,
                NextValue(adr_r, self.adr),
                NextValue(we_r,  self.we),
                NextValue(din_r, self.dout),
                NextState("DECODE")
            )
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
        self.comb += self.din.eq(rdata)
