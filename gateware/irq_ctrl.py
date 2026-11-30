#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# IRQ controller for the 6502 (cpu_type=None has no CPU interrupt controller).
#
#   IRQB = |(pending & mask)       (active high `irq` output, the adapter inverts for the real IRQB pin)
#
# Sources are level signals, numbered like the SoC IRQs (uart, timer0, ...): `sources[n]`. Pending is the live level
# of the sources; drivers acknowledge through the peripheral's own EV_PENDING, not here.

from migen import *

from litex.gen import *

from litex.soc.interconnect.csr import *

# IRQController ------------------------------------------------------------------------------------

class IRQController(LiteXModule):
    def __init__(self, n_sources=8):
        assert 1 <= n_sources <= 32
        self.sources = Signal(n_sources)
        self.irq     = Signal()

        self.pending = CSRStatus(n_sources, description="Live level of the IRQ sources.")
        self.mask    = CSRStorage(n_sources, description="IRQ enable mask (1 = source can raise IRQB).")

        # # #

        self.comb += [
            self.pending.status.eq(self.sources),
            self.irq.eq((self.sources & self.mask.storage) != 0),
        ]
