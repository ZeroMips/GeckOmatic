#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# Access to a running GeckOS SoC through litex_server (UARTBone, Etherbone or PCIe): memory in several address spaces, the ROM modules,
# the flash, the FAT disk, the CPU (halt, step, breakpoints) and the console. One library for the command line (tools/gk.py) and the
# web UI (tools/busscope.py).
#
# Address spaces:
#   bus    32-bit address on the SoC bus (BRAM $01000000, flash window $10000000, CSRs $0, main RAM $40000000, ...)
#   phys   6502 physical address (20 bit): BRAM $00000-$0FFFF, main RAM $10000-, Ethernet buffers $EE000
#   cpu    6502 CPU address (16 bit) through the live MMU mapping (cpu_ctrl_mmu_map0..3); the I/O window $E800-$EFFF is the CSR slots
#   flash  offset into the SPI flash (read only, through the memory mapped window)

import os
import struct
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "gateware"))

from geckos_layout import Layout, LayoutError, BRAM_END, RAM_END
from flash_layout import FAT_OFFSET, BOOT_OFFSET, FLASH_SIZE, unpack_header, HEADER_SIZE
from busdecode import Decoder, load_labels
from bus_trace_fmt import order, WORDS_PER_RECORD, S_IDLE, S_ARMED, S_POST, S_DONE

SPACES = ("bus", "phys", "cpu", "flash")
PAGE = 0x1000
CHUNK_WORDS = 256

BAR0_SIZE = 0x20000      # the PCIe BAR0 of the card: bus addresses 0-$1FFFF

class TargetError(Exception):
    pass

# Symbols ---------------------------------------------------------------------------------------------

class Symbols:
    """Code labels from xa label files (build/os*/lxkernel.lab ...)."""
    def __init__(self, files=()):
        self.by_name, self.items = {}, []
        for f in files:
            for a, n in load_labels(f):
                self.by_name.setdefault(n, a)
                self.items.append((a, n))
        self.items.sort()
        self._addrs = [a for a, _ in self.items]

    def resolve(self, text):
        """'0x8000' / '$8000' / 'name' / 'name+0x10' -> address."""
        t = text.strip()
        off = 0
        if "+" in t and not t.startswith(("0x", "$")):
            t, o = t.split("+", 1)
            off = int(o, 0)
        if t.startswith("$"):
            return int(t[1:], 16) + off
        try:
            return int(t, 0) + off
        except ValueError:
            pass
        if t in self.by_name:
            return self.by_name[t] + off
        raise TargetError(f"unknown symbol or address: {text!r}")

    def name(self, addr, max_off=0x200):
        import bisect
        i = bisect.bisect_right(self._addrs, addr) - 1
        if i < 0 or addr - self.items[i][0] > max_off:
            return None
        off = addr - self.items[i][0]
        return self.items[i][1] + (f"+{off:#x}" if off else "")

    def search(self, q, limit=50):
        q = q.lower()
        return [(a, n) for a, n in self.items if q in n.lower()][:limit]

# FAT (read only) ------------------------------------------------------------------------------------

