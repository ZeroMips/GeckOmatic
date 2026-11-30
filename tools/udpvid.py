#!/usr/bin/env python3
#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# Configure and watch the FPGA's UDP video streamer (gateware/udp_video.py, `udpvid_*` CSRs) through litex_server.
#
#   tools/udpvid.py --csr-csv build/i9v_s1/csr.csv --dst 192.168.109.1 --mode dirty        # start streaming to 192.168.109.1:5004
#   tools/udpvid.py --csr-csv build/i9v_s1/csr.csv --status                                # counters, twice a second, Ctrl-C to stop
#   tools/udpvid.py --csr-csv build/i9v_s1/csr.csv --mode off

import argparse
import socket
import struct
import sys
import time

from litex.tools.litex_client import RemoteClient


def main():
    ap = argparse.ArgumentParser(description="Configure the UDP video streamer.")
    ap.add_argument("--csr-csv", required=True)
    ap.add_argument("--host", default="localhost")
    ap.add_argument("--server-port", type=int, default=1234)
    ap.add_argument("--dst", help="destination IP address")
    ap.add_argument("--dst-port", type=int, default=5004)
    ap.add_argument("--mode", choices=["off", "dirty", "full"])
    ap.add_argument("--refresh", type=int, help="refresh period log2 (frames)")
    ap.add_argument("--gap", type=int, help="pacing gap in sys clocks between packets")
    ap.add_argument("--announce", action="store_true", help="send an announce packet now")
    ap.add_argument("--status", action="store_true", help="print the counters until Ctrl-C")
    args = ap.parse_args()

    bus = RemoteClient(host=args.host, port=args.server_port, csr_csv=args.csr_csv)
    bus.open()
    r = bus.regs
    if args.dst:
        r.udpvid_dst_ip.write(struct.unpack(">I", socket.inet_aton(args.dst))[0])
        r.udpvid_dst_port.write(args.dst_port)
    if args.refresh is not None:
        r.udpvid_refresh.write(args.refresh)
    if args.gap is not None:
        r.udpvid_gap.write(args.gap)
    if args.mode:
        r.udpvid_control.write({"off": 0, "dirty": 1, "full": 3}[args.mode])
    if args.announce:
        r.udpvid_control.write(r.udpvid_control.read() | 4)

    def show():
        st = r.udpvid_status.read()
        print("control %d  status busy=%d synced=%d fifo_overflow=%d enabled=%d | frames %d lines_sent %d dropped %d packets %d bytes %d" % (
            r.udpvid_control.read() & 3, st & 1, (st >> 1) & 1, (st >> 2) & 1, (st >> 3) & 1,
            r.udpvid_frames.read(), r.udpvid_lines_sent.read(), r.udpvid_lines_dropped.read(), r.udpvid_packets.read(), r.udpvid_bytes.read()), flush=True)
    show()
    if args.status:
        try:
            while True:
                time.sleep(0.5)
                show()
        except KeyboardInterrupt:
            pass
    bus.close()


if __name__ == "__main__":
    main()
