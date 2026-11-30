# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
import os, socket, struct, subprocess, sys, tempfile, time

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")

def rrq(port, name):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.settimeout(3)
    s.sendto(struct.pack(">H", 1) + name.encode() + b"\0octet\0", ("127.0.0.1", port))
    out, tid = b"", None
    while True:
        pkt, src = s.recvfrom(1024)
        op, blk = struct.unpack(">HH", pkt[:4])
        if op == 5:
            return None, pkt[4:-1]
        tid = tid or src
        s.sendto(struct.pack(">HH", 4, blk), tid)
        out += pkt[4:]
        if len(pkt) - 4 < 512:
            return out, None

def test_tftpd_serves_files():
    with tempfile.TemporaryDirectory() as d:
        sizes = {"empty": 0, "small": 100, "exact": 1024, "odd": 1300}
        for n, size in sizes.items():
            open(os.path.join(d, n), "wb").write(bytes(i * 7 & 255 for i in range(size)))
        port = 46969
        p = subprocess.Popen([sys.executable, os.path.join(ROOT, "tools", "tftpd.py"), "--dir", d, "--port", str(port), "--alias", "boot=odd"],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            time.sleep(0.5)
            for n, size in sizes.items():
                data, err = rrq(port, n)
                assert err is None and data == bytes(i * 7 & 255 for i in range(size)), n
            assert rrq(port, "boot")[0] == bytes(i * 7 & 255 for i in range(1300))
            assert rrq(port, "missing")[0] is None
            assert rrq(port, "../etc/passwd")[0] is None
        finally:
            p.terminate(); p.wait()
