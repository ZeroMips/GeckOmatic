/*
 * Xoboing, the Boing ball demo for Xosera: C port (llvm-mos) of xoboing.s of ZeroMips/zeromips-playground (commit 40ce4a0), itself based on the
 * xoboing demo by 0xTJ and the Xosera version of it by Xark. The original assembly is in orig/.
 *
 * The program drives Xosera through its host registers: 16 registers of 16 bit, register n at XOSERA_BASE + 2n (high byte, even) and
 * + 2n + 1 (low byte, odd); the low byte write commits. The register layout is that of Xosera bbae403 (third_party/xosera).
 *
 * Differences to the original (see README.md): the compact VRAM layout (layout.h), the blank-row trick in the copper list (generate.c), and
 *  - XR_PA_LINE_LEN / XR_PB_LINE_LEN are XR registers: the original wrote them through XM_* register numbers $13/$1B, which on its bus
 *    aliased onto XM_RD_ADDR/XM_WR_ADDR and left the line lengths at their reset value;
 *  - the scroll value for the copper goes to copper word $03 (the data of instruction 1, which the copper copies to PB_HV_SCROLL); the original
 *    wrote it to $11, an unused word.
 */
#include <stdint.h>

#include "layout.h"
#ifdef GECKOS
#include "gk.h"
#endif

#ifndef XOSERA_BASE
#define XOSERA_BASE 0xEFA0           /* device port of the 6502 bridge (gateware/xosera_host.py) */
#endif

/* Host registers (XM_*) */
#define XM_XR_ADDR   0
#define XM_XR_DATA   1
#define XM_RD_INCR   2
#define XM_RD_ADDR   3
#define XM_WR_INCR   4
#define XM_WR_ADDR   5
#define XM_DATA      6
#define XM_SYS_CTRL  8

/* XR registers and memories */
#define XR_VID_CTRL      0x00
#define XR_COPP_CTRL     0x01
#define XR_SCANLINE      0x08
#define XR_PA_GFX_CTRL   0x10
#define XR_PA_DISP_ADDR  0x12
#define XR_PA_LINE_LEN   0x13
#define XR_PB_GFX_CTRL   0x18
#define XR_PB_TILE_CTRL  0x19
#define XR_PB_DISP_ADDR  0x1A
#define XR_PB_LINE_LEN   0x1B
#define XR_COLOR_A_ADDR  0x8000
#define XR_COLOR_B_ADDR  0x8100
#define XR_COPPER_ADDR   0xC000

#define GFX_BM           (1 << 6)
#define GFX_BPP_1        (0 << 4)
#define GFX_BPP_4        (1 << 4)
#define GFX_HX_2         (1 << 2)
#define GFX_VX_2         (1 << 0)
#define TILE_MAP_IN_VRAM (0 << 9)
#define TILE_DEF_IN_VRAM (1 << 8)
#define TILE_HEIGHT_8    7

#define WIDTH_WORDS_A    40          /* 320 pixels / 8 per word */
#define WIDTH_WORDS_B    80          /* 640 pixels / 8 per tile */
#define HEIGHT_WORDS_B   60
#define BALL_TILES       32          /* the ball is 256 x 256 pixels = 32 x 32 tiles */

#define XM_HI(r)  (*(volatile uint8_t *)(XOSERA_BASE + 2 * (r)))
#define XM_LO(r)  (*(volatile uint8_t *)(XOSERA_BASE + 2 * (r) + 1))

static void xm_set(uint8_t r, uint16_t v)       /* write a 16-bit register: high byte first, the low byte commits */
{
    XM_HI(r) = (uint8_t)(v >> 8);
    XM_LO(r) = (uint8_t)v;
}

static void xr_set(uint16_t addr, uint16_t v)
{
    xm_set(XM_XR_ADDR, addr);
    xm_set(XM_XR_DATA, v);
}

/* Assets (assets.c, generated: run length encoded) and the physics (physics.c). */
extern const uint8_t bg_bitmap[], ball_tiles[], palettes[], copperlist[];
extern int dst, scroll, gfxctrl;
void init_physics(void);
void do_physics(void);

