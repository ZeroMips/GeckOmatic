# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# Run by tests/test_eth_mac_stages.py in a subprocess with deps/liteeth first on PYTHONPATH (LiteEth's own test helpers are the package `test`, which the standard
# library's `test` would shadow inside pytest): the MAC core in loopback against LiteEth's PHY and MAC models, with the registered stages of gateware/eth_pipe.py
# (TX: in front of the PHY and behind the CDC FIFO; RX: behind the padding checker). Packets must come back unchanged, with and without the store-and-forward FIFOs,
# with the PHY accepting every cycle or every second one (a 100 Mbit/s link).

import sys

from migen import *
from litex.gen import *
from litex.gen.sim import *

from test.stream_helpers import *
from test.model import phy, mac

from liteeth.common import *
from liteeth.mac.core import LiteEthMACCore

from eth_pipe import LiteEthPHYTxBuffered, install_registered_stages


class SlowPHY(phy.PHY):
    """The PHY model with a sink that is ready every second cycle only (10/100 Mbit/s)."""
    def __init__(self, dw, every_second):
        super().__init__(dw)
        self.every_second = every_second


class DUT(LiteXModule):
    def __init__(self, staged, with_store_and_forward, every_second, sysdp=False):
        self.phy_model = phy.PHY(8, debug=False)
        self.mac_model = mac.MAC(self.phy_model, debug=False, loopback=True)
        mac_phy = self.phy_model
        if every_second:
            # gate the PHY's sink: ready only on every second eth_tx cycle (the model's PacketLogger sink is ready all the time)
            gate = Signal()
            self.sync.eth_tx += gate.eq(~gate)
            self.slow = stream.Endpoint(eth_phy_description(8))
            self.comb += [
                self.slow.connect(self.phy_model.sink, omit={"ready", "valid"}),
                self.phy_model.sink.valid.eq(self.slow.valid & gate),
                self.slow.ready.eq(self.phy_model.sink.ready & gate),
            ]
            class Gated:
                dw = 8
                sink = self.slow
                source = self.phy_model.source
            mac_phy = Gated()
        if staged:
            self.tx_pipe = mac_phy = LiteEthPHYTxBuffered(mac_phy)      # an attribute: the wrapper's stages must be part of the design
        if sysdp:
            # padding, CRC and preamble in sys at 32 bit, as add_ethernet(data_width=32) builds it (the Colorlight i9 target's default)
            self.core = LiteEthMACCore(phy=mac_phy, dw=32, with_sys_datapath=True, with_preamble_crc=True, with_store_and_forward=with_store_and_forward)
            return

        self.core = LiteEthMACCore(phy=mac_phy, dw=8, with_preamble_crc=True, with_store_and_forward=with_store_and_forward)

        self.streamer = PacketStreamer(eth_phy_description(8), be=1)
        self.streamer_randomizer = Randomizer(eth_phy_description(8), level=50)
        self.logger_randomizer = Randomizer(eth_phy_description(8), level=50)
        self.logger = PacketLogger(eth_phy_description(8))
        self.comb += [
            Record.connect(self.streamer.source, self.streamer_randomizer.sink),
            Record.connect(self.streamer_randomizer.source, self.core.sink),
            Record.connect(self.core.source, self.logger_randomizer.sink),
            Record.connect(self.logger_randomizer.source, self.logger.sink),
        ]


def main_generator(dut, results):
    for n in (46, 90):
        packet = mac.MACPacket([(i * 3 + n) & 255 for i in range(n)])
        packet.target_mac    = 0x010203040506
        packet.sender_mac    = 0x090A0B0C0C0D
        packet.ethernet_type = 0x0800
        packet.encode_header()
        dut.streamer.send(packet)
        yield from dut.logger.receive()
        results.append(check(packet, dut.logger.packet))


def sysdp_generator(dut, results):
    """Send frames as 32 bit words (little endian lanes, `be` on the last one) into the core and collect what the loopback sends back."""
    for n in (46, 90, 61):
        packet = mac.MACPacket([(i * 3 + n) & 255 for i in range(n)])
        packet.target_mac    = 0x010203040506
        packet.sender_mac    = 0x090A0B0C0C0D
        packet.ethernet_type = 0x0800
        packet.encode_header()
        data = list(packet)                   # MACPacket is a list of the frame bytes
        for i in range(0, len(data), 4):
            chunk = data[i:i + 4]
            yield dut.core.sink.data.eq(int.from_bytes(bytes(chunk), "little"))
            yield dut.core.sink.be.eq((1 << len(chunk)) - 1)                # byte enables of the word (the last word may be partial)
            yield dut.core.sink.last.eq(i + 4 >= len(data))
            yield dut.core.sink.valid.eq(1)
            yield
            while not (yield dut.core.sink.ready):
                yield
        yield dut.core.sink.valid.eq(0)
        got = []
        yield dut.core.source.ready.eq(1)
        for _ in range(4000):
            yield
            if (yield dut.core.source.valid):
                word = (yield dut.core.source.data)
                got += list(word.to_bytes(4, "little"))
                if (yield dut.core.source.last):
                    be = (yield dut.core.source.be)
                    keep = bin(be).count("1") if be else 4
                    got = got[:len(got) - 4 + keep]
                    break
        results.append(got[:len(data)] == data and len(got) >= len(data))


def run_sysdp(staged, saf, every_second):
    dut = DUT(staged, saf, every_second, sysdp=True)
    results = []
    generators = {
        "sys": [sysdp_generator(dut, results)],
        "eth_tx": [dut.phy_model.phy_sink.generator(), dut.phy_model.generator()],
        "eth_rx": [dut.phy_model.phy_source.generator()],
    }
    run_simulation(dut, generators, {"sys": 10, "eth_rx": 10, "eth_tx": 10})
    return results


def run(staged, saf, every_second):
    dut = DUT(staged, saf, every_second)
    results = []
    generators = {
        "sys": [main_generator(dut, results), dut.streamer.generator(), dut.streamer_randomizer.generator(), dut.logger_randomizer.generator(), dut.logger.generator()],
        "eth_tx": [dut.phy_model.phy_sink.generator(), dut.phy_model.generator()],
        "eth_rx": [dut.phy_model.phy_source.generator()],
    }
    run_simulation(dut, generators, {"sys": 10, "eth_rx": 10, "eth_tx": 10})
    return results


if __name__ == "__main__":
    install_registered_stages()
    bad = 0
    for staged, saf, slow in ((False, False, False), (True, False, False), (True, True, False), (True, True, True)):
        res = run(staged, saf, slow)
        # check() returns (shift, length, errors): the data must be identical (no shift, no errors); the length is the packet length
        ok = len(res) == 2 and all(r[0] == 0 and r[2] == 0 for r in res)
        print(f"staged={staged} store_and_forward={saf} slow_phy={slow}: {res} {'OK' if ok else 'FAILED'}", flush=True)
        bad += 0 if ok else 1
    # the 32 bit datapath in sys
    for staged, saf, slow in ((False, False, False), (True, False, False), (True, True, True)):
        res = run_sysdp(staged, saf, slow)
        ok = len(res) == 3 and all(res)
        print(f"sys datapath 32 bit: staged={staged} store_and_forward={saf} slow_phy={slow}: {res} {'OK' if ok else 'FAILED'}", flush=True)
        bad += 0 if ok else 1
    sys.exit(1 if bad else 0)
