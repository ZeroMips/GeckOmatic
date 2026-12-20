#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# Prepares the Xosera RTL (submodule third_party/xosera, pinned at bbae403, the revision whose register layout the xoboing demo uses; the
# current upstream has a different host register map) for ECP5 and the Verilator simulation. The submodule is never edited: the RTL is copied
# into <gateware dir>/xosera_rtl and patched there.
#
# Patches (each must apply exactly once, the build fails otherwise):
#   xosera_pkg.sv  NO_TESTPATTERN (no VRAM test pattern: the pattern loops would also write beyond a smaller VRAM).
#                  VRAM_W stays 16: addr_t is also the type of the XR addresses ($8000 colour, $A000 tile, $C000 copper memory), a narrower
#                  type would lose bit 15 of them.
#   vram.sv        the generic (inferred) memory for synthesis too (upstream uses four SB_SPRAM256KA of the iCE40UP5K), only `vram_bits`
#                  address bits wide (15 = 32K words = 64 KB: 32 instead of 64 DP16KD, see docs/measurements.md): VRAM addresses above it
#                  alias (bit 15 is ignored), so the data of a program must stay below $8000
#   copper.sv      the port `[C_PC:0]` uses C_PC before its declaration, which yosys rejects: use xv::COPP_W-1
# The memory init files are read relative to the working directory of yosys / the simulation: they go to <gateware dir> itself.

import glob
import os
import re
import shutil

ROOT   = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
XOSERA = os.path.join(ROOT, "third_party", "xosera")

# Unused by xosera_main (the SPI host interface and the older blitter, the top level uses blitter2).
EXCLUDE = ("spi_target.sv", "blitter.sv")

def _patch(path, subs):
    text = open(path).read()
    for sub in subs:
        pattern, repl = sub[:2]
        expected = sub[2] if len(sub) > 2 else 1
        text, n = re.subn(pattern, repl, text, flags=re.M)
        if n != expected:
            raise RuntimeError(f"{path}: patch {pattern!r} applied {n} times, expected {expected} (is third_party/xosera at bbae403?)")
    open(path, "w").write(text)

def prepare_rtl(gateware_dir, vram_bits=15, src=XOSERA, dump_vram_cycles=None, dump_vram_every=None):
    """Copies and patches the RTL. Returns the list of source files (xosera_pkg.sv first) and the include directory."""
    rtl = os.path.join(src, "rtl")
    dst = os.path.join(gateware_dir, "xosera_rtl")
    os.makedirs(dst, exist_ok=True)
    for f in sorted(glob.glob(os.path.join(rtl, "*.sv"))):
        if os.path.basename(f) not in EXCLUDE:
            shutil.copy(f, dst)
    for f in glob.glob(os.path.join(rtl, "*.mem")):
        shutil.copy(f, gateware_dir)
    shutil.copytree(os.path.join(rtl, "tilesets"), os.path.join(gateware_dir, "tilesets"), dirs_exist_ok=True)

    _patch(os.path.join(dst, "xosera_pkg.sv"), [
        (r"^//`define NO_TESTPATTERN", "`define NO_TESTPATTERN"),
    ])
    _patch(os.path.join(dst, "vram.sv"), [
        (r"^word_t memory\[0: 65535\]", f"localparam VRAM_BITS = {vram_bits};\nword_t memory[0: (1<<VRAM_BITS)-1]"),
        (r"memory\[address_in\]", "memory[address_in[VRAM_BITS-1:0]]", 5),
        (r"^`ifndef SYNTHESIS", "`ifndef SYNTHESIS_NEVER"),
    ])
    if dump_vram_cycles:
        # simulation only: write the VRAM to vram_dump.mem (hex, one word per line) after that many pixel clocks
        _patch(os.path.join(dst, "vram.sv"), [
            (r"^endmodule", f"integer dump_cycle = 0;\nalways @(posedge clk) begin\n    dump_cycle <= dump_cycle + 1;\n    if (dump_cycle == {dump_vram_cycles}) $writememh(\"vram_dump.mem\", memory);\nend\n\nendmodule"),
        ])
        _patch(os.path.join(dst, "coppermem.sv"), [        # the copper memory (two instances, even and odd words: the file name has the instance path)
            (r"^endmodule", f"integer dump_cycle = 0;\nalways @(posedge clk) begin\n    dump_cycle <= dump_cycle + 1;\n    if (dump_cycle == {dump_vram_cycles}) $writememh($sformatf(\"copper_%m.mem\"), bram);\nend\n\nendmodule"),
        ])
    if dump_vram_every:
        # simulation only: rewrite vram_dump_live.mem every that many pixel clocks (a test reads the screen while the system runs; a reader
        # can see a file that is being written: check for the full 32K lines)
        _patch(os.path.join(dst, "vram.sv"), [
            (r"^endmodule", f"integer dump_every = 0;\nalways @(posedge clk) begin\n    dump_every <= (dump_every == {dump_vram_every - 1}) ? 0 : dump_every + 1;\n    if (dump_every == {dump_vram_every - 1}) $writememh(\"vram_dump_live.mem\", memory);\nend\n\nendmodule"),
        ])
    # A level interrupt output for the 6502's IRQ controller (its sources are levels, acknowledged at the peripheral): high while an enabled
    # interrupt is pending (intr_status & intr_mask; the CPU clears it by writing the bits to XM_TIMER). bus_intr_o is only a one clock strobe.
    _patch(os.path.join(dst, "xosera_main.sv"), [
        (r"^(\s*output logic\s+bus_intr_o,.*)$", r"\1\n    output logic              bus_intr_level_o,     // (patched in) enabled interrupt pending"),
        (r"^endmodule", "assign bus_intr_level_o = (intr_status & intr_mask) != 4'b0;\n\nendmodule"),
    ])
    _patch(os.path.join(dst, "copper.sv"), [
        (r"logic \[C_PC:0\] coppermem_rd_addr_o", "logic [xv::COPP_W-1:0] coppermem_rd_addr_o"),
    ])

    files = [os.path.join(dst, "xosera_pkg.sv")] + [f for f in sorted(glob.glob(os.path.join(dst, "*.sv"))) if not f.endswith("xosera_pkg.sv")]
    return files, dst
