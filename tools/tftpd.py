#!/usr/bin/env python3
#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# Minimal read-only TFTP server (RFC 1350: RRQ, octet, 512 byte blocks, no options) for the boot firmware's `tftp` / `netboot` commands
# (firmware/boot/net.c). Port 69 needs root; the firmware's `server <ip> <port>` command takes another port, so a normal user can run it:
#
#   tools/tftpd.py --dir build --port 6969                  # then at the litex> prompt: server <this PC> 6969, netboot flash_data_distro.bin
#   tools/tftpd.py --dir build --port 6969 --alias gkfl.bin=flash_data_distro.bin     # `netboot` without an argument asks for gkfl.bin
#
# Every transfer runs in its own thread on its own port (the TID), retransmits after 1 s up to 10 times, and logs to stdout.

import argparse
import os
import socket
import struct
import sys
import threading
import time

def serve_file(addr, path, log):
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind(("", 0))
    sock.settimeout(1.0)
    try:
        data = open(path, "rb").read()
    except OSError as e:
        sock.sendto(struct.pack(">HH", 5, 1) + b"File not found\0", addr)
        log("%s: %s: not found (%s)" % (addr[0], path, e))
        return
    blocks = len(data) // 512 + 1                       # the last block is shorter than 512 (an empty one if the size is a multiple)
    t0 = time.time()
    blk = 1
    retries = 0
    while blk <= blocks:
        payload = data[(blk - 1) * 512: blk * 512]
        sock.sendto(struct.pack(">HH", 3, blk & 0xffff) + payload, addr)
        try:
            pkt, src = sock.recvfrom(1024)
        except socket.timeout:
            retries += 1
            if retries > 10:
                log("%s: %s: timeout at block %d" % (addr[0], path, blk))
                return
            continue
        if src != addr or len(pkt) < 4:
            continue
        op, n = struct.unpack(">HH", pkt[:4])
        if op == 4 and n == blk & 0xffff:
            blk += 1
            retries = 0
        elif op == 5:
            log("%s: %s: client error" % (addr[0], path))
            return
    dt = time.time() - t0
    log("%s: %s: %d bytes in %.1f s (%.0f KB/s)" % (addr[0], path, len(data), dt, len(data) / 1024 / max(dt, 1e-3)))

def main():
    ap = argparse.ArgumentParser(description="Minimal TFTP server (read only).")
    ap.add_argument("--dir", default=".", help="directory of the served files")
    ap.add_argument("--port", type=int, default=69)
    ap.add_argument("--bind", default="")
    ap.add_argument("--alias", action="append", default=[], help="name=file: serve file when name is requested")
    args = ap.parse_args()
    aliases = dict(a.split("=", 1) for a in args.alias)
    root = os.path.realpath(args.dir)
    srv = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    srv.bind((args.bind, args.port))
    log = lambda m: print(time.strftime("%H:%M:%S"), m, flush=True)
    log("tftpd: serving %s on UDP port %d" % (root, args.port))
    while True:
        pkt, addr = srv.recvfrom(1024)
        if len(pkt) < 4 or struct.unpack(">H", pkt[:2])[0] != 1:
            continue
        parts = pkt[2:].split(b"\0")
        name = aliases.get(parts[0].decode("latin-1"), parts[0].decode("latin-1"))
        path = os.path.realpath(os.path.join(root, name))
        if not path.startswith(root + os.sep):              # no .. tricks
            srv.sendto(struct.pack(">HH", 5, 2) + b"Access violation\0", addr)
            log("%s: refused %r" % (addr[0], name))
            continue
        threading.Thread(target=serve_file, args=(addr, path, log), daemon=True).start()

if __name__ == "__main__":
    sys.exit(main())
