#!/usr/bin/env python3
#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# Console hub for the GeckOS crossover UART: one process owns the console (through litex_server), so several people/tools can use it without stealing
# each other's bytes.
#   - everything the 6502 prints is appended to a log file (follow it with `tail -f build/logs/console.log`) and sent to every connected client,
#   - every client (127.0.0.1:2323) can type: bytes it sends go to the 6502; Enter (LF) is turned into CR, which the GeckOS console expects.
#
#   tools/consolehub.py serve --csr-csv build/geckos_step5/csr.csv [--log build/logs/console.log] [--listen 2323]
#   tools/consolehub.py send 'ls\r'                  send text (C escapes) to a running hub
#   tools/consolehub.py attach                       interactive client (raw terminal, Ctrl-] leaves)

import argparse
import os
import select
import socket
import sys
import termios
import threading
import time
import tty

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

def serve(args):
    from litex.tools.litex_client import RemoteClient
    from xover import Console
    from tcterm import TcDecoder
    decoder = TcDecoder()
    state = {}
    lock = threading.Lock()
    clients = []

    def connect():
        """(Re)open the litex_server connection; the bridge can drop it (another client, a restart): retry until it is back."""
        while True:
            try:
                if state.get("bus"):
                    try:
                        state["bus"].close()
                    except OSError:
                        pass
                bus = RemoteClient(host=args.host, port=args.port, csr_csv=args.csr_csv)
                bus.open()
                state["bus"], state["con"] = bus, Console(bus)
                return
            except OSError:
                time.sleep(1)

    connect()
    log = open(args.log, "ab", buffering=0)
    srv = socket.socket()
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", args.listen))
    srv.listen(5)
    print("consolehub: log %s, clients on 127.0.0.1:%d" % (args.log, args.listen), flush=True)

    def broadcast(data):
        log.write(data)
        for c in list(clients):
            try:
                c.sendall(data)
            except OSError:
                clients.remove(c)

    def client_reader(c):
        try:
            while True:
                d = c.recv(256)
                if not d:
                    break
                text = d.decode("latin-1").replace("\r\n", "\r").replace("\n", "\r").replace("\x7f", "\x08")    # terminals send DEL for Backspace, GeckOS wants BS (TC_BS = 8)
                for i in range(0, len(text), Console.CHUNK):      # a chunk at a time, only when the 6502 has taken the last one
                    chunk, t_end = text[i:i + Console.CHUNK], time.time() + 5.0
                    while True:
                        with lock:                                    # the lock is free while waiting: the main loop keeps draining the output
                            try:
                                if state["con"].rx_ready() or time.time() > t_end:
                                    state["con"].write_chunk(chunk)
                                    break
                            except (OSError, EOFError, ValueError):
                                connect()
                        time.sleep(0.004)
        except OSError:
            pass
        if c in clients:
            clients.remove(c)

    def acceptor():
        while True:
            c, _ = srv.accept()
            clients.append(c)
            threading.Thread(target=client_reader, args=(c,), daemon=True).start()

    threading.Thread(target=acceptor, daemon=True).start()
    while True:
        new = ""
        with lock:
            try:
                new = state["con"].poll()
                state["con"].text = ""
            except (OSError, EOFError, ValueError):
                connect()
        if new:
            data = new.replace("\r\n", "\n").replace("\r", "\n").replace("\n", "\r\n").encode("latin-1", "replace")
            broadcast(data if args.raw else decoder.feed(data))      # GeckOS terminal codes -> ANSI (tools/tcterm.py)
        # always let the sender thread have the lock (an endless flood from the 6502 must not starve the keyboard)
        time.sleep(0.01 if not new else 0.002)

def send(args):
    text = args.text.encode().decode("unicode_escape")
    with socket.create_connection(("127.0.0.1", args.listen)) as s:
        for ch in text:                      # paced: the 6502 console loses characters that arrive back to back
            s.sendall(ch.encode("latin-1"))
            time.sleep(args.delay)
        time.sleep(0.2)

def attach(args):
    s = socket.create_connection(("127.0.0.1", args.listen))
    fd = sys.stdin.fileno()
    old = termios.tcgetattr(fd)
    tty.setraw(fd)
    try:
        while True:
            r, _, _ = select.select([fd, s], [], [])
            if s in r:
                d = s.recv(4096)
                if not d:
                    break
                os.write(1, d)
            if fd in r:
                ch = os.read(fd, 1)
                if not ch or ch == b"\x1d":
                    break
                s.sendall(ch)
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old)

def main():
    ap = argparse.ArgumentParser(description="Console hub for the GeckOS crossover UART.")
    ap.add_argument("--listen", type=int, default=2323)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("serve")
    p.add_argument("--csr-csv", required=True)
    p.add_argument("--host", default="localhost")
    p.add_argument("--port", type=int, default=1234)
    p.add_argument("--log", default="build/logs/console.log")
    p.add_argument("--raw", action="store_true", help="do not translate GeckOS terminal codes ($80-$9F) to ANSI")
    p = sub.add_parser("send")
    p.add_argument("text")
    p.add_argument("--delay", type=float, default=0.08, help="seconds between characters")
    sub.add_parser("attach")
    args = ap.parse_args()
    {"serve": serve, "send": send, "attach": attach}[args.cmd](args)

if __name__ == "__main__":
    main()