/* Run length decoder (the encoding of rlepack.c, based on code by Per Olofsson): a byte equal to the one before is followed by a count of
 * further copies, a count of 0 ends the stream. `store` says where a decoded byte goes. */
enum { ST_DATA_LO, ST_DATA_WORDS, ST_XR_WORDS };

static uint8_t word_hi;                     /* the next byte of a word stream is the high byte */

static void rle_store(uint8_t mode, uint8_t b)
{
    switch (mode) {
    case ST_DATA_LO:                        /* VRAM word: the low byte only, the high byte stays what it was (the bitmap attribute) */
        XM_LO(XM_DATA) = b;
        break;
    case ST_DATA_WORDS:                     /* VRAM word, big endian pairs */
    case ST_XR_WORDS: {                     /* XR memory word, big endian pairs */
        uint8_t r = (mode == ST_DATA_WORDS) ? XM_DATA : XM_XR_DATA;
        if (word_hi) XM_HI(r) = b; else XM_LO(r) = b;
        word_hi = !word_hi;
        break;
    }
    }
}

static void rle_unpack(const uint8_t *src, uint8_t mode)
{
    uint8_t last, b, n;
    word_hi = 1;
    last = *src++;
    rle_store(mode, last);
    for (;;) {
        b = *src++;
        if (b != last) {
            last = b;
            rle_store(mode, b);
            continue;
        }
        n = *src++;
        if (n == 0)
            return;
        do rle_store(mode, last); while (--n);
    }
}

/* Fills a tile map: `rows` rows of `cols` words, the first row at `row_base` and each next row `line_len` words further, tile numbers
 * counting up by `incval` (the count carries on across rows). */
static void vram_fill_tiled(uint16_t row_base, uint8_t cols, uint8_t rows, uint8_t line_len, uint16_t tile, uint8_t incval)
{
    uint8_t x;
    do {
        xm_set(XM_WR_ADDR, row_base);
        row_base += line_len;
        x = cols;
        do {
            xm_set(XM_DATA, tile);
            tile += incval;
        } while (--x);
    } while (--rows);
}

/* The vertical blank flag is bit 15 of XR_SCANLINE. */
static uint8_t in_vblank(void)
{
    xm_set(XM_XR_ADDR, XR_SCANLINE);
    return XM_HI(XM_XR_DATA) & 0x80;
}

#ifdef GECKOS
static uint8_t frame_signals;                   /* a:display sends a signal per frame (gk_frame_start worked): sleep instead of polling */
#endif

static void wait_frames(uint8_t n)
{
#ifdef GECKOS
    if (frame_signals) {
        gk_wait_frames(n);                      /* the task sleeps: the CPU is free for the other tasks (slipd, the shells) */
        return;
    }
#endif
    do {
        while (in_vblank()) ;
        while (!in_vblank()) ;
    } while (--n);
}

