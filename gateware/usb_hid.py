#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# USB keyboard for the 6502 SoC: the low-speed HID host core (third_party/usb_hid_host, patched by gateware/usb_hid_rtl.py) on one USB port of the
# PMOD-USBHOST (bare D+/D-), its keyboard reports turned into key events for the 6502 (docs/PLAN-xosera-console.md).
#
#   usb domain (12 MHz)        sys domain
#   usb_hid_host --report--> hold registers --PulseSynchronizer--> HidKeyEvents --> event FIFO --> CSRs `event` / `next`
#
# HidKeyEvents compares each keyboard report (8 bytes: modifiers, reserved, 6 key usages) with the previous one and pushes events: first a release
# for every key that left the report, then a press for every new key, and a modifier-only event (usage 0) when only the modifiers changed.
# ErrorRollOver reports (usage 1 in the key array: too many keys) are ignored. Typematic repeat: the last pressed key repeats after `repeat_delay` ms
# every `repeat_rate` ms while it is held; a repeat is only queued when the FIFO is empty (no pile-up when nobody reads). Events that find the FIFO
# full are dropped and counted. A modifier-only event has `pressed` set while any modifier is down.
#
# Event word (CSR `event`, read byte 0 first): bits 0-7 HID usage, 8-15 modifiers (bit 8 left ctrl, 9 left shift, 10 left alt, 11 left GUI,
# 12-15 the right ones), bit 16 pressed, bit 17 repeat, bit 31 valid. Writing CSR `next` (byte 3 on the 6502) removes the event.

from functools import reduce
from operator import or_

from migen import *
from migen.genlib.cdc import MultiReg, PulseSynchronizer
from migen.genlib.fifo import SyncFIFO

from litex.gen import *

from litex.soc.interconnect.csr import *

from usb_hid_rtl import prepare_rtl

TYPE_NONE, TYPE_KEYBOARD, TYPE_MOUSE, TYPE_GAMEPAD = range(4)

EV_USAGE    = 0
EV_MODS     = 8
EV_PRESSED  = 16
EV_REPEAT   = 17
EV_VALID    = 31

# HidKeyEvents -------------------------------------------------------------------------------------

class HidKeyEvents(LiteXModule):
    """Keyboard reports in, key events out (sys domain).

    Inputs: `report` (one clock strobe), `data` (the 8 report bytes, byte 0 in bits 0-7), `keyboard` (a keyboard is attached; when it drops, the
    previous report is forgotten and the repeat stops), `tick` (one clock strobe every ms), `repeat_delay` / `repeat_rate` (ms, 0 = no repeat).
    Outputs: `source_valid` / `source_data` (18 bits: usage, modifiers, pressed, repeat) / `source_ready`, a first-word-fall-through FIFO;
    `dropped` (count of events lost to a full FIFO).
    """
    def __init__(self, depth=16):
        self.report       = Signal()
        self.data         = Signal(64)
        self.keyboard     = Signal()
        self.tick         = Signal()
        self.repeat_delay = Signal(16)
        self.repeat_rate  = Signal(16)
        self.source_valid = Signal()
        self.source_data  = Signal(18)
        self.source_ready = Signal()
        self.dropped      = Signal(8)

        # # #

        self.fifo = fifo = SyncFIFO(18, depth)
        self.comb += [
            self.source_valid.eq(fifo.readable),
            self.source_data.eq(fifo.dout),
            fifo.re.eq(self.source_ready),
        ]

        old_mods = Signal(8)
        new_mods = Signal(8)
        old = Array(Signal(8, name=f"old{i}") for i in range(6))
        new = Array(Signal(8, name=f"new{i}") for i in range(6))
        idx = Signal(3)

        # an event to push this clock
        push       = Signal()
        push_usage = Signal(8)
        push_rep   = Signal()
        push_press = Signal()
        self.comb += [
            fifo.din.eq(Cat(push_usage, new_mods, push_press, push_rep)),
            fifo.we.eq(push & fifo.writable),
        ]
        self.sync += If(push & ~fifo.writable & (self.dropped != 0xff), self.dropped.eq(self.dropped + 1))

        def contains(arr, value):
            return reduce(or_, [arr[i] == value for i in range(6)])

        rollover = Signal()
        self.comb += rollover.eq(reduce(or_, [self.data[16 + 8*i:24 + 8*i] == 1 for i in range(6)]))

        # typematic repeat
        rep_key = Signal(8)
        rep_cnt = Signal(16)
        start     = Signal()
        do_repeat = Signal()

        self.fsm = fsm = FSM(reset_state="IDLE")
        self.comb += [
            start.eq(self.report & self.keyboard & ~rollover),
            do_repeat.eq(fsm.ongoing("IDLE") & ~start & self.keyboard & (rep_key != 0) & (rep_cnt == 0) &
                         (self.repeat_delay != 0) & (self.repeat_rate != 0) & ~fifo.readable),
        ]
        fsm.act("IDLE",
            If(~self.keyboard,
                NextValue(rep_key, 0), NextValue(old_mods, 0), *[NextValue(old[i], 0) for i in range(6)],
            ).Elif(start,
                NextValue(new_mods, self.data[0:8]),
                *[NextValue(new[i], self.data[16 + 8*i:24 + 8*i]) for i in range(6)],
                NextValue(idx, 0),
                NextState("RELEASE"),
            ).Elif(do_repeat,
                push.eq(1), push_usage.eq(rep_key), push_press.eq(1), push_rep.eq(1),
            ),
        )
        fsm.act("RELEASE",
            If((old[idx] != 0) & ~contains(new, old[idx]),
                push.eq(1), push_usage.eq(old[idx]),
                If(old[idx] == rep_key, NextValue(rep_key, 0)),
            ),
            NextValue(idx, idx + 1),
            If(idx == 5, NextValue(idx, 0), NextState("PRESS")),
        )
        new_key = Signal()
        self.comb += new_key.eq((new[idx] != 0) & ~contains(old, new[idx]))
        changed = Signal()
        self.sync += If(fsm.ongoing("IDLE"), changed.eq(0)).Elif(push, changed.eq(1))
        fsm.act("PRESS",
            If(new_key,
                push.eq(1), push_usage.eq(new[idx]), push_press.eq(1),
                NextValue(rep_key, new[idx]),
            ),
            NextValue(idx, idx + 1),
            If(idx == 5, NextState("MODS")),
        )
        fsm.act("MODS",
            If(~changed & (new_mods != old_mods),
                push.eq(1), push_usage.eq(0), push_press.eq(new_mods != 0),
            ),
            NextValue(old_mods, new_mods),
            *[NextValue(old[i], new[i]) for i in range(6)],
            NextState("IDLE"),
        )

        # repeat timer: (re)loaded with the delay on every press of a new key, then counts ms; reloaded with the rate after each repeat
        self.sync += [
            If(fsm.ongoing("PRESS") & new_key,
                rep_cnt.eq(self.repeat_delay),
            ).Elif(do_repeat,
                rep_cnt.eq(self.repeat_rate),
            ).Elif(self.tick & (rep_cnt != 0),
                rep_cnt.eq(rep_cnt - 1),
            ),
        ]

