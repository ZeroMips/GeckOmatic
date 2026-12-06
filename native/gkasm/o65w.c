/*
 * Copyright (c) 2026 Dirk Eibach
 * SPDX-License-Identifier: BSD-2-Clause
 *
 * o65 output of gkasm, same layout as xa -R writes: header, text, data, undefined labels, text relocations, data relocations,
 * globals. Pass 2 writes the text bytes straight to the output, the data bytes and the two relocation tables go to temporary
 * files that are appended at the end (no table in RAM, nothing to seek).
 */
#include <string.h>
#include "str.h"
#include <stdio.h>
#include "gkasm.h"

#include "tmps.h"

struct stream { fh_t fh; uint16_t n; uint8_t buf[256]; };
static struct stream s_out;
#define K_DATA 0
#define K_RT   1
#define K_RD   2
static char g_oname[96];
static char g_tname[100];
static uint16_t g_last[2];                 /* last relocation address of the text / data table */
static int g_align_bits;
static int g_objmode;

static void sflush(struct stream *s)
{
    if (s->n && s->fh >= 0 && p_write(s->fh, s->buf, s->n)) fatal("write error");
    s->n = 0;
}
static void sput(struct stream *s, uint8_t b)
{
    if (s->n == sizeof s->buf) sflush(s);
    s->buf[s->n++] = b;
}
static void sput16(struct stream *s, uint16_t v) { sput(s, v & 255); sput(s, v >> 8); }

int out_begin(const char *name)
{
    strncpy(g_oname, name, sizeof g_oname - 1);
    s_out.fh = p_open_w(name);
    if (s_out.fh < 0) return -1;
    ts_name(g_tname, sizeof g_tname, name);
    if (ts_open(g_tname)) return -1;
    g_last[0] = (uint16_t)(g_base[SEG_TEXT] - 1);
    g_last[1] = (uint16_t)(g_base[SEG_DATA] - 1);
    return 0;
}

void out_abort(void)
{
    p_close(s_out.fh);
    p_remove(g_oname);
    ts_remove();
}

void out_align(int bits) { g_align_bits = bits; }
void out_objmode(void) { g_objmode = 1; }

void out_header(void)
{
    struct stream *s = &s_out;
    sput(s, 1); sput(s, 0); sput(s, 'o'); sput(s, '6'); sput(s, '5'); sput(s, 0);
    sput16(s, (g_objmode ? 0x1000 : 0) | (g_align == 2 ? 1 : g_align == 4 ? 2 : g_align == 256 ? 3 : 0));
    sput16(s, g_base[SEG_TEXT]); sput16(s, g_pc[SEG_TEXT] - g_base[SEG_TEXT]);
    sput16(s, g_base[SEG_DATA]); sput16(s, g_pc[SEG_DATA] - g_base[SEG_DATA]);
    sput16(s, g_base[SEG_BSS]);  sput16(s, g_pc[SEG_BSS] - g_base[SEG_BSS]);
    sput16(s, g_base[SEG_ZERO]); sput16(s, g_pc[SEG_ZERO] - g_base[SEG_ZERO]);
    sput16(s, 0);                                                    /* stack size: unknown */
    sput(s, 0);                                                      /* end of the option list */
}

void out_text_byte(uint8_t b) { sput(&s_out, b); }
void out_data_byte(uint8_t b) { ts_put(K_DATA, b); }

/* index of an undefined label in the file's list (assigned at the first relocation that uses it) */
static uint16_t und_index(uint16_t symp1)
{
    struct sym *s = &g_sym[symp1 - 1];
    if (!s->uidx) {
        if (g_nund >= MAXUND) { fatal("too many undefined labels (limit MAXUND)"); return 0; }
        g_und[g_nund++] = symp1 - 1;
        s->uidx = g_nund;
    }
    return s->uidx - 1;
}

void out_reloc(int seg, uint16_t addr, uint16_t afl, uint16_t ulab, uint8_t lowbyte)
{
    int k = seg == SEG_TEXT ? K_RT : K_RD;
    uint16_t *last = seg == SEG_TEXT ? &g_last[0] : &g_last[1];
    uint8_t sg = (afl >> 8) & 15, type;
    int d;

    (void)lowbyte;
    if (addr < *last + 1 && !(addr == 0 && *last == 0xFFFF)) { err_at("relocations out of order (the address went back)%s", ""); return; }
    d = (int)addr - (int)*last;
    while (d > 254) { ts_put(k, 255); d -= 254; }
    ts_put(k, d);
    *last = addr;
    type = (afl >> 8) & 255;
    if (sg < SEG_TEXT) type ^= 1;                                     /* file format: 0 is undefined, 1 absolute */
    ts_put(k, type);
    if (sg == SEG_UNDEF) { uint16_t u = und_index(ulab); ts_put(k, u & 255); ts_put(k, u >> 8); }
    if ((afl & 0xe000) == A_HIGH) ts_put(k, afl & 255);
}

int out_finish(void)
{
    int i, n = 0;

    sflush(&s_out);
    ts_close_write();
    if (ts_copy(K_DATA, s_out.fh)) fatal("cannot reread the temporary file");   /* data */
    sput16(&s_out, g_nund);                                            /* undefined labels */
    for (i = 0; i < g_nund; i++) {
        const char *nm = g_names + g_sym[g_und[i]].name;
        while (*nm) sput(&s_out, *nm++);
        sput(&s_out, 0);
    }
    sflush(&s_out);
    if (ts_copy(K_RT, s_out.fh)) fatal("cannot reread the temporary file");     /* text relocations */
    sput(&s_out, 0); sflush(&s_out);
    if (ts_copy(K_RD, s_out.fh)) fatal("cannot reread the temporary file");     /* data relocations */
    sput(&s_out, 0);
    sflush(&s_out);
    for (i = 0; i < g_nsym; i++) if (!g_sym[i].blk && g_sym[i].fl == 1) n++;
    sput16(&s_out, n);                                                 /* globals */
    for (i = 0; i < g_nsym; i++) {
        struct sym *s = &g_sym[i];
        const char *nm;
        uint8_t sg;
        if (s->blk || s->fl != 1) continue;
        nm = g_names + s->name;
        while (*nm) sput(&s_out, *nm++);
        sput(&s_out, 0);
        sg = s->afl & 15;
        if (sg < SEG_TEXT) sg ^= 1;
        sput(&s_out, sg);
        sput16(&s_out, (uint16_t)s->val);
    }
    sflush(&s_out);
    p_close(s_out.fh);
    ts_remove();
    return 0;
}