static void setup(void)
{
    xr_set(XR_VID_CTRL, 0x0000);

    /* playfield A: 1 bpp bitmap with attribute, shown 2x wide and 2x high */
    xr_set(XR_PA_GFX_CTRL, GFX_BM | GFX_BPP_1 | GFX_HX_2 | GFX_VX_2);
    xr_set(XR_PA_DISP_ADDR, VRAM_BASE_A);
    xr_set(XR_PA_LINE_LEN, WIDTH_WORDS_A);

    /* playfield B: 4 bpp tiles, 8 lines high, map and definitions in VRAM */
    xr_set(XR_PB_GFX_CTRL, GFX_BPP_4);
    xr_set(XR_PB_TILE_CTRL, VRAM_TILEDEFS | TILE_MAP_IN_VRAM | TILE_DEF_IN_VRAM | TILE_HEIGHT_8);
    xr_set(XR_PB_DISP_ADDR, VRAM_BASE_B);
    xr_set(XR_PB_LINE_LEN, WIDTH_WORDS_B);

    /* playfield A colours */
    xr_set(XR_COLOR_A_ADDR + 0, 0x0BBB);    /* grey */
    xr_set(XR_COLOR_A_ADDR + 1, 0x0B0B);    /* purple */

    /* background: the low byte of each word from the stream, the high byte (the attribute: colours 0 and 1) is $01 */
    xm_set(XM_WR_INCR, 1);
    xm_set(XM_WR_ADDR, VRAM_BASE_A);
    XM_HI(XM_DATA) = 0x01;
    rle_unpack(bg_bitmap, ST_DATA_LO);

    /* ball tile definitions */
    xm_set(XM_WR_ADDR, VRAM_TILEDEFS);
    rle_unpack(ball_tiles, ST_DATA_WORDS);

    /* playfield B palettes (14 x 16 words) and the copper program */
    xm_set(XM_XR_ADDR, XR_COLOR_B_ADDR);
    rle_unpack(palettes, ST_XR_WORDS);
    xm_set(XM_XR_ADDR, XR_COPPER_ADDR);
    rle_unpack(copperlist, ST_XR_WORDS);

    /* tile maps: playfield B (two extra rows for fine scrolling), the blank row, the ball (tiles 0 .. 1023) */
    vram_fill_tiled(VRAM_BASE_B,     WIDTH_WORDS_B, HEIGHT_WORDS_B + 2, WIDTH_WORDS_B, 0, 0);
    vram_fill_tiled(VRAM_BASE_BLANK, BALL_TILES,    1,                  BALL_TILES,    0, 0);
    vram_fill_tiled(VRAM_BASE_BALL,  BALL_TILES,    BALL_TILES,         BALL_TILES,    0, 1);

    init_physics();
    xr_set(XR_COPPER_ADDR + 5, GFX_BPP_4);          /* initial palette selection (the data of copper instruction 2) */
}

/* one step: the physics every second frame, its results go into the copper program, which draws the ball during the vertical blank */
static void step(void)
{
    do_physics();
    xr_set(XR_COPPER_ADDR + 0x01, dst);             /* copper instruction 0: where the ball goes in the map */
    xr_set(XR_COPPER_ADDR + 0x03, scroll);          /* instruction 1: fine scroll */
    xr_set(XR_COPPER_ADDR + 0x05, gfxctrl);         /* instruction 2: palette rotation */
    xr_set(XR_COPP_CTRL, 1 << 15);                  /* (re)start the copper */
    wait_frames(2);
}

#ifndef GECKOS
int main(void)
{
    setup();
    for (;;)
        step();
}

/* NMI and IRQ are not used (the vectors of xoboing.ld point here). */
__attribute__((interrupt_norecurse)) void isr(void)
{
}

#else
/*
 * GeckOS program (Makefile target `gk`, tools/gkcc.py): `xoboing [frames] [-c] [-n] [-p] [-b]`
 *   runs until a key is pressed on its standard input (or for `frames` steps of two frames); claims Xosera from the console
 *   through the device a:display (os/arch/litex/devices/disp_xosera.a65), saves the console's text pages (VRAM $0000-$3FFF,
 *   screen n at $n000, 80x30 words) before and puts them back afterwards, then tells the console so ("K").
 *   -c  prints checksums of the tile definitions and the bitmap as read back from VRAM (the simulation test)
 *   -n  does not save the text pages (the console clears its screens when the claim ends)
 *   -p  waits for the frames by polling XR_SCANLINE (the CPU stays busy) instead of sleeping on the display's frame signals
 *       (gk_wait_frames; the polling is also the fallback when a:display has no frame signals: gateware without XOSERA_IRQ)
 *   -b  background (`xoboing -b &`): never reads its standard input. lsh gives a background program the shell's own input, so
 *       without -b xoboing takes keys typed for the shell or the foreground program (ged) and ends on the first one. Ends with
 *       `kill <pid>` (lib6502 closes a:display) or after `frames` steps. (`<a:nuldev` does not help: the null device cannot be read.)
 * ^C ends it too (lib6502 closes a:display, the console takes Xosera back and clears its screens).
 */
