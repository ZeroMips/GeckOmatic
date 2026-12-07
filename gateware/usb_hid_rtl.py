#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# Prepares the USB HID host RTL (submodule third_party/usb_hid_host, nand2mario/usb_hid_host pinned at 678b013, Apache-2.0) for LiteX and the
# simulations. The submodule is never edited: src/usb_hid_host.v is copied to <gateware dir>/usb_hid_rtl/usb_hid_host.sv (it uses SystemVerilog
# array declarations) and patched there.
#
# Patches (each must apply exactly once, the build fails otherwise):
#   - the `inout` D+/D- of `usb_hid_host` and `ukp` become separate input, output and output enable ports (`*_i`, `*_o`, `usb_oe`): the SoC puts a
#     TSTriple behind them, the iverilog test resolves the bus in its test bench.
#   - `report_len`: the number of bytes of the last packet (0-8), valid with the `report` pulse. A keyboard report has 8; the status stage of
#     SET_ADDRESS (a zero length DATA1 packet) also ends in a `report` pulse once the type is known, with 2 garbage bytes (its CRC).
#   - parameter `INTERVAL` (default 12001: the 1 ms frame of the microcode's `wait` at 12 MHz): the simulation shortens the waits with it.
#   - `dpi`, `dmi`, `ukprdyd`, `nakd` are declared at the end of `ukp`, after their use: moved to the top (iverilog rejects it).
#   - the ROM file is read from an absolute path (yosys and the simulators run elsewhere).
#
# Microcode (src/firmware/ukp.s, assembled here with the submodule's own src/firmware/asukp.py, which reproduces the shipped ROM byte for byte):
#   - fast turnaround: the receive routine waits for the device's SYNC with its `start` instruction, but upstream reaches it only through
#     `hiz; jmp rcvdt; ldi 104; start` (about 2.5 bit times after the bus is released, 3.5 after the end of the host's EOP). A device that answers
#     sooner (USB allows 2 to 7.5 bit times) is missed or decoded one bit off. Patched: every `jmp rcvdt` after a `hiz` becomes
#     `start; in; jmp rcvdt2`, and the `ldi 104` (the receive bit limit) moves to the start of the token subroutines (in00, in10, in11, getdesc,
#     getconfig, setadr1, setconfig1), nothing uses the W register in between. tests/usb/usb_kbd_tb.v sweeps the device turnaround over the range.
#   - `dpi`, `dmi`, `ukprdyd`, `nakd` are declared at the end of `ukp`, after their use: moved to the top (iverilog rejects it).
#   - the ROM file is read from an absolute path (yosys and the simulators run elsewhere).

import os
import re
import shutil
import subprocess
import sys

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
SRC  = os.path.join(ROOT, "third_party", "usb_hid_host", "src")

TOKEN_SUBS = ("in00", "in10", "in11", "getdesc", "getconfig", "setadr1", "setconfig1")

def _patch(text, path, subs):
    for sub in subs:
        pattern, repl = sub[:2]
        expected = sub[2] if len(sub) > 2 else 1
        text, n = re.subn(pattern, repl, text, flags=re.M)
        if n != expected:
            raise RuntimeError(f"{path}: patch {pattern!r} applied {n} times, expected {expected} (is third_party/usb_hid_host at 678b013?)")
    return text

