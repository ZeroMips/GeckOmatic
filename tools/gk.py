#!/usr/bin/env python3
#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# gk: command line access to a GeckOS SoC (Versa or simulation) through litex_server: memory, CSRs, ROM modules, flash, the FAT disk,
# the CPU (halt / step / breakpoints) and the console. The same functions as the web UI (tools/busscope.py), from tools/geckos_target.py.
#
#   litex_server --uart --uart-port /dev/ttyUSB1 --uart-baudrate 1000000          # once
#   export GK_CSR_CSV=build/geckos_step4/csr.csv GK_LABELS=build/os_hw_mon/lxkernel.lab   # or --csr-csv / --labels
#   gk.py info
#   gk.py mem read cpu 0x8000 64                 gk.py mem read bus 0x40000000 16
#   gk.py mem write phys 0x100 --hex 48656c6c6f  (needs the CPU halted, or --force)
#   gk.py mem find cpu 0x0000 0x8000 --text "Init"
#   gk.py csr timer0_value                       gk.py csr uart_ev_enable 3
#   gk.py rom ls                                 gk.py rom dump devices -o devices.bin
#   gk.py flash table                            gk.py flash read 0x200000 64
#   gk.py fs ls                                  gk.py fs cat /lsh | head       gk.py fs get /LS ./ls   gk.py fs put ./x.bin /X.BIN
#   gk.py cpu status | halt | resume | reset | release | reboot [--no-bootrom] | step 5 | break preset | break 0x00FB w | where | stack | mmu
#   gk.py trace 40                               gk.py console --send $'help\r' --wait '#'
#
# Spaces: bus (SoC bus), phys (6502 physical), cpu (6502 address through the live MMU map), flash (offset). Addresses may be symbols
# from the label files (name, name+0x10). Writes need the 6502 halted (or --force).

import argparse
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from geckos_target import Target, TargetError, SPACES

def hexdump(addr, data, symbols=None, width=16):
    lines = []
    for i in range(0, len(data), width):
        chunk = data[i:i + width]
        hx = " ".join(f"{b:02x}" for b in chunk).ljust(width * 3 - 1)
        asc = "".join(chr(b) if 32 <= b < 127 else "." for b in chunk)
        sym = symbols.name(addr + i) if symbols else None
        lines.append(f"{addr + i:08x}  {hx}  |{asc}|" + (f"  <{sym}>" if sym else ""))
    return "\n".join(lines)

def parse_bytes(args):
    if getattr(args, "hex", None) is not None:
        return bytes.fromhex(args.hex.replace(" ", ""))
    if getattr(args, "text", None) is not None:
        return args.text.encode("latin-1").decode("unicode_escape").encode("latin-1")
    if getattr(args, "file", None):
        return open(args.file, "rb").read()
    raise TargetError("give --hex, --text or --file")

def out_bytes(data, path):
    if path:
        open(path, "wb").write(data)
        print(f"{len(data)} bytes -> {path}")
    else:
        sys.stdout.buffer.write(data)
        sys.stdout.buffer.flush()

# Commands -----------------------------------------------------------------------------------------

def cmd_info(t, a):
    print("regions:")
    for name, (origin, size) in sorted(t.layout.regions.items(), key=lambda kv: kv[1][0]):
        print(f"  {name:12s} {origin:#010x}  {size:#x}")
    st = t.cpu_status()
    print("cpu:", ", ".join(k for k in ("reset", "halt", "busy", "trace_halt", "running") if st[k]) or "-")
    print("mmu:", " ".join(f"{p:X}:{b:02X}" for p, b in enumerate(t.mmu_map())))
    mods, _ = t.rom_modules()
    print("rom:", ", ".join(f"{m['name']}({m['kind']})" for m in mods) or "(none)")
    print(f"trace: state {t.trace_state()}, symbols {len(t.symbols.items)}")

