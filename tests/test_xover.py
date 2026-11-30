# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
import os, sys, types
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "tools"))

from xover import Console

class FloodBus:
    """A UARTBone whose crossover receive FIFO is always full (a program printing without end)."""
    def __init__(self):
        self.reads = 0
        self.regs = types.SimpleNamespace(uart_xover_txfull=types.SimpleNamespace(addr=0x100), uart_xover_rxtx=types.SimpleNamespace(addr=0x200))

    def read(self, addr, length=1, burst="incr"):
        self.reads += 1
        if addr == 0x100:
            return [0, 0, 0, 0, 0, 1, 1][:length]          # txfull rxempty ev_status ev_pending ev_enable txempty rxfull
        assert addr == 0x200
        return [ord("x")] * length if length > 1 else ord("x")

def test_poll_returns_during_an_endless_flood():
    bus = FloodBus()
    con = Console(bus)
    new = con.poll(max_rounds=3)
    assert new == "x" * 48 and bus.reads == 6              # three rounds of (status, 16 byte burst)

def test_poll_stops_when_the_fifo_is_empty():
    bus = FloodBus()
    bus.read = lambda addr, length=1, burst="incr": [0, 1, 0, 0, 0, 1, 0][:length]    # rxempty = 1
    assert Console(bus).poll() == ""
