#!/usr/bin/env python3
#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# Check the USB keyboard port (gateware/usb_hid.py, `usbhid_*` CSRs, --with-usb-hid) from the host through litex_server, before any 6502 code.
#
#   tools/usbkbd.py --csr-csv build/i9usb_s2/csr.csv               # port status once: device type, line state, counters
#   tools/usbkbd.py --csr-csv build/i9usb_s2/csr.csv --swap 1      # D+ and D- the other way round (PMOD-USBHOST row order)
#   tools/usbkbd.py --csr-csv build/i9usb_s2/csr.csv --watch       # print key events (and raw reports with -v) until Ctrl-C
#
# --watch takes the events out of the FIFO: do not run it while a 6502 driver reads them.
# With an idle low-speed keyboard attached, `dm` must be 1 and `dp` 0; dm=0 dp=1 means the rows are swapped (--swap 1), both 0 means nothing
# is attached (or no VBUS).

import argparse
import sys
import time

TYPES = ("none", "keyboard", "mouse", "other HID")

MODS = ("LCtrl", "LShift", "LAlt", "LGUI", "RCtrl", "RShift", "RAlt", "RGUI")

def usage_name(u):
    """Name of a HID keyboard usage (US labels)."""
    if 0x04 <= u <= 0x1d:
        return chr(ord("A") + u - 0x04)
    if 0x1e <= u <= 0x26:
        return chr(ord("1") + u - 0x1e)
    if 0x3a <= u <= 0x45:
        return "F%d" % (u - 0x3a + 1)
    if 0x59 <= u <= 0x61:
        return "KP%d" % (u - 0x58)
    names = {
        0x54: "KP/", 0x55: "KP*", 0x56: "KP-", 0x57: "KP+", 0x58: "KPEnter", 0x62: "KP0", 0x63: "KP,",
        0x00: "-", 0x27: "0", 0x28: "Enter", 0x29: "Esc", 0x2a: "Backspace", 0x2b: "Tab", 0x2c: "Space", 0x2d: "-", 0x2e: "=", 0x2f: "[",
        0x30: "]", 0x31: "\\", 0x32: "#~", 0x33: ";", 0x34: "'", 0x35: "`", 0x36: ",", 0x37: ".", 0x38: "/", 0x39: "CapsLock",
        0x46: "PrintScreen", 0x47: "ScrollLock", 0x48: "Pause", 0x49: "Insert", 0x4a: "Home", 0x4b: "PageUp", 0x4c: "Delete", 0x4d: "End",
        0x4e: "PageDown", 0x4f: "Right", 0x50: "Left", 0x51: "Down", 0x52: "Up", 0x53: "NumLock", 0x64: "<>", 0x65: "Menu",
    }
    return names.get(u, "0x%02x" % u)

def decode_event(word):
    """CSR `usbhid_event` word -> text, or None if the valid bit is clear."""
    if not (word >> 31) & 1:
        return None
    usage, mods = word & 0xff, (word >> 8) & 0xff
    pressed, repeat = (word >> 16) & 1, (word >> 17) & 1
    m = "+".join(MODS[i] for i in range(8) if mods >> i & 1)
    what = "repeat" if repeat else ("down" if pressed else "up")
    if usage == 0:
        return "modifiers %s" % (m or "none")
    return "%-10s %-6s%s" % (usage_name(usage), what, ("  [" + m + "]") if m else "")

def main():
    ap = argparse.ArgumentParser(description="Check the USB keyboard port through litex_server.")
    ap.add_argument("--csr-csv", required=True)
    ap.add_argument("--host", default="localhost")
    ap.add_argument("--server-port", type=int, default=1234)
    ap.add_argument("--swap", type=int, choices=[0, 1], help="swap D+ and D- (CSR usbhid_ctrl)")
    ap.add_argument("--repeat", nargs=2, type=int, metavar=("DELAY", "RATE"), help="typematic delay and period in ms (0 0: off)")
    ap.add_argument("--watch", action="store_true", help="print key events until Ctrl-C")
    ap.add_argument("-v", "--verbose", action="store_true", help="with --watch: also print every new raw report")
    args = ap.parse_args()

    from litex.tools.litex_client import RemoteClient
    bus = RemoteClient(host=args.host, port=args.server_port, csr_csv=args.csr_csv)
    bus.open()
    r = bus.regs
    if args.swap is not None:
        r.usbhid_ctrl.write(args.swap)
        time.sleep(1.0)     # the core sees the new order at its next connect check
    if args.repeat:
        r.usbhid_repeat_delay.write(args.repeat[0])
        r.usbhid_repeat_rate.write(args.repeat[1])

    def status():
        st = r.usbhid_status.read()
        return "device %s  error %d  dm %d dp %d  swap %d  reports %d  dropped %d  repeat %d/%d ms" % (
            TYPES[st & 3], (st >> 2) & 1, (st >> 4) & 1, (st >> 5) & 1, r.usbhid_ctrl.read() & 1, r.usbhid_reports.read(),
            r.usbhid_dropped.read(), r.usbhid_repeat_delay.read(), r.usbhid_repeat_rate.read())

    print(status(), flush=True)
    if args.watch:
        last_st, last_count = None, r.usbhid_reports.read()
        try:
            while True:
                st = r.usbhid_status.read() & 3
                if st != last_st:
                    print("-- device: %s" % TYPES[st], flush=True)
                    last_st = st
                if args.verbose:
                    count = r.usbhid_reports.read()
                    if count != last_count:
                        print("   report %016x" % r.usbhid_report.read(), flush=True)
                        last_count = count
                text = decode_event(r.usbhid_event.read())
                if text is None:
                    time.sleep(0.01)
                    continue
                r.usbhid_next.write(1)
                print(text, flush=True)
        except KeyboardInterrupt:
            print("\n" + status())
    bus.close()

if __name__ == "__main__":
    main()
