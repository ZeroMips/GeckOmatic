#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# USB keyboard (gateware/usb_hid.py, gateware/usb_hid_rtl.py):
#   - HidKeyEvents in Migen simulation: reports in, key events out (release before press, modifier-only events, ErrorRollOver ignored,
#     typematic repeat, full FIFO, disconnect).
#   - the patched usb_hid_host core with a behavioural low-speed keyboard in iverilog (tests/usb/usb_kbd_tb.v): enumeration and reports, with the
#     device's turnaround at both ends of the USB range and its bit clock 1.5 % off (skipped without iverilog).
#   - the whole port (core, clock domain crossing, key events) converted to Verilog with the same keyboard model: events arrive in the sys domain.

import os
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "gateware"))

from migen import *

from usb_hid import HidKeyEvents, EV_PRESSED, EV_REPEAT

HERE = os.path.dirname(os.path.abspath(__file__))

def report(mods=0, *keys):
    keys = list(keys) + [0] * (6 - len(keys))
    data = mods
    for i, k in enumerate(keys):
        data |= k << (16 + 8 * i)
    return data

class KeyEventsTB:
    def __init__(self, depth=16):
        self.dut = HidKeyEvents(depth=depth)
        self.events = []

    def send(self, data):
        dut = self.dut
        yield dut.data.eq(data)
        yield dut.report.eq(1)
        yield
        yield dut.report.eq(0)
        for _ in range(20):
            yield

    def drain(self, n=None):
        dut = self.dut
        out = []
        while (yield dut.source_valid) and (n is None or len(out) < n):
            d = yield dut.source_data
            out.append((d & 0xff, (d >> 8) & 0xff, (d >> EV_PRESSED) & 1, (d >> EV_REPEAT) & 1))
            yield dut.source_ready.eq(1)
            yield
            yield dut.source_ready.eq(0)
            yield
        return out

def run(tb, gen):
    run_simulation(tb.dut, gen(tb.dut))

class TestHidKeyEvents(unittest.TestCase):
    def test_press_release(self):
        tb = KeyEventsTB()
        got = []
        def gen(dut):
            yield dut.keyboard.eq(1)
            yield dut.repeat_delay.eq(0)
            yield dut.repeat_rate.eq(0)
            yield
            yield from tb.send(report(0, 0x04))              # a down
            got.append((yield from tb.drain()))
            yield from tb.send(report(0, 0x04, 0x05))        # b down
            got.append((yield from tb.drain()))
            yield from tb.send(report(0, 0x05))              # a up
            got.append((yield from tb.drain()))
            yield from tb.send(report(0x02, 0x06))           # b up, shift + c down: release first, with the new modifiers
            got.append((yield from tb.drain()))
            yield from tb.send(report(0x02, 0x06))           # same report again: nothing
            got.append((yield from tb.drain()))
            yield from tb.send(report(0x00, 0x06))           # shift up only: modifier-only event
            got.append((yield from tb.drain()))
            yield from tb.send(report(0x00))                 # c up
            got.append((yield from tb.drain()))
        run(tb, gen)
        self.assertEqual(got, [
            [(0x04, 0, 1, 0)],
            [(0x05, 0, 1, 0)],
            [(0x04, 0, 0, 0)],
            [(0x05, 2, 0, 0), (0x06, 2, 1, 0)],
            [],
            [(0x00, 0, 0, 0)],
            [(0x06, 0, 0, 0)],
        ])

    def test_rollover_and_disconnect(self):
        tb = KeyEventsTB()
        got = []
        def gen(dut):
            yield dut.keyboard.eq(1)
            yield
            yield from tb.send(report(0, 0x04, 0x05))
            got.append((yield from tb.drain()))
            yield from tb.send(report(0, 1, 1, 1, 1, 1, 1))  # ErrorRollOver: ignored
            got.append((yield from tb.drain()))
            yield from tb.send(report(0, 0x04))              # b up
            got.append((yield from tb.drain()))
            yield dut.keyboard.eq(0)                         # unplugged: state forgotten
            for _ in range(4):
                yield
            yield from tb.send(report(0, 0x07))              # no keyboard: ignored
            got.append((yield from tb.drain()))
            yield dut.keyboard.eq(1)
            yield
            yield from tb.send(report(0, 0x04))              # a down again: a press, no release of the old state
            got.append((yield from tb.drain()))
        run(tb, gen)
        self.assertEqual(got, [
            [(0x04, 0, 1, 0), (0x05, 0, 1, 0)],
            [],
            [(0x05, 0, 0, 0)],
            [],
            [(0x04, 0, 1, 0)],
        ])

    def test_repeat(self):
        tb = KeyEventsTB()
        got = []
        def gen(dut):
            yield dut.keyboard.eq(1)
            yield dut.repeat_delay.eq(5)
            yield dut.repeat_rate.eq(2)
            yield
            def ticks(n):
                for _ in range(n):
                    yield dut.tick.eq(1)
                    yield
                    yield dut.tick.eq(0)
                    for _ in range(3):
                        yield
            yield from tb.send(report(0x02, 0x04))
            got.append((yield from tb.drain()))
            yield from ticks(4)
            got.append((yield from tb.drain()))                  # before the delay: nothing
            yield from ticks(2)
            got.append((yield from tb.drain()))                  # first repeat
            yield from ticks(4)                                  # 2 more due, read late: only one queued (no pile-up) ...
            got.append((yield from tb.drain()))
            yield from tb.send(report(0x02, 0x04, 0x05))          # ... the other one is sent when the FIFO is empty; b down: b repeats now
            got.append((yield from tb.drain()))
            yield from ticks(6)
            got.append((yield from tb.drain()))
            yield from tb.send(report(0x02, 0x04))               # b up: repeat stops (a is not resumed)
            got.append((yield from tb.drain()))
            yield from ticks(10)
            got.append((yield from tb.drain()))
        run(tb, gen)
        self.assertEqual(got, [
            [(0x04, 2, 1, 0)],
            [],
            [(0x04, 2, 1, 1)],
            [(0x04, 2, 1, 1)],
            [(0x04, 2, 1, 1), (0x05, 2, 1, 0)],
            [(0x05, 2, 1, 1)],
            [(0x05, 2, 0, 0)],
            [],
        ])

    def test_full_fifo(self):
        tb = KeyEventsTB(depth=4)
        got = []
        def gen(dut):
            yield dut.keyboard.eq(1)
            yield
            yield from tb.send(report(0, 4, 5, 6, 7, 8, 9))       # 6 presses, room for 4
            got.append((yield from tb.drain()))
            got.append((yield dut.dropped))
        run(tb, gen)
        self.assertEqual(got, [[(k, 0, 1, 0) for k in (4, 5, 6, 7)], 2])

