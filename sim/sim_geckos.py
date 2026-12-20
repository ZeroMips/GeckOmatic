#!/usr/bin/env python3

#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# Verilator simulation of the 6502 subsystem (no PCIe): soft 6502 + CPUBridge (MMU, CSR window, local registers) +
# BRAM + a RAM standing in for DDR3 + a ROM standing in for the SPI flash + UART on the console.
#
#   python3 sim/sim_geckos.py --firmware hello [--timeout 120]
#
# The UART output goes to stdout through litex's serial2console. The run ends by `timeout` (the 6502 never stops).

import os
import sys
import argparse

root = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.join(root, "gateware"))
sys.path.insert(0, os.path.join(root, "firmware"))
sys.path.insert(0, os.path.join(root, "tools"))

from migen import *

from litex.gen import *

from litex.build.generic_platform import *
from litex.build.sim              import SimPlatform
from litex.build.sim.config       import SimConfig

from litex.soc.integration.soc_core import SoCCore
from litex.soc.integration.builder  import Builder

from asm6502    import to_words
from geckos6502 import add_6502_subsystem, CSR_PAGES, add_xosera_irq

_io = [
    ("sys_clk", 0, Pins(1)),
    ("sys_rst", 0, Pins(1)),
    ("pix_clk", 0, Pins(1)),
    ("serial", 0,
        Subsignal("source_valid", Pins(1)),
        Subsignal("source_ready", Pins(1)),
        Subsignal("source_data",  Pins(8)),
        Subsignal("sink_valid",   Pins(1)),
        Subsignal("sink_ready",   Pins(1)),
        Subsignal("sink_data",    Pins(8)),
    ),
]

class Platform(SimPlatform):
    def __init__(self):
        SimPlatform.__init__(self, "SIM", _io)

class CRG(LiteXModule):
    def __init__(self, platform, with_pix=False):
        self.cd_sys = ClockDomain()
        rst = platform.request("sys_rst")
        self.comb += [
            self.cd_sys.clk.eq(platform.request("sys_clk")),
            self.cd_sys.rst.eq(rst),
        ]
        if with_pix:
            # Pixel clock of Xosera (a separate clocker in the simulation).
            self.cd_pix = ClockDomain()
            self.comb += [
                self.cd_pix.clk.eq(platform.request("pix_clk")),
                self.cd_pix.rst.eq(rst),
            ]

