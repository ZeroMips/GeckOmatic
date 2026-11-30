/*
 * VRAM and screen layout of the xoboing demo, shared by the asset generator (generate.c), the physics (physics.c) and the program (xoboing.c).
 *
 * The original demo (ZeroMips/zeromips-playground) spread its data over the whole 64K-word VRAM of a 128 KB Xosera (tile definitions at $C000). The Versa
 * SoC has 32K words (64 KB, 32 DP16KD instead of 64: docs/measurements.md), VRAM addresses from $8000 up alias into the lower half, so everything is packed
 * below $8000. In words:
 *   $0000  ball tile definitions   1024 tiles x 16 words = 16384  (the tile base field of XR_PB_TILE_CTRL needs a 1K-word boundary)
 *   $4000  playfield A bitmap        40 words x 240 lines =  9600  (1 bpp, attribute in the high byte, 320x240 shown doubled)
 *   $6580  playfield B tile map      80 words x 62 rows   =  4960  (62 = 60 + 2 rows for fine scrolling)
 *   $78E0  blank tile row            32 words (the blitter repeats it for all 32 rows: BLIT_MOD_A = -32, set by the copper around that blit; the original kept 1024 zero words)
 *   $7900  ball tile map             32 x 32 words        =  1024  -> ends at $7D00, 768 words free
 */
#ifndef XOBOING_LAYOUT_H
#define XOBOING_LAYOUT_H

#define VRAM_TILEDEFS    0x0000
#define VRAM_BASE_A      0x4000
#define VRAM_BASE_B      0x6580
#define VRAM_BASE_BLANK  0x78E0
#define VRAM_BASE_BALL   0x7900

#endif
