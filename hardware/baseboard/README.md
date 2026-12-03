# GeckOmatic baseboard (KiCad 10)

A baseboard that turns a Colorlight i9 module (ECP5, SODIMM-200) into a 6502 computer: W65C02S/W65C816S socket, floppy interface, HDMI, microSD, two USB host ports, FT2232H for JTAG and console, three Pmod ports and the Muse Lab Ethernet header. Board: 4 layers, 180 x 110 mm.

- Spec and pin assignment: [`6502 Colorlight i9 Baseboard – Connection Overview.md`](6502%20Colorlight%20i9%20Baseboard%20%E2%80%93%20Connection%20Overview.md)
- Open the project with `geckomatic.kicad_pro` (KiCad 10). Project symbol and footprint libraries (`geckomatic.kicad_sym`, `geckomatic.pretty`) are found through the project's `sym-lib-table` / `fp-lib-table`.
- Geometry notes (socket, JTAG holes, module outline): [`notes/muse_socket_and_jtag_geometry.md`](notes/muse_socket_and_jtag_geometry.md)
- Vendor datasheets are not stored here: [`datasheets/README.md`](datasheets/README.md)

Status: schematic complete (ERC clean), PCB placed, planes drawn but not filled, not routed.