class SimGeckOS(SoCCore):
    csr_map = dict(CSR_PAGES)  # Pinned CSR pages: the 6502 slots.
    csr_map["floppy"] = csr_map.pop("ddrphy")     # the 6502 reaches CSR slots 0-14 only (the floppy's page 22 is host-only): the simulation has no DDR3 PHY, its slot 4 is free (the i9 target does the same)

    def __init__(self, firmware, sys_clk_freq=int(50e6), flash_contents=None, trace=False, trace_all=0, trace_sample=0, ram_contents=None, trace_adr=(), host_bridge=False, bus_trace_depth=1024, with_ethernet=False, eth_tx_buffer=False, with_xosera=False, output_dir="build/sim_geckos", dump_frames=None, dump_vram=None, dump_vram_every=None, floppy_image=None, bootrom=None, sdram_cache_words=2048):
        platform = Platform()
        self.crg = CRG(platform, with_pix=with_xosera)
        SoCCore.__init__(self, platform, sys_clk_freq,
            cpu_type             = None,
            # host_bridge: like the Versa SoC, the 6502 console is the crossover UART and a UARTBone (on a TCP port, for
            # litex_server --uart --uart-port socket://127.0.0.1:PORT) gives the host access to the bus and to that console.
            uart_name            = "crossover" if host_bridge else "sim",
            integrated_rom_size  = 0,
            integrated_sram_size = 0,
            ident                = "GeckOS 6502 simulation",
        )
        if host_bridge:
            from litex.soc.cores.uart import RS232PHYModel, UARTBone
            self.uartbone_phy = RS232PHYModel(platform.request("serial"))
            self.uartbone     = UARTBone(phy=self.uartbone_phy, clk_freq=sys_clk_freq, address_width=self.bus.address_width)
            self.bus.add_master(name="uartbone", master=self.uartbone.wishbone)

        # Stand-ins for DDR3 (1 MB) and the SPI flash (64 KB, read only).
        self.add_ram("main_ram", origin=0x40000000, size=0x100000, contents=ram_contents or [])
        self.add_rom("spiflash", origin=0x10000000, size=0x10000, contents=flash_contents or [])
        # Floppy drive (optional, --floppy-image): the disk image in a bus region (physical bus address 0x50000000, read by the model) and the model of the floppy reader with the real
        # CSRs (gateware/floppy_model.py); a sector is copied into main RAM. The model's millisecond is 500 clocks: a revolution is 100 k clocks instead of 10 M.
        if floppy_image is not None:
            from floppy_model import FloppyImageModel
            hd = len(floppy_image) > 800 * 1024
            size = 1440 * 1024 if hd else 720 * 1024
            self.add_ram("floppy_image", origin=0x50000000, size=size, contents=to_words(bytes(floppy_image).ljust(size, b"\xe5")), mode="r")
            self.floppy = FloppyImageModel(sys_clk_freq, ram_base=0x40000000, image_base=0x50000000, hd_media=hd)
            self.bus.add_master(name="floppy", master=self.floppy.bus)
        # Ethernet (optional): the LiteEth MAC behind the simulation PHY model; the host injects and reads frames through the
        # NetPort CSRs (gateware/netport.py), no TAP device. The MAC raises IRQ source 2 and its buffers are the physical blocks $EE-$EF.
        if with_ethernet:
            from liteeth.phy.model import LiteEthPHYModel
            from migen.genlib.record import Record
            from netport import NetPort
            pads = Record([("source_valid", 1), ("source_data", 8), ("sink_valid", 1), ("sink_data", 8)])
            self.ethphy  = LiteEthPHYModel(pads)
            eth_mac_phy = self.ethphy
            if eth_tx_buffer:      # the registered stages of the Versa target (gateware/eth_pipe.py)
                from eth_pipe import LiteEthPHYTxBuffered, install_registered_stages
                install_registered_stages()
                self.eth_tx_pipe = eth_mac_phy = LiteEthPHYTxBuffered(self.ethphy)
            self.add_ethernet(phy=eth_mac_phy, with_timing_constraints=False)
            self.netport = NetPort(pads)
        # Board I/O (DIP switches, alphanumeric display) as on the Versa; the DIP switches are set by the host (simio_dip).
        from board_io import BoardIO
        from litex.soc.interconnect.csr import CSRStorage
        board = BoardIO()
        self.simio_dip = CSRStorage(8, description="Simulated DIP switch pins.")
        self.comb += board.dip_pins.eq(self.simio_dip.storage)
        # 6502 subsystem, running after the power-up reset.
        add_6502_subsystem(self,
            bram_contents = to_words(firmware),
            irq_sources   = [self.uart.ev.irq, self.timer0.ev.irq],   # bit 0 uart, bit 1 timer0: as in geckos_versa.py
            autorun       = not host_bridge,   # with a host bridge the host releases the 6502 (cpu_ctrl)
            bus_trace_depth = bus_trace_depth,
            board         = board,
            with_dev      = with_xosera,
            bootrom       = bootrom,
            sdram_cache_words = sdram_cache_words,    # the main RAM cache of the CPU bridge, as on the i9 (the simulated RAM is fast, this tests the logic)
            sdram_cache_end   = 0xEB if floppy_image else 0xEE,
        )
        if with_xosera:
            # Xosera video (RTL of third_party/xosera, patched copy in <output dir>/gateware): host bus on the bridge's device port $EFA0-$EFBF.
            from xosera import Xosera
            self.xosera = Xosera(platform, self.cpu_bridge, os.path.join(os.path.abspath(output_dir), "gateware"), dump_vram_cycles=dump_vram, dump_vram_every=dump_vram_every)
            add_xosera_irq(self, self.xosera)
            self.add_constant("XOSERA_BASE", 0xEFA0)   # 6502 address of the Xosera registers: GeckOS builds its console (os/Makefile LX_XOSERA)
            if dump_frames:
                # $display of the pixel stream of the frames [first, first + count) (frame = vsync rising edges since reset): "FRAME n" at the start of
                # each, then one "PX rgb" line (12 bits, hex) per display-enable pixel; tools/simframes.py turns a log into PNGs.
                first, count = dump_frames
                x = self.xosera
                vs_d, frame, nframe = Signal(), Signal(16), Signal(16)
                pixv = Signal(12)
                self.comb += [nframe.eq(frame + 1), pixv.eq(Cat(x.blue, x.green, x.red))]
                self.sync.pix += [
                    vs_d.eq(x.vsync),
                    If(x.vsync & ~vs_d, frame.eq(nframe), If((nframe >= first) & (nframe < first + count), Display("FRAME %d", nframe))),
                    If(x.de & (frame >= first) & (frame < first + count), Display("PX %03x", pixv)),
                ]
        if trace:
            # $display of the 6502 accesses to the CSR slots and local registers ($E800-$EFEF, not the MMU), the vectors ($FFF0-$FFFF), and a heartbeat
            # with the current address every 2**22 sys clocks.
            b   = self.cpu_bridge
            rw  = Signal(8)
            dat = Signal(8)
            self.comb += [
                rw.eq(Mux(b.we, ord("W"), ord("R"))),
                dat.eq(Mux(b.we, b.dout, b.din)),
            ]
            self.sync += If(b.done & (((b.adr[11:16] == 0b11101) & (b.adr[4:11] != 0b1111111)) | (b.adr[4:16] == 0xfff)),
                Display("T6502 %04x %s %02x", b.adr, rw, dat))
            for a in trace_adr:
                # every access to one CPU address, e.g. 0xeff7 = MMU register of CPU page 7 (the disk window of drv_litex.a65)
                self.sync += If(b.done & (b.adr == a), Display("ADR6502 %04x %s %02x", b.adr, rw, dat))
            if trace_all:
                # every access (address, read/write, data) for the first `trace_all` accesses: ~40 bytes each
                n = Signal(32)
                self.sync += If(b.done & (n < trace_all),
                    n.eq(n + 1),
                    Display("A6502 %04x %s %02x", b.adr, rw, dat))
            if trace_sample:
                # a sample of the access stream for profiling a long run: the first 256 accesses of every 2**trace_sample accesses (lines "A6502 ..." as above, "S6502 <window>" before each window)
                ns  = Signal(32)
                win = Signal(32)
                self.comb += win.eq(ns[trace_sample:])
                self.sync += If(b.done,
                    ns.eq(ns + 1),
                    If(ns[:trace_sample] == 0, Display("S6502 %d", win)),
                    If(ns[8:trace_sample] == 0, Display("A6502 %04x %s %02x", b.adr, rw, dat)))
            if with_xosera:
                # one line per Xosera host bus access: at the read sample point (and at the end of the CS time for writes)
                h = self.xosera.host
                self.sync.pix += If(h.pfsm.ongoing("CS") & (h.cnt == h.sample),
                    Display("XH reg=%d bs=%d rnw=%d din=%02x dout=%02x", h.bus_reg_num, h.bus_bytesel, h.bus_rd_nwr, h.bus_data_i, h.bus_data_o))
            hb = Signal(22)
            self.sync += hb.eq(hb + 1)
            self.sync += If(hb == 0, Display("HB6502 adr=%04x", b.adr))

