#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause

import os
import sys
import tempfile
import unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.join(ROOT, "tools"))
sys.path.insert(0, os.path.join(ROOT, "gateware"))

from busdecode import Decoder, build_table, disassemble, load_labels
from geckos_layout import Layout
from bus_trace_fmt import pack, unpack

CSV = """\
csr_base,uart,0x00000000,,
csr_register,uart_rxtx,0x00000000,1,rw
csr_register,uart_txfull,0x00000004,1,ro
csr_register,timer0_load,0x00000800,1,rw
memory_region,main_ram,0x40000000,134217728,cached
memory_region,spiflash,0x10000000,16777216,cached
memory_region,bram6502,0x01000000,65536,cached
memory_region,csr,0x00000000,65536,io
"""

def layout():
    with tempfile.NamedTemporaryFile("w", suffix=".csv", delete=False) as f:
        f.write(CSV)
    try:
        return Layout(f.name)
    finally:
        os.unlink(f.name)

class Trace:
    """Builds records like the hardware: one per cycle, 12 sys clocks apart."""
    def __init__(self):
        self.recs, self.ts = [], 1000
    def cyc(self, adr, data, we=0, sync=0, io=None, irq=0, phys=None):
        if io is None:
            io = 1 if 0xE800 <= adr < 0xF000 else 0
        self.ts += 12
        self.recs.append(unpack(*pack(self.ts, adr, data, we=we, sync=sync, irq=irq, io=io, phys=adr if phys is None else phys, dt=12)))
        return self
    def rd(self, adr, data, **kw): return self.cyc(adr, data, 0, **kw)
    def wr(self, adr, data, **kw): return self.cyc(adr, data, 1, **kw)

def program(sync=False):
    """reset vector -> $F000: LDX #0 / LDA $F100,X / BEQ / TAY / LDA $E804 / TYA / STA $E800 / STA $E803 / RTS."""
    t = Trace()
    t.rd(0xFFFC, 0x00).rd(0xFFFD, 0xF0)
    s = 1 if sync else 0
    t.rd(0xF000, 0xA2, sync=s).rd(0xF001, 0x00)                                  # LDX #$00
    t.rd(0xF002, 0xBD, sync=s).rd(0xF003, 0x00).rd(0xF004, 0xF1).rd(0xF100, 0x48)   # LDA $F100,X (reads 'H')
    t.rd(0xF005, 0xF0, sync=s).rd(0xF006, 0x0A)                                  # BEQ $F011 (not taken)
    t.rd(0xF007, 0xA8, sync=s).rd(0xF008, 0xEA)                                  # TAY (dummy read of the next byte)
    t.rd(0xF008, 0xAD, sync=s).rd(0xF009, 0x04).rd(0xF00A, 0xE8).rd(0xE804, 0x00)   # LDA $E804 (uart_txfull)
    t.rd(0xF00B, 0x98, sync=s).rd(0xF00C, 0x8D)                                  # TYA (dummy read)
    t.rd(0xF00C, 0x8D, sync=s).rd(0xF00D, 0x00).rd(0xF00E, 0xE8).wr(0xE800, 0x48)   # STA $E800: latch byte 0
    t.rd(0xF00F, 0x8D, sync=s).rd(0xF010, 0x03).rd(0xF011, 0xE8).wr(0xE803, 0x48)   # STA $E803: commit
    t.rd(0xF012, 0x60, sync=s).rd(0xF013, 0xEA).rd(0x01F8, 0x01).rd(0x01F9, 0xFF)    # RTS
    return t.recs

class TestTable(unittest.TestCase):
    def test_counts(self):
        self.assertEqual(len(build_table()), 151)       # the documented NMOS opcodes
        self.assertEqual(len(build_table(True)), 212)   # + the CMOS additions (W65C02S)

    def test_disassembly(self):
        t = build_table()
        cases = [([0xA9, 1], "LDA #$01"), ([0x8D, 0, 0xE8], "STA $E800"), ([0x6C, 0x34, 0x12], "JMP ($1234)"),
                 ([0xB1, 0x20], "LDA ($20),Y"), ([0x91, 0x20], "STA ($20),Y"), ([0x96, 5], "STX $05,Y"),
                 ([0xBE, 0, 0x10], "LDX $1000,Y"), ([0xD0, 0xFB], "BNE $EFFD"), ([0x20, 0, 0x80], "JSR $8000"),
                 ([0x0A], "ASL A"), ([0xEA], "NOP"), ([0x9D, 0, 2], "STA $0200,X"), ([0x02], ".byte $02")]
        for b, text in cases:
            self.assertEqual(disassemble(t, 0xF000, b), text)
        self.assertEqual(disassemble(build_table(True), 0xF000, [0x80, 0x10]), "BRA $F012")
        self.assertEqual(disassemble(build_table(True), 0xF000, [0x0F, 0x05, 0x10]), "BBR0 $05,$F013")

