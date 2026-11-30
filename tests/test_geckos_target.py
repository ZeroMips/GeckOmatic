#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause

import os
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.join(ROOT, "tools"))
sys.path.insert(0, os.path.join(ROOT, "gateware"))

from geckos_layout import Layout
from geckos_target import Target, TargetError, FATImage, Symbols, parse_rom

CSV = """\
csr_base,uart,0x00000000,,
csr_register,uart_rxtx,0x00000000,1,rw
csr_register,uart_txfull,0x00000004,1,ro
csr_register,cpu_ctrl_control,0x00001800,1,rw
csr_register,cpu_ctrl_step,0x00001804,1,rw
csr_register,cpu_ctrl_status,0x00001808,1,ro
csr_register,cpu_ctrl_mmu_map0,0x0000180c,1,ro
csr_register,cpu_ctrl_mmu_map1,0x00001810,1,ro
csr_register,cpu_ctrl_mmu_map2,0x00001814,1,ro
csr_register,cpu_ctrl_mmu_map3,0x00001818,1,ro
csr_register,bustrace_arm,0x00006800,1,rw
csr_register,bustrace_control,0x00006840,1,rw
memory_region,main_ram,0x40000000,134217728,cached
memory_region,spiflash,0x10000000,16777216,cached
memory_region,bram6502,0x01000000,65536,cached
memory_region,csr,0x00000000,65536,io
"""

class Reg:
    def __init__(self, bus, name, value=0):
        self.bus, self.name, self.value = bus, name, value
    def read(self):
        if self.name == "cpu_ctrl_status":
            c = self.bus.regs.cpu_ctrl_control.value
            return (c & 1) | (c & 2)
        return self.value
    def write(self, v):
        self.value = v
        if self.name == "cpu_ctrl_step":
            self.bus.steps += 1

class Regs:
    pass

class FakeBus:
    def __init__(self):
        self.mem, self.steps, self.regs = {}, 0, Regs()
        for n in ("cpu_ctrl_control", "cpu_ctrl_step", "cpu_ctrl_status", "cpu_ctrl_mmu_map0", "cpu_ctrl_mmu_map1", "cpu_ctrl_mmu_map2",
                  "cpu_ctrl_mmu_map3", "uart_rxtx", "uart_txfull", "bustrace_status", "bustrace_control", "bustrace_arm", "bustrace_adr_mask",
                  "bustrace_adr_value", "bustrace_data_mask", "bustrace_data_value", "bustrace_flags_mask", "bustrace_flags_value",
                  "bustrace_post_count", "bustrace_stop", "bustrace_depth", "bustrace_count", "bustrace_wr_ptr"):
            setattr(self.regs, n, Reg(self, n))
        # identity MMU map
        for k in range(4):
            getattr(self.regs, f"cpu_ctrl_mmu_map{k}").value = sum((4*k + j) << (8*j) for j in range(4))
    def read(self, addr, length=None):
        if addr < 0x10000 and length is None:                        # CSR word read: uart registers
            return {0x0: 0x48, 0x4: 0}.get(addr, 0)
        n = 1 if length is None else length
        out = [self.mem.get(addr + 4*i, 0) for i in range(n)]
        return out[0] if length is None else out
    def write(self, addr, words):
        for i, w in enumerate(words):
            self.mem[addr + 4*i] = w
    def open(self): pass
    def close(self): pass

def layout():
    with tempfile.NamedTemporaryFile("w", suffix=".csv", delete=False) as f:
        f.write(CSV)
    try:
        return Layout(f.name)
    finally:
        os.unlink(f.name)

def mk():
    return Target(FakeBus(), layout(), Symbols())

