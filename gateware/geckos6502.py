#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# The 6502 subsystem of the GeckOS SoC: BRAM, CPUBridge (MMU, CSR window, local registers), CPU control, IRQ
# controller and the soft core. Shared by the simulation SoC (sim/sim_geckos.py) and the Versa SoC.

from migen import *

from litex.gen import *

from cpu_bridge import CPUBridge
from cpu_ctrl   import CPUControl
from irq_ctrl   import IRQController
from local_regs import LocalRegs
from soft6502   import Soft6502
from bus_trace  import BusTrace

from litex.soc.integration.soc import SoCRegion

# CSR pages. A page is 2 KB of the CSR region; the 6502 sees pages 0-14 as 128-byte slots at $E800 + n*$80, so the
# peripherals it uses are pinned there. Larger or host-only ones follow (page 15 and up are not reachable by the 6502).
CSR_PAGES = {
    "uart"           :  0,   # crossover UART (rxtx, txfull, rxempty, ev_*, ...); host side xover_* in the same page
    "timer0"         :  1,
    "irq_ctrl"       :  2,
    "cpu_ctrl"       :  3,
    "ddrphy"         :  4,
    "sdram"          :  5,
    "spiflash"       :  6,   # LiteSPI master CSRs
    "ctrl"           :  7,
    "identifier_mem" :  8,
    "pcie_msi"       :  9,
    "serdes"         : 10,
    "pcie_phy"       : 11,
    "ethmac"         : 12,   # LiteEth MAC (only with --with-ethernet); packet buffers are physical blocks $EE-$EF
    "bustrace"       : 13,   # 6502 bus trace buffer control (gateware/bus_trace.py)
    "ethphy"         : 14,
    "board"          : 15,   # DIP switches and alphanumeric display (host side; the 6502 uses the local registers $EF81-$EF84)
    "scanout"        : 16,   # scanout capture of Xosera into a DDR3 frame buffer (host only, gateware/scanout_capture.py)
    "barwin"         : 17,   # page register of the BAR0 window onto DDR3 (host only, gateware/bar_window.py)
    "framedma"       : 19,   # frame sender: DDR3 frame buffer into the PCIe DMA writer (--with-frame-dma, gateware/frame_dma.py)
    "framedma_writer": 20,   # the LitePCIe DMA writer's own CSRs (descriptor table, enable, progress)
    "udpvid"         : 21,   # UDP video streamer (gateware/udp_video.py, --with-udp-video on the i9)
    "floppy"         : 22,   # PC floppy drive: decoder, stepper, sector reader (gateware/floppy.py, --with-floppy on the i9)
    "barwin2"        : 18,   # page register of the second window (--third-dram-port, a test of the crossbar cost, not at BAR0)
}

# Bus region of the trace memory (read only for the host). 0x10000 is inside the 128 KB BAR0 window of the PCIe core.
BUS_TRACE_ORIGIN = 0x00010000

BRAM_ORIGIN = 0x01000000
BRAM_SIZE   = 0x10000

# IRQ source numbers (bits of irq_ctrl pending/mask): 0 uart, 1 timer0, 2 the LiteEth MAC (if any), 3 Xosera (if any).
XOSERA_IRQ = 3

def add_irq_source(soc, n, signal):
    """Connects a level `signal` to IRQ source `n` of the 6502's IRQ controller."""
    soc.comb += soc.irq_ctrl.sources[n].eq(signal)

def add_xosera_irq(soc, xosera):
    """Xosera's interrupt level as IRQ source XOSERA_IRQ, published as the constant XOSERA_IRQ (GeckOS's a:display, devices/disp_xosera.a65)."""
    add_irq_source(soc, XOSERA_IRQ, xosera.irq)
    soc.add_constant("XOSERA_IRQ", XOSERA_IRQ)