def cmd_mem(t, a):
    sp = a.space
    addr = t.symbols.resolve(a.addr)
    if a.action == "read":
        data = t.read(sp, addr, int(a.length, 0), io=a.io)
        if a.out:
            out_bytes(data, a.out)
        else:
            print(hexdump(addr, data, t.symbols if sp == "cpu" else None))
    elif a.action == "write":
        data = parse_bytes(a)
        t.write(sp, addr, data, force=a.force)
        print(f"wrote {len(data)} bytes to {sp} {addr:#x}")
    elif a.action == "fill":
        t.write(sp, addr, bytes([int(a.value, 0)]) * int(a.length, 0), force=a.force)
    elif a.action == "find":
        pat, n = parse_bytes(a), int(a.length, 0)
        data = t.read(sp, addr, n, io=False)
        i, found = data.find(pat), 0
        while i >= 0 and found < 64:
            print(f"{addr + i:#08x}" + (f"  <{t.symbols.name(addr + i)}>" if t.symbols.name(addr + i) else ""))
            found, i = found + 1, data.find(pat, i + 1)
        if not found:
            print("not found")
            return 1

def cmd_csr(t, a):
    if a.name is None:
        for name in sorted(n for n in t.layout.registers):
            print(f"{t.layout.registers[name][0]:#08x}  {name}")
    elif a.value is None:
        v = t.csr_read(a.name)
        print(f"{a.name} = {v:#x} ({v})")
    else:
        t.csr_write(a.name, int(a.value, 0))
        print(f"{a.name} := {int(a.value, 0):#x}")

def cmd_rom(t, a):
    mods, data = t.rom_modules()
    if a.action == "ls":
        print(f"{'name':10s} {'address':8s} {'end':8s} {'size':>6s}  kind  flags       ram  stdin/out")
        for m in mods:
            flags = ("autoexec " if m["autoexec"] else "") + ("restart" if m["restart"] else "")
            print(f"{m['name']:10s} {m['address']:#06x}   {m['end']:#06x}   {m['size']:6d}  {m['kind']:5s} {flags:11s} {m['ram_pages']:3d}  {m['stdin']}/{m['stdout']}")
    else:
        out_bytes(t.rom_module_data(a.name), a.out)

def cmd_flash(t, a):
    if a.action == "table":
        try:
            for e in t.flash_boot_table():
                print(f"{e['name']:12s} flash {e['offset']:#08x}  {e['length']:8d} bytes  load ${e['phys']:05x}{'  (boot)' if e['flags'] else ''}")
        except ValueError as e:
            print(f"no boot table in the flash ({e})")
            return 1
    else:
        off, n = int(a.offset, 0), int(a.length, 0)
        data = t.read("flash", off, n)
        out_bytes(data, a.out) if a.out else print(hexdump(off, data))

def cmd_fs(t, a):
    src = a.src
    if a.action in ("ls", "tree"):
        fat = t.fs(src)
        if a.action == "tree":
            for p, e in fat.walk("/"):
                print(p + ("/" if e["dir"] else f"  ({e['size']})"))
        else:
            for e in fat.ls(a.path):
                print(f"{e['size']:8d}  {e['date']} {e['time']}  {e['name']}{'/' if e['dir'] else ''}" if a.long else e["name"] + ("/" if e["dir"] else ""))
            print(f"-- {fat.label or 'no label'}, {fat.free_clusters * fat.clus_bytes} bytes free", file=sys.stderr)
    elif a.action == "cat":
        out_bytes(t.fs(src).read(a.path), None)
    elif a.action == "get":
        data = t.fs(src).read(a.path)
        out_bytes(data, a.local or os.path.basename(a.path))
    elif a.action == "put":
        n = t.fs_modify(src, ["mcopy", "-o", a.local, "::" + a.path])
        print(f"{a.local} -> {a.path} ({n} blocks written; fsfat caches the FAT: restart the kernel with `gk.py cpu reboot --no-bootrom` (the CPU must be running, not halted; a reboot WITH the boot ROM reloads the disk from the flash and loses the file); until then files longer than one cluster read truncated)")
    elif a.action == "rm":
        t.fs_modify(src, ["mdel", "::" + a.path])
    elif a.action == "mkdir":
        t.fs_modify(src, ["mmd", "::" + a.path])