def main():
    parser = argparse.ArgumentParser(description="GeckOS 6502 simulation (Verilator).")
    parser.add_argument("--firmware",   default=None, help="Firmware module in firmware/ (build() returns a 64 KB image); default hello, "
                                                            "or an empty BRAM when --load is used.")
    parser.add_argument("--load",       action="append", default=[], metavar="FILE@ADDR",
                        help="Preload FILE at 6502 physical address ADDR: BRAM below $10000, main RAM above (identity map for the "
                             "BRAM), e.g. the GeckOS images and the disk of os/ "
                             "(see build/os_sim/gecko.load). Can be repeated.")
    parser.add_argument("--output-dir", default="build/sim_geckos")
    parser.add_argument("--trace", action="store_true", help="Log 6502 I/O accesses and a heartbeat ($display).")
    parser.add_argument("--trace-all", type=int, default=0, metavar="N", help="With --trace: log the first N 6502 accesses.")
    parser.add_argument("--trace-sample", type=int, default=0, metavar="K", help="With --trace: log 256 accesses out of every 2**K (a statistical profile of a long run).")
    parser.add_argument("--trace-adr", action="append", default=[], type=lambda x: int(x, 0), metavar="ADDR",
                        help="With --trace: log every access to this CPU address (repeatable).")
    parser.add_argument("--host-bridge", action="store_true", help="Crossover UART + UARTBone on --tcp-port, the 6502 stays in reset "
                        "until released by the host (litex_server --uart --uart-port socket://127.0.0.1:PORT; tools/hw_smoke.py).")
    parser.add_argument("--tcp-port", type=int, default=4444, help="TCP port of the simulated UARTBone (--host-bridge).")
    parser.add_argument("--with-ethernet", action="store_true", help="LiteEth MAC with the simulation PHY model and the NetPort test CSRs.")
    parser.add_argument("--eth-tx-buffer", action="store_true", help="With --with-ethernet: the registered transmit stages of the Versa target (gateware/eth_pipe.py).")
    parser.add_argument("--with-xosera", action="store_true", help="Xosera video on the device port $EFA0-$EFBF (pixel clock = sys clock / 3).")
    parser.add_argument("--sdram-cache-words", type=int, default=2048, help="Main RAM cache of the CPU bridge in words (0 = none).")
    parser.add_argument("--dump-frames", metavar="FIRST:COUNT", help="With --with-xosera: print the pixels of COUNT frames from frame FIRST ($display, see tools/simframes.py).")
    parser.add_argument("--dump-vram-every", type=int, metavar="CYCLES", help="With --with-xosera: rewrite <output dir>/gateware/vram_dump_live.mem every CYCLES pixel clocks (tests read the screen).")
    parser.add_argument("--dump-vram", type=int, metavar="CYCLES", help="With --with-xosera: write the VRAM to <output dir>/gateware/vram_dump.mem after CYCLES pixel clocks.")
    parser.add_argument("--bootrom", action="store_true", help="Boot ROM overlay on $FF00-$FFFF (gateware/bootrom.py; the BIOS record is looked for at the start of the 64 KB flash stand-in).")
    parser.add_argument("--bios-record", metavar="FILE", help="A BIOS record (gateware/bootrom.bios_record) as the content of the flash stand-in; implies --bootrom.")
    parser.add_argument("--floppy-image", metavar="IMG", help="Floppy drive model (gateware/floppy_model.py) with this disk image (1.44 MB HD or 720 KB DD); the 6502 sees the floppy as GeckOS drive d:.")
    parser.add_argument("--generate-only", action="store_true", help="Generate and compile, do not run.")
    args = parser.parse_args()

    if args.firmware is None:
        args.firmware = "empty" if (args.load or args.host_bridge) else "hello"
    module = __import__(args.firmware)
    firmware = bytearray(module.build())
    ram = bytearray(0x100000)          # the main RAM stand-in: physical $10000-$10FFFF+, offset = physical - $10000
    for spec in args.load:
        path, _, addr = spec.rpartition("@")
        addr, data = int(addr, 0), open(path, "rb").read()
        if addr < 0x10000:             # BRAM
            if addr + len(data) > 0x10000:
                raise SystemExit(f"{spec}: crosses the end of the 64 KB BRAM")
            firmware[addr:addr + len(data)] = data
        else:                          # main RAM (DDR3 on the Versa)
            if addr + len(data) - 0x10000 > len(ram):
                raise SystemExit(f"{spec}: does not fit the main RAM stand-in")
            ram[addr - 0x10000:addr - 0x10000 + len(data)] = data
    flash    = getattr(module, "flash_image", lambda: b"")()
    bootrom_img = None
    if args.bootrom or args.bios_record:
        import bootrom as bootrom_module
        bootrom_img = bootrom_module.build(window=0)              # the flash stand-in is 64 KB: the record is at its start
        if args.bios_record:
            flash = open(args.bios_record, "rb").read()
    soc = SimGeckOS(firmware, flash_contents=to_words(flash) if len(flash) else None, trace=args.trace, trace_all=args.trace_all, trace_sample=args.trace_sample,
                    ram_contents=to_words(bytes(ram)), trace_adr=args.trace_adr, host_bridge=args.host_bridge, with_ethernet=args.with_ethernet, eth_tx_buffer=args.eth_tx_buffer,
                    with_xosera=args.with_xosera, output_dir=args.output_dir,
                    dump_frames=tuple(int(v) for v in args.dump_frames.split(":")) if args.dump_frames else None,
                    dump_vram=args.dump_vram, dump_vram_every=args.dump_vram_every, floppy_image=open(args.floppy_image, "rb").read() if args.floppy_image else None, bootrom=bootrom_img,
                    sdram_cache_words=args.sdram_cache_words)

    sim_config = SimConfig()
    sim_config.add_clocker("sys_clk", freq_hz=int(50e6))
    if args.with_xosera:
        sim_config.add_clocker("pix_clk", freq_hz=int(50e6 / 3))
    if args.host_bridge:
        sim_config.add_module("serial2tcp", "serial", args={"port": args.tcp_port})
    else:
        sim_config.add_module("serial2console", "serial")

    builder = Builder(soc, output_dir=args.output_dir, csr_csv=os.path.join(args.output_dir, "csr.csv"), compile_software=False)
    builder.build(sim_config=sim_config, interactive=False, run=not args.generate_only)

if __name__ == "__main__":
    main()
