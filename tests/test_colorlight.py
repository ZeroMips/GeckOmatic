# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# The Colorlight i9 target (gateware/geckos_colorlight.py) elaborates: the memory map (8 MB SDR SDRAM, 8 MB flash), no PCIe, SDRAM and Ethernet CSRs, the 6502 pieces
# and the registered Ethernet stages are there. Generates the Verilog only (no synthesis).

import os
import subprocess
import sys
import tempfile

import pytest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")

pytest.importorskip("litex_boards.platforms.colorlight_i5")

def elaborate(*args):
    out = tempfile.mkdtemp(prefix="geckos-i9-")
    r = subprocess.run([sys.executable, os.path.join(ROOT, "gateware", "geckos_colorlight.py"), "--output-dir", out, *args], capture_output=True, text=True, timeout=600)
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
    return out, open(os.path.join(out, "csr.csv")).read()

def test_i9_with_6502_ethernet_and_xosera():
    out, csv = elaborate("--with-6502", "--firmware", "hello", "--with-ethernet", "--with-xosera")
    assert "memory_region,main_ram,0x40000000,8388608" in csv
    assert "memory_region,spiflash,0x10000000,8388608" in csv
    for name in ("sdram_dfii_control", "ethmac_sram_writer_slot", "cpu_ctrl_control", "scanout_status", "bustrace_status", "spiflash_master_cs"):
        assert name in csv, name
    assert "pcie" not in csv and "ddrphy" not in csv
    gw = os.path.join(out, "gateware")
    verilog = "".join(open(os.path.join(gw, f)).read() for f in os.listdir(gw) if f.endswith(".v"))
    assert "eth_tx_pipe" in verilog                          # the registered Ethernet stages are part of the design (the wrapper's name)

def test_i9_minimum_without_ethernet_and_video():
    _, csv = elaborate("--with-6502", "--firmware", "hello")
    assert "ethmac" not in csv and "scanout" not in csv
    assert "memory_region,bram6502" in csv

def test_sdr_init_sequence_of_the_firmware_matches_the_generated_one():
    """firmware/boot/ddr3.c replays the SDR init sequence by hand: its mode register values and command order must be what the build generates (CL 2, burst length 1)."""
    import re
    out, _ = elaborate("--with-6502", "--firmware", "hello")
    gen = open(os.path.join(out, "software", "include", "generated", "sdram_phy.h")).read()
    seq = re.search(r"static inline void init_sequence\(void\)\s*\{(.*?)\n\}", gen, re.S).group(1)
    addrs = [int(a, 16) for a in re.findall(r"sdram_dfii_pi0_address_write\((0x[0-9a-f]+)\)", seq)]
    cmds = re.findall(r"command_p0\(([A-Z_|]+)\)", seq)
    assert "SDRAM_PHY_CL 2" in gen and "SDRAM_PHY_PHASES 1" in gen
    assert addrs == [0x0, 0x400, 0x120, 0x400, 0x0, 0x0, 0x20]
    PRE, MRS, REF = "DFII_COMMAND_RAS|DFII_COMMAND_WE|DFII_COMMAND_CS", "DFII_COMMAND_RAS|DFII_COMMAND_CAS|DFII_COMMAND_WE|DFII_COMMAND_CS", "DFII_COMMAND_RAS|DFII_COMMAND_CAS|DFII_COMMAND_CS"
    assert cmds == [PRE, MRS, PRE, REF, REF, MRS]
    fw = open(os.path.join(ROOT, "firmware", "boot", "ddr3.c")).read()
    assert re.search(r"#define SDR_MODE\s+0x020u", fw) and re.search(r"#define SDR_MODE_DLL\s+0x120u", fw)
    order = re.findall(r"sdr_command\((0x400|SDR_MODE_DLL|SDR_MODE|0x000), (SDR_CMD_[A-Z_ |]+)\)", fw)
    assert [a for a, _ in order] == ["0x400", "SDR_MODE_DLL", "0x400", "0x000", "0x000", "SDR_MODE"]


def test_i9_etherbone_variants_elaborate():
    """Host access over UDP: Etherbone alone, and with the CPU's MAC next to it (hybrid MAC)."""
    _, csv = elaborate("--with-6502", "--firmware", "hello", "--with-etherbone", "--eth-ip", "192.168.109.66")
    assert "ethmac" not in csv and "memory_region,bram6502" in csv
    _, csv = elaborate("--with-6502", "--firmware", "hello", "--with-etherbone", "--with-ethernet")
    assert "ethmac_sram_writer_slot" in csv


