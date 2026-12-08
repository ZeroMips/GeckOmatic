#!/usr/bin/env python3
#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# Host side of the network tests in the simulation (sim_geckos.py --host-bridge --with-ethernet): plays the other host on the wire.
# Frames go into the MAC through the NetPort CSRs (gateware/netport.py) and the frames the MAC sends are read from them.
#
#   NetPort(bus).send(frame_bytes) / .recv() -> frame bytes or None
#   arp_request(...), icmp_echo(...), parse_frame(...) build and decode ARP/IPv4/ICMP/UDP frames.
#
# Run as a script: boot GeckOS (loaded and released beforehand, see tests/test_hostflow.py), start slipd on eth0 on the console, then
#   tools/nettest.py --csr-csv build/sim_net/csr.csv --port 11236 ping
# sends ARP and ICMP echo requests and prints the answers.

import argparse
import os
import struct
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

HOST_MAC = bytes.fromhex("0a0b0c0d0e0f")
HOST_IP  = bytes([192, 168, 0, 1])
SoC_MAC  = bytes.fromhex("024745434b30")         # LX_ETH_MAC default of os/arch/litex/devices/eth_litex.a65
SoC_IP   = bytes([192, 168, 0, 64])
BCAST    = b"\xff" * 6

def checksum(data):
    if len(data) % 2:
        data += b"\0"
    s = sum(struct.unpack(">%dH" % (len(data) // 2), data))
    while s >> 16:
        s = (s & 0xffff) + (s >> 16)
    return (~s) & 0xffff

def eth(dst, src, ethertype, payload):
    return dst + src + struct.pack(">H", ethertype) + payload

def arp(op, sha, spa, tha, tpa):
    return struct.pack(">HHBBH", 1, 0x0800, 6, 4, op) + sha + spa + tha + tpa

def arp_request(target_ip=SoC_IP, sender_mac=HOST_MAC, sender_ip=HOST_IP):
    return eth(BCAST, sender_mac, 0x0806, arp(1, sender_mac, sender_ip, b"\0" * 6, target_ip)).ljust(60, b"\0")

def arp_reply(target_mac, target_ip, sender_mac=HOST_MAC, sender_ip=HOST_IP):
    return eth(target_mac, sender_mac, 0x0806, arp(2, sender_mac, sender_ip, target_mac, target_ip)).ljust(60, b"\0")

def ipv4(src, dst, proto, payload, ident=1, ttl=64):
    hdr = struct.pack(">BBHHHBBH4s4s", 0x45, 0, 20 + len(payload), ident, 0, ttl, proto, 0, src, dst)
    hdr = hdr[:10] + struct.pack(">H", checksum(hdr)) + hdr[12:]
    return hdr + payload

def icmp_echo(ident, seq, data=b"geckos", reply=False):
    body = struct.pack(">BBHHH", 0 if reply else 8, 0, 0, ident, seq) + data
    return body[:2] + struct.pack(">H", checksum(body)) + body[4:]

def icmp_frame(dst_mac=SoC_MAC, dst_ip=SoC_IP, ident=0x1234, seq=1, data=b"geckos", src_mac=HOST_MAC, src_ip=HOST_IP):
    return eth(dst_mac, src_mac, 0x0800, ipv4(src_ip, dst_ip, 1, icmp_echo(ident, seq, data))).ljust(60, b"\0")

def udp(sport, dport, data):
    return struct.pack(">HHHH", sport, dport, 8 + len(data), 0) + data

def udp_frame(dst_mac, src_mac, dst_ip, src_ip, sport, dport, data):
    return eth(dst_mac, src_mac, 0x0800, ipv4(src_ip, dst_ip, 17, udp(sport, dport, data))).ljust(60, b"\0")

def tcp(src_ip, dst_ip, sport, dport, seq, ack, flags, data=b"", window=64240, options=b""):
    """A TCP segment with a valid checksum (flags: FIN 1, SYN 2, RST 4, PSH 8, ACK 16)."""
    options += b"\0" * (-len(options) % 4)
    hdr = struct.pack(">HHIIBBHHH", sport, dport, seq & 0xffffffff, ack & 0xffffffff, (20 + len(options)) // 4 << 4, flags, window, 0, 0) + options
    pseudo = src_ip + dst_ip + struct.pack(">BBH", 0, 6, len(hdr) + len(data))
    return hdr[:16] + struct.pack(">H", checksum(pseudo + hdr + data)) + hdr[18:] + data

# the options of a Linux SYN: MSS 1460, SACK permitted, timestamps, NOP, window scale 7
LINUX_SYN_OPTIONS = bytes([2, 4, 0x05, 0xb4, 4, 2, 8, 10]) + struct.pack(">II", 0x12345678, 0) + bytes([1, 3, 3, 7])

def tcp_frame(sport, dport, seq, ack, flags, data=b"", dst_mac=SoC_MAC, dst_ip=SoC_IP, src_mac=HOST_MAC, src_ip=HOST_IP, **kw):
    return eth(dst_mac, src_mac, 0x0800, ipv4(src_ip, dst_ip, 6, tcp(src_ip, dst_ip, sport, dport, seq, ack, flags, data, **kw))).ljust(60, b"\0")

class SimHost:
    """A peer at the frame level for the simulation (the MAC's netport): answers ARP and ICMP echo for its address and serves files over TFTP
    (RFC 1350 read requests, 512 byte blocks, on `tftp_port`; the data comes from the server TID port 5000). handle(frame) returns the frames to send."""
    def __init__(self, ip=HOST_IP, mac=HOST_MAC, files=None, tftp_port=6969):
        self.ip, self.mac, self.files, self.tftp_port = ip, mac, files or {}, tftp_port
        self.sessions = {}                   # (client ip, client port) -> [data, next block to send]
        self.log = []

    def _udp(self, dst_mac, dst_ip, dport, data):
        return udp_frame(dst_mac, self.mac, dst_ip, self.ip, 5000, dport, data)

    def handle(self, frame):
        f = parse_frame(frame)
        out = []
        if f["kind"] == "arp" and f["op"] == 1 and f["tpa"] == self.ip:
            self.log.append("arp who-has")
            out.append(arp_reply(f["sha"], f["spa"], self.mac, self.ip))
        elif f["kind"] == "icmp" and f["icmp_type"] == 8 and f["ip_dst"] == self.ip:
            self.log.append("ping")
            body = icmp_echo(f["ident"], f["seq"], f["data"], reply=True)
            out.append(eth(frame[6:12], self.mac, 0x0800, ipv4(self.ip, f["ip_src"], 1, body)).ljust(60, b"\0"))
        elif f["kind"] == "ip" and f["proto"] == 17 and f["ip_dst"] == self.ip:
            p = frame[14:]
            ihl = (p[0] & 15) * 4
            sport, dport, ulen, _ = struct.unpack(">HHHH", p[ihl:ihl + 8])
            data = p[ihl + 8: ihl + ulen]
            key = (f["ip_src"], sport)
            op = struct.unpack(">H", data[:2])[0] if len(data) >= 2 else 0
            if dport == self.tftp_port and op == 1:
                name = data[2:].split(b"\0")[0].decode()
                self.log.append("rrq " + name)
                if name not in self.files:
                    out.append(self._udp(frame[6:12], f["ip_src"], sport, struct.pack(">HH", 5, 1) + b"File not found\0"))
                else:
                    self.sessions[key] = [self.files[name], 1]
                    out.append(self._data(frame[6:12], key))
            elif op == 4 and key in self.sessions and dport == 5000:
                blk = struct.unpack(">H", data[2:4])[0]
                d, nxt = self.sessions[key]
                if blk == nxt:
                    self.log.append("ack %d" % blk)
                    if (nxt - 1) * 512 + 512 > len(d):          # that was the last (short) block
                        del self.sessions[key]
                    else:
                        self.sessions[key][1] = nxt + 1
                        out.append(self._data(frame[6:12], key))
        return out

    def _data(self, mac, key):
        d, blk = self.sessions[key]
        return self._udp(mac, key[0], key[1], struct.pack(">HH", 3, blk) + d[(blk - 1) * 512: blk * 512])

def parse_frame(frame):
    """A dict describing the frame: kind arp/icmp/ip/other plus the fields."""
    f = {"dst": frame[0:6], "src": frame[6:12], "type": struct.unpack(">H", frame[12:14])[0], "len": len(frame)}
    p = frame[14:]
    if f["type"] == 0x0806:
        _, _, _, _, op = struct.unpack(">HHBBH", p[:8])
        f.update(kind="arp", op=op, sha=p[8:14], spa=p[14:18], tha=p[18:24], tpa=p[24:28])
    elif f["type"] == 0x0800:
        ihl = (p[0] & 15) * 4
        total = struct.unpack(">H", p[2:4])[0]
        f.update(kind="ip", proto=p[9], ip_src=p[12:16], ip_dst=p[16:20], ttl=p[8], total=total, ip_ok=checksum(p[:ihl]) == 0)
        body = p[ihl:total]
        if p[9] == 1 and len(body) >= 8:
            f.update(kind="icmp", icmp_type=body[0], icmp_code=body[1], ident=struct.unpack(">H", body[4:6])[0],
                     seq=struct.unpack(">H", body[6:8])[0], data=body[8:], icmp_ok=checksum(body) == 0)
        elif p[9] == 6 and len(body) >= 20:
            sport, dport, seq, ack, doff, flags, window = struct.unpack(">HHIIBBH", body[:16])
            pseudo = p[12:16] + p[16:20] + struct.pack(">BBH", 0, 6, len(body))
            f.update(kind="tcp", sport=sport, dport=dport, seq=seq, ack=ack, flags=flags, window=window,
                     options=body[20:(doff >> 4) * 4], data=body[(doff >> 4) * 4:], tcp_ok=checksum(pseudo + body) == 0)
        else:
            f["payload"] = body
    else:
        f["kind"] = "other"
    return f

class NetPort:
    """The NetPort CSRs of the simulation (netport_*) through a litex_server RemoteClient."""
    def __init__(self, bus):
        self.regs = bus.regs

    def send(self, frame):
        for i, b in enumerate(frame):
            self.regs.netport_rx_push.write(b | (0x100 if i == len(frame) - 1 else 0))

    def recv(self):
        """The oldest frame the MAC has sent, or None."""
        r = self.regs
        if r.netport_tx_frames.read() == 0:
            return None
        out = bytearray()
        while True:
            v = r.netport_tx_data.read()
            r.netport_tx_pop.write(1)
            out.append(v & 0xff)
            if v & 0x100:
                return bytes(out)

    def recv_wait(self, timeout=20.0, want=None):
        """Wait for a frame (for which want(parsed) is true, other frames are dropped); None on timeout."""
        deadline = time.time() + timeout
        while time.time() < deadline:
            fr = self.recv()
            if fr is None:
                time.sleep(0.05)
                continue
            if want is None or want(parse_frame(fr)):
                return fr
        return None

def main():
    from litex.tools.litex_client import RemoteClient
    ap = argparse.ArgumentParser(description="Network test frames for the simulation.")
    ap.add_argument("--csr-csv", required=True)
    ap.add_argument("--port", type=int, default=1234)
    ap.add_argument("cmd", choices=["ping", "arp", "recv"])
    args = ap.parse_args()
    bus = RemoteClient(port=args.port, csr_csv=args.csr_csv)
    bus.open()
    np = NetPort(bus)
    if args.cmd in ("arp", "ping"):
        np.send(arp_request())
        fr = np.recv_wait(30, lambda f: f["kind"] == "arp" and f["op"] == 2)
        print("ARP reply:", parse_frame(fr) if fr else None)
    if args.cmd == "ping":
        np.send(icmp_frame())
        fr = np.recv_wait(60, lambda f: f["kind"] == "icmp")
        print("ICMP:", parse_frame(fr) if fr else None)
    if args.cmd == "recv":
        fr = np.recv()
        print(parse_frame(fr) if fr else None)
    bus.close()

if __name__ == "__main__":
    main()