class FATImage:
    def __init__(self, data):
        d = self.data = bytes(data)
        if len(d) < 512:
            raise TargetError("not a FAT image (too short)")
        self.bps = struct.unpack_from("<H", d, 11)[0]
        self.spc = d[13]
        res, nfats = struct.unpack_from("<HB", d, 14)
        rootent = struct.unpack_from("<H", d, 17)[0]
        total = struct.unpack_from("<H", d, 19)[0] or struct.unpack_from("<I", d, 32)[0]
        self.spf = struct.unpack_from("<H", d, 22)[0]
        if self.bps not in (128, 256, 512, 1024, 2048, 4096) or not self.spc or not self.spf or not nfats:
            raise TargetError("not a FAT image (bad boot sector)")
        self.total = total
        self.fat_start = res * self.bps
        self.root_start = (res + nfats * self.spf) * self.bps
        self.root_secs = (rootent * 32 + self.bps - 1) // self.bps
        self.data_start = self.root_start + self.root_secs * self.bps
        self.clus_bytes = self.spc * self.bps
        self.nclusters = (total - (res + nfats * self.spf + self.root_secs)) // self.spc
        self.fat12 = self.nclusters < 4085
        self.label = d[43:54].decode("latin-1", "replace").strip()
        self.free_clusters = sum(1 for c in range(2, self.nclusters + 2) if self.fat_entry(c) == 0)

    def fat_entry(self, n):
        if self.fat12:
            off = self.fat_start + n + n // 2
            v = self.data[off] | (self.data[off + 1] << 8)
            return (v >> 4) if n & 1 else (v & 0xFFF)
        return struct.unpack_from("<H", self.data, self.fat_start + 2*n)[0]

    def chain(self, first):
        out, n, eof = [], first, 0xFF8 if self.fat12 else 0xFFF8
        while 2 <= n < self.nclusters + 2 and n not in out and len(out) <= self.nclusters:
            out.append(n)
            n = self.fat_entry(n)
            if n >= eof:
                break
        return out

    def cluster_data(self, n):
        off = self.data_start + (n - 2) * self.clus_bytes
        return self.data[off:off + self.clus_bytes]

    def entries(self, first_cluster=None):
        """Directory entries: dicts name, attr, dir, cluster, size, date, time. first_cluster None = the root directory."""
        if first_cluster is None:
            raw = self.data[self.root_start:self.root_start + self.root_secs * self.bps]
        else:
            raw = b"".join(self.cluster_data(c) for c in self.chain(first_cluster))
        out = []
        for k in range(0, len(raw) - 31, 32):
            e = raw[k:k + 32]
            if e[0] == 0:
                break
            if e[0] == 0xE5 or e[11] == 0x0F or e[11] & 0x08:
                continue
            name = e[:8].decode("latin-1").rstrip()
            ext = e[8:11].decode("latin-1").rstrip()
            time_, date = struct.unpack_from("<HH", e, 22)
            out.append({"name": name + ("." + ext if ext else ""), "attr": e[11], "dir": bool(e[11] & 0x10),
                        "cluster": struct.unpack_from("<H", e, 26)[0], "size": struct.unpack_from("<I", e, 28)[0],
                        "date": f"{1980 + (date >> 9)}-{(date >> 5) & 15:02d}-{date & 31:02d}", "time": f"{time_ >> 11:02d}:{(time_ >> 5) & 63:02d}"})
        return out

    def find(self, path):
        """Entry for 'dir/file' (case-insensitive, '/' or '\\'), or None. '' or '/' = the root (returned as a pseudo entry)."""
        parts = [p for p in path.replace("\\", "/").split("/") if p and p != "."]
        cur = {"name": "/", "dir": True, "cluster": None, "size": 0, "attr": 0x10}
        for p in parts:
            if not cur["dir"]:
                return None
            nxt = [e for e in self.entries(cur["cluster"] or None if cur["cluster"] != 0 else None) if e["name"].lower() == p.lower()]
            if not nxt:
                return None
            cur = nxt[0]
            if cur["dir"] and cur["cluster"] == 0:
                cur["cluster"] = None
        return cur

    def ls(self, path="/"):
        e = self.find(path)
        if e is None:
            raise TargetError(f"no such file or directory: {path}")
        if not e["dir"]:
            return [e]
        return self.entries(e["cluster"])

    def read(self, path):
        e = self.find(path)
        if e is None or e["dir"]:
            raise TargetError(f"no such file: {path}")
        data = b"".join(self.cluster_data(c) for c in self.chain(e["cluster"])) if e["size"] else b""
        return data[:e["size"]]

    def walk(self, path="/"):
        for e in self.ls(path):
            if e["name"] in (".", ".."):
                continue
            p = path.rstrip("/") + "/" + e["name"]
            yield p, e
            if e["dir"]:
                yield from self.walk(p)

# ROM modules -----------------------------------------------------------------------------------------

KINDS = {0: "prg", 1: "dev", 2: "fs", 3: "init", 4: "lib", 5: "bin"}

