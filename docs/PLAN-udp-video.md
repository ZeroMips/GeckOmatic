# Plan: UDP video stream straight from the FPGA

Status (2026-11-24): works on the Colorlight i9 at 100 % of 60 fps in full mode (see "Progress" at the end); the Versa, the firmware command and a GUI viewer are still open. Decided with the user: a gigabit switch port and cable are available; the streamer gets its own MAC and IP; the receiver is a Linux PC;
native 12-bit colour is fine (an RTP/RFC 4175 mode for ffplay/VLC can follow). Related: `docs/NETWORKING.md` (Ethernet hardware, the 125 MHz timing fix), `docs/measurements.md`
(resources, timing), `gateware/scanout_capture.py`, `host/geckos-view` (the PCIe/WebSocket live view that this does not replace).

## Goal
Send the Xosera screen (640x480, 0x0RGB, 60 Hz) as UDP packets from the Versa's own Ethernet port, with no host in between: the Futro (or any PC on the LAN) only receives.
Packet loss is tolerated; there are no retransmissions.

## What the repo already has
- `ScanoutCapture` takes the final pixel stream of Xosera (`init` domain) through an async FIFO into `sys` and writes DDR3 buffers for the frame DMA. A second consumer of the stream
  behind that FIFO costs no DDR3 bandwidth and no new clock domain (3 of the 8 routable global clock lines are free).
- `LiteEthUDPIPCore(interface="hybrid")` builds a `LiteEthMAC` in hybrid mode with `hw_mac = mac_address`: frames to that MAC address go to the hardware path (ARP, IP, UDP crossbar), all other
  unicast frames to the CPU's Wishbone slots; broadcast and multicast go to both. The CPU stack (boot firmware `net.c`, GeckOS `a:eth0`) keeps working unchanged under its own MAC.
- The 125 MHz `eth` timing is closed (`--eth-tx-buffer`, docs/NETWORKING.md), so the gigabit datapath is no longer blocked by timing.

## Architecture
```
Xosera pixels (init) -> async FIFO (sys) -+-> ScanoutCapture -> DDR3 frame buffers (unchanged)
                                          +-> UdpVideo snoop -> line buffer -> hash/dirty table -> packet builder -> LiteEthUDPIPCore UDP port
                                                                                                                     |
                                              CPU Wishbone slots (net.c, GeckOS) <-- hybrid MAC --- PHY <-----------+
```
- **Identity.** The streamer is a second host on the LAN: MAC `02:47:45:43:4b:31`, IP `192.168.109.65` (CSRs, build-time defaults). The CPU stack stays at MAC `...:30`, IP `.64`. The IP core answers ARP
  for `.65` only and has ICMP off (`with_icmp=False`). The destination IP and port are CSRs; ARP resolution of the destination is automatic (one table entry), or use a multicast address
  (MAC `01:00:5e:...`, no ARP; switches without IGMP snooping flood it, so unicast is the default).
- **Snoop.** `gateware/udp_video.py` watches the stream behind the capture FIFO (valid/data/frame/line markers). It never applies back-pressure: if its line buffer is full when a line completes
  the line is dropped and counted (`lines_dropped`). The capture and the frame DMA are not affected.
- **Line buffer.** Two buffers of one line each (640 pixels packed to 960 bytes: 2 pixels = 3 bytes), one filling while the other is sent.
- **Dirty lines.** A 32-bit CRC of every line is compared with the hash the same line had in the previous frame (480 entries, about 1 DP16KD). Only changed lines are sent, plus a full refresh so that each
  line is sent at least every `refresh_frames` frames. A lost packet therefore heals at the next refresh, and a static screen costs almost no bandwidth.
- **Modes.** `dirty` (default), `full` (every line every frame: 480 packets/frame, 28.8k packets/s, about 29.8 MB/s = 238 Mbit/s on the wire; needs the gigabit link), and later `rtp` (RFC 4175 raw video:
  8 bit per component by nibble replication, whole frames, marker bit; gigabit only).
- **Pacing.** A programmable gap (sys clocks) between packets spreads a frame over the frame time instead of bursting it into the switch.

## Packet format (version 1, big endian)
UDP payload = 8 byte header + 960 byte line (968 bytes; 1014 bytes on the wire with headers and FCS):

| offset | size | field |
|---|---|---|
| 0 | 2 | magic `0x4756` ("GV") |
| 2 | 1 | flags: bit 0 last line of the frame, bit 1 refresh line (sent although unchanged), bit 7 announce packet |
| 3 | 1 | pixel format: 0 = RGB444 packed, 2 pixels in 3 bytes (`R0G0 B0R1 G1B1`) |
| 4 | 2 | frame number (wraps) |
| 6 | 2 | line number 0-479 |
| 8 | 960 | the line |

An announce packet (flags bit 7, once per second, payload: width u16, height u16, fps u8, format u8, refresh_frames u16, mode u8) lets a receiver start without configuration.
At 100 Mbit/s (12.5 MB/s) `full` mode fits only about 25 frames/s; `dirty` mode is the 100 Mbit choice.

