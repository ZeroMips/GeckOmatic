#!/usr/bin/env python3
#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# Install the GeckOS images into the SPI flash boot area with the boot firmware's own flash driver, over ONE litex_server connection
# (several clients at once make the bridge drop connections). Everything the firmware prints is appended to a log (follow it with tail -f).
#
#   tools/load6502.py --csr-csv CSV --no-release $(cat build/boot/boot.load)       # firmware into the BRAM, CPU held
#   tools/fwflash.py --csr-csv CSV build/flash_data.bin [--log build/logs/console.log]
#
# Steps: release the CPU, wait for the firmware prompt (after the DDR3 init and its memtest, which overwrite main RAM blocks $10-$4F), upload
# the image to main RAM, compare its CRC-32 with the one the 6502 computes, `flash_write`, then verify the flash from the host byte by byte.
# The bitstream area (first 2 MB of the flash) is never written: the firmware refuses it.

import argparse
import os
import re
import sys
import time
import zlib

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from xover import Console
from spiflash import Flash

BOOT_OFFSET = 0x200000
PHYS_BUF    = 0x10000

def main():
    from litex.tools.litex_client import RemoteClient
    ap = argparse.ArgumentParser()
    ap.add_argument("--csr-csv", required=True)
    ap.add_argument("--host", default="localhost")
    ap.add_argument("--port", type=int, default=1234)
    ap.add_argument("--log", default="build/logs/console.log")
    ap.add_argument("--baud", type=int, default=1000000, help="baud rate of the litex_server UART (the upload is paced for it)")
    ap.add_argument("image")
    args = ap.parse_args()

    data = open(args.image, "rb").read()
    data += b"\0" * (-len(data) % 4)
    crc = zlib.crc32(data)
    log = open(args.log, "ab", buffering=0)
    seen = {"text": ""}

    bus = RemoteClient(host=args.host, port=args.port, csr_csv=args.csr_csv)
    bus.open()
    con = Console(bus)

    def pump(seconds=0.0):
        end = time.time() + seconds
        while True:
            new = con.poll()
            con.text = ""
            if new:
                seen["text"] += re.sub(r"\x1b\[[0-9;]*m", "", new)       # the prompt and titles carry ANSI colour codes
                log.write(new.replace("\r\n", "\n").replace("\r", "\n").replace("\n", "\r\n").encode("latin-1", "replace"))
            if time.time() >= end:
                return
            time.sleep(0.05)

    def wait_for(marker, timeout):
        start = len(seen["text"])
        end = time.time() + timeout
        while time.time() < end:
            pump(0.2)
            if marker in seen["text"][start:]:
                return seen["text"][start:]
        raise SystemExit("timeout waiting for %r; last output: %r" % (marker, seen["text"][-200:]))

    def command(text, marker, timeout):
        start = len(seen["text"])
        for ch in text + "\r":
            con.send(ch)
            time.sleep(0.02)
        end = time.time() + timeout
        while time.time() < end:
            pump(0.2)
            if marker in seen["text"][start:]:
                return seen["text"][start:]
        raise SystemExit("timeout for command %r; last output: %r" % (text, seen["text"][-200:]))

    try:
        pump(0.5)
        bus.regs.cpu_ctrl_control.write(0)                         # release the 6502: the firmware starts
        # With a valid boot table the firmware autoboots after 2 s unless a key is pressed ("Booting from flash in 2 s, press a key for the
        # prompt..."): press one as soon as that line appears. Without a boot table it goes to the prompt by itself.
        start = len(seen["text"])
        end = time.time() + 180
        pressed = False
        while time.time() < end:
            pump(0.1)
            tail = seen["text"][start:]
            if "litex>" in tail:
                break
            if not pressed and "press a key" in tail:
                con.send(" ")
                pressed = True
        else:
            raise SystemExit("timeout waiting for 'litex>'; last output: %r" % seen["text"][-200:])
        print("firmware prompt reached", flush=True)
        command("", "litex>", 10)                                   # an empty line: clears anything typed before
        # upload to main RAM (UARTBone writes are not acknowledged: the read flushes them)
        base = bus.mems.main_ram.base + (PHYS_BUF - 0x10000)
        words = [int.from_bytes(data[i:i + 4], "little") for i in range(0, len(data), 4)]
        t0 = time.time()
        for i in range(0, len(words), 255):
            bus.write(base + 4 * i, words[i:i + 255])
        # The writes return as soon as litex_server has them, long before the serial line has carried them (1 Mbaud = about 100 KB/s): a read
        # in that time times out and leaves the UARTBone link out of step (short or shifted answers afterwards). Wait for the line, then check the last word.
        time.sleep(max(0.0, t0 + len(data) * 11.5 / args.baud - time.time()))
        for _ in range(30):
            last = bus.read(base + 4 * (len(words) - 1))
            if last == words[-1]:
                break
            time.sleep(1)
        else:
            raise SystemExit("the upload did not arrive in main RAM (last word %r, expected %#x)" % (last, words[-1]))
        print("uploaded %d bytes in %.1fs, host CRC-32 %08x" % (len(data), time.time() - t0, crc), flush=True)
        out = command("crc %x %x" % (PHYS_BUF, len(data)), "litex>", 120)
        got = [l.strip() for l in out.replace("\r", "").split("\n") if len(l.strip()) == 8 and all(c in "0123456789abcdef" for c in l.strip())]
        if not got or int(got[0], 16) != crc:
            raise SystemExit("CRC mismatch after the upload: 6502 %s, host %08x" % (got, crc))
        print("CRC of the uploaded image matches (%08x)" % crc, flush=True)
        # Wait for the prompt that follows the command, not for the echo of the command line (it contains "flash_write" itself): the verdict
        # line comes before that prompt, so a missing "flash_write OK" is a failure and not a race.
        out = command("flash_write %x %x %x" % (PHYS_BUF, BOOT_OFFSET, len(data)), "litex>", 900)
        if "flash_write OK" not in out:
            raise SystemExit("flash_write did not report OK: %r" % out[-300:])
        print("flash_write reported OK (CRC verified by the 6502)", flush=True)
        flash = Flash(bus)
        read = flash.read(BOOT_OFFSET, len(data))
        bad = [i for i in range(len(data)) if read[i] != data[i]]
        if bad:
            raise SystemExit("host verify FAILED: %d bytes differ, first at %#x" % (len(bad), BOOT_OFFSET + bad[0]))
        print("host verify OK: %d bytes at %#x equal %s" % (len(data), BOOT_OFFSET, args.image), flush=True)
    finally:
        bus.close()

if __name__ == "__main__":
    main()