def parse_rom(data, base=0x8000):
    """The GeckOS ROM module chain (kdefs.i65 'Prg-Header, ROM style'): .word end, kind, load address, ram, shared, priority,
    two device bytes (stdin, stdout), name, command line."""
    mods, a = [], base
    while a - base + 12 <= len(data):
        o = a - base
        end = data[o] | (data[o + 1] << 8)
        if end in (0xFFFF, 0) or end <= a:
            break
        kind = data[o + 2]
        name = data[o + 10:o + 26].split(b"\0")[0].decode("latin-1")
        mods.append({"name": name, "address": a, "end": end, "size": end - a, "kind": KINDS.get(kind & 0x3F, f"?{kind & 0x3F}"),
                     "autoexec": bool(kind & 0x80), "restart": bool(kind & 0x40), "ram_pages": data[o + 5], "stdin": data[o + 8], "stdout": data[o + 9]})
        a = end
    return mods

# Target ----------------------------------------------------------------------------------------------

class Target:
    def __init__(self, bus, layout, symbols=None, disk_block=0x50, rom_base=0x8000):
        self.bus, self.layout, self.regs = bus, layout, bus.regs
        self.symbols = symbols or Symbols()
        self.disk_block = disk_block
        self.rom_base = rom_base
        self.fast = None      # optional tools/bar0.py reader: main RAM through the PCIe BAR0 window (about 2 MB/s instead of the bus's 50-100 KB/s)
        self.decoder = Decoder(layout, labels=self.symbols.items, eth="ethmac" in layout.regions)

    @classmethod
    def connect(cls, csr_csv, host="localhost", port=1234, labels=(), history=True, **kw):
        from litex.tools.litex_client import RemoteClient
        layout = Layout(csr_csv)
        bus = RemoteClient(host=host, port=port, csr_csv=csr_csv)
        bus.open()
        t = cls(bus, layout, Symbols(labels), **kw)
        if history and "bustrace_arm" in layout.registers and t.trace_state() == S_IDLE:
            t.history_on()          # the trace ring records the newest cycles all the time: `where` works at any moment
        return t

    def close(self):
        self.bus.close()

    # raw bus ---------------------------------------------------------------------------------------
    def _read_words(self, addr, nwords):
        out = []
        for i in range(0, nwords, CHUNK_WORDS):
            n = min(CHUNK_WORDS, nwords - i)
            got = self.bus.read(addr + 4*i, n)
            out += [got] if isinstance(got, int) else list(got)
        return out

    def _check_pcie_reach(self, addr, n):
        """Over PCIe (`fast` is set) the host sees BAR0 only: bus addresses 0-$1FFFF and, read only, the DDR3 through the window. litex_server answers anything else
        with zeros (or drops the connection): that looked like an empty memory. The BRAM of the 6502 ($01000000) is not reachable that way: use UARTBone."""
        if self.fast is not None and not self.fast.covers(addr, n) and addr + n > BAR0_SIZE:
            raise TargetError(f"bus address {addr:#x}+{n} is not reachable over PCIe (BAR0 maps $0-${BAR0_SIZE - 1:x} and the DDR3 window): "
                              "the 6502 BRAM needs UARTBone (litex_server --uart)")

    def read_bus(self, addr, n):
        if self.fast is not None and self.fast.covers(addr, n):
            return self.fast.read(addr, n)
        self._check_pcie_reach(addr, n)
        start = addr & ~3
        words = self._read_words(start, (addr + n - start + 3) // 4)
        raw = b"".join(w.to_bytes(4, "little") for w in words)
        return raw[addr - start:addr - start + n]

    def write_bus(self, addr, data):
        """Byte-accurate write with read-modify-write at the edges. Every KB a word is read back (UARTBone has no write acknowledge)."""
        if not data:
            return
        if self.fast is not None:
            if self.fast.covers(addr, len(data)):
                raise TargetError("the DDR3 window is read only: write main RAM through UARTBone or the 6502")
            self._check_pcie_reach(addr, len(data))
        start = addr & ~3
        end = (addr + len(data) + 3) & ~3
        buf = bytearray(self.read_bus(start, end - start))
        buf[addr - start:addr - start + len(data)] = data
        words = [int.from_bytes(buf[i:i + 4], "little") for i in range(0, len(buf), 4)]
        pending = 0
        for i in range(0, len(words), 128):
            chunk = words[i:i + 128]
            self.bus.write(start + 4*i, chunk)
            pending += 4*len(chunk)
            if pending >= 1024:
                got = self.bus.read(start + 4*(i + len(chunk) - 1))
                got = got[0] if isinstance(got, (list, tuple)) else got
                if got != chunk[-1]:
                    raise TargetError(f"write barrier failed near {start + 4*(i + len(chunk) - 1):#x}")
                pending = 0

    # spaces ----------------------------------------------------------------------------------------
    def phys_bus(self, phys, n=1):
        """Bus address of a 6502 physical address (BRAM, main RAM, Ethernet buffers)."""
        if "ethmac" in self.layout.regions and 0xEE000 <= phys < 0xF0000:
            return self.layout.regions["ethmac"][0] + phys - 0xEE000
        return self.layout.phys_to_bus(phys, n)

    def mmu_map(self):
        w = [self.regs.cpu_ctrl_mmu_map0.read(), self.regs.cpu_ctrl_mmu_map1.read(), self.regs.cpu_ctrl_mmu_map2.read(), self.regs.cpu_ctrl_mmu_map3.read()]
        return [(w[k // 4] >> (8 * (k % 4))) & 0xFF for k in range(16)]

    def read(self, space, addr, n, io=False, mmu=None):
        """Bytes. For `cpu`: pages in the I/O window read as 0xFF unless io=True (CSR reads can have side effects), pages mapped to the flash
        window or unmapped regions as 0xFF too (use the `flash` space)."""
        if space == "bus":
            return self.read_bus(addr, n)
        if space == "phys":
            return self.read_bus(self.phys_bus(addr, n), n)
        if space == "flash":
            if addr + n > FLASH_SIZE:
                raise TargetError("outside the flash")
            return self.read_bus(self.layout.regions["spiflash"][0] + addr, n)
        if space == "cpu":
            if addr < 0 or addr + n > 0x10000:
                raise TargetError("CPU addresses are 16 bit")
            mmu = mmu or self.mmu_map()
            out = bytearray()
            while n:
                page, off = divmod(addr, PAGE)
                take = min(n, PAGE - off)
                if 0xE800 <= addr < 0xF000:
                    out += self._read_io(addr, take, mmu) if io else b"\xff" * take
                else:
                    phys = (mmu[page] << 12) | off
                    try:
                        out += self.read_bus(self.phys_bus(phys, take), take)
                    except (LayoutError, TargetError):
                        out += b"\xff" * take
                addr, n = addr + take, n - take
            return bytes(out)
        raise TargetError(f"unknown address space {space!r}")

    def _read_io(self, addr, n, mmu):
        out = bytearray()
        for a in range(addr, addr + n):
            if a >= 0xEFF0:
                out.append(mmu[a & 0xF])
            elif a >= 0xEF80:
                out.append(0xFF)                                    # local registers: not visible to the host
            else:
                slot, off = divmod(a - 0xE800, 0x80)
                word = self.bus.read(self.layout.csr_origin + slot * 0x800 + (off & ~3))
                word = word[0] if isinstance(word, (list, tuple)) else word
                out.append((word >> (8 * (off & 3))) & 0xFF)
        return bytes(out)

    def write(self, space, addr, data, force=False):
        if not force and not self.is_halted():
            raise TargetError("the 6502 is running: halt it first (gk cpu halt), or force the write (the 6502 may modify the bytes meanwhile)")
        data = bytes(data)
        if space == "bus":
            return self.write_bus(addr, data)
        if space == "phys":
            return self.write_bus(self.phys_bus(addr, len(data)), data)
        if space == "cpu":
            mmu = self.mmu_map()
            while data:
                page, off = divmod(addr, PAGE)
                take = min(len(data), PAGE - off)
                if 0xE800 <= addr < 0xF000:
                    raise TargetError("the I/O window cannot be written from the host (write CSRs by name)")
                self.write_bus(self.phys_bus((mmu[page] << 12) | off, take), data[:take])
                addr, data = addr + take, data[take:]
            return
        raise TargetError(f"cannot write the {space!r} space")

    # CSR access by name ----------------------------------------------------------------------------
    def csr_read(self, name):
        return getattr(self.regs, name).read()

    def csr_write(self, name, value):
        getattr(self.regs, name).write(value)

    # CPU -------------------------------------------------------------------------------------------
    def cpu_status(self):
        s = self.csr_read("cpu_ctrl_status")
        c = self.csr_read("cpu_ctrl_control")
        out = {"reset": bool(s & 1), "halt": bool(s & 2), "busy": bool(s & 4), "trace_halt": bool(s & 8), "control": c}
        out["running"] = not out["reset"] and not out["halt"] and not out["trace_halt"]
        return out

    def is_halted(self):
        s = self.cpu_status()
        return s["reset"] or s["halt"] or s["trace_halt"]

    def history_on(self):
        """Free-running trace ring: the newest cycles are always in the buffer (trigger ignored, bustrace control.free_run)."""
        self.csr_write("bustrace_control", 2)
        self.csr_write("bustrace_arm", 1)

    def history_freeze(self):
        if self.trace_state() in (S_ARMED, S_POST):
            self.csr_write("bustrace_stop", 1)

    def halt(self):
        self.csr_write("cpu_ctrl_control", self.csr_read("cpu_ctrl_control") | 2)
        self.history_freeze()                 # keep what the CPU did up to now

    def resume(self):
        """Continue: clears the host halt and the breakpoint halt, and restarts the history ring."""
        self.csr_write("bustrace_control", 0)
        self.csr_write("cpu_ctrl_control", self.csr_read("cpu_ctrl_control") & ~2)
        if "bustrace_arm" in self.layout.registers:
            self.history_on()

    def reset(self):
        self.csr_write("cpu_ctrl_control", self.csr_read("cpu_ctrl_control") | 1)

    def reboot(self, bootrom=True):
        """Reset the 6502 and let it start again by itself; with `bootrom` the boot ROM runs (it loads the BIOS from the flash), else the vector of the BRAM is used (gateware without a boot ROM: always)."""
        if "cpu_ctrl_bootrom" in self.layout.registers:
            self.csr_write("cpu_ctrl_bootrom", 1 if bootrom else 0)
        self.reset()
        self.release()

    def release(self):
        self.csr_write("cpu_ctrl_control", self.csr_read("cpu_ctrl_control") & ~1)

    def step(self, n=1, trace=True):
        """Run n bus cycles with the CPU halted (the bridge stalls the CPU between cycles). Returns the decoded cycles when trace=True."""
        if not self.is_halted():
            self.halt()
        if trace:
            self.trace_arm(post=n)
        for _ in range(n):
            self.csr_write("cpu_ctrl_step", 1)
        if trace:
            time.sleep(0.02)
            return self.trace_fetch()
        return None

    def trace_arm(self, adr=0, adr_mask=0, data=0, data_mask=0, we=None, irq=None, post=0, halt=False, phys=0, phys_mask=0):
        """`phys`/`phys_mask`: compare the physical address too (gateware with `bustrace_phys_mask`; mask 0 = off)."""
        if hasattr(self.regs, "bustrace_phys_mask"):
            self.regs.bustrace_phys_mask.write(phys_mask)
            self.regs.bustrace_phys_value.write(phys)
        elif phys_mask:
            raise TargetError("this gateware has no physical address trigger (bustrace_phys_mask)")
        flags_mask = flags_value = 0
        if we is not None:
            flags_mask |= 1; flags_value |= 1 if we else 0
        if irq is not None:
            flags_mask |= 4; flags_value |= 4 if irq else 0
        r = self.regs
        for name, v in (("adr_mask", adr_mask), ("adr_value", adr), ("data_mask", data_mask), ("data_value", data),
                        ("flags_mask", flags_mask), ("flags_value", flags_value), ("post_count", post), ("control", 1 if halt else 0)):
            getattr(r, "bustrace_" + name).write(v)
        r.bustrace_arm.write(1)

    def trace_state(self):
        return self.csr_read("bustrace_status") & 3

    def trace_fetch(self, last=None):
        """The trace buffer decoded (busdecode.Decoder.decode); `last` keeps only the newest records."""
        r = self.regs
        depth = r.bustrace_depth.read()
        count, wr = r.bustrace_count.read(), r.bustrace_wr_ptr.read()
        origin = self.layout.regions["bustrace"][0]
        words = []
        nwords = WORDS_PER_RECORD * depth
        for i in range(0, nwords, 256):
            n = min(256, nwords - i)
            got = self.bus.read(origin + 4*i, n)
            words += [got] if isinstance(got, int) else list(got)
        recs = order(words, count, wr, depth)
        if last:
            recs = recs[-last:]
        out = self.decoder.decode(recs)
        out["state"] = self.trace_state()
        return out

    def breakpoint(self, addr, kind="x", post=0):
        """Halt the CPU when `addr` is read (kind x/r), written (w) or accessed (rw): a hardware breakpoint/watchpoint through the bus trace
        (the CPU stops after the matching cycle). Resume with resume()."""
        we = {"x": 0, "r": 0, "w": 1, "rw": None}[kind]
        self.trace_arm(adr=addr, adr_mask=0xFFFF, we=we, post=post, halt=True)

    def break_hit(self):
        return self.trace_state() == S_DONE and bool(self.csr_read("cpu_ctrl_status") & 8)

    def wait_halt(self, timeout=10.0):
        end = time.time() + timeout
        while time.time() < end:
            if self.is_halted():
                return True
            time.sleep(0.05)
        return False

    def where(self, n=12):
        """The last n instructions (decoded from the trace buffer) and the cycles after the last one."""
        self.history_freeze()
        t = self.trace_fetch()
        return t["instructions"][-n:], t

    # ROM / flash -----------------------------------------------------------------------------------
    def rom_modules(self):
        data = self.read("phys", self.rom_base, 0xC800 - self.rom_base)
        return parse_rom(data, self.rom_base), data

    def rom_module_data(self, name):
        mods, data = self.rom_modules()
        for m in mods:
            if m["name"] == name:
                return data[m["address"] - self.rom_base:m["end"] - self.rom_base]
        raise TargetError(f"no ROM module {name!r}: " + ", ".join(m["name"] for m in mods))

    def flash_boot_table(self):
        return unpack_header(self.read("flash", BOOT_OFFSET, HEADER_SIZE))

    # FS --------------------------------------------------------------------------------------------
    def disk_image(self, src="ram"):
        """The FAT image bytes: 'ram' (physical memory at disk_block, size from the boot sector), 'flash' (flash offset 0x240000), or a file."""
        if src.startswith("file:"):
            return open(src[5:], "rb").read()
        if src == "ram":
            head = self.read("phys", self.disk_block << 12, 512)
        elif src == "flash":
            head = self.read("flash", FAT_OFFSET, 512)
        else:
            raise TargetError("disk source: ram, flash or file:PATH")
        bps = struct.unpack_from("<H", head, 11)[0]
        total = struct.unpack_from("<H", head, 19)[0] or struct.unpack_from("<I", head, 32)[0]
        size = bps * total
        if bps not in (512, 1024, 2048, 4096) or not 0 < size <= FLASH_SIZE:
            raise TargetError("no FAT boot sector at the disk location (is the disk loaded? --disk-block / src)")
        return self.read("phys", self.disk_block << 12, size) if src == "ram" else self.read("flash", FAT_OFFSET, size)

    def fs(self, src="ram"):
        return FATImage(self.disk_image(src))

    def fs_modify(self, src, args):
        """Run an mtools command on a copy of the disk image (mcopy/mdel/mmd ...) and write the changed 4 KB blocks back (RAM disk only,
        CPU halted). args: the mtools command line without the -i image, e.g. ['mcopy', '-o', 'local', '::/dest']."""
        if src != "ram":
            raise TargetError("only the RAM disk can be modified from the host (the flash image is rebuilt with tools/flash_image.py)")
        if not self.is_halted():
            raise TargetError("halt the 6502 first: fsfat caches sectors and does not notice host writes (after the change, reset it)")
        old = self.disk_image("ram")
        with tempfile.NamedTemporaryFile(suffix=".img", delete=False) as f:
            f.write(old)
            path = f.name
        try:
            cmd = [args[0], "-i", path] + list(args[1:])
            r = subprocess.run(cmd, capture_output=True, text=True)
            if r.returncode != 0:
                raise TargetError(f"{args[0]} failed: {r.stderr.strip() or r.stdout.strip()}")
            new = open(path, "rb").read()
        finally:
            os.unlink(path)
        changed = 0
        for off in range(0, len(new), PAGE):
            if new[off:off + PAGE] != old[off:off + PAGE]:
                self.write_bus(self.phys_bus((self.disk_block << 12) + off, 1), new[off:off + PAGE])
                changed += 1
        return changed

    # console ---------------------------------------------------------------------------------------
    def console(self):
        from xover import Console
        return Console(self.bus)
