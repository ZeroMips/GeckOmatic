#!/usr/bin/env python3
#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# Build GeckOS programs (C, llvm-mos assembly or xa assembly: tools/gkcc.py), put them on the FAT disk of a GeckOS system and run them in the Verilator simulation of the SoC.
# The simulator is compiled once (build/gkdev/sim, about 15 s); every run only rewrites its memory images, which the model reads at start-up ($readmemh): boot to the shell
# takes about a minute of wall-clock time, the program itself seconds. See docs/GECKOS-DEV.md.
#
#   tools/gkrun.py examples/hello.c --cmd "hello a b"       build, boot, type the command at the shell prompt, print the output
#   tools/gkrun.py examples/hello.c examples/loop.a65 --cmd "hello" --cmd "loop 5"     several programs (the file name without the extension is the program name)
#   tools/gkrun.py examples/hello.c --shell                 interactive: your terminal is the GeckOS console (Ctrl-C ends it), the programs are on the disk
#   tools/gkrun.py --cmd "ls"                               no program: the stock system
#   tools/gkrun.py prog_dir/ --cmd prog                     a directory is one program built from all its .c/.s files (named like the directory)
#
# Environment: `source env.sh` (xa65 tools on the PATH), the llvm-mos SDK (setup/setup.sh), mtools, verilator (as for sim/sim_geckos.py).

import argparse
import os
import re
import signal
import subprocess
import sys
import time

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, os.path.join(ROOT, "tools"))

from asm6502 import to_words

WORK = os.path.join(ROOT, "build", "gkdev")
SIM = os.path.join(WORK, "sim")
OSDIR = os.path.join(WORK, "os")
GATEWARE = VSIM = SIM_ARGS = FLOPPY = None


def select_sim(trace_adr, floppy=None, trace_sample=0, xosera=False):
    """The normal simulator, or (with --trace-adr) a separate build that logs every access to the given CPU addresses; with --floppy one that has the floppy drive model (a separate build per disk format:
    the image is only the initial content of the model's memory region, gkrun replaces it before every run)."""
    global SIM, GATEWARE, VSIM, SIM_ARGS, FLOPPY, OSDIR
    FLOPPY = None
    name = "sim_trace" if trace_adr else "sim"
    SIM_ARGS = (["--trace"] + [x for a in trace_adr for x in ("--trace-adr", a)]) if trace_adr else []
    if trace_sample:
        name = "sim_sample%d" % trace_sample
        SIM_ARGS = ["--trace", "--trace-sample", str(trace_sample)]
    if floppy:
        data = open(floppy, "rb").read()
        kb = 1440 if len(data) > 800 * 1024 else 720
        FLOPPY = data.ljust(kb * 1024, b"\xe5")
        name += "_floppy%d" % kb
        SIM_ARGS += ["--floppy-image", floppy]
    if xosera:
        # Xosera (and with it the GeckOS console video1..video4, devices/con_xosera.a65); the simulator rewrites the VRAM into
        # gateware/vram_dump_live.mem every XOSERA_DUMP_EVERY pixel clocks (read it with read_screen)
        name += "_xosera"
        SIM_ARGS += ["--with-xosera", "--dump-vram-every", str(XOSERA_DUMP_EVERY)]
    SIM = os.path.join(WORK, name)
    OSDIR = os.path.join(WORK, "os" if name == "sim" else "os_" + name[4:].lstrip("_"))      # the OS is built per csr.csv (a variant has other CSRs): own directory, no stale csr.i65
    GATEWARE = os.path.join(SIM, "gateware")
    VSIM = os.path.join(GATEWARE, "obj_dir", "Vsim")
BIN = os.path.join(WORK, "bin")
XOSERA_DUMP_EVERY = 1 << 19      # pixel clocks (sys / 3) between two VRAM dumps: about 30 ms of simulated time


def read_vram():
    """The last complete VRAM dump of an --xosera simulator (32K words), or None if there is none yet."""
    try:
        lines = open(os.path.join(GATEWARE, "vram_dump_live.mem")).read().split()
    except FileNotFoundError:
        return None
    words = [int(w, 16) for w in lines if not w.startswith("//")]
    return words if len(words) == 32768 else None      # the simulator may be writing it


def read_screen(page=0, vram=None):
    """The text of GeckOS console page `page` (video1 = 0): 30 lines of 80 characters, trailing blanks removed; [] if there is no dump yet."""
    vram = vram or read_vram()
    if vram is None:
        return []
    base = page * 0x1000
    return ["".join(chr(vram[base + r * 80 + c] & 0xff) for c in range(80)).rstrip(" \0") for r in range(30)]


def run(cmd, **kw):
    r = subprocess.run(cmd, **kw)
    if r.returncode:
        sys.exit(f"gkrun: {' '.join(cmd[:3])} ... failed ({r.returncode})")


