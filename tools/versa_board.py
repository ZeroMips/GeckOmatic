#!/usr/bin/env python3
#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# Host tool for the Versa board I/O (DIP switches and the 14 segment display) through litex_server (CSRs board_*, gateware/board_io.py).
#
#   versa_board.py dip                    show the 8 DIP switches (raw pins and after the polarity)
#   versa_board.py show "HI"              write a character (the display has one position) with the font of tools/seg14.py
#   versa_board.py raw 0x7fff             set the 15 segments a b c d e f g h j k l m n p dp (bit 0 ... 14)
#   versa_board.py walk [--delay 0.7]     light the segments one by one, printing the name: the way to check the segment order [VERIFY]
#   versa_board.py polarity [--alnum-high] [--dip-high]   set the polarity (BOARD_CTRL; reset: both active low as on the Versa; the flags select active high)
#   versa_board.py watch                  print the DIP switches when they change

import argparse
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from seg14 import font, SEGMENTS

def glyph(ch):
    c = ord(ch.upper())
    return font()[c - 0x20] if 0x20 <= c < 0x60 else 0

def main():
    from litex.tools.litex_client import RemoteClient
    ap = argparse.ArgumentParser(description="Versa DIP switches and alphanumeric display.")
    ap.add_argument("--csr-csv", required=True)
    ap.add_argument("--host", default="localhost")
    ap.add_argument("--port", type=int, default=1234)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("dip")
    sub.add_parser("watch")
    p = sub.add_parser("show"); p.add_argument("text")
    p = sub.add_parser("raw"); p.add_argument("value", type=lambda x: int(x, 0))
    p = sub.add_parser("walk"); p.add_argument("--delay", type=float, default=0.7)
    p = sub.add_parser("polarity"); p.add_argument("--alnum-high", action="store_true", help="display active high (default: active low)"); p.add_argument("--dip-high", action="store_true", help="DIP ON = raw 1 (default: ON = raw 0)")
    args = ap.parse_args()

    bus = RemoteClient(host=args.host, port=args.port, csr_csv=args.csr_csv)
    bus.open()
    r = bus.regs
    try:
        if args.cmd == "dip":
            raw, val = r.board_dip_raw.read(), r.board_dip.read()
            print(f"raw pins {raw:08b} ({raw:#04x}), after polarity {val:08b} ({val:#04x}); switch 0 is the right-most bit")
        elif args.cmd == "watch":
            old = None
            while True:
                v = r.board_dip.read()
                if v != old:
                    print(f"{time.strftime('%H:%M:%S')}  {v:08b}  {v:#04x}", flush=True)
                    old = v
                time.sleep(0.1)
        elif args.cmd == "show":
            for ch in args.text:
                r.board_alnum.write(glyph(ch))
                if len(args.text) > 1:
                    time.sleep(0.6)
        elif args.cmd == "raw":
            r.board_alnum.write(args.value & 0x7fff)
        elif args.cmd == "walk":
            for i, name in enumerate(SEGMENTS):
                r.board_alnum.write(1 << i)
                print(f"bit {i:2d} = segment {name}", flush=True)
                time.sleep(args.delay)
            r.board_alnum.write(0)
        elif args.cmd == "polarity":
            r.board_ctrl.write((0 if args.alnum_high else 1) | (0 if args.dip_high else 2))
            print(f"BOARD_CTRL = {r.board_ctrl_now.read():#x}")
    finally:
        bus.close()

if __name__ == "__main__":
    main()