def prepare_rtl(gateware_dir):
    """Copies and patches the RTL. Returns the list of source files."""
    dst = os.path.join(os.path.abspath(gateware_dir), "usb_hid_rtl")
    os.makedirs(dst, exist_ok=True)
    hexfile = os.path.join(dst, "usb_hid_host_rom.hex")

    # microcode
    fw = os.path.join(dst, "firmware")
    os.makedirs(fw, exist_ok=True)
    shutil.copy(os.path.join(SRC, "firmware", "asukp.py"), fw)
    path = os.path.join(SRC, "firmware", "ukp.s")
    text = _patch(open(path).read(), path,
        [(r"^\thiz\n((?:[ \t]*(?:;.*)?\n)*)\tjmp\s+rcvdt[ \t]*$", r"\thiz\n\1\tstart\t\t\t; (patched) wait for the SYNC right away\n\tin\n\tjmp\trcvdt2", 9),
         (r"^(rcvdt:.*\n.*\n)\tldi\t104\n", r"\1\t\t\t\t\t; (patched) ldi 104 is in the token subroutines\n")] +
        [(rf"^({name}:.*\n)", r"\1\tldi\t104\t\t; (patched) receive bit limit, from rcvdt\n") for name in TOKEN_SUBS])
    open(os.path.join(fw, "ukp.s"), "w").write(text)
    subprocess.run([sys.executable, "asukp.py"], cwd=fw, check=True, stdout=subprocess.DEVNULL)   # writes ../usb_hid_host_rom.{v,hex}

    path = os.path.join(SRC, "usb_hid_host.v")
    text = _patch(open(path).read(), path, [
        # usb_hid_host ports
        (r"^module usb_hid_host \(",
         "module usb_hid_host #(parameter INTERVAL = 12001) ("),
        (r"^    inout  usb_dm, usb_dp,          // USB D- and D\+\n",
         "    input  usb_dm_i, usb_dp_i,      // USB D- and D+ (patched: split into in/out/oe)\n"
         "    output usb_dm_o, usb_dp_o, usb_oe,\n"
         "    output reg [3:0] report_len,    // (patched) bytes of the last packet, valid with `report`\n"),
        (r"^ukp ukp\(\n    \.usbrst_n\(usbrst_n\), \.usbclk\(usbclk\),\n    \.usb_dp\(usb_dp\), \.usb_dm\(usb_dm\), \.usb_oe\(\),",
         "ukp #(.INTERVAL(INTERVAL)) ukp(\n    .usbrst_n(usbrst_n), .usbclk(usbclk),\n"
         "    .usb_dp_i(usb_dp_i), .usb_dm_i(usb_dm_i), .usb_dp_o(usb_dp_o), .usb_dm_o(usb_dm_o), .usb_oe(usb_oe),"),
        (r"^(    if\(~data_rdy && data_rdy_r && typ != 0\)    // falling edge of ukp data ready\n        report <= 1;)",
         r"    if(~data_rdy && data_rdy_r) report_len <= rcvct;\n\1"),
        # ukp ports and body
        (r"^module ukp\(", "module ukp #(parameter INTERVAL = 12001) ("),
        (r"^    inout usb_dp, usb_dm,\t\t// D\+, D-\n",
         "    input usb_dp_i, usb_dm_i,\t\t// D+, D- (patched: split into in/out/oe)\n    output usb_dp_o, usb_dm_o,\n"),
        (r"wire interval_cy = interval == 12001;", "wire interval_cy = interval == INTERVAL;"),
        # declared after use upstream (iverilog rejects that): move the declarations to the top
        (r"^    reg    dpi, dmi; \n    reg    ukprdyd;\n    reg    nakd;\n", ""),
        (r"^(    reg \[2:0\] nrztxct, nrzrxct;.*\n)", r"\1    reg    dpi, dmi;\t\t\t\t\t// (patched: declared here, not at the end)\n    reg    ukprdyd;\n    reg    nakd;\n"),
        (r"dpi <= usb_dp; dmi <= usb_dm;", "dpi <= usb_dp_i; dmi <= usb_dm_i;"),
        (r"^    assign usb_dp = ug \? up : 1'bZ;\n    assign usb_dm = ug \? um : 1'bZ;\n",
         "    assign usb_dp_o = up;\n    assign usb_dm_o = um;\n"),
    ])
    open(os.path.join(dst, "usb_hid_host.sv"), "w").write(text)

    path = os.path.join(dst, "usb_hid_host_rom.v")   # the one asukp.py generated (its memory size follows the ROM)
    text = _patch(open(path).read(), path, [
        (r'\$readmemh\("usb_hid_host_rom.hex", mem\)', f'$readmemh("{hexfile}", mem)'),
    ])
    open(os.path.join(dst, "usb_hid_host_rom.v"), "w").write(text)
    return [os.path.join(dst, "usb_hid_host.sv"), os.path.join(dst, "usb_hid_host_rom.v")]
