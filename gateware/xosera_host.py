#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# Adapter between the 6502 bridge's device port (sys clock, one byte access with wait states) and the Xosera host bus
# (pixel clock, active-low CS strobe, 4-bit register number, byte select, 8-bit data).
#
# 6502 view: 16 registers of 16 bit at $EFA0: register n at base + 2n (high byte, even) and base + 2n + 1 (low byte, odd), the
# layout the xoboing demo uses (XOSERA_BASE + addr*2 [+ 1]).
#
# Xosera's bus_interface samples the bus signals through synchronizers and acts on the assertion of CS (a write or read strobe about
# 4 pixel clocks later); read data is combinational from the synchronized register number and byte select and is valid from the third
# pixel clock after CS falls, until the read strobe's side effects (the pre-read of the next data word after the odd byte) change it.
# So the adapter holds CS low for CS_LOW pixel clocks, samples the read data in pixel clock SAMPLE after CS fell (before the side effects
# of the strobe show), and keeps the bus signals stable until HOLD pixel clocks after CS fell.
#
# Flow control. Xosera drops an access that arrives while an earlier one is still being served (an XR write right after the XR address
# was set, while the XR pre-read is pending: found in the simulation); it flags this in `mem_wait`, bit 7 of the low byte of XM_SYS_CTRL
# (register 8). A 1 MHz 6502 never gets that close, this one does, so after every access the adapter reads XM_SYS_CTRL itself until
# `mem_wait` is clear and only then acknowledges the 6502.
#
# The handshake between the two clock domains is a toggle (request) and a toggle (acknowledge) through two-flop synchronizers; the
# captured request and the captured read data are stable while the other domain looks at them.

from migen import *
from migen.genlib.cdc import MultiReg

from litex.gen import *

# Pixel clock cycles, counted from the first one with CS low (cnt = 0).
CS_LOW   = 6    # CS low time
SAMPLE   = 4    # read data is sampled at the end of this cycle (the strobe becomes visible in Xosera in cycle 4)
HOLD     = 10   # bus signals stay stable until this cycle
MAX_POLL = 255  # polls of mem_wait per access; then the access is acknowledged anyway

XM_SYS_CTRL = 8

class XoseraHost(LiteXModule):
    def __init__(self, cd_pix="pix", cs_low=CS_LOW, sample=SAMPLE, hold=HOLD, poll=True, max_poll=MAX_POLL):
        # Bridge side (sys clock): `stb` is held until the one-cycle pulse `ack`.
        self.stb  = Signal()
        self.adr  = Signal(5)    # [4:1] register number, [0] byte select (0 = even/high byte)
        self.we   = Signal()
        self.din  = Signal(8)
        self.dout = Signal(8)
        self.ack  = Signal()
        # Pixel domain: Xosera is out of reset and takes bus cycles. A request that arrives earlier waits (the CPU stalls in the device port): a register write during the power-up reset
        # (gateware/xosera.py) would be lost, and a fast CPU bridge reaches the first access well within it.
        self.ready = Signal(reset=1)

        # Xosera side (pixel clock domain).
        self.bus_cs_n    = Signal(reset=1)
        self.bus_rd_nwr  = Signal()
        self.bus_reg_num = Signal(4)
        self.bus_bytesel = Signal()
        self.bus_data_i  = Signal(8)
        self.bus_data_o  = Signal(8)

        # # #

        assert sample < cs_low <= hold

        req_tgl = Signal()   # sys domain: toggles per request
        ack_tgl = Signal()   # pixel domain: toggles per completed access
        c_we    = Signal()   # request, captured in sys (stable while the access runs)
        c_adr   = Signal(5)
        c_din   = Signal(8)
        rd_cap  = Signal(8)  # read data of the access, captured in the pixel domain
        busy    = Signal()   # mem_wait seen by the last poll
        polls   = Signal(8)

        # `dout` is valid during the `ack` pulse (the bridge latches it then): it follows the captured data, stable at that time.
        self.comb += self.dout.eq(rd_cap)

        # sys domain: capture the request, toggle, wait for the acknowledge toggle.
        ack_s    = Signal()
        ack_prev = Signal()
        self.specials += MultiReg(ack_tgl, ack_s, "sys")
        self.submodules.fsm = fsm = FSM(reset_state="IDLE")
        fsm.act("IDLE",
            If(self.stb,
                NextValue(c_we,  self.we),
                NextValue(c_adr, self.adr),
                NextValue(c_din, self.din),
                NextValue(req_tgl, ~req_tgl),
                NextState("WAIT")
            )
        )
        fsm.act("WAIT",
            If(ack_s != ack_prev,
                NextValue(ack_prev, ack_s),
                self.ack.eq(1),
                NextState("IDLE")
            )
        )

        # Pixel domain.
        req_s    = Signal()
        req_prev = Signal()
        cnt      = Signal(5)
        self.cnt, self.sample = cnt, sample   # for simulation traces
        self.specials += MultiReg(req_tgl, req_s, cd_pix)
        pfsm = FSM(reset_state="IDLE")
        pfsm = ClockDomainsRenamer(cd_pix)(pfsm)
        self.submodules.pfsm = pfsm
        pfsm.act("IDLE",
            If((req_s != req_prev) & self.ready,
                NextValue(req_prev, req_s),
                NextValue(self.bus_rd_nwr,  ~c_we),
                NextValue(self.bus_reg_num, c_adr[1:5]),
                NextValue(self.bus_bytesel, c_adr[0]),
                NextValue(self.bus_data_i,  c_din),
                NextValue(cnt, 0),
                NextValue(polls, 0),
                NextState("CS")
            )
        )
        pfsm.act("CS",
            NextValue(cnt, cnt + 1),
            If(cnt == sample,
                NextValue(rd_cap, self.bus_data_o)
            ),
            If(cnt == cs_low - 1,
                NextState("HOLD")
            )
        )
        if poll:
            pfsm.act("HOLD",
                NextValue(cnt, cnt + 1),
                If(cnt == hold - 1,
                    # Poll mem_wait: read the low byte of XM_SYS_CTRL.
                    NextValue(self.bus_rd_nwr,  1),
                    NextValue(self.bus_reg_num, XM_SYS_CTRL),
                    NextValue(self.bus_bytesel, 1),
                    NextValue(cnt, 0),
                    NextState("PCS")
                )
            )
            pfsm.act("PCS",
                NextValue(cnt, cnt + 1),
                If(cnt == sample,
                    NextValue(busy, self.bus_data_o[7])
                ),
                If(cnt == cs_low - 1,
                    NextState("PHOLD")
                )
            )
            pfsm.act("PHOLD",
                NextValue(cnt, cnt + 1),
                If(cnt == hold - 1,
                    NextValue(polls, polls + 1),
                    If(busy & (polls != max_poll),
                        NextValue(cnt, 0),
                        NextState("PCS")
                    ).Else(
                        NextValue(ack_tgl, ~ack_tgl),
                        NextState("IDLE")
                    )
                )
            )
        else:
            pfsm.act("HOLD",
                NextValue(cnt, cnt + 1),
                If(cnt == hold - 1,
                    NextValue(ack_tgl, ~ack_tgl),
                    NextState("IDLE")
                )
            )
        # CS is low in the CS and PCS states only (the first cycle of each has cnt = 0).
        if poll:
            self.comb += self.bus_cs_n.eq(~(pfsm.ongoing("CS") | pfsm.ongoing("PCS")))
        else:
            self.comb += self.bus_cs_n.eq(~pfsm.ongoing("CS"))