def ensure_sim(rebuild=False):
    """Generates and compiles the simulated SoC (the 6502 subsystem with the console UART) if it is not there."""
    if os.path.exists(VSIM) and not rebuild:
        return
    print("gkrun: building the simulator (once, about 15 s) ...", flush=True)
    run([sys.executable, os.path.join(ROOT, "sim", "sim_geckos.py"), "--generate-only", "--firmware", "empty", "--output-dir", SIM, *SIM_ARGS], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    script = open(os.path.join(GATEWARE, "build_sim.sh")).read().replace("OPT_LEVEL=O0", "OPT_LEVEL=O3")      # -O3: about 3x faster than the default
    r = subprocess.run(["bash", "-c", script], cwd=GATEWARE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
    if r.returncode or not os.path.exists(VSIM):
        sys.exit("gkrun: the simulator did not compile:\n" + r.stderr[-1500:])


def program_name(path):
    return os.path.basename(os.path.normpath(path)).split(".")[0].lower()


def build_programs(sources):
    """-> the files for the disk (o65 programs named like the sources)."""
    files = []
    for src in sources:
        name = program_name(src)
        out = os.path.join(BIN, name)
        if os.path.isdir(src):
            parts = sorted(os.path.join(src, f) for f in os.listdir(src) if f.endswith((".c", ".s")))
            if not parts:
                sys.exit(f"gkrun: no .c or .s file in {src}")
            run([sys.executable, os.path.join(ROOT, "tools", "gkcc.py"), *parts, "-o", out])
        elif src.endswith(".o65"):
            os.makedirs(BIN, exist_ok=True)
            subprocess.run(["cp", src, out], check=True)
        else:
            run([sys.executable, os.path.join(ROOT, "tools", "gkcc.py"), src, "-o", out])
        files.append(out)
    return files


def build_os(files):
    """GeckOS (ROM modules, kernel, lib6502, lsh) and the FAT disk with the programs; returns the --load list."""
    run(["make", "-C", os.path.join(ROOT, "os"), f"OUT={OSDIR}", f"CSR_CSV={os.path.join(SIM, 'csr.csv')}", "EXTRA_DISK_FILES=" + " ".join(files), "-s"], stdout=subprocess.DEVNULL)
    return open(os.path.join(OSDIR, "gecko.load")).read().split()


def write_images(loads):
    """The simulator reads its BRAM and main RAM from .init files when it starts: write them from the load list (physical addresses, as sim/sim_geckos.py does)."""
    bram, ram = bytearray(0x10000), bytearray(0x100000)
    for tok in loads:
        if tok == "--load":
            continue
        path, _, addr = tok.rpartition("@")
        addr, data = int(addr, 0), open(path, "rb").read()
        if addr < 0x10000:
            bram[addr:addr + len(data)] = data
        else:
            ram[addr - 0x10000:addr - 0x10000 + len(data)] = data
    images = [("sim_bram6502.init", bram), ("sim_main_ram.init", ram)]
    if FLOPPY is not None:
        images.append(("sim_floppy_image.init", FLOPPY))
    for name, img in images:
        with open(os.path.join(GATEWARE, name), "w") as f:
            f.writelines("%08x\n" % w for w in to_words(img))


class Console:
    """The simulated system on a pipe: reads its console, types into it."""
    def __init__(self):
        self.p = subprocess.Popen([VSIM], cwd=GATEWARE, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True)
        os.set_blocking(self.p.stdout.fileno(), False)
        self.text = ""
        self.last = time.time()
        self.sample = False      # with --trace-sample: lines "A6502 ..." / "S6502 ..." are split off into self.trace
        self.trace = []
        self.pend = ""

    def pump(self):
        try:
            c = os.read(self.p.stdout.fileno(), 65536)
        except BlockingIOError:
            c = None
        if c:
            c = c.decode(errors="replace").replace("\0", "")
            if self.sample:
                self.pend += c
                self.trace += re.findall(r"[A-Z]{1,3}6502 [^\n]*\n", self.pend)
                self.pend = re.sub(r"[A-Z]{1,3}6502 [^\n]*\n", "", self.pend)
                m = re.search(r"(?:[A-Z]{1,3}(?:6(?:5(?:0(?:2(?: [^\n]*)?)?)?)?)?)?$", self.pend)      # keep a trace line that is still arriving
                c, self.pend = (self.pend[:m.start()], self.pend[m.start():]) if m else (self.pend, "")
                if c:
                    self.text += c
                    self.last = time.time()
                return bool(c)
            self.text += c
            self.last = time.time()
            return True
        if self.p.poll() is not None:
            raise SystemExit("gkrun: the simulator ended")
        time.sleep(0.05)
        return False

    def wait_for(self, pattern, timeout, idle=0.0, start=0):
        """Waits until `pattern` (regex) matches the text from `start`, and the console was quiet for `idle` seconds; returns the match end or None."""
        end = time.time() + timeout
        while time.time() < end:
            self.pump()
            m = re.search(pattern, self.text[start:])
            if m and time.time() - self.last >= idle:
                return start + m.end()
        return None

    def type(self, line):
        self.trace.append("CMD %s\n" % line)      # marks where in the trace (--trace-sample) the command starts
        self.p.stdin.write(line.encode() + b"\r")
        self.p.stdin.flush()

    def stop(self):
        try:
            os.killpg(self.p.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        self.p.wait()


def main():
    ap = argparse.ArgumentParser(description="Build GeckOS programs and run them in the simulated SoC.")
    ap.add_argument("sources", nargs="*", help="programs: .c / .s / .a65 / .o65 files or directories (see the header)")
    ap.add_argument("--cmd", action="append", default=[], help="command typed at the GeckOS shell (repeatable)")
    ap.add_argument("--file", action="append", default=[], metavar="PATH", help="a file copied to the disk as it is, under its own name (sources and includes for the native assembler, native/tests/test_native_sim.py)")
    ap.add_argument("--shell", action="store_true", help="interactive: the terminal is the console")
    ap.add_argument("--timeout", type=float, default=240, help="seconds to wait for each command to finish (loading a program is slow in the simulation: about 5 s per KB of file)")
    ap.add_argument("--boot-timeout", type=float, default=240, help="seconds to wait for the shell after the start")
    ap.add_argument("--floppy", metavar="IMG", help="a floppy disk image (1.44 MB HD or 720 KB DD, e.g. tools/mkfloppy.py) for the simulated floppy drive: GeckOS drive d: (try `ls d:`)")
    ap.add_argument("--rebuild-sim", action="store_true", help="regenerate and recompile the simulator")
    ap.add_argument("--trace-adr", action="append", default=[], metavar="ADDR", help="debugging: log every access to this CPU address (a separate simulator build; lines `A6502 <adr> <R|W> <data>`)")
    ap.add_argument("--trace-sample", type=int, default=0, metavar="K", help="profiling: log 256 6502 accesses out of every 2**K (a separate simulator build); the whole console text, trace lines included, goes to --log")
    ap.add_argument("--xosera", action="store_true", help="a simulator with Xosera: GeckOS gets the console video1..video4 (with its own lsh on video1); the screen is printed at the end")
    ap.add_argument("--log", metavar="FILE", help="write the whole console text of the run to this file")
    args = ap.parse_args()
    select_sim(args.trace_adr, args.floppy, args.trace_sample, args.xosera)

    ensure_sim(args.rebuild_sim)
    files = build_programs(args.sources) + [os.path.abspath(f) for f in args.file]
    write_images(build_os(files))
    cmds = args.cmd or ([program_name(args.sources[0])] if args.sources and not args.shell else [])

    if args.shell:
        print("gkrun: booting (about a minute); programs on the disk: %s. Ctrl-C ends it." % (", ".join(program_name(s) for s in args.sources) or "none"), flush=True)
        p = subprocess.Popen([VSIM], cwd=GATEWARE, start_new_session=False)
        try:
            p.wait()
        except KeyboardInterrupt:
            p.send_signal(signal.SIGTERM)
            p.wait()
        return

    con = Console()
    con.sample = bool(args.trace_sample or args.trace_adr)
    status = 0
    try:
        t = time.time()
        pos = con.wait_for(r"sh v[^\r\n]*\r?\n(?:[^#]*)#", args.boot_timeout, idle=1.0)
        if pos is None:
            print(con.text[-800:])
            sys.exit("gkrun: the shell did not come up (see the output above)")
        print("gkrun: shell up after %.0f s" % (time.time() - t), flush=True)
        for cmd in cmds:
            mark = len(con.text)
            con.type(cmd)
            end = con.wait_for(r"\r?\n#\s*$", args.timeout, idle=2.0, start=mark)
            out = con.text[mark:end if end else None]
            if args.trace_adr:
                want = {int(a, 0) for a in args.trace_adr}
                hits = []
                for l in out.replace("\r", "").split("\n"):
                    m = re.match(r"[A-Z]6502 ([0-9a-f]{4}) ([RW]) ([0-9a-f]{2})", l)
                    if m and int(m.group(1), 16) in want:
                        hits.append(l)
                print("[%d lines of trace, %d accesses to %s]" % (out.count("6502 "), len(hits), ", ".join(args.trace_adr)))
                print("\n".join(hits[:6] + (["..."] if len(hits) > 12 else []) + hits[-6:] if len(hits) > 6 else hits))
                print("\n".join(l for l in out.replace("\r", "").split("\n") if not re.match(r"[A-Z]6502 ", l)))
                continue
            print(out.replace("\r", ""), end="\n" if not out.endswith("\n") else "")
            if end is None:
                print("gkrun: no prompt after %r within %.0f s" % (cmd, args.timeout))
                status = 1
                break
        if args.xosera:
            time.sleep(3)      # a VRAM dump after the last output
            print("gkrun: video%d (Xosera VRAM):" % 1)
            print("\n".join("|" + l for l in read_screen(0)))
    finally:
        con.stop()
        if args.log:
            open(args.log, "w").write(con.text + "".join(con.trace))
    sys.exit(status)


if __name__ == "__main__":
    main()