def show_cycles(t, trace, last=None):
    recs = trace["records"][-last:] if last else trace["records"]
    for r in recs:
        sym = t.symbols.name(r["adr"]) if not r["io"] and r["role"] in ("op",) else None
        print(f"{r['i']:5d} {r['t']:9d}  {r['adr']:04X} {'W' if r['we'] else 'R'} {r['data']:02X}  {r['region']:9s} {r['text']}")

def cmd_cpu(t, a):
    act = a.action
    if act == "status":
        st = t.cpu_status()
        print("running" if st["running"] else "stopped: " + ", ".join(k for k in ("reset", "halt", "trace_halt") if st[k]), f"(busy={st['busy']})")
    elif act == "halt":
        t.halt(); print("halted")
    elif act == "resume":
        t.resume(); print("resumed")
    elif act == "reset":
        t.reset(); print("6502 held in reset")
    elif act == "release":
        t.release(); print("6502 released")
    elif act == "reboot":
        t.reboot(bootrom=not a.no_bootrom); print("6502 rebooted" + ("" if not a.no_bootrom else " without the boot ROM"))
    elif act == "step":
        tr = t.step(a.count)
        show_cycles(t, tr)
    elif act == "break":
        t.breakpoint(t.symbols.resolve(a.addr), a.kind)
        print(f"breakpoint armed: {a.kind} {a.addr}")
        if a.wait:
            if t.wait_halt(a.timeout) and t.break_hit():
                print("hit:")
                instrs, tr = t.where(8)
                for i in instrs:
                    print(f"  {i['pc']:04X}  {(i['sym'] or ''):20s} {i['text']}")
            else:
                print("not hit (timeout)")
                return 1
    elif act == "where":
        instrs, tr = t.where(a.count)
        for i in instrs:
            print(f"{i['pc']:04X}  {' '.join(f'{b:02X}' for b in i['bytes']):9s} {(i['sym'] or ''):22s} {i['text']}" + ("" if i["exact"] else "  ~"))
        print(f"({len(tr['records'])} cycles in the trace buffer, state {tr['state']})")
    elif act == "stack":
        data = t.read("cpu", 0x0100, 256)
        print(hexdump(0x0100, data))
        print("(page $01 of the current CPU map: the stack pointer is not visible to the host)")
    elif act == "mmu":
        for p, b in enumerate(t.mmu_map()):
            print(f"cpu {p << 12:04X}-{(p << 12) | 0xFFF:04X} -> phys {b << 12:05X}" + ("  *" if b != p else ""))

def cmd_trace(t, a):
    tr = t.trace_fetch()
    show_cycles(t, tr, a.last)
    print(f"-- {len(tr['records'])} cycles, {len(tr['instructions'])} instructions, state {tr['state']}", file=sys.stderr)

def cmd_console(t, a):
    c = t.console()
    if a.send:
        c.send(a.send.encode().decode("unicode_escape"))
    if a.wait:
        ok = c.wait_for(a.wait, a.timeout)
        print(c.text if ok else c.text + "\n[timeout]")
        return 0 if ok else 1
    end = time.time() + (a.timeout if not a.follow else 1e9)
    while time.time() < end:
        new = c.poll()
        if new:
            sys.stdout.write(new); sys.stdout.flush()
        elif not a.follow:
            break
        time.sleep(0.05)

# Parser -------------------------------------------------------------------------------------------

