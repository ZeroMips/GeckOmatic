# Networking on the Versa: hardware, LiteX support, GeckOS driver

## Hardware (ECP5 Versa, LFE5UM-45F)
- Two Marvell 88E1512 gigabit PHYs (RJ45), RGMII to the FPGA (`eth_clocks`/`eth` pads 0 and 1 of litex-boards' `lattice_versa_ecp5.py`).
- LiteX/LiteEth support: `liteeth.phy.ecp5rgmii.LiteEthPHYRGMII` (ECP5 DDR input/output primitives, no PLL: the TX clock is the clock
  delivered with the RX data, so there is no clock without a cable), MAC (`LiteEthMAC`, wishbone SRAM slots), Etherbone (UDP bridge to
  the SoC bus, host side `litex_server --udp --udp-ip <ip>`), hardware ARP/ICMP/UDP stack.
- The pinned litex-boards target uses 0 ns RGMII delays in the FPGA: the 88E1512 has to add them (strap/MDIO). **[VERIFY] on hardware.**
- The pinned target only does 1 Gbit/s (`LiteEthPHYRGMII` with `with_hw_init_reset`, no dynamic link speed). 10/100 would need the PHY
  to be set to those speeds by MDIO (`ethphy_mdio_*` CSRs exist) and a clock-speed-aware MAC.

## Gateware options (`gateware/geckos_versa.py`)
| Option | What | Cost (LUT4 / DP16KD) |
|---|---|---|
| `--with-ethernet` | MAC only: CSR page `ethmac`, packet buffers = physical blocks `$EE`-`$EF`, IRQ source 2 | about +1,800 / +6 |
| `--with-etherbone` | UDP host bridge (`--eth-ip`); also adds the MAC with `--with-ethernet` | about +5,800 / +9 on top of the MAC |
| `--eth-phy 0|1` | which of the two PHYs | |

Results (`docs/measurements.md`): step 4 + MAC only is 20,124 LUT4 (45%), sys 78.5 MHz passes, **`eth_rx` closes at 124.97 MHz against
125 MHz** (a different seed or a constraint on the RGMII input registers should close it). With Etherbone sys (70 MHz) and eth_rx
(95.8 MHz) fail. Recommendation: MAC only for GeckOS, Etherbone only when a UDP host bridge is wanted and the timing is worked on.

## GeckOS driver (`os/arch/litex/devices/eth_litex.a65`, device `a:eth0`)
GeckOS' IP stack, `slipd`/`slipmind` (SLIP over a serial line on stdin/stdout), runs unmodified: the driver makes the MAC look like a
serial line that carries SLIP packets.

- Receive: Ethernet frames for our MAC (or a group address) with ethertype IPv4 and our IP (or 255.255.255.255) are cut to the IP total
  length and SLIP encoded into the stream. ARP requests for our IP are answered, ARP replies and requests teach the 4 entry cache.
- Transmit: SLIP decoded IP packets are assembled directly in a MAC transmit slot behind the 14 byte header (no copy). Next hop = the
  destination on our subnet, else the gateway; unknown MAC: up to 3 ARP requests (0.5 s apart), then the packet is dropped.
- The two MAC buffer blocks are mapped into the CPU pages 4 and 5 (`LX_ETH_PAGE`) only while the driver runs (interrupt and 50 Hz timer tick)
  and the previous mapping is restored. The rx event is disabled while a frame cannot be delivered (the stream is full).
- Settings at build time (`-D` through `XAFLAGS`): `LX_ETH_IP` (default 192,168,0,64), `LX_ETH_MASK`, `LX_ETH_GW` (192,168,0,1),
  `LX_ETH_MAC` (02:47:45:43:4b:30). Start the stack with the same address: `slipmind -i 192.168.0.64 a:eth0`
  (the device path needs the drive: `a:eth0`; `slipd` in place of `slipmind` adds telnet, http, echo/discard/chargen).
- `make -C os ... LX_ETH_IP=192,168,109,64 LX_ETH_GW=192,168,109,1` sets them (the i9's BIOS uses 192.168.109.64). An image built with the default and a
  slipd started with `-i 192.168.109.64` gets no packets at all (the ARP requests are seen, nothing is answered; 2026-12-08).
- **slipd starts at boot (2026-12-11).** init starts `c:slipd -i <LX_ETH_IP> a:eth0` after the shells (`os/arch/litex/lx_lsh.a65`, built in
  when the MAC is there; `LX_SLIPD=` leaves it to the user). It has no input; its output (upstream slipd always prints a line per TCP
  segment sent) goes to the null device (2026-12-17: on video4 it stopped TCP while xoboing owned the display, see below). Do not start a second slipd by hand: eth0 is taken.
  The null device needed a fix for that (upstream bug: `DC_GS` returned the stream number in A, the kernel took it for an error code;
  `>a:nuldev` never worked either). Fixed upstream by our PR fachat/GeckOS-V2#121 (merged 2026-12-11).
- **The driver drops a packet that slipd does not take (2026-12-11).** A packet waiting for room in slipd's input stream is dropped
  after one second without progress (`rxage`, counted in timer ticks), and every packet starts with a SLIP END (RFC 1055), so a packet
  cut off halfway becomes a bad packet that slipd discards. ARP and the next packets keep working whatever slipd does (checked on the
  i9: ARP still answered with slipd stuck).
- **Telnet works (2026-12-11, i9).** `telnet 192.168.109.64`, login `c64`, password `guest` (tlogin's built-in account), then an
  `lsh` in `c:`; several sessions one after the other. Four bugs were in the way, three of them upstream (traced on the board with the
  kernel's thread table and slipd's own variables read over the bridge):
  1. eth0: `txproc` pointed the shared pointer `ep` at a transmit slot while a received packet waited for room in slipd's stream; the
     delivery resumed in the transmit slot (endless `input buffer overflow!`). `ethirq` saves `ep` (2026-12-09).
  2. Kernel, csa65 (upstream): every thread started with SP $FF, but all threads of a task share its stack page. slipd's second thread
     (it loads tlogin) overwrote the main thread's stack; slipd stopped on a BRK (thread state TS_BRK, SP $03). `initsp` in
     `os/arch/litex/kernel/kenv.a65` splits the page: first thread $FF, second $9F, more $3F. Sent as fachat/GeckOS-V2#118: Andre
     wants a deterministic scheme (a fixed stack slot per thread, freed when the thread ends) and thinks about it; the port keeps this.
  3. slipd (upstream): its thread passed `forkto` a command line without the closing empty argument; forkto copied on through the
     buffer and failed with E_FNAMLEN, slipd closed the connection. Fixed upstream by our PR #120 (merged 2026-12-11).
  4. lib6502 `Exec` (upstream): started the program with A/Y = its start address instead of its command line, so a program started
     with `exec` (lsh from tlogin) parsed its own code as options. Fixed upstream by our PR #119 (merged 2026-12-11): `Exec` passes
     `LT_CMDPARS` as libfork does. tlogin now starts `c:lsh -v -d c:` (`os/arch/litex/apps/tlogin-shell.patch`): slipd's tasks are in drive `a:` (init gives
     no directory), where no command is found.
  Echo: upstream tlogin hands the echo back to the client after the password, and lsh's line editor echoes too (every character
  twice). The tlogin patch keeps the server echo and adds suppress-go-ahead (character mode: line editing, Backspace, history work
  in `telnet`); the line editor keeps its last character across reads, so the LF of CR LF does not end an empty line.
  Test: `RUN_NET_SIM=1 tests/test_netsim.py` waits for the login prompt over TCP. Debugging note: slipd prints a line per segment; if
  that goes to the serial console and nobody reads the crossover UART, slipd blocks on it and TCP times out (start it with output on
  the null device, as init does).
- `make -C os ...` adds the device and the `slipd`/`slipmind` programs to the disk automatically when `csr.csv` has the MAC (`LX_ETH`).
- Limits: IPv4 only, no fragments, no multicast, 1536 byte packets, one packet being assembled, an unresolved peer drops the first packets.
  Delivery of a long packet needs several timer ticks when the stream is smaller than the packet.

## Simulation
`sim/sim_geckos.py --host-bridge --with-ethernet` has the MAC behind LiteEth's simulation PHY model and a `netport_*` CSR port
(`gateware/netport.py`): the host injects frames and reads the frames the MAC sends, no TAP device needed. `tools/nettest.py` has the
frame builders (ARP, IPv4, ICMP) and the `NetPort` access; `tools/nettest.py --csr-csv ... --port ... ping` sends ARP and ICMP echo.
The simulation is slow (several minutes from release to the shell, then minutes per command).

## Not done / [VERIFY]
- Hardware: nothing has run on the wire. Check the RGMII delays, link negotiation, the 125 MHz timing closure, the frame byte order in the
  MAC slots (verified in the simulation only), and padding/FCS by the MAC.
- No DHCP, no IPv6, no ARP aging/refresh (the cache entries are replaced round robin), no promiscuous mode.

## Hardware findings (2026-11-15)
Tested with the small diagnostic SoC `gateware/mini_soc.py` (CRG, UARTBone, LiteEth MAC + RGMII PHY; no 6502), host side through litex_server:
- **Which jack:** the lower RJ45 is the PHY U15 = **PHY 2** = `--eth-phy 1` (pins F20 ... J19). `--eth-phy 0` (default) is the upper jack (U14).
- **PHY registers over MDIO** (`ethphy_mdio_w/r`, bit banging, PHY address 0 on each MDIO bus): ID `0x0141 0x0dd1` = Marvell 88E1512; page 2 register 21 = `0x1076` (RGMII RX and TX clock delays are enabled by the PHY, so
  `tx_delay = rx_delay = 0` in the FPGA is right).
- **The link is 100 Mbit/s full duplex** (the switch partner advertises 10/100 only). LiteEth's `LiteEthPHYRGMII` is a **fixed 1 Gbit/s datapath unless `with_dynamic_link=True`**:
  with the default every received frame was a preamble error (`ethmac_rx_datapath_preamble_errors` rising with the traffic) and nothing sent was seen by the peer. With `with_dynamic_link=True`
  (now set in `geckos_versa.py` and `mini_soc.py`) both directions work: an ARP request built by the host and sent through the MAC slot was answered by a PC on the LAN, whose neighbour table then held the board's MAC.
- **MAC slot byte order seen from the bus: little endian words** (`int.from_bytes(frame[i:i+4], "little")`), the same as the 6502 sees it.
- Frames received while nobody empties the slots show up as `ethmac_sram_writer_errors`; harmless.
- Marginal timing of the eth_rx clock (125 MHz) is not needed at 100 Mbit/s (25 MHz) but the 1 Gbit/s case still needs it.

### The full SoC with Ethernet does not start (open)
The SoC bitstreams built with `--with-ethernet` (PHY 1, seeds 11 and 13, the flashed one) are completely silent on the UARTBone and the `sys` heartbeat LED stays dark, while the same SoC without Ethernet (step5) works.
Bisecting with `gateware/mini_soc.py`: Ethernet alone, Ethernet + DDR3, Ethernet + PCIe all work; **Ethernet + DDR3 + PCIe is silent** (two nextpnr seeds, also with the Marvell PHY held in reset). `mini_clock.py --with-ethernet` (CRG + RGMII PHY) works.

### Working on the hardware: SoC without PCIe (2026-11-15)
`gateware/geckos_versa.py --no-pcie --flash-freq 62.0 --with-6502 --firmware hello --with-ethernet --eth-phy 1 --seed 2` (`build/geckos_step8_nopcie_s2`; eth_rx 135 MHz, sys 85.7 MHz, both pass) comes up on the Versa.
With DDR3 initialized from the host (`tools/ddr3_init.py`, `PASS`) and GeckOS built for its CSR map (`make -C os OUT=../build/os_s8 CSR_CSV=../build/geckos_step8_nopcie_s2/csr.csv
'XAFLAGS=-DLX_ETH -DLX_ETH_IP=192,168,109,64 -DLX_ETH_MASK=255,255,252,0 -DLX_ETH_GW=192,168,108,1'`; note that a command line `XAFLAGS` replaces the makefile's own `-DLX_ETH`, so it has to be repeated), loaded with `tools/load6502.py`,
`slipmind -i 192.168.109.64 a:eth0` answers **ping from a PC on the LAN: 4/4, 48-58 ms** (100 Mbit/s link on the lower RJ45, PHY 2). The simulation test (`tests/test_netsim.py`) passed the same flow earlier.
The first echo request to a freshly started stack was lost in the simulation (and `slipmind` needs several timer ticks per packet), hence the long round trip times: the 6502 is the bottleneck, not the MAC.

### Ethernet + DDR3 + PCIe: what the bisecting showed
Any two of the three work, all three do not (full SoC, small SoC, PHY 1 and 2, several seeds, PHY held in reset, DDR PHY stop/reset tied off, no power-on-reset counter). With the clock status on the LEDs (`mini_soc.py`): power-on reset done, GSRN high, PLL locked, the PLL's 150 MHz output runs,
the init clock and clk100 run, but **`sys` (CLKDIVF output of the DDR edge clock) never starts**; nextpnr places the clock primitives exactly as in the working step5. Not understood; PCIe is therefore left out of the network build (`--no-pcie`).

### TCP services of slipd on the hardware (2026-11-15, no-PCIe SoC, 100 Mbit link)
Tested from a PC on the LAN with `slipd -i 192.168.109.64 a:eth0` (the full stack; `slipmind` has ping only):
- **ping**: 0 % loss, 43-58 ms (a 6502 at 75 MHz handles one packet per timer tick or so; the MAC is not the limit).
- **TCP echo (port 7)**: connects in 0.2 s and echoes ("hello geckos"), a real TCP session with the 6502.
- **HTTP (port 80)**: answers `GET /` with an `HTTP/1.0 400` error page (no document root: `-w <drive>` is the option for it; `slipd -w c: ...` printed `queue overrun` and never came up, not investigated).
- **telnet (23) and chargen (19)**: the connection attempt jammed the stack (`input buffer overflow!`, `bfree: owncnt zero`, `Packet dropped due to full out queue`, pings unanswered). **Cause found (2026-11-19, Colorlight i9, same on the Versa):
  not the driver.** slipd's file-system-over-TCP client (fstcp, `FSTCP_SERVER_IP` 192.168.0.1:8090 by default) starts a connection at launch and retransmits its SYN for ever when nothing answers; the output queue (3 packets) fills,
  the dropped packets are freed again and again (`owncnt zero`), which looks like what wrecks the buffer pool (not traced further) and the stack stops. The first TCP connection from outside (any port) makes it visible. `os/Makefile` now builds `slipd` with `-DNO_FSTCP` (`SLIPD_FLAGS`, override to give
  slipd a file server): echo, discard, chargen, HTTP and 1200-byte pings then run side by side with 0 % ping loss.
Recovery: `gk.py cpu reset`, `load6502.py --no-release $(cat build/os_s8/gecko.load)`, `gk.py cpu release` (about 90 s).

### Ethernet + DDR3 + PCIe: cause found, 9 or more global clock buffers (2026-11-15, late)
The three-way combination is dead exactly when nextpnr uses **9 or more `DCCA` (global clock buffers)**; with 8 it runs. Evidence:
- Ethernet + PCIe (8 buffers, works) plus one dummy PLL-derived clock domain with a counter (`mini_soc.py --dummy-clk`, 11 buffers): dead (`build/mini_ep_dummy`).
- Ethernet + DDR3 + PCIe with the power-on-reset counter's clock removed (`--no-por`: `clk100` then feeds only the PLL and needs no global buffer) and no diagnostic clock nets (`--lean-leds`), **8 buffers: alive** (`build/mini3_lean`):
  UARTBone answers, `tools/ddr3_init.py` PASS (read leveling OK, memtests OK), Ethernet PHY 2 link up at 100 Mbit/s (in-band status 0xb), PCIe core present.
  My earlier `--no-por` test (`mini3_nopor`) was not clean: the diagnostic LED counters on `sys2x_i` added a buffer again (9).
- Which buffer is lost when the count exceeds 8 was not found: the bitstream's clock path of `sys` is identical in working and dead designs (CLKDIV_L0 -> LDCC4); it is the ninth buffer anywhere that kills `sys`
  (the failure always shows as `sys` dark, the PLL's own outputs run). Treat the limit as: at most 8 global clock nets for this SoC.
  The clocks: `sys`, `init`, `eth_rx`, and the PCIe SERDES/PHY clocks (`pcie_clk`, `pcie_pipe_clk`, `pcie_rx0_clk`, SERDES tx/rx out clocks); the CRG's `clk100` power-on-reset counter was the ninth.
- Rule: every new clock domain (e.g. Xosera's pixel clock!) costs a global buffer, so something else has to go for each one. The power-on reset counter is gone with `--no-por` (the PLL then starts without it; `rst_n` (GSRN) still resets it).
The full SoC target has the option: `geckos_versa.py --no-por ...` (builds `build/geckos_step9_nopor_s*` were started).

#### Why 8: nextpnr routes only 8 global clock lines (found in the nextpnr logs, 2026-11-16; the source was not read)
Comparing `build/geckos_step7_p2_s13/litex.log` (dead, 9 buffers) with `build/geckos_step9_nopor_s13/litex.log` (works, 8):
- "Promoting globals" promotes 9 nets in the dead design (`sys_clk`, the PCIe clocks, `eth_clocks1_rx`, `serdes_clkin_signal`, `crg_clkout1`, `clk100`) and reports `DCCA: 9/56`; nextpnr is happy.
- "Routing globals" then lists `using global 0` ... `using global 7` and **no more**: eight nets get a global line. In the dead design these are `clk100, crg_clkout1, pcie_rx_full_clk, serdes_clkin_signal, eth rx,
  pcie_rx0_clk, pcie_pipe_clk, pcie_clk`: **`sys_clk` (the CLKDIVF output, promoted first) is not in the list**, although its DCCA is placed and configured (`G_LDCC4CLKI <- G_JLCDIVX0` is in the config).
  In the working design `sys_clk` is `global 7`.
- The final config only uses the quadrant clock lines `G_{UL,UR,LL,LR}PCLK0..7` (never 8..15). So the tool has 8 global clock lines for the fabric, one per `global N`; the ninth buffer exists but has no line
  to the flip-flops, and nothing reports it. That is why `sys` is dark while the DCCA and the CLKDIVF path look identical to a working design.
- Consequence: the limit is **8 global clock nets that reach the fabric**, counted after promotion (check `Routing globals` in `litex.log`: it must list every net named under `Promoting globals`).
  A net is not promoted (and costs no line) if its fanout is small enough for ordinary routing; `clk100` feeding only the PLL needs none.
- **Resolved (2026-11-16): a nextpnr router limit, not the chip.** The ECP5 has 16 global lines (the Trellis database lets every slice/CIB clock mux select `G_HPBX00..15`). `ecp5/globals.cc` `route_globals()` splits them in two pools:
  nets that have a sink outside `is_clock_port()` (slice FF clock, `WCK`, DCUA, IOLOGIC; block RAM and the PLL are *not* in the list) may only use 0..7 (`fab_globals`); clock-only nets may use 0..15 but take the lowest free line.
  When `fab_globals` is empty the net is skipped (`continue`), and since it is marked `ECP5_IS_GLOBAL` router1 skips it too: no message, bitstream written, clock dead. Upstream: issue YosysHQ/nextpnr#1821 (our confirmation is in it), fix
  PR #1822 (clock-only nets from 8..15 first, fatal error instead of `continue`), older question #1165; not merged yet, `globals.cc` of the 2026-10-30 OSS CAD Suite equals master.
  **Tested:** nextpnr 9691ce8c + the PR diff, same netlist as the dead build (`geckos_step6_s11`, 9 nets): all nine routed (clock-only nets on 8..11, `sys_clk` on 4), loaded into the SRAM of the Versa: UARTBone and `ddr3_init.py` PASS (`sys` alive).
  The PR is on hardware-validated record in #1821/#1822. Build of the patched tool: libtrellis (prjtrellis, with `-DBUILD_PYTHON=ON`, database from the OSS CAD Suite) and `cmake -S nextpnr -DARCH=ecp5 -DTRELLIS_INSTALL_PREFIX=... -DTRELLIS_LIBDIR=...`; `git apply` the PR diff first.
  Until it is merged, a 9th fabric-type clock needs this patched nextpnr; with stock nextpnr stay at 8.
- **Guard:** `tools/check_globals.py <nextpnr log>` fails when a promoted net has no global line or when the DCCA count differs from the routed nets; `geckos_versa.py --build` runs it on `gateware/nextpnr.log` (nextpnr gets `--log nextpnr.log`) and aborts the build.
  `tests/test_check_globals.py` covers it (also against the real dead/working logs when `build/` has them).
  (nextpnr should fail instead of leaving a promoted net unrouted). A cheap guard for our builds: a post-build check that compares the two lists in `litex.log`.

### Ethernet 125 MHz timing: bottleneck and fix (2026-11-18)
The full SoC (`geckos_db_*`: Xosera, window, frame DMA, Ethernet) failed `eth_rx`/`eth_tx` (one net, `eth_clocks1_rx`, the PHY's receive clock is also the transmit clock) at 125 MHz on every seed: 102-113 MHz. Irrelevant at 100 Mbit/s (25 MHz clock), but the
constraint is for gigabit and an open timing failure hides real ones.

**Where the time goes.** On every seed the worst path is the transmit *ready* chain, not data: the ECP5 RGMII PHY's `sink.ready` is combinational (`link_1G | tx_enable & ~sdr_phase`), and the MAC's stages (gap, packet FIFO buffer, stride converter, CDC FIFO read side)
pass ready on combinationally, so it runs from the PHY's phase flip-flop through 8 LUT levels to the read pointer of the TX CDC FIFO (gray counter), then the FIFO memory and its output flip-flops: 9.8 ns against 8 ns, with a 1.5-2 ns route between the PHY side of the chip
(column 88) and the FIFO (column 51). With that cut, the next path is the RX side: CRC checker registers, the padding checker's `length + length_inc < 60` compare and the stride converter's input in one cycle (8.01 ns).

**Fix (`gateware/eth_pipe.py`, option `--eth-tx-buffer` of `geckos_versa.py` and `sim/sim_geckos.py`; the MAC code in `deps/liteeth` is not edited).** Three registered stages (`stream.Buffer` with registered valid and ready):
1. in front of the PHY's sink (`LiteEthPHYTxBuffered`, passes everything else through to the real PHY; it builds the inter-frame gap itself, *behind* the buffer on the PHY side, so the gap is not shortened by the words the buffer holds);
2. behind the TX CDC FIFO (`LiteEthMACCDC` replaced by a subclass for the `eth_tx` crossing only, reset with the FIFO);
3. behind the RX padding checker (`LiteEthMACPaddingChecker` replaced by a subclass).
Cost: a few dozen flip-flops. Both replacements are done by `install_registered_stages()` through the module attributes `LiteEthMACCore` looks its stages up with.

**Tests (2026-11-18).** `tests/test_eth_pipe.py` (Migen: the wrapper passes data and keeps the gap with a PHY that is ready every cycle or every second cycle; both replaced stages pass every word in order under random ready; the PHY is not a submodule of the wrapper),
`tests/test_eth_mac_stages.py` (the MAC core in loopback with LiteEth's PHY/MAC models, with and without store-and-forward and with a PHY that accepts every second cycle: 100 Mbit/s), the firmware network simulation `SIM_ETH_ARGS=--eth-tx-buffer RUN_NET_SIM=1 pytest tests/test_netfw_sim.py`
(and the same variable for `tests/test_netsim.py`). Status: the unit tests and the four MAC loopback configurations pass (the loopback harness once hung because the wrapper was not attached to the design, so its stages were not simulated: an
attribute of the design, like `self.eth_tx_pipe` in the SoC targets). **Not tested on the hardware yet** (no build was loaded).
**Open, independent of these stages:** `tests/test_netfw_sim.py` (boot firmware `net`/`ping`/`tftp` in Verilator) passes `net` and `ping`, but the `tftp` data frames arrive with only their first 21 payload bytes intact and zeros after them
(CRC mismatch; the same with and without `--eth-tx-buffer`; the same firmware fetched a 630,784 byte image with the right CRC on the hardware). Suspect: the simulation's NetPort/MAC for 558 byte frames, or the host side being too slow for the bridge
(`litex_server` drops the connection with "UART read timeout" while a frame is pushed byte by byte). Next: read `ethmac_sram_writer_length/errors` and the RX slot right after one injected 558 byte frame.

**Results** (`build/geckos_ep{1,2,3}_s*`, the same SoC as `geckos_db_s13` plus `--eth-tx-buffer`; eth = `eth_clocks1_rx`, required 125 MHz):
| stages | seeds: eth MHz | sys MHz (75 required) |
|---|---|---|
| none (`geckos_db_*`) | 102-113, all fail | 76.8-80.5, all pass |
| 1 (PHY side) | 13: 119.1, 5: 122.1, 1: 125.7 | 77.4, 76.6, 74.7 |
| 1+2 | 13: 124.9, 5: 124.1, 1: 133.0, 6: 129.9 | 73.8, 75.7, 76.7, 72.7 |
| 1+2+3 | 1: 138.0, 13: 129.2, 5: 143.5, 6: 143.8, 7: 150.9, 2: 138.7, 3: 156.6, 8: 153.8 (all 8 pass) | 72.1, 64.9, 69.3, 66.8, 76.2, 77.7, 68.8, 80.1 |
Seeds 2, 7 and 8 of the full configuration (`build/geckos_ep3_s{2,7,8}`) meet **every** clock; seed 7: eth 150.9, sys 76.2, pcie_clk 85.5, pcie_pipe 89.2, pcie_rx0 107.7, serdes 178.6, crg 86.6 MHz; so does `build/geckos_ep2_s1` (stages 1+2): eth 133.0, sys 76.65.
The eth path is fixed on every seed. `sys` is a separate, seed-dependent problem (the Wishbone crossbar's round-robin arbiter chain through the Ethernet slave decoder, 12 ns of routing in a 15 ns path on seed 13): it scatters 58-77 MHz from seed to seed, so a seed has to be picked (the project's usual way).

### Colorlight i9: losses at 1000 Mbit/s when the PHY is the 1000BASE-T slave (2026-12-17, fixed)
After some link-ups the board lost 60-100 % of the pings at 1000 Mbit/s (direct cable to a USB RTL8153 adapter), after others none.
The difference was the master/slave resolution of the 1000BASE-T autonegotiation, which is random between two single-port devices:
as **master** the B50612D never lost a frame (more than 20 link-ups), as **slave** it lost most of them every time, and its 1000BASE-T
status (register 10) showed the link partner's receiver as "not OK"; the PC's adapter counted no receive errors, the MAC no CRC or
preamble errors. Forcing slave reproduced the loss, forcing master removed it. Not the FPGA's RGMII timing (the PHY's RX skew on or
off and the FPGA delays were not the cause; the earlier guess "RGMII input timing" was wrong) and not GeckOS. Why the PHY's slave mode
fails on this board is not known (the FPGA transmits on the PHY's receive clock, as LiteEth's ECP5 RGMII does).

Fix: the boot firmware (`net_phy_setup()` in `firmware/boot/net.c`, called in `main` at the start of the boot section) sets register 9 bit 10 ("multiport
device") on the B50612D over MDIO and restarts the autonegotiation. A multiport device wins the master/slave resolution against a
single-port device (a PC) and still negotiates normally with a switch or a forced partner; forcing master (bits 12/11) would fail
against a partner that is forced to master too. The BIOS runs after every reset; the restart happens only when the bit is not set
yet, so a warm reboot keeps the link (power cycle: about 3 s of autonegotiation while the BIOS starts). `net_link_wait` also checks
the PHY's link bit (BMSR), because the speed detector reports 1000 Mbit/s for an unlinked B50612D. Checked on the i9 from the flash:
every boot master, 0 % loss over 30 pings and a telnet session, also when the link had come up as slave before the BIOS ran.
`tools/mdio.py --max-speed 100` is no longer needed.

Power-up (2026-12-20, fixed): after a power cycle the bit was not set. Called first in `main`, `net_phy_setup()` ran while the PHY
was still in reset (MDIO reads `ffff`), found no B50612D and did nothing; the warm reboots of the first check did not show it. It now
runs after the memory test (`timer_begin` first: `sdram_init` stops the timer) and waits up to 100 x 5 ms for PHY 0 to answer.
Test without a power cycle: hold `ethphy_crg_reset` (it drives the PHY's reset pin), reset the 6502 and release the PHY reset when
the console shows the boot section; the old BIOS left register 9 at `0200`, the new one sets `0600` (from the flash: master, 0 % loss,
telnet). Code size: a second constant for `delay_us` links a 32-bit multiply (103 bytes) and an out-of-line `net_phy_setup` costs
140 bytes, so it loops on `delay_us(20)` (as `spi.c`) and is `always_inline`.

The power cycle showed a second, older fault: the board did not boot by itself at all when nobody read the crossover UART. The BIOS
waited forever on `UART_TXFULL` (during the memory test) and on `UART_TXEMPTY` before it jumped to GeckOS, and in GeckOS `init`
blocked on its boot messages to the serial console (the serial driver does not block, but the stream filled), before it started the
`lsh` on video1 (the splash stayed) and slipd. Now the BIOS waits about 5 s for the first character to be taken, then drops its output
while the FIFO stays full (`putc_`, `tx_flush` in `firmware/boot/console.c`), and the serial driver (`ser_litex.a65`) drops what its
stream holds after 250 ticks (5 s) with the FIFO full; a host that drains the FIFO gets the output again. Checked from the flash with no
console reader: network after 18 s, master, 0 % loss; a console attached later works. `tools/bootlog.sh` attaches the console from
power-on (it waits for the serial port, starts its own litex_server on port 1235 and runs gkterm), for a recording of the whole boot.

### slipd blocked while a program owns the display (2026-12-17, fixed)
Telnet stopped while xoboing ran. slipd's output (a log line per TCP segment) went to video4. While a program owns Xosera
(`a:display`), the console holds all screen output back, so slipd's output stream filled, slipd waited on its next log line and
answered nothing until the program ended. init now gives slipd the null device as output on every build (`lx_lsh.a65`).
