#!/usr/bin/env python3
#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# Load images into the 6502's physical memory through litex_server (UARTBone or PCIe), then release the 6502.
#
#   litex_server --uart --uart-port /dev/ttyUSB1 --uart-baudrate 1000000        # or: --pcie --pcie-bar 0000:01:00.0
#   tools/load6502.py --csr-csv build/geckos_step2/csr.csv --load kern.bin@0xe200 --load lib.bin@0xcc00 --verify
#
# `file@address`: address is the 6502 physical address; with the identity MMU map after reset it equals the CPU address
# (kernel at $E200 is physical $0E200). The 6502 is held in reset while loading (cpu_ctrl_control.reset = 1) and
# released at the end unless --no-release. Only BRAM and main RAM can be loaded; the SPI flash window is read only.

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from geckos_layout import Layout, LayoutError

CHUNK_WORDS = 128
BARRIER_BYTES = 1024   # after this many bytes written, read one word back (see load_image)

def to_words(data):
    data = bytes(data) + b"\x00" * (-len(data) % 4)
    return [int.from_bytes(data[i:i + 4], "little") for i in range(0, len(data), 4)]

def load_image(bus, layout, phys, data, verify=False, barrier=BARRIER_BYTES):
    """Writes `data` at 6502 physical address `phys` (word aligned start, the last word is padded with zeros).

    barrier: after every `barrier` bytes written, the last word is read back and compared. UARTBone writes have no acknowledge and
    a bridge without flow control (the simulation's serial2tcp) loses bytes when too many are in flight; the read waits until
    everything before it was executed, and catches a lost burst early. 0 disables it."""
    if phys % 4:
        raise LayoutError(f"load address ${phys:05x} is not word aligned")
    # One region at a time: split at the BRAM / main RAM boundary.
    from geckos_layout import BRAM_END
    pos = 0
    while pos < len(data):
        end = len(data)
        if phys + pos < BRAM_END < phys + end:
            end = BRAM_END - phys
        part = data[pos:end]
        padded = len(part) + (-len(part) % 4)
        base = layout.phys_to_bus(phys + pos, padded)
        words = to_words(part)
        pending = 0
        for i in range(0, len(words), CHUNK_WORDS):
            chunk = words[i:i + CHUNK_WORDS]
            bus.write(base + 4*i, chunk)
            pending += 4*len(chunk)
            if barrier and pending >= barrier:
                last = base + 4*(i + len(chunk) - 1)
                got = bus.read(last)
                got = got[0] if isinstance(got, (list, tuple)) else got
                if got != chunk[-1]:
                    raise LayoutError(f"write barrier failed near physical ${phys + pos + 4*(i + len(chunk) - 1):05x}: "
                                      f"wrote {chunk[-1]:08x}, read {got:08x}")
                pending = 0
        if verify:
            for i in range(0, len(words), CHUNK_WORDS):
                chunk = words[i:i + CHUNK_WORDS]
                got   = bus.read(base + 4*i, len(chunk))
                got   = [got] if isinstance(got, int) else list(got)
                if got != chunk:
                    bad = next(j for j in range(len(chunk)) if got[j] != chunk[j])
                    raise LayoutError(f"verify failed at physical ${phys + pos + 4*(i + bad):05x}: "
                                      f"wrote {chunk[bad]:08x}, read {got[bad]:08x}")
        pos = end

def parse_load(spec):
    path, _, addr = spec.rpartition("@")
    if not path:
        raise argparse.ArgumentTypeError(f"{spec!r}: expected file@address")
    return path, int(addr, 0)

def main():
    parser = argparse.ArgumentParser(description="Load the 6502 physical memory over litex_server and release it.")
    parser.add_argument("--csr-csv",    required=True)
    parser.add_argument("--host",       default="localhost")
    parser.add_argument("--port",       default=1234, type=int)
    parser.add_argument("--load",       action="append", default=[], type=parse_load, metavar="FILE@ADDR")
    parser.add_argument("--verify",     action="store_true", help="Read back everything that was written.")
    parser.add_argument("--barrier",    type=int, default=BARRIER_BYTES, help="Read one word back after this many bytes written (0 = never).")
    parser.add_argument("--no-release", action="store_true", help="Leave the 6502 in reset.")
    parser.add_argument("--bootrom", action="store_true", help="Let the boot ROM run after the release (it loads the BIOS from the flash if there is one). Without this option the boot ROM is switched off (cpu_ctrl_bootrom = 0) so that the firmware just loaded is what the 6502 starts.")
    args = parser.parse_args()

    from litex.tools.litex_client import RemoteClient
    layout = Layout(args.csr_csv)
    bus = RemoteClient(host=args.host, port=args.port, csr_csv=args.csr_csv)
    bus.open()
    try:
        bus.regs.cpu_ctrl_control.write(0b01)       # reset = 1, halt = 0
        if hasattr(bus.regs, "cpu_ctrl_bootrom"):
            bus.regs.cpu_ctrl_bootrom.write(1 if args.bootrom else 0)
        for path, phys in args.load:
            with open(path, "rb") as f:
                data = f.read()
            print(f"{path}: {len(data)} bytes -> physical ${phys:05x}")
            load_image(bus, layout, phys, data, verify=args.verify, barrier=args.barrier)
        if not args.no_release:
            bus.regs.cpu_ctrl_control.write(0b00)
            print("6502 released")
    finally:
        bus.close()

if __name__ == "__main__":
    main()