#define TEXT_PAGES 4
#define TEXT_WORDS (80 * 30)

static uint8_t text_save[TEXT_PAGES][TEXT_WORDS][2];

static void text_pages(uint8_t restore)
{
    uint8_t p;
    uint16_t i;
    xm_set(XM_RD_INCR, 1);
    xm_set(XM_WR_INCR, 1);
    for (p = 0; p < TEXT_PAGES; p++) {
        uint16_t a = (uint16_t)p << 12;
        uint8_t (*w)[2] = text_save[p];
        if (restore) {
            xm_set(XM_WR_ADDR, a);
            for (i = 0; i < TEXT_WORDS; i++, w++) {
                XM_HI(XM_DATA) = (*w)[0];
                XM_LO(XM_DATA) = (*w)[1];
            }
        } else {
            xm_set(XM_RD_ADDR, a);
            for (i = 0; i < TEXT_WORDS; i++, w++) {
                (*w)[0] = XM_HI(XM_DATA);
                (*w)[1] = XM_LO(XM_DATA);
            }
        }
    }
}

static uint16_t vram_sum(uint16_t addr, uint16_t words)       /* rotate left by one, xor the word */
{
    uint16_t s = 0;
    xm_set(XM_RD_INCR, 1);
    xm_set(XM_RD_ADDR, addr);
    do {
        uint16_t w = (uint16_t)XM_HI(XM_DATA) << 8;
        w |= XM_LO(XM_DATA);
        s = (uint16_t)((s << 1) | (s >> 15)) ^ w;
    } while (--words);
    return s;
}

static void put_str(const char *t)
{
    while (*t)
        gk_putc(GK_STDOUT, *t++);
}

static void put_hex(uint16_t v)
{
    uint8_t i;
    for (i = 0; i < 4; i++, v <<= 4)
        gk_putc(GK_STDOUT, "0123456789abcdef"[v >> 12]);
}

static uint16_t parse_num(const char *t)
{
    uint16_t n = 0;
    while (*t >= '0' && *t <= '9')
        n = n * 10 + (uint16_t)(*t++ - '0');
    return n;
}

int main(int argc, char **argv)
{
    uint16_t frames = 0;
    uint8_t sums = 0, save = 1, poll = 0, bg = 0;
    int fd, i;

    for (i = 1; i < argc; i++) {
        if (argv[i][0] == '-' && argv[i][1] == 'c')
            sums = 1;
        else if (argv[i][0] == '-' && argv[i][1] == 'n')
            save = 0;
        else if (argv[i][0] == '-' && argv[i][1] == 'p')
            poll = 1;
        else if (argv[i][0] == '-' && argv[i][1] == 'b')
            bg = 1;
        else
            frames = parse_num(argv[i]);
    }
    fd = gk_open("a:display", GK_OPEN_WR);
    if (fd < 0) {
        put_str("xoboing: a:display is busy or missing\r\n");
        return 1;
    }
    frame_signals = !poll && gk_frame_start(fd) == 0;
    if (save)
        text_pages(0);
    setup();
    for (;;) {
        step();
        if (frames && !--frames)
            break;
        if (bg)
            continue;
        int key = gk_getc_nb(GK_STDIN);
        /* NUL and LF are not keys: a telnet client sends Enter as CR NUL or CR LF, and the second byte of the command line's
         * Enter arrives after the shell started us (from telnet xoboing ended at once) */
        if (key >= 0 && key != 0 && key != '\n')
            break;
    }
    xr_set(XR_COPP_CTRL, 0);                            /* the copper off, its last blit done */
    while (XM_LO(XM_SYS_CTRL) & 0x60) ;
    if (sums) {
        put_str("tiles ");
        put_hex(vram_sum(VRAM_TILEDEFS, 1024 * 16));
        put_str(" bitmap ");
        put_hex(vram_sum(VRAM_BASE_A, 40 * 240));
        put_str("\r\n");
    }
    if (save) {
        text_pages(1);
        gk_putc(fd, 'K');
    }
    gk_close(fd);
    return 0;
}
#endif