# iverilog: the core and the whole port with the keyboard model ------------------------------------

def iverilog():
    return shutil.which("iverilog") and shutil.which("vvp")

def run_tb(sources, params, top="usb_kbd_tb", defines=()):
    with tempfile.TemporaryDirectory() as d:
        vvp = os.path.join(d, "tb.vvp")
        cmd = ["iverilog", "-g2012", "-s", top, "-o", vvp] + [f"-D{x}" for x in defines] + [f"-P{top}.{k}={v}" for k, v in params.items()] + sources
        subprocess.run(cmd, check=True, capture_output=True, text=True)
        r = subprocess.run(["vvp", "-n", vvp], capture_output=True, text=True, timeout=600, cwd=d)
        return r.stdout + r.stderr

@unittest.skipUnless(iverilog(), "iverilog not found")
class TestUsbHidCore(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from usb_hid_rtl import prepare_rtl
        cls.tmp = tempfile.TemporaryDirectory()
        cls.rtl = prepare_rtl(cls.tmp.name)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def check(self, **params):
        out = run_tb([os.path.join(HERE, "usb", "usb_kbd_tb.v")] + self.rtl, params)
        self.assertIn("PASS", out, out)
        return out

    def test_fast_device_slow_clock(self):
        self.check(TURNAROUND=2.0, BIT_PPM=-15000.0)

    def test_slow_device_fast_clock(self):
        self.check(TURNAROUND=7.5, BIT_PPM=15000.0)

def build_port(d, sys_clk_freq=50e6):
    """The whole port (usb_hid_host, report hand-over to sys, HidKeyEvents) as Verilog module `usb_hid_port` in `d`. Returns the source files."""
    from migen.fhdl.verilog import convert
    from usb_hid import UsbHidHost

    class Platform:
        def __init__(self):
            self.sources = []
        def add_source(self, f):
            self.sources.append(f)

    platform = Platform()
    top = Module()
    top.submodules.port = port = UsbHidHost(platform, None, sys_clk_freq=sys_clk_freq, gateware_dir=d, interval=1199)
    top.clock_domains.cd_sys = ClockDomain("sys")
    top.clock_domains.cd_usb = ClockDomain("usb")
    sigs = dict(dp_i=port.dp_i, dm_i=port.dm_i, dp_o=port.dp_o, dm_o=port.dm_o, oe=port.oe,
                ev_valid=port.keys.source_valid, ev_data=port.event.status, ev_pop=port.next.re, kbd=port.keys.keyboard)
    io = {n: Signal(len(x), name=n) for n, x in sigs.items()}
    for n in ("dp_i", "dm_i", "ev_pop"):
        top.comb += sigs[n].eq(io[n])
    for n in ("dp_o", "dm_o", "oe", "ev_valid", "ev_data", "kbd"):
        top.comb += io[n].eq(sigs[n])
    ios = set(io.values()) | {top.cd_sys.clk, top.cd_sys.rst, top.cd_usb.clk, top.cd_usb.rst}
    path = os.path.join(d, "usb_hid_port.v")
    convert(top, ios=ios, name="usb_hid_port").write(path)
    return [path] + platform.sources

@unittest.skipUnless(iverilog(), "iverilog not found")
class TestUsbHidPort(unittest.TestCase):
    def test_events(self):
        """The port with the keyboard model: the reports arrive as key events in the sys domain (50 MHz)."""
        with tempfile.TemporaryDirectory() as d:
            out = run_tb([os.path.join(HERE, "usb", "usb_kbd_tb.v")] + build_port(d), {}, defines=["PORT"])
        self.assertIn("PASS", out, out)

class TestUsbKbdTool(unittest.TestCase):
    def test_decode_event(self):
        sys.path.insert(0, os.path.join(HERE, "..", "tools"))
        from usbkbd import decode_event
        self.assertIsNone(decode_event(0x0001_0004))                        # valid bit clear
        self.assertEqual(decode_event(0x8001_0204).split(), ["A", "down", "[LShift]"])
        self.assertEqual(decode_event(0x8000_001e).split(), ["1", "up"])
        self.assertEqual(decode_event(0x8003_0052).split(), ["Up", "repeat"])
        self.assertEqual(decode_event(0x8001_1100), "modifiers LCtrl+RCtrl")

if __name__ == "__main__":
    unittest.main()