def build_parser():
    p = argparse.ArgumentParser(description="Access a GeckOS SoC through litex_server.", formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    p.add_argument("--csr-csv", default=os.environ.get("GK_CSR_CSV"))
    p.add_argument("--host", default="localhost")
    p.add_argument("--port", type=int, default=int(os.environ.get("GK_PORT", 1234)), help="litex_server port")
    p.add_argument("--labels", action="append", default=[x for x in os.environ.get("GK_LABELS", "").split(":") if x], help="xa .lab file (repeatable)")
    p.add_argument("--disk-block", type=lambda x: int(x, 0), default=0x50, help="4 KB block of the FAT disk image in physical memory")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("info")
    m = sub.add_parser("mem"); ms = m.add_subparsers(dest="action", required=True)
    for name in ("read", "write", "fill", "find"):
        s = ms.add_parser(name); s.add_argument("space", choices=SPACES); s.add_argument("addr")
        if name in ("read", "fill", "find"):
            s.add_argument("length")
        if name == "read":
            s.add_argument("-o", "--out"); s.add_argument("--io", action="store_true", help="read the I/O window of the cpu space (CSR reads)")
        if name == "fill":
            s.add_argument("value")
        if name in ("write", "find"):
            g = s.add_mutually_exclusive_group(required=True)
            g.add_argument("--hex"); g.add_argument("--text")
            if name == "write":
                g.add_argument("--file")
        if name in ("write", "fill"):
            s.add_argument("--force", action="store_true", help="write although the 6502 runs")
    c = sub.add_parser("csr"); c.add_argument("name", nargs="?"); c.add_argument("value", nargs="?")
    r = sub.add_parser("rom"); rs = r.add_subparsers(dest="action", required=True)
    rs.add_parser("ls"); d = rs.add_parser("dump"); d.add_argument("name"); d.add_argument("-o", "--out")
    f = sub.add_parser("flash"); fs_ = f.add_subparsers(dest="action", required=True)
    fs_.add_parser("table"); rd = fs_.add_parser("read"); rd.add_argument("offset"); rd.add_argument("length"); rd.add_argument("-o", "--out")
    fsp = sub.add_parser("fs"); fsp.add_argument("--src", default="ram", help="ram | flash | file:PATH"); fss = fsp.add_subparsers(dest="action", required=True)
    l = fss.add_parser("ls"); l.add_argument("path", nargs="?", default="/"); l.add_argument("-l", "--long", action="store_true")
    fss.add_parser("tree")
    fss.add_parser("cat").add_argument("path")
    g = fss.add_parser("get"); g.add_argument("path"); g.add_argument("local", nargs="?")
    pt = fss.add_parser("put"); pt.add_argument("local"); pt.add_argument("path")
    fss.add_parser("rm").add_argument("path"); fss.add_parser("mkdir").add_argument("path")
    cp = sub.add_parser("cpu"); cs = cp.add_subparsers(dest="action", required=True)
    for n in ("status", "halt", "resume", "reset", "release", "stack", "mmu"):
        cs.add_parser(n)
    cs.add_parser("reboot").add_argument("--no-bootrom", action="store_true", help="start through the BRAM's own vector instead of the boot ROM")
    st = cs.add_parser("step"); st.add_argument("count", nargs="?", type=int, default=1)
    b = cs.add_parser("break"); b.add_argument("addr"); b.add_argument("kind", nargs="?", default="x", choices=["x", "r", "w", "rw"])
    b.add_argument("--wait", action="store_true"); b.add_argument("--timeout", type=float, default=30)
    w = cs.add_parser("where"); w.add_argument("count", nargs="?", type=int, default=12)
    tr = sub.add_parser("trace"); tr.add_argument("last", nargs="?", type=int, default=60)
    co = sub.add_parser("console"); co.add_argument("--send"); co.add_argument("--wait"); co.add_argument("--timeout", type=float, default=3.0)
    co.add_argument("--follow", action="store_true")
    return p

COMMANDS = {"info": cmd_info, "mem": cmd_mem, "csr": cmd_csr, "rom": cmd_rom, "flash": cmd_flash, "fs": cmd_fs, "cpu": cmd_cpu,
            "trace": cmd_trace, "console": cmd_console}

def main(argv=None):
    args = build_parser().parse_args(argv)
    if not args.csr_csv:
        print("gk: --csr-csv (or GK_CSR_CSV) is required", file=sys.stderr)
        return 2
    t = Target.connect(args.csr_csv, args.host, args.port, labels=args.labels, disk_block=args.disk_block)
    try:
        return COMMANDS[args.cmd](t, args) or 0
    except (TargetError, ValueError) as e:
        print(f"gk: {e}", file=sys.stderr)
        return 1
    finally:
        t.close()

if __name__ == "__main__":
    sys.exit(main())
