#!/usr/bin/env python3
#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# Interactive console for GeckOS on the crossover UART through litex_server. Unlike `litex_term crossover` Enter sends CR (0x0d), which the
# GeckOS console and monitor expect (litex_term sends LF). Ctrl-] leaves, Ctrl-C is sent to GeckOS.
#
#   tools/gkterm.py --csr-csv build/geckos_step5/csr.csv [--port 1234] [--boot]
#
# --quiet drops the [gkterm] messages. Exit status 3: the connection to litex_server broke (tools/bootlog.sh waits for the board again).
#
# Do not run it at the same time as another client that reads the console (hw_smoke.py --load/--expect, gk.py console): they steal each other's bytes.

import argparse
import os
import select
import sys
import termios
import threading
import time
import tty

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from xover import Console
from tcterm import TcDecoder

def main():
    from litex.tools.litex_client import RemoteClient
    ap = argparse.ArgumentParser(description="GeckOS console on the crossover UART.")
    ap.add_argument("--csr-csv", required=True)
    ap.add_argument("--host", default="localhost")
    ap.add_argument("--port", type=int, default=1234)
    ap.add_argument("--lf", action="store_true", help="send LF for Enter instead of CR")
    ap.add_argument("--quiet", action="store_true", help="no [gkterm] messages (a clean screen for a recording, tools/bootlog.sh)")
    ap.add_argument("--boot", action="store_true", help="hold the 6502 in reset first and release it once the terminal is attached (watch the boot; the image in BRAM is not reloaded)")
    args = ap.parse_args()

    bus = RemoteClient(host=args.host, port=args.port, csr_csv=args.csr_csv)
    bus.open()
    con = Console(bus)
    if args.boot:
        bus.regs.cpu_ctrl_control.write(1)
        time.sleep(0.3)
        con.poll()
        con.text = ""
    lock = threading.Lock()
    alive = True
    lost = []                                                 # the connection to litex_server broke (the board went away): exit 3

    tc = TcDecoder()

    def reader():
        while alive:
            try:
                with lock:
                    new = con.poll()
            except Exception as e:
                lost.append(e)
                return
            if new:
                os.write(1, tc.feed(new.replace("\r\n", "\n").replace("\r", "\n").replace("\n", "\r\n").encode("latin-1", "replace")))
                con.text = ""
            else:
                time.sleep(0.01)

    fd = sys.stdin.fileno()
    old = termios.tcgetattr(fd)
    if not args.quiet:
        print("[gkterm] connected, Ctrl-] to leave, Enter sends %s" % ("LF" if args.lf else "CR"), file=sys.stderr)
    t = threading.Thread(target=reader, daemon=True)
    t.start()
    if args.boot:
        with lock:
            bus.regs.cpu_ctrl_control.write(0)
    try:
        tty.setraw(fd)
        while True:
            r, _, _ = select.select([fd], [], [], 0.1)
            if lost:
                break
            if not r:
                continue
            ch = os.read(fd, 1)
            if not ch or ch == b"\x1d":
                break
            if ch == b"\x7f":
                ch = b"\x08"                                  # terminals send DEL for Backspace, GeckOS wants BS (TC_BS = 8)
            if ch in (b"\r", b"\n"):
                ch = b"\n" if args.lf else b"\r"
            try:
                with lock:
                    con.send(ch.decode("latin-1"))
            except Exception as e:
                lost.append(e)
                break
    finally:
        alive = False
        termios.tcsetattr(fd, termios.TCSADRAIN, old)
        try:
            bus.close()
        except Exception:
            pass
        if not args.quiet:
            print("\n[gkterm] " + ("connection lost: %s" % lost[0] if lost else "closed"), file=sys.stderr)
    return 3 if lost else 0

if __name__ == "__main__":
    sys.exit(main())