## CSRs (`udpvid_*`, one CSR page)
`control` (enable, mode, send announce), `dst_ip`, `dst_port`, `src_port`, `src_mac_hi/lo`, `src_ip` (read at build, writable), `gap`, `refresh_frames`,
and read-only counters: `frames`, `lines_sent`, `lines_dropped`, `packets`, `bytes`, `status` (link, arp resolved). The boot firmware gets a `stream <ip> <port> [mode]` command (like `server`/`netboot`
in `firmware/boot/net.c`); the host service can set the same CSRs over PCIe.

## Receiver (Linux PC)
Phase 1: `tools/udpview.py` (numpy + SDL2 or OpenCV): keeps a persistent frame buffer, updates lines as packets arrive, presents when the last-line flag arrives or on a timer, shows loss and refresh
statistics. A reference reassembler (`tools/udpvideo.py`: parse, unpack the 12-bit line, apply to a frame buffer) is shared with the simulation tests. Phase 2 (optional): a Rust receiver
in `host/geckos-view` (`recvmmsg`, about 29k packets/s) and an SDP file for the `rtp` mode.

## Tests
1. **Unit (Migen, seconds):** the line buffer and drop rule, the CRC and dirty table (changed/unchanged/refresh), the packet builder against the Python reference byte for byte, pacing.
2. **Simulation (Verilator, `sim/sim_geckos.py --with-ethernet --with-xosera`):** the NetPort captures the frames; the reassembled image must equal the existing frame dump (`--dump-frames`) in `full` mode and
   for the changed lines in `dirty` mode; with injected loss the next refresh repairs the picture. The CPU path (ARP/ping to `.64`, `tftp`) must still work in the same run (hybrid MAC).
3. **Receiver:** property tests with reordering, duplicates, loss, a late frame, a wrapped frame number, garbage packets (fuzz the parser).
4. **Build:** resources, timing (all clocks, seed hunt for `sys`), `tools/check_globals.py`.
5. **Hardware:** see milestones.

## Milestones
1. **Gigabit check, no streaming (hardware, needs the user):** put the Versa on a gigabit switch port and cable; boot the firmware, `net` should show `1000 Mbit/s`, `ping` and `tftp` must pass.
   The RGMII 1 Gbit path has never run on the hardware (the link was always 100 Mbit): this decides whether `full` mode can work at all. Also a build with `--eth-tx-buffer` (`build/geckos_ep3_s7`, `s2`, `s8`
   meet all clocks) is the one to test, since it is also the first hardware test of the registered stages.
2. **Spec and reference code:** `tools/udpvideo.py` (pack/unpack, reassembler) with tests; freeze the packet format.
3. **Gateware:** `gateware/udp_video.py` + unit tests; hybrid-MAC integration in `geckos_versa.py` (`--with-udp-video`, replacing the plain `add_ethernet`) and `sim/sim_geckos.py`; the simulation test above.
4. **Build and timing:** seeds until every clock passes; measure LUT/BRAM (target: at most 5 DP16KD more, about 2.5k LUT4 more).
5. **Hardware, 100 Mbit then 1 Gbit:** `dirty` mode first (needs no gigabit), then `full`; loss, packet rate, receiver CPU; run with xoboing for 10 minutes.
6. **Control and docs:** firmware `stream` command, docs/NETWORKING.md, measurements, receiver README. Then optionally the `rtp` mode and the Rust receiver.

## Risks and open points
- **BRAM:** 97 of 108 DP16KD are used. The streamer needs about 3-5; the MAC's slot RAM can be trimmed if needed (`ntxslots`).
- **MAC data width:** `add_ethernet` runs the MAC core at 32 bit (`dw=32`); `LiteEthUDPIPCore` defaults to `dw=8`. Which one the hybrid build uses has to be settled in simulation (the registered stages of
  `eth_pipe.py` apply to both, the loopback test covers 8 bit only: extend it).
- **`sys` timing** is already thin and seed-dependent; the snoop is simple logic but adds fan-out on the pixel path.
- **ARP and multicast:** broadcast ARP requests for the CPU's `.64` also reach the IP core (it ignores them). Gratuitous behaviour of the second IP on the LAN (switch port security, DHCP reservations) is the
  user's network: use a static address.
- **Security:** the streamer sends only to the configured destination and accepts no control traffic; changing the destination needs CSR access (UARTBone, PCIe, the 6502).
- **Bandwidth:** `full` mode is 238 Mbit/s of the gigabit link; the same cable carries GeckOS networking.

## Progress
- **Gigabit on the i9 is verified** (milestone 1 for that board): link 1000 Mbit full duplex with a USB RTL8153 adapter, the RGMII receive path clean for 1,800 random frames up to 1400 bytes, netboot at gigabit (docs/COLORLIGHT-I9.md). The Versa has never run gigabit.
- **Reference and tests (done):** `tools/udpvideo.py` (packing, header, announce, the CRC-32 line hash, `Reassembler` with late/duplicate/wrapped-frame handling) with `tests/test_udpvideo.py` (17 tests, garbage never raises). The packet format is frozen as written above, except that the announce
  payload is: width u16, height u16, fps u8, format u8, refresh_log2 u8, mode u8, spare u16 (10 bytes).
