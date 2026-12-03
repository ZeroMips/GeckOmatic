# Datasheets used for the baseboard (not stored in this repository)

The vendor files below were used while designing the board and are referenced from `notes/` and the design. They are not committed (redistribution is up to the vendors); download them again if needed and drop them in this folder, everything here except this file is ignored by git.

| File used | What | Where to get it |
|---|---|---|
| `i9SpecificationV1.4.1.pdf` | Colorlight i9 specification: module size 67.6 x 35.5 x 4.2 mm, SODIMM pin definition | Colorlight, www.colorlightinside.com |
| `1612618-4_TE_Connectivity.pdf` | TE Connectivity drawing of the DDR1/DDR2 SODIMM socket 1612618-4 (9.2 mm height): pad pattern, card centre 7.3 mm above the board | TE Connectivity, part number 1612618-4 |
| `1612618-4.zip`, `1612618-4.STEP` | SnapEDA symbol/footprint/3D model of the same socket (the footprint is in `../geckomatic.pretty`, one STEP copy in `../3dmodels`) | SnapEDA, search 1612618-4 |
| `Muse-Lab_i5-i9-extboard_schematic.pdf`, `Muse-Lab_i9-v7.2-extboard-pinout.png` | Muse Lab i5/i9 extension board: P1 Ethernet header pinout, JTAG holes, pinout | `wuxx/Colorlight-FPGA-Projects` on GitHub (i5/i9 extension board) |
| `TI_TPD12S016.pdf` | TPD12S016 HDMI ESD/level shifter datasheet | Texas Instruments |
| `WCH_CH224K_ENG.pdf` | CH224K USB PD sink controller datasheet | WCH |
| pogo pin datasheets | ZY (Shenzhen Xintan, www.xyzpogopin.com) 8.5 mm single pin, free height 8.5 mm, working height 6.8 mm (the JTAG contacts, see `notes/`) | ZY |
