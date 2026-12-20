#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# CPU control registers (host and 6502 visible through a CSR slot). All 6502 iteration is possible without a
# bitstream reload.
#
#   control.reset : hold the 6502 in reset (reset value 1: the host loads memory first, then releases).
#   control.halt  : stop starting new 6502 cycles (the current cycle completes).
#   step          : write 1 to let exactly one 6502 cycle run while halted.
#   status        : bit0 held in reset, bit1 halted, bit2 cycle in progress.
#
# Planned (needs the SYNC pin of the real W65C02S, the soft core has none): step to the next SYNC, breakpoint
# address comparator on SYNC cycles, cycle trace buffer.
#
# Adapter contract: the adapter starts a 6502 cycle only when `may_run` is 1 and pulses `cycle_start` when it does.

from migen import *

from litex.gen import *

from litex.soc.interconnect.csr import *

# CPUControl ---------------------------------------------------------------------------------------

class CPUControl(LiteXModule):
    def __init__(self, reset_hold=1):
        # reset_hold: reset value of control.reset (1: the host releases the 6502 after loading memory; 0: runs
        # after the power-up reset, used by the simulation).
        self.cycle_start = Signal()  # From the adapter: a cycle begins now.
        self.busy        = Signal()  # From the adapter: a cycle is in progress.
        self.may_run     = Signal()  # To the adapter: a new cycle may start.
        self.cpu_rst     = Signal()  # To the adapter / bridge: 6502 reset.
        self.external_halt = Signal() # From the bus trace (hardware breakpoint): stop starting cycles; `step` still works.

        self.control = CSRStorage(fields=[
            CSRField("reset", size=1, offset=0, reset=reset_hold, description="Hold the 6502 in reset."),
            CSRField("halt",  size=1, offset=1, reset=0, description="Do not start new 6502 cycles."),
        ])
        self.step   = CSRStorage(1, description="Write 1: run one 6502 cycle while halted.")
        self.bootrom = CSRStorage(1, reset=1, description="1: after a 6502 reset the boot ROM runs (it loads the BIOS from the flash if there is one); 0: the 6502 starts through the vector of the BRAM as loaded by the host.")
        self.reboot = CSRStorage(1, description="Write 1: reset the 6502 (a short pulse, it starts again by itself): from the 6502 this is a warm reboot into the boot ROM.")
        self.status = CSRStatus(fields=[
            CSRField("reset", size=1, offset=0),
            CSRField("halt",  size=1, offset=1),
            CSRField("busy",  size=1, offset=2),
            CSRField("trace_halt", size=1, offset=3, description="Halted by the bus trace (breakpoint)."),
        ])

        # # #

        # Power-up reset: a few cycles of 6502 reset even if control.reset is released, so that the core and the MMU
        # always start from a defined state.
        por = Signal(4, reset=15)
        self.sync += If(por != 0, por.eq(por - 1))

        rb = Signal(4)
        self.sync += [
            If(self.reboot.re & self.reboot.storage[0], rb.eq(15)).Elif(rb != 0, rb.eq(rb - 1)),
        ]

        step_pending = Signal()
        self.sync += [
            If(self.step.re & self.step.storage[0],
                step_pending.eq(1)
            ),
            If(self.cycle_start,
                step_pending.eq(0)
            ),
        ]
        self.comb += [
            self.cpu_rst.eq(self.control.fields.reset | (por != 0) | (rb != 0)),
            self.may_run.eq(~self.cpu_rst & ((~self.control.fields.halt & ~self.external_halt) | step_pending)),
            self.status.fields.reset.eq(self.control.fields.reset),
            self.status.fields.halt.eq(self.control.fields.halt),
            self.status.fields.busy.eq(self.busy),
            self.status.fields.trace_halt.eq(self.external_halt),
        ]

    def mirror_mmu(self, regs):
        """Read-only CSR copy of the 16 MMU registers (mmu_map0..3, four 8-bit registers each, register 0 in the low byte): the host cannot
        see them on the bus, and needs them to show the CPU address space (tools/geckos_target.py)."""
        self.mmu_maps = []
        for k in range(4):
            c = CSRStatus(32, name=f"mmu_map{k}")
            setattr(self, f"mmu_map{k}", c)
            self.comb += c.status.eq(Cat(*[regs[4*k + j] for j in range(4)]))
            self.mmu_maps.append(c)

    def add_cache(self, bridge):
        """CSRs of the bridge's main RAM cache (added last so that no existing CSR address moves): `cache_enable` (reset 1), `cache_flush` (write 1: invalidate), `cache_hits` /
        `cache_misses` (lookup counters, free running). The cache is also invalidated when the host resumes a halted 6502 or steps it, and when `cache_enable` is written (lines stay stale while the cache is off): the memory may have changed meanwhile."""
        self.cache_enable = CSRStorage(1, reset=1, description="1: the main RAM cache of the CPU bridge is used, 0: every main RAM access goes to the bus.")
        self.cache_flush  = CSRStorage(1, description="Write 1: invalidate the main RAM cache (it takes a few thousand clocks, the CPU runs uncached meanwhile).")
        self.cache_hits   = CSRStatus(32, description="Main RAM cache lookups that hit.")
        self.cache_misses = CSRStatus(32, description="Main RAM cache lookups that missed.")
        halted      = Signal()
        halted_prev = Signal()
        resume      = Signal()
        self.comb += [
            halted.eq(self.control.fields.halt | self.external_halt),
            resume.eq(halted_prev & ~halted),
        ]
        self.sync += halted_prev.eq(halted)
        self.comb += [
            bridge.cache_enable.eq(self.cache_enable.storage[0]),
            bridge.cache_flush.eq((self.cache_flush.re & self.cache_flush.storage[0]) | self.cache_enable.re | resume | (self.step.re & self.step.storage[0])),
            self.cache_hits.status.eq(bridge.cache_hits),
            self.cache_misses.status.eq(bridge.cache_misses),
        ]

    def add_wprot(self, bridge):
        """Write protect for debugging (added last so that no existing CSR address moves): `wprot` (enable, block) makes the bridge drop CPU writes to one
        physical BRAM block, e.g. $0F (the GeckOS kernel: nothing writes it after the boot). `wprot_count` counts the dropped writes, `wprot_first` holds
        the first one (CPU address, data, block) until `wprot` is written again. Off after reset: the BIOS loads the kernel into that block."""
        self.wprot = CSRStorage(fields=[
            CSRField("enable", size=1, offset=0, description="1: drop CPU writes to physical block `block`."),
            CSRField("block",  size=8, offset=8, description="The protected physical block (BRAM, below $10)."),
        ])
        self.wprot_count = CSRStatus(32, description="Writes dropped since `wprot` was last written.")
        self.wprot_first = CSRStatus(fields=[
            CSRField("adr",   size=16, offset=0,  description="CPU address of the first dropped write."),
            CSRField("data",  size=8,  offset=16, description="Its data."),
            CSRField("valid", size=1,  offset=24, description="A write was dropped."),
        ])
        count = Signal(32)
        first = Signal(25)
        self.sync += [
            If(self.wprot.re,
                count.eq(0),
                first.eq(0),
            ).Elif(bridge.wp_hit,
                count.eq(count + 1),
                If(~first[24], first.eq(Cat(bridge.wp_adr, bridge.wp_data, Constant(1, 1)))),
            ),
        ]
        self.comb += [
            bridge.wp_enable.eq(self.wprot.fields.enable),
            bridge.wp_block.eq(self.wprot.fields.block),
            self.wprot_count.status.eq(count),
            self.wprot_first.status.eq(first),
        ]