- **Gateware (done, simulated):** `gateware/udp_video.py` (`UdpVideo`: pixel-domain snoop with sof/eol marks, async FIFO, pair packing into a two-bank line memory, CRC-32 on the way, hash table, dirty/full/refresh decision, drop when the transmitter is busy, 1 byte per clock transmitter, pacing gap,
  announce once a second, CSRs `udpvid_*`: control, dst_ip, dst_port, src_port, gap, refresh, height, status, frames, lines_sent, lines_dropped, packets, bytes; output is a LiteEth UDP user port source). `tests/test_udp_video.py` (8 tests, about 70 s): full mode, dirty mode with the refresh
  schedule `(frame + line) mod 2**refresh_log2`, dropped lines are sent again, announce, pacing, back pressure from the sink, the CRC step against zlib; every packet is compared byte for byte with the reference.
- **Integration on the i9 (done):** `geckos_colorlight.py --with-udp-video` (needs `--with-ethernet --with-xosera`): LiteEth's hybrid UDP/IP core on the one PHY (`add_udp_video_core`): own MAC `02:47:45:43:4b:31`, IP `192.168.109.65` (`--udp-video-ip`), no ICMP, the CPU's MAC and
  slots as before (`ethmac` CSRs unchanged), padding/CRC/preamble in sys at 32 bit. CSR page `udpvid` 21. `tools/udpvid.py` configures it through `litex_server`, `tools/udpview.py` receives (stats per second, live page on `--serve PORT`, PNG), tests `tests/test_udpview.py`.
- **Findings on the board (2026-11-24, build `i9z_s1`: `sys` 58.4 MHz, `eth_rx` 131.4 MHz, 90 of 108 DP16KD, 18.5k LUT4):**
  - **dirty mode** (xoboing): 5,700 lines/s, 44 Mbit/s, the picture is intact; **full mode: 59-60 fps, 28,600 lines/s, 221 Mbit/s of UDP payload, 0 bad, 0 late, 0 dropped lines**; the FPGA's packet counter and the laptop NIC's receive counter agree (289,771 sent, 289,852 received in 10 s).
  - **The user port must be 32 bit.** An 8 bit port delivers 50 MB/s at 50 MHz, below the gigabit PHY's 125 MB/s; the transmit stream then runs dry in the middle of a frame and the PHY pins show 1.4 million bursts of 4 bytes per second (wire counters, `--eth-diag`) and nothing arrives. LiteEth's store-and-forward
    option fixes that too but its TX packet FIFO (BRAM clock-to-out 5.8 ns) and the RX drop FIFO miss the 125 MHz `eth_rx` timing (99 MHz). So the module sends 32 bit words, one per clock (200 MB/s).
  - **Lane order is the core's endianness.** The hybrid core takes the CPU's (little): the first byte of a packet is in the low lane of the 32 bit word. `UdpVideo(endianness=...)`, both orders are tested.
  - The announce payload is 12 bytes (spare u32) so that every packet is whole words.
  - The viewer's "fps" counts last-line packets, which dirty mode sends only when line 479 changes or is due: read the lines/s in dirty mode.
  - Not every seed meets `eth_rx`: build seeds and keep the ones that pass (seed 1 passed, seed 3 did not in the last round).
- **SDL viewer (done):** `tools/udpview_sdl.py` (Python standard library + ctypes + libSDL2, no pygame): resizable window at the monitor's refresh rate, nearest-neighbour scaling, title with lines/s, Mbit/s and bad/late counts; keys Esc/q quit, f fullscreen, i statistics overlay, s screen.png, space pause. The overlay (a built-in VGA 8x16 font, drawn once a second into a box that is copied into every picture) shows frames/s, lines/s, payload Mbit/s, packets/s, the lines lost per frame in full mode (`Reassembler.stats["missing_lines"]`), totals of bad/late/lost, and what the announce packet says. 29,000 lines/s received without loss; `tests/test_udpview_sdl.py` (conversion against the reference, window code with SDL's dummy driver).
- **geckos-view (done):** `host/geckos-view --udp-video 0.0.0.0:5004` shows the stream in its live view and REST API without a card (`src/udpvideo.rs`: receiver, reassembler, publisher at 60 Hz in the existing `z16` WebSocket format, `GET /api/udp` counters, `Source::Udp`; `tests/udpvideo.rs`, golden test against the Python reference). On the board: about 55 frames/s to a WebSocket client, 16 KB per frame for the Boing demo.
- **Not done:** the Versa target, the firmware `stream` command (the host tool sets the CSRs), the `rtp` mode, a Rust receiver (the SDL viewer covers a native window), the HDMI output and the stream together on one build, a long run with loss measurements over a switch, the simulation through `sim/sim_geckos.py`.
