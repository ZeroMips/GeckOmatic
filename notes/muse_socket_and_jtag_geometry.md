# Muse Lab i5/i9 ext board: SODIMM pad pattern and JTAG holes

Source: vector PCB drawing inside `datasheets/Muse-Lab_i5-i9-extboard_schematic.pdf` (no Gerbers published; wuxx repo has only PDFs and photos).
The PDF is a scaled print: pad pitch 2.2943 pt = 0.6 mm -> 3.8238 pt/mm. Hole pitch then measures 2.54 mm (cross-check OK).
Photo/pinout image: `datasheets/Muse-Lab_i9-v7.2-extboard-pinout.png`.

## SODIMM footprint on the Muse board
- 200 pads, rectangular 0.35 x 2.00 mm, 0.6 mm pitch, in two rows of 100.
- Row centres 8.19 mm apart; the two rows are staggered by 0.30 mm.
- Key gap sits after the 21st pad counted from the right end (between pins 41 and 43), so pin 1 is at the RIGHT end in the drawing.

## JTAG holes (TCK, TMS, TDI, TDO, left to right in the drawing)
- 4 round holes, 2.54 mm pitch, in a row parallel to the pad rows.
- Row centre-line is 29.10 mm from the nearer pad-row centre line and 37.30 mm from the farther one, on the side the module body covers.
- Measured from the pad nearest pin 1 (end of the nearer row): TDO 7.31 mm, TDI 9.85 mm, TMS 12.39 mm, TCK 14.93 mm.
- Hole/pad diameter is not in the drawing (dots only); the photo shows ordinary plated holes. Use 1.0 mm drill / 1.7 mm pad.
- On the module the four pads are near the module edge; the baseboard holes sit beyond the module edge, so the link is a short wire. Position tolerance is not critical.

## TE 1612618-4 footprint (installed 2026-11-30)
- Files: `geckomatic.pretty/TE_1612618-4.kicad_mod` (SnapEDA download, text positions tidied, 3D model reference added), STEP in `3dmodels/TE_1612618-4.step`, original download in `datasheets/1612618-4.zip`.
- Checked against the Muse measurements: 200 pads 0.35 x 2.00 mm, 0.6 mm pitch, rows at y = +4.1 (odd pads) and y = -4.1 (even pads) = 8.2 mm apart, 0.3 mm stagger. Matches.
- Footprint origin is the socket centre. Pad 1 is at x = -31.65 (left). Module extends toward -y (body outline reaches y = -21.5). Two NPTH locating holes at x = -33.4 (1.6 mm) and x = +33.4 (1.1 mm). Two large mechanical pads SH1/SH2 (4.0 x 6.8 mm) at x = +/-37.0, y = -11.3: not in the schematic symbol, so assign them to GND on the PCB.
- Muse drawing is this orientation rotated 180 degrees (pin 1 right, module down).
- JTAG footprint `geckomatic:JTAG_Pads_1x4_P2.54mm` (pad 4 = TDO at origin, then TDI, TMS, TCK at +2.54 mm steps). Place its origin at socket-footprint coordinates x = -24.04 mm, y = -33.20 mm (pad row parallel to the socket, TDO nearest pin 1). Short wires link to the module pads.
- 3D model orientation/offset not yet checked.