class TestMemory(unittest.TestCase):
    def test_unaligned_bus_roundtrip(self):
        t = mk()
        t.regs.cpu_ctrl_control.value = 2                 # halted: writes allowed
        data = bytes(range(1, 40))
        t.write("bus", 0x40000003, data)
        self.assertEqual(t.read("bus", 0x40000003, len(data)), data)
        self.assertEqual(t.read("bus", 0x40000000, 3), b"\0\0\0")            # neighbours untouched
        self.assertEqual(t.read("bus", 0x40000003 + len(data), 2), b"\0\0")

    def test_write_needs_halted_cpu(self):
        t = mk()
        with self.assertRaises(TargetError):
            t.write("phys", 0x100, b"x")
        t.write("phys", 0x100, b"x", force=True)
        t.halt()
        t.write("phys", 0x101, b"y")
        self.assertEqual(t.read("phys", 0x100, 2), b"xy")
        self.assertEqual(t.read("bus", 0x01000100, 2), b"xy")                # BRAM

    def test_cpu_space_follows_the_mmu(self):
        t = mk()
        t.halt()
        t.write("phys", 0x21234, b"\xAA\xBB")                                 # physical block $21 is main RAM
        t.regs.cpu_ctrl_map = None
        # map CPU page 5 to block $21: mmu_map1 holds pages 4-7 (page 5 = second byte)
        t.regs.cpu_ctrl_mmu_map1.value = 0x07 << 24 | 0x06 << 16 | 0x21 << 8 | 0x04
        self.assertEqual(t.mmu_map()[5], 0x21)
        self.assertEqual(t.read("cpu", 0x5234, 2), b"\xAA\xBB")
        self.assertEqual(t.read("cpu", 0xE800, 4), b"\xff" * 4)               # I/O window: not read by default
        self.assertEqual(t.read("cpu", 0xE800, 1, io=True), b"\x48")          # a CSR word read (uart_rxtx byte 0)
        self.assertEqual(t.read("cpu", 0xEFF5, 1, io=True), b"\x21")          # MMU register from the mirror
        with self.assertRaises(TargetError):
            t.write("cpu", 0xE800, b"x")

    def test_cpu_halt_resume_step_and_breakpoint(self):
        t = mk()
        t.regs.cpu_ctrl_control.value = 0
        self.assertTrue(t.cpu_status()["running"])
        t.halt()
        self.assertTrue(t.is_halted())
        t.step(3, trace=False)
        self.assertEqual(t.regs.cpu_ctrl_step.value, 1)
        self.assertEqual(t.regs.bustrace_arm.value, 0)
        t.breakpoint(0xF123, "x")
        r = t.regs
        self.assertEqual((r.bustrace_adr_value.value, r.bustrace_adr_mask.value, r.bustrace_flags_mask.value, r.bustrace_flags_value.value,
                          r.bustrace_control.value, r.bustrace_arm.value), (0xF123, 0xFFFF, 1, 0, 1, 1))
        t.breakpoint(0x00FB, "w")
        self.assertEqual((r.bustrace_flags_mask.value, r.bustrace_flags_value.value), (1, 1))
        t.resume()
        self.assertEqual(r.bustrace_control.value, 2)          # the history ring (free_run) is back on, the breakpoint halt is off
        self.assertEqual(r.bustrace_arm.value, 1)
        self.assertFalse(t.cpu_status()["halt"])

    def test_history_freezes_on_halt(self):
        t = mk()
        t.regs.bustrace_status.value = 1                        # armed (free run)
        t.regs.cpu_ctrl_control.value = 0
        t.halt()
        self.assertEqual(t.regs.bustrace_stop.value, 1)         # the ring was frozen when the CPU stopped
        t.regs.bustrace_stop.value = 0
        t.regs.bustrace_status.value = 3                        # done: nothing to freeze
        t.halt()
        self.assertEqual(t.regs.bustrace_stop.value, 0)

class TestSymbols(unittest.TestCase):
    def test_resolve_and_name(self):
        with tempfile.NamedTemporaryFile("w", suffix=".lab", delete=False) as f:
            f.write("preset, 0xf000, 0, 0x0000\nloop, 0xf010, 0, 0x0000\n")
        try:
            s = Symbols([f.name])
        finally:
            os.unlink(f.name)
        self.assertEqual(s.resolve("preset"), 0xF000)
        self.assertEqual(s.resolve("loop+4"), 0xF014)
        self.assertEqual(s.resolve("$e800"), 0xE800)
        self.assertEqual(s.resolve("0x10"), 0x10)
        self.assertEqual(s.name(0xF012), "loop+0x2")
        self.assertIsNone(s.name(0x0100))
        with self.assertRaises(TargetError):
            s.resolve("nosuch")

ROM = os.path.join(ROOT, "build", "os_sim_mon", "lxrom.bin")
DISK = os.path.join(ROOT, "build", "os_sim", "disk.img")
BIN = os.path.join(ROOT, "build", "os_sim", "bin")