# UsbHidHost ---------------------------------------------------------------------------------------

class UsbHidHost(LiteXModule):
    """One USB port with the HID host core, its key events and CSRs. `pads` has `dp` and `dm` (or is None: the test bench drives `dp_i`, `dm_i`
    and reads `dp_o`, `dm_o`, `oe`). Needs a 12 MHz clock domain `cd_usb`. `interval` is the core's 1 ms frame in usb clocks - 1 (simulation)."""
    def __init__(self, platform, pads, sys_clk_freq, gateware_dir, cd_usb="usb", interval=12001):
        self.dp_i, self.dm_i = Signal(), Signal()
        self.dp_o, self.dm_o, self.oe = Signal(), Signal(), Signal()

        self.status = CSRStatus(description="Port status.", fields=[
            CSRField("type",  size=2, description="Attached device: 0 none, 1 keyboard, 2 mouse, 3 other HID (gamepad)."),
            CSRField("error", size=1, description="Connection or protocol error (the core's watchdog)."),
            CSRField("valid", size=1, description="An event is waiting in `event`."),
            CSRField("dm",    size=1, description="Line state of D- (after `swap`): 1 when idle with a low-speed device attached."),
            CSRField("dp",    size=1, description="Line state of D+ (after `swap`): 1 when idle with a full-speed device attached (not supported)."),
        ])
        self.ctrl = CSRStorage(description="Port control.", fields=[
            CSRField("swap", size=1, description="Swap D+ and D- (the PMOD-USBHOST's row order is unverified: with an idle low-speed device "
                                                 "attached, `status.dm` must read 1, otherwise set this bit)."),
        ])
        self.event = CSRStatus(32, description="Oldest key event: usage [7:0], modifiers [15:8], pressed [16], repeat [17], valid [31].")
        self.next  = CSR()
        self.next.description = "Write: remove the event shown in `event`."
        self.report  = CSRStatus(64, description="Last report of the device (raw, 8 bytes, byte 0 in bits 7:0).")
        self.reports = CSRStatus(16, description="Count of 8 byte reports received.")
        self.dropped = CSRStatus(8,  description="Count of key events lost to a full FIFO (saturates).")
        self.repeat_delay = CSRStorage(16, reset=500, description="Typematic delay in ms (0: no repeat).")
        self.repeat_rate  = CSRStorage(16, reset=33,  description="Typematic period in ms (0: no repeat).")

        # # #

        for f in prepare_rtl(gateware_dir):
            platform.add_source(f)

        if pads is not None:
            from migen.fhdl.specials import Tristate
            self.specials += [
                Tristate(pads.dp, self.dp_o, self.oe, self.dp_i),
                Tristate(pads.dm, self.dm_o, self.oe, self.dm_i),
            ]

        # D+/D- as the core sees them (`ctrl.swap` exchanges the two pins)
        swap = Signal()
        self.specials += MultiReg(self.ctrl.fields.swap, swap, odomain=cd_usb)
        core_dp_i, core_dm_i, core_dp_o, core_dm_o = Signal(), Signal(), Signal(), Signal()
        self.comb += [
            If(swap,
                core_dp_i.eq(self.dm_i), core_dm_i.eq(self.dp_i), self.dp_o.eq(core_dm_o), self.dm_o.eq(core_dp_o),
            ).Else(
                core_dp_i.eq(self.dp_i), core_dm_i.eq(self.dm_i), self.dp_o.eq(core_dp_o), self.dm_o.eq(core_dm_o),
            ),
        ]
        line_dp, line_dm = Signal(), Signal()
        self.specials += [MultiReg(core_dp_i, line_dp), MultiReg(core_dm_i, line_dm)]

        # core (usb domain)
        typ         = Signal(2)
        report      = Signal()
        report_len  = Signal(4)
        conerr      = Signal()
        hid_report  = Signal(64)
        self.specials += Instance("usb_hid_host",
            p_INTERVAL      = interval,
            i_usbclk        = ClockSignal(cd_usb),
            i_usbrst_n      = ~ResetSignal(cd_usb),
            i_usb_dp_i      = core_dp_i,
            i_usb_dm_i      = core_dm_i,
            o_usb_dp_o      = core_dp_o,
            o_usb_dm_o      = core_dm_o,
            o_usb_oe        = self.oe,
            o_report_len    = report_len,
            o_typ           = typ,
            o_report        = report,
            o_conerr        = conerr,
            o_key_modifiers = Signal(8), o_key1 = Signal(8), o_key2 = Signal(8), o_key3 = Signal(8), o_key4 = Signal(8),
            o_mouse_btn     = Signal(8), o_mouse_dx = Signal(8), o_mouse_dy = Signal(8),
            o_game_l = Signal(), o_game_r = Signal(), o_game_u = Signal(), o_game_d = Signal(),
            o_game_a = Signal(), o_game_b = Signal(), o_game_x = Signal(), o_game_y = Signal(), o_game_sel = Signal(), o_game_sta = Signal(),
            o_dbg_hid_report = hid_report,
        )

        # usb -> sys: full (8 byte) reports through hold registers, stable for at least a ms after the pulse (the core polls every 10 ms)
        hold = Signal(64)
        hold_stb = Signal()
        sync_usb = getattr(self.sync, cd_usb)
        self.comb += hold_stb.eq(report & (report_len == 8))
        sync_usb += If(hold_stb, hold.eq(hid_report))
        hold_d = Signal()       # the pulse one usb clock later, when `hold` has the report
        sync_usb += hold_d.eq(hold_stb)
        self.ps = ps = PulseSynchronizer(cd_usb, "sys")
        self.comb += ps.i.eq(hold_d)

        typ_s, conerr_s = Signal(2), Signal()
        self.specials += [MultiReg(typ, typ_s), MultiReg(conerr, conerr_s)]

        data = Signal(64)
        count = Signal(16)
        self.sync += If(ps.o, data.eq(hold), count.eq(count + 1))
        data_stb = Signal()
        self.sync += data_stb.eq(ps.o)

        # 1 ms tick
        div = int(round(sys_clk_freq / 1000))
        ms = Signal(max=div)
        tick = Signal()
        self.sync += [tick.eq(ms == 0), If(ms == 0, ms.eq(div - 1)).Else(ms.eq(ms - 1))]

        self.keys = keys = HidKeyEvents()
        self.comb += [
            keys.report.eq(data_stb),
            keys.data.eq(data),
            keys.keyboard.eq(typ_s == TYPE_KEYBOARD),
            keys.tick.eq(tick),
            keys.repeat_delay.eq(self.repeat_delay.storage),
            keys.repeat_rate.eq(self.repeat_rate.storage),
            keys.source_ready.eq(self.next.re),
            self.status.fields.type.eq(typ_s),
            self.status.fields.error.eq(conerr_s),
            self.status.fields.valid.eq(keys.source_valid),
            self.status.fields.dm.eq(line_dm),
            self.status.fields.dp.eq(line_dp),
            self.event.status.eq(Cat(keys.source_data, Constant(0, 13), keys.source_valid)),
            self.report.status.eq(data),
            self.reports.status.eq(count),
            self.dropped.status.eq(keys.dropped),
        ]