def test_i9_hdmi_output_elaborates():
    """--with-hdmi: TMDS on the GPDI pins (clock + 3 data lanes, a 125 MHz DDR serializer clock) next to the DVI Pmod; it needs Xosera."""
    out, csv = elaborate("--with-6502", "--firmware", "hello", "--with-xosera", "--with-hdmi")
    v = open(os.path.join(out, "gateware", "colorlight_i5.v")).read()
    for pin in ("gpdi_clk_p", "gpdi_data0_p", "gpdi_data1_p", "gpdi_data2_p"):
        assert pin in v
    assert "init5x" in v and "dvi_pmod_r" in v


def test_i9_floppy_reader_elaborates():
    """--with-floppy: the floppy CSR page (4, reachable by the 6502), a DMA bus master next to the 6502, the Pmod G pins in the pin constraints."""
    out, csv = elaborate("--with-6502", "--firmware", "hello", "--with-floppy")
    for name in ("floppy_drive", "floppy_seek", "floppy_recal", "floppy_target", "floppy_dma", "floppy_read", "floppy_status", "floppy_seen", "floppy_index_period"):
        assert "csr_register,%s," % name in csv, name
    assert "csr_register,floppy_drive,0x00002000" in csv      # CSR page 4 (the DDR3 PHY slot of the Versa): the 6502 can reach it, slot 4 of its CSR window
    gw = os.path.join(out, "gateware")
    lpf = open(os.path.join(gw, [f for f in os.listdir(gw) if f.endswith(".lpf")][0])).read()
    assert lpf.count("floppy_") >= 8

def test_i9_usb_hid_elaborates():
    """--with-usb-hid: CSR page 9 (reachable by the 6502), the 12 MHz usb clock from the PLL, the patched core, D+/D- on Pmod F with pull-downs."""
    out, csv = elaborate("--with-6502", "--firmware", "hello", "--with-xosera", "--with-floppy", "--with-usb-hid")
    for name in ("usbhid_status", "usbhid_ctrl", "usbhid_event", "usbhid_next", "usbhid_report", "usbhid_reports", "usbhid_dropped",
                 "usbhid_repeat_delay", "usbhid_repeat_rate"):
        assert "csr_register,%s," % name in csv, name
    assert "csr_register,usbhid_status,0x00004800" in csv     # CSR page 9 (pcie_msi on the Versa): slot 9 of the 6502's CSR window
    gw = os.path.join(out, "gateware")
    assert os.path.exists(os.path.join(gw, "usb_hid_rtl", "usb_hid_host.sv"))
    lpf = open(os.path.join(gw, [f for f in os.listdir(gw) if f.endswith(".lpf")][0])).read()
    for line in ('LOCATE COMP "usb_host_dp" SITE "C1"', 'LOCATE COMP "usb_host_dm" SITE "D2"'):     # pmodf:1 (pin 2, U1P), pmodf:5 (pin 8, U1N): checked on the i9
        assert line in lpf, line
    assert lpf.count("PULLMODE=DOWN") >= 2
    v = "".join(open(os.path.join(gw, f)).read() for f in os.listdir(gw) if f.endswith(".v"))
    assert "usb_hid_host #(" in v and "usb_clk" in v

def _cpu_ctrl_reset_value(out):
    import re
    gw = os.path.join(out, "gateware")
    v = "".join(open(os.path.join(gw, f)).read() for f in os.listdir(gw) if f.endswith(".v"))
    m = re.search(r"reg\s+\[1:0\]\s+\w*cpu_ctrl_control_storage\s*=\s*2'd(\d)", v)
    assert m, "cpu_ctrl_control_storage not found"
    return int(m.group(1))

def test_i9_bootrom_starts_the_6502_at_power_up():
    """With the boot ROM the board starts by itself: control.reset comes up 0 (the ROM loads the BIOS, which boots GeckOS); without it the 6502 waits for the host (1)."""
    out, _ = elaborate("--with-6502", "--firmware", "hello", "--with-bootrom")
    assert _cpu_ctrl_reset_value(out) & 1 == 0
    out, _ = elaborate("--with-6502", "--firmware", "hello")
    assert _cpu_ctrl_reset_value(out) & 1 == 1