class TestROM(unittest.TestCase):
    @unittest.skipUnless(os.path.exists(ROM), "no built ROM (make -C os ... LX_SHELL=mon)")
    def test_module_chain_of_the_built_rom(self):
        data = open(ROM, "rb").read()
        mods = parse_rom(data)
        self.assertEqual([m["name"] for m in mods], ["devices", "init", "fsdev", "mon"])
        self.assertEqual([m["kind"] for m in mods], ["dev", "init", "fs", "prg"])
        self.assertEqual(mods[0]["address"], 0x8000)
        self.assertEqual(mods[1]["address"], mods[0]["end"])
        self.assertTrue(mods[3]["autoexec"] and mods[0]["autoexec"])
        self.assertEqual((mods[3]["stdin"], mods[3]["stdout"]), (0, 0))      # the monitor on device 0, the console

    def test_through_the_target(self):
        if not os.path.exists(ROM):
            self.skipTest("no built ROM")
        t = mk()
        t.regs.cpu_ctrl_control.value = 2
        data = open(ROM, "rb").read()
        t.write("phys", 0x8000, data)
        mods, _ = t.rom_modules()
        self.assertEqual([m["name"] for m in mods], ["devices", "init", "fsdev", "mon"])
        self.assertEqual(t.rom_module_data("init"), data[mods[1]["address"] - 0x8000:mods[1]["end"] - 0x8000])
        with self.assertRaises(TargetError):
            t.rom_module_data("nosuch")

class TestFAT(unittest.TestCase):
    @unittest.skipUnless(os.path.exists(DISK), "no built disk image (make -C os ...)")
    def test_every_file_of_the_built_disk_reads_back(self):
        fat = FATImage(open(DISK, "rb").read())
        self.assertEqual((fat.bps, fat.fat12), (512, True))
        entries = {e["name"].lower(): e for e in fat.ls("/")}
        self.assertIn("lsh", entries)
        checked = 0
        for name in os.listdir(BIN):
            self.assertIn(name, entries, name)
            self.assertEqual(fat.read("/" + name.upper()), open(os.path.join(BIN, name), "rb").read(), name)   # case-insensitive lookup
            self.assertEqual(entries[name]["size"], os.path.getsize(os.path.join(BIN, name)))
            checked += 1
        self.assertGreaterEqual(checked, 15)
        self.assertGreater(fat.free_clusters, 100)
        with self.assertRaises(TargetError):
            fat.read("/nosuch")

    @unittest.skipUnless(shutil.which("mformat") and shutil.which("mcopy"), "mtools not installed")
    def test_subdirectories_and_modify_through_the_target(self):
        with tempfile.TemporaryDirectory() as d:
            img = os.path.join(d, "disk.img")
            subprocess.run(["mformat", "-C", "-i", img, "-f", "360", "::"], check=True)
            subprocess.run(["mmd", "-i", img, "::/SUB"], check=True)
            open(os.path.join(d, "a.txt"), "wb").write(b"hello world\n" * 100)
            subprocess.run(["mcopy", "-i", img, os.path.join(d, "a.txt"), "::/SUB/A.TXT"], check=True)
            raw = open(img, "rb").read()
            fat = FATImage(raw)
            self.assertEqual([e["name"] for e in fat.ls("/")], ["SUB"])
            self.assertEqual(fat.read("/sub/a.txt"), b"hello world\n" * 100)
            self.assertEqual(sorted(p for p, _ in fat.walk("/")), ["/SUB", "/SUB/A.TXT"])
            # put the image in the RAM disk of a fake target and modify it through mtools
            t = mk()
            t.regs.cpu_ctrl_control.value = 2
            t.write("phys", 0x50000, raw)
            open(os.path.join(d, "b.txt"), "wb").write(b"new file\n")
            with self.assertRaises(TargetError):
                Target.fs_modify(mk(), "ram", ["mcopy", "x", "::/"])      # a running CPU: refused
            changed = t.fs_modify("ram", ["mcopy", "-o", os.path.join(d, "b.txt"), "::/B.TXT"])
            self.assertGreater(changed, 0)
            self.assertLess(changed, len(raw) // 4096)                    # only the touched 4 KB blocks were written back
            self.assertEqual(t.fs("ram").read("/B.TXT"), b"new file\n")
            self.assertEqual(t.fs("ram").read("/SUB/A.TXT"), b"hello world\n" * 100)

if __name__ == "__main__":
    unittest.main()
