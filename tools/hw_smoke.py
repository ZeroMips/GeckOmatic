#!/usr/bin/env python3
#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# First-light smoke test of the GeckOS SoC through litex_server (UARTBone or PCIe), on the Versa or on the simulation
# (sim/sim_geckos.py --host-bridge). Each step prints PASS/FAIL; the exit code is 0 only if all steps pass.
#
#   litex_server --uart --uart-port /dev/ttyUSB1 --uart-baudrate 1000000     # or --pcie --pcie-bar 0000:01:00.0
#   tools/hw_smoke.py --csr-csv build/geckos_step2/csr.csv                                    # bus, timer, BRAM
#   tools/hw_smoke.py --csr-csv build/geckos_step2/csr.csv $(cat build/os_hw_mon/gecko.load) --expect "MON V1.4"   # + boot
#
# Steps: scratch register, 6502 held in reset, timer counts, BRAM write/read, (main RAM = DDR3 write/read with --ram),
# then with --load: load the images, release the 6502 and wait for --expect on the crossover console, optionally --send text.

import argparse
import os
import random
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from geckos_layout import Layout
from load6502 import load_image, parse_load
from xover import Console

def report(name, ok, detail=""):
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f": {detail}" if detail else ""), flush=True)
    return ok

def memtest(bus, base, nwords, seed=1):
    rnd = random.Random(seed)
    data = [rnd.getrandbits(32) for _ in range(nwords)]
    bus.write(base, data)
    got = bus.read(base, nwords)
    got = [got] if isinstance(got, int) else list(got)
    bad = [i for i in range(nwords) if got[i] != data[i]]
    return not bad, (f"first mismatch at word {bad[0]}: wrote {data[bad[0]]:08x}, read {got[bad[0]]:08x}" if bad else f"{nwords} words")

def main():
    parser = argparse.ArgumentParser(description="Smoke test of the GeckOS SoC through litex_server.")
    parser.add_argument("--csr-csv", required=True)
    parser.add_argument("--host",    default="localhost")
    parser.add_argument("--port",    default=1234, type=int)
    parser.add_argument("--csr-only", action="store_true", help="Only the CSR checks (scratch, reset, timer). Needed over PCIe: BAR0 reaches "
                        "the CSR region only, not the BRAM or the main RAM; load images over UARTBone.")
    parser.add_argument("--ram",     action="store_true", help="Also test the main RAM (DDR3 must have been initialized).")
    parser.add_argument("--load",    action="append", default=[], type=parse_load, metavar="FILE@ADDR", help="Images to load, then release the 6502.")
    parser.add_argument("--release", action="store_true", help="Release the 6502 without loading anything: runs the hello program that "
                        "is in the BRAM initialization of the bitstream (expect 'Hello from the 6502').")
    parser.add_argument("--barrier", type=int, default=1024, help="load6502 write barrier in bytes (see load6502.load_image).")
    parser.add_argument("--verify",  action="store_true", help="Read back the loaded images.")
    parser.add_argument("--expect",  default=None, help="Text to wait for on the crossover console after the release.")
    parser.add_argument("--send",    default=None, help="Text to type on the console once --expect was seen; then --expect2 is awaited.")
    parser.add_argument("--expect2", default=None)
    parser.add_argument("--timeout", default=120.0, type=float)
    args = parser.parse_args()
    if args.send is not None:
        args.send = args.send.encode().decode("unicode_escape")     # "m 8000\r" typed in a shell

    from litex.tools.litex_client import RemoteClient
    layout = Layout(args.csr_csv)
    bus = RemoteClient(host=args.host, port=args.port, csr_csv=args.csr_csv)
    bus.open()
    ok = True
    try:
        regs = bus.regs

        # 1. the bus: LiteX scratch register (reset value 0x12345678)
        first = regs.ctrl_scratch.read()
        regs.ctrl_scratch.write(0xA5C3E10F)
        ok &= report("CSR bus: scratch write/read", regs.ctrl_scratch.read() == 0xA5C3E10F, f"reset value {first:#010x}")
        regs.ctrl_scratch.write(0x12345678)

        # 2. the 6502 must be held in reset (cpu_ctrl_control.reset = 1 at configuration)
        status = regs.cpu_ctrl_status.read()
        ok &= report("6502 held in reset", status & 1 == 1, f"cpu_ctrl_status = {status:#x}")

        # 3. timer0 counts down
        regs.timer0_en.write(0)
        regs.timer0_load.write(0xFFFFFFFF)
        regs.timer0_en.write(1)
        regs.timer0_update_value.write(1)
        v1 = regs.timer0_value.read()
        time.sleep(0.05)
        regs.timer0_update_value.write(1)
        v2 = regs.timer0_value.read()
        regs.timer0_en.write(0)
        ok &= report("timer0 counts down", v2 < v1, f"{v1:#x} -> {v2:#x}")

        # 4. BRAM (6502 physical blocks $00-$0F)
        if not args.csr_only:
            bram = layout.regions["bram6502"][0]
            good, detail = memtest(bus, bram, 256)
            ok &= report("BRAM write/read", good, detail)

        # 5. main RAM (DDR3)
        if args.ram and not args.csr_only:
            good, detail = memtest(bus, layout.regions["main_ram"][0], 1024, seed=2)
            ok &= report("main RAM write/read", good, detail)

        # 6. load, release, console
        if (args.load or args.release) and not args.csr_only:
            regs.cpu_ctrl_control.write(1)
            for path, phys in args.load:
                with open(path, "rb") as f:
                    data = f.read()
                t0 = time.time()
                load_image(bus, layout, phys, data, verify=args.verify, barrier=args.barrier)
                ok &= report(f"loaded {os.path.basename(path)}", True, f"{len(data)} bytes -> ${phys:05x} in {time.time() - t0:.1f} s")
            console = Console(bus)
            regs.cpu_ctrl_control.write(0)
            print("6502 released", flush=True)
            if args.expect:
                got = console.wait_for(args.expect, args.timeout)
                ok &= report(f"console shows {args.expect!r}", got)
                if got and args.send is not None:
                    console.send(args.send)
                    if args.expect2:
                        ok &= report(f"after typing {args.send!r}: {args.expect2!r}", console.wait_for(args.expect2, args.timeout))
    finally:
        bus.close()
    print("ALL PASS" if ok else "FAILED", flush=True)
    sys.exit(0 if ok else 1)

if __name__ == "__main__":
    main()