def add_6502_subsystem(soc, bram_contents=None, bram_size=BRAM_SIZE, bram_origin=BRAM_ORIGIN, irq_sources=(), autorun=False, bus_trace_depth=1024, board=None, with_dev=False, bootrom=None,
                       sdram_cache_words=0, sdram_cache_end=0xEB):
    """Adds the 6502 subsystem to `soc` (needs regions: csr, main_ram, spiflash)."""
    csr_origin   = soc.mem_map["csr"]
    ram_origin   = soc.bus.regions["main_ram"].origin
    flash_origin = soc.bus.regions["spiflash"].origin

    soc.add_ram("bram6502", origin=bram_origin, size=bram_size, contents=bram_contents or [])
    # Second port of the BRAM for the CPU bridge's fast path (gateware/cpu_bridge.py): true dual port, the Wishbone side stays as it is (host access, DMA).
    bram_port = soc.bram6502.mem.get_port(write_capable=True, we_granularity=8)
    # The port is a special like any other: it must be registered with a module, else its clock is not lowered to the domain's clock signal and the memory generator sees two different clocks.
    soc.specials += bram_port

    # The LiteEth MAC, if the SoC has one, shows its packet buffers at physical blocks $EE-$EF and raises IRQ source 2.
    eth_origin = soc.bus.regions["ethmac"].origin if "ethmac" in soc.bus.regions else None
    if eth_origin is not None:
        irq_sources = list(irq_sources) + [soc.ethmac.ev.irq]

    soc.cpu_bridge = bridge = CPUBridge(
        csr_base   = csr_origin,
        bram_base  = bram_origin,
        ram_base   = ram_origin,
        flash_base = flash_origin,
        eth_base   = eth_origin,
        with_dev   = with_dev,   # device port $EFA0-$EFBF (Xosera host bus)
        bootrom    = bootrom,    # 256 bytes of the boot ROM overlay $FF00-$FFFF (gateware/bootrom.py), None = no boot ROM
        bram_port  = bram_port,  # BRAM fast path: 2 instead of 7 clocks per 6502 cycle in BRAM
        cache_words = sdram_cache_words,       # main RAM cache (gateware/cpu_bridge.py); 0 = none
        cache_end   = sdram_cache_end,         # first physical block it must not cache (the floppy's DMA buffer, else the Ethernet buffers at $EE)
        cache_flush_slots = (CSR_PAGES["sdram"],) if sdram_cache_words else (),   # a write to the SDRAM controller invalidates it
    )
    soc.bus.add_master(name="cpu6502", master=bridge.wishbone)
    if board is not None:
        soc.board = board
    soc.local_regs = LocalRegs(bridge, board=board)

    soc.irq_ctrl = IRQController(n_sources=8)
    soc.cpu_ctrl = CPUControl(reset_hold=0 if autorun else 1)
    soc.comb += bridge.rom_enable.eq(soc.cpu_ctrl.bootrom.storage)
    for n, src in enumerate(irq_sources):                  # bit by bit, so that add_irq_source can add one later
        soc.comb += soc.irq_ctrl.sources[n].eq(src)

    soc.core6502 = Soft6502(soc.platform, bridge, soc.cpu_ctrl, irq=soc.irq_ctrl.irq)
    soc.cpu_ctrl.mirror_mmu(bridge.mmu.regs)
    if sdram_cache_words:
        soc.cpu_ctrl.add_cache(bridge)
    soc.cpu_ctrl.add_wprot(bridge)

    # Logic analyzer for the 6502 bus: one record per bus cycle (see gateware/bus_trace.py, tools/busscope.py).
    if bus_trace_depth:
        soc.bustrace = bt = BusTrace(depth=bus_trace_depth)
        soc.comb += [
            bt.valid.eq(bridge.done),
            bt.adr.eq(bridge.adr),
            bt.we.eq(bridge.we),
            bt.data.eq(Mux(bridge.we, bridge.dout, bridge.din)),
            bt.io.eq(bridge.mmu.is_io),
            bt.phys.eq(bridge.mmu.phys_adr),
            bt.irq.eq(soc.irq_ctrl.irq),
            bt.nmi.eq(soc.core6502.nmi),
            bt.rst.eq(soc.cpu_ctrl.cpu_rst),
            # bt.sync_in: the soft core has no SYNC pin; the W65C02S adapter connects it.
        ]
        soc.comb += soc.cpu_ctrl.external_halt.eq(bt.halt_req)
        soc.bus.add_slave("bustrace", bt.sram.bus, SoCRegion(origin=BUS_TRACE_ORIGIN, size=bt.size, mode="r"))