class TestDecode(unittest.TestCase):
    def check_program(self, sync):
        d = Decoder(layout(), cmos=False).decode(program(sync))
        texts = [i["text"] for i in d["instructions"]]
        self.assertEqual(texts, ["LDX #$00", "LDA $F100,X", "BEQ $F011", "TAY", "LDA $E804", "TYA", "STA $E800", "STA $E803", "RTS"])
        self.assertEqual(d["instructions"][0]["pc"], 0xF000)
        self.assertEqual(d["console"], "H")                                # the UART byte, from the committed write
        self.assertTrue(all(i["exact"] == sync for i in d["instructions"]))
        return d

    def test_instruction_stream_heuristic(self):
        self.check_program(sync=False)

    def test_instruction_stream_with_sync_pin(self):
        self.check_program(sync=True)

    def test_csr_and_regions(self):
        d = self.check_program(False)
        recs = d["records"]
        byadr = {}
        for r in recs:
            byadr.setdefault((r["adr"], r["we"]), r)
        self.assertEqual(byadr[(0xE804, 0)]["region"], "CSR:uart")
        self.assertIn("uart_txfull", byadr[(0xE804, 0)]["text"])
        self.assertIn("uart_rxtx := 0x48000048 'H'", byadr[(0xE803, 1)]["text"])     # byte 3 is stored too (the commit); the UART uses byte 0
        self.assertIn("(latch)", byadr[(0xE800, 1)]["text"])
        self.assertEqual(byadr[(0xFFFD, 0)]["text"], "RESET vector hi = $F0")
        self.assertEqual(byadr[(0xF100, 0)]["region"], "BRAM")
        ev = [e for e in d["csr_events"] if e["write"]]
        self.assertEqual((ev[0]["name"], ev[0]["value"]), ("uart_rxtx", 0x48000048))

    def test_csr_read_word_assembly(self):
        t = Trace()
        for k, v in enumerate((0x78, 0x56, 0x34, 0x12)):
            t.rd(0xE804 + k, v)
        d = Decoder(layout()).decode(t.recs)
        self.assertEqual([e for e in d["csr_events"] if not e["write"]][0]["value"], 0x12345678)

    def test_mmu_tracking_and_regions(self):
        t = Trace()
        t.wr(0xEFF5, 0x21)                       # MMU[5] := $21
        t.rd(0x5000, 0x33, phys=0x21000)         # RAM
        t.rd(0x6000, 0x44, phys=0xF1000)         # flash window
        t.rd(0x7000, 0x55, phys=0xEE000)         # packet buffers: only with eth=True
        d = Decoder(layout(), eth=True).decode(t.recs)
        r = d["records"]
        self.assertIn("MMU[5] := $21", r[0]["text"])
        self.assertEqual(r[1]["mmu"][5], 0x21)
        self.assertEqual([x["region"] for x in r], ["MMU", "RAM", "FLASH", "ETH"])
        self.assertEqual(Decoder(layout()).decode(t.recs)["records"][3]["region"], "RAM")

    def test_interrupt_entry_resyncs(self):
        t = Trace()
        t.rd(0xFFFE, 0x00).rd(0xFFFF, 0xE3)       # IRQ vector -> $E300
        t.rd(0xE300, 0xA9).rd(0xE301, 0x01)       # LDA #$01
        d = Decoder(layout()).decode(t.recs)
        self.assertEqual([i["text"] for i in d["instructions"]], ["LDA #$01"])
        self.assertEqual(d["instructions"][0]["pc"], 0xE300)

    def test_trace_starting_mid_run_finds_the_loop(self):
        # A polling loop captured mid-run (no vector read in the trace): LDA $E804 / BNE $F000, the branch is taken
        t = Trace()
        t.rd(0xF002, 0xE8)                                            # the tail of an instruction: the start of the capture is mid-instruction
        for n in range(8):
            t.rd(0xF000, 0xAD).rd(0xF001, 0x04).rd(0xF002, 0xE8).rd(0xE804, 0x01)       # LDA $E804
            t.rd(0xF003, 0xD0).rd(0xF004, 0xFB).rd(0xF005, 0x00)                           # BNE $F000 taken (dummy read of $F005)
        d = Decoder(layout()).decode(t.recs)
        texts = [i["text"] for i in d["instructions"]]
        self.assertGreaterEqual(len(texts), 14)
        self.assertEqual(texts[:4], ["LDA $E804", "BNE $F000", "LDA $E804", "BNE $F000"])
        self.assertTrue(all(i["exact"] is False for i in d["instructions"]))

    def test_labels(self):
        with tempfile.NamedTemporaryFile("w", suffix=".lab", delete=False) as f:
            f.write("preset, 0xf000, 0, 0x0000\nloop, 0xf010, 0, 0x0000\nTTS_FREE, 0x0000, 0, 0x0000\n")
        try:
            labels = load_labels(f.name, 0x1000)
        finally:
            os.unlink(f.name)
        d = Decoder(layout(), labels=labels).decode(program(False))
        self.assertEqual(d["instructions"][0]["sym"], "preset")
        self.assertTrue(d["records"][2]["text"].startswith("preset: LDX"))

if __name__ == "__main__":
    unittest.main()
