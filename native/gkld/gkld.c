/*
 * Copyright (c) 2026 Dirk Eibach
 * SPDX-License-Identifier: BSD-2-Clause
 *
 * gkld: the linker for o65 files (the ones gkasm and xa -c write); the result is a relocatable o65 program for GeckOS.
 *
 *   gkld [-o out] [-bt n] [-bd n] [-bb n] [-bz n] [-U] [-Lname] [-G] [-v] file.o65 ...
 *
 * The segments of the files are put one after the other (text, data, bss, zero page, in the order of the files), undefined labels
 * are resolved against the globals of the other files, and the relocation tables are rewritten for the new addresses. Same
 * defaults and options as ldo65 of xa65, which is the oracle of the tests (native/tests/test_ld.py).
 * The same source is built for the host (plat_host.c) and for GeckOS (plat_gk.c).
 */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <stdint.h>
#include "../gkasm/plat.h"
#include "../gkasm/str.h"
#include "../gkasm/tmps.h"

#ifndef MAXFILES
#define MAXFILES 12
#endif
#ifndef LDNAMES
#define LDNAMES 8192            /* pool of undefined and global names */
#endif
#ifndef MAXGLOB
#define MAXGLOB 700
#endif
#ifndef MAXUNDS
#define MAXUNDS 300             /* undefined labels of all files together */
#endif
#ifndef TDMAX
#define TDMAX 24000             /* text + data of one object file */
#endif

#define TEXT 0
#define DATA 1
#define BSS  2
#define ZERO 3

struct file {
    const char *name;
    uint16_t mode, align;
    uint16_t base[4], len[4], nbase[4];
    uint16_t und0, nund;
};
static struct file g_f[MAXFILES];
static int g_nf;

static char g_pool[LDNAMES];
static int g_ptop;
struct glob { uint16_t name; uint8_t file, seg; uint16_t val; uint16_t next; };
static struct glob g_g[MAXGLOB];
static int g_ng;
static uint16_t g_ghash[128];
struct und { uint16_t name; uint16_t glob;          /* global + 1, 0 = not resolved */ uint16_t outidx; /* index + 1 in the output list */ };
static struct und g_u[MAXUNDS];
static int g_nu;
static uint16_t g_outund[MAXUNDS];                   /* output undefined list: index into g_u */
static int g_noutund;

static int g_undefok, g_noglob, g_verbose;
static const char *g_extern[16];
static int g_nextern;
static uint16_t g_obase[4] = { 0x0400, 0x1000, 0x4000, 0x0002 };
static int g_errors;
static uint8_t g_buf[TDMAX];

void p_error(const char *a, const char *b)
{
    char m[200];
    scopy(m, sizeof m, "gkld: "); scat(m, sizeof m, a); if (b) scat(m, sizeof m, b); scat(m, sizeof m, "\n");
    p_puts(m);
    g_errors++;
}

/* ---------------------------------------------------------------- reader */
struct rd { fh_t fh; int n, pos; uint8_t buf[256]; };
static int rd8(struct rd *r)
{
    if (r->pos >= r->n) {
        r->n = p_read(r->fh, r->buf, sizeof r->buf);
        r->pos = 0;
        if (r->n <= 0) { r->n = 0; return -1; }
    }
    return r->buf[r->pos++];
}
static int rd16(struct rd *r) { int a = rd8(r), b = rd8(r); return (a | (b << 8)) & 0xffff; }

static int rd_open(struct rd *r, const char *name)
{
    r->fh = p_open_r(name);
    r->n = r->pos = 0;
    return r->fh < 0 ? -1 : 0;
}

/* header; returns 0 if it is an o65 file this linker understands */
static int rd_header(struct rd *r, struct file *f)
{
    int i, c;
    if (rd8(r) != 1 || rd8(r) != 0 || rd8(r) != 'o' || rd8(r) != '6' || rd8(r) != '5' || rd8(r) != 0) return -1;
    f->mode = rd16(r);
    for (i = 0; i < 4; i++) { f->base[i] = rd16(r); f->len[i] = rd16(r); }
    rd16(r);                                                          /* stack size */
    while ((c = rd8(r)) > 0) { for (i = 1; i < c; i++) rd8(r); }       /* options are dropped */
    if (c < 0) return -1;
    f->align = f->mode & 3;
    if (f->mode & 0x8000) return -2;                                  /* 65816 */
    if (f->mode & 0x2000) return -3;                                  /* 32 bit */
    return 0;
}

static int pool_add(const char *s, int n)
{
    int o = g_ptop;
    if (g_ptop + n + 1 > LDNAMES) { p_error("name pool full (limit LDNAMES)", NULL); exit(2); }
    memcpy(g_pool + g_ptop, s, n);
    g_pool[g_ptop + n] = 0;
    g_ptop += n + 1;
    return o;
}

static int rd_name(struct rd *r, char *buf, int max)
{
    int n = 0, c;
    while ((c = rd8(r)) > 0) if (n < max - 1) buf[n++] = c;
    buf[n] = 0;
    return n;
}

static unsigned hash(const char *s)
{
    unsigned h = 0;
    while (*s) h = h * 31 + (unsigned char)*s++;
    return h & 127;
}

static int glob_find(const char *name)
{
    int i = g_ghash[hash(name)];
    while (i) {
        if (!strcmp(g_pool + g_g[i - 1].name, name)) return i - 1;
        i = g_g[i - 1].next;
    }
    return -1;
}

/* the relocation table of a segment, calling cb for every entry; returns 0 on success */
typedef void (*reloc_cb)(struct rd *r, struct file *f, int seg, int off, int type, int sid, int idx, int extra, void *ctx);
static int rd_relocs(struct rd *r, struct file *f, int seg, reloc_cb cb, void *ctx)
{
    int addr = f->base[seg] - 1, d;
    while ((d = rd8(r)) != 0) {
        int t, sid, idx = 0, extra = 0;
        if (d < 0) return -1;
        if (d == 255) { addr += 254; continue; }
        addr += d;
        t = rd8(r);
        if (t < 0) return -1;
        sid = t & 15;
        if (sid == 0) idx = rd16(r);
        if ((t & 0xe0) == 0x40) extra = rd8(r);
        if (cb) cb(r, f, seg, addr - f->base[seg], t & 0xe0, sid, idx, extra, ctx);
    }
    return 0;
}

/* ---------------------------------------------------------------- phase A: headers, undefined labels, globals */
static void load_info(int fi)
{
    struct file *f = &g_f[fi];
    struct rd r;
    char name[96];
    int i, n, c;
    uint32_t skip;

    if (rd_open(&r, f->name)) { p_error("cannot open ", f->name); exit(2); }
    if (rd_header(&r, f)) { p_error("not an o65 file (or not supported): ", f->name); exit(2); }
    skip = (uint32_t)f->len[TEXT] + f->len[DATA];
    while (skip--) rd8(&r);
    n = rd16(&r);
    f->und0 = g_nu;
    f->nund = n;
    for (i = 0; i < n; i++) {
        if (g_nu >= MAXUNDS) { p_error("too many undefined labels (limit MAXUNDS)", NULL); exit(2); }
        rd_name(&r, name, sizeof name);
        g_u[g_nu].name = pool_add(name, strlen(name));
        g_u[g_nu].glob = 0; g_u[g_nu].outidx = 0;
        g_nu++;
    }
    rd_relocs(&r, f, TEXT, NULL, NULL);
    rd_relocs(&r, f, DATA, NULL, NULL);
    n = rd16(&r);
    for (i = 0; i < n; i++) {
        int seg, val, gi;
        rd_name(&r, name, sizeof name);
        seg = rd8(&r);
        val = rd16(&r);
        gi = glob_find(name);
        if (gi >= 0) {
            if (g_g[gi].seg == 1 && seg == 1 && g_g[gi].val == val) continue;        /* the same constant in several files */
            p_error("label defined in two files: ", name);
            continue;
        }
        if (g_ng >= MAXGLOB) { p_error("too many global labels (limit MAXGLOB)", NULL); exit(2); }
        g_g[g_ng].name = pool_add(name, strlen(name));
        g_g[g_ng].file = fi; g_g[g_ng].seg = seg; g_g[g_ng].val = val;
        c = hash(name);
        g_g[g_ng].next = g_ghash[c];
        g_ghash[c] = ++g_ng;
    }
    p_close(r.fh);
}

/* ---------------------------------------------------------------- output */
struct stream { fh_t fh; uint16_t n; uint8_t buf[256]; };
static struct stream s_out;
static char g_oname[96], g_tname[100];
#define K_DATA 0
#define K_RT   1
#define K_RD   2
static uint32_t g_last[2];

static void sflush(struct stream *s)
{
    if (s->n && p_write(s->fh, s->buf, s->n)) { p_error("write error", NULL); exit(2); }
    s->n = 0;
}
static void sput(struct stream *s, uint8_t b) { if (s->n == sizeof s->buf) sflush(s); s->buf[s->n++] = b; }
static void sput16(struct stream *s, uint16_t v) { sput(s, v & 255); sput(s, v >> 8); }

static int out_und(int ui)
{
    if (!g_u[ui].outidx) {
        if (g_noutund >= MAXUNDS) { p_error("too many undefined labels (limit MAXUNDS)", NULL); exit(2); }
        g_outund[g_noutund++] = ui;
        g_u[ui].outidx = g_noutund;
    }
    return g_u[ui].outidx - 1;
}

/* one relocation entry of the output: seg 2..5 (segment relative), 0 (undefined label g_u[ui]) */
static void out_reloc(int tbl, uint32_t addr, int type, int sid, int ui, int extra)
{
    int k = tbl == TEXT ? K_RT : K_RD;
    uint32_t *last = &g_last[tbl];
    int d = (int)(addr - *last);
    while (d > 254) { ts_put(k, 255); d -= 254; }
    ts_put(k, d);
    *last = addr;
    ts_put(k, type | sid);
    if (sid == 0) { int u = out_und(ui); ts_put(k, u & 255); ts_put(k, u >> 8); }
    if (type == 0x40) ts_put(k, extra);
}

struct ctx { int fi; uint8_t *seg; };

static void apply(struct rd *r, struct file *f, int seg, int off, int type, int sid, int idx, int extra, void *vctx)
{
    struct ctx *c = vctx;
    uint8_t *p = c->seg + off;
    int32_t v, delta = 0;
    int osid = sid, oui = 0;
    uint32_t outaddr = (uint32_t)f->nbase[seg] + off;

    (void)r;
    if (off + (type == 0x80 ? 2 : 1) > f->len[seg]) { p_error("relocation outside the segment in ", f->name); return; }
    if (sid == 0) {                                                     /* an undefined label of this file */
        struct und *u;
        if (idx >= f->nund) { p_error("bad undefined label number in ", f->name); return; }
        oui = f->und0 + idx;
        u = &g_u[oui];
        if (u->glob) {
            struct glob *g = &g_g[u->glob - 1];
            osid = g->seg;
            if (g->seg >= 2 && g->seg <= 5) {
                struct file *gf = &g_f[g->file];
                delta = (int32_t)g->val - gf->base[g->seg - 2] + gf->nbase[g->seg - 2];
            } else delta = g->val;
        }
    } else if (sid >= 2 && sid <= 5) {
        delta = (int32_t)f->nbase[sid - 2] - f->base[sid - 2];
    }
    if (type == 0x80) v = p[0] | (p[1] << 8);
    else if (type == 0x20) v = p[0];
    else v = (p[0] << 8) | extra;
    v += delta;
    if (type == 0x80) { p[0] = v & 255; p[1] = (v >> 8) & 255; }
    else if (type == 0x20) p[0] = v & 255;
    else { p[0] = (v >> 8) & 255; extra = v & 255; }
    if (osid == 1) return;                                              /* became absolute: no relocation entry */
    out_reloc(seg, outaddr, type, osid, oui, extra);
}

static void emit_file(int fi)
{
    struct file *f = &g_f[fi];
    struct rd r;
    struct ctx c;
    uint32_t i, tl = f->len[TEXT], dl = f->len[DATA];
    int n;
    char name[8];

    if (tl + dl > TDMAX) { p_error("text + data of an object file too big (limit TDMAX): ", f->name); exit(2); }
    rd_open(&r, f->name);
    rd_header(&r, f);
    for (i = 0; i < tl + dl; i++) g_buf[i] = rd8(&r);
    n = rd16(&r);
    for (i = 0; i < (uint32_t)n; i++) rd_name(&r, name, sizeof name);       /* the names are known from phase A */
    c.fi = fi;
    c.seg = g_buf;
    rd_relocs(&r, f, TEXT, apply, &c);
    c.seg = g_buf + tl;
    rd_relocs(&r, f, DATA, apply, &c);
    p_close(r.fh);
    for (i = 0; i < tl; i++) sput(&s_out, g_buf[i]);
    for (i = 0; i < dl; i++) ts_put(K_DATA, g_buf[tl + i]);
}

int main(int argc, char **argv)
{
    int i, ntot[4] = { 0, 0, 0, 0 }, k, mode = 0, unres = 0;
    const char *out = "a.o65";

    for (i = 1; i < argc; i++) {
        const char *a = argv[i];
        if (a[0] == '-' && a[1]) {
            const char *v;
            switch (a[1]) {
            case 'v': g_verbose = 1; break;
            case 'G': g_noglob = 1; break;
            case 'U': g_undefok = 1; break;
            case 'o': out = a[2] ? a + 2 : (i + 1 < argc ? argv[++i] : out); break;
            case 'L': if (g_nextern < 16) g_extern[g_nextern++] = a[2] ? a + 2 : (i + 1 < argc ? argv[++i] : ""); break;
            case 'b':
                v = a[3] ? a + 3 : (i + 1 < argc ? argv[++i] : "0");
                k = a[2] == 't' ? TEXT : a[2] == 'd' ? DATA : a[2] == 'b' ? BSS : a[2] == 'z' ? ZERO : -1;
                if (k < 0) { p_error("unknown segment: ", a); return 2; }
                g_obase[k] = atoi(v);
                break;
            default: p_error("unknown option: ", a); return 2;
            }
        } else {
            if (g_nf >= MAXFILES) { p_error("too many input files (limit MAXFILES)", NULL); return 2; }
            g_f[g_nf++].name = a;
        }
    }
    if (!g_nf) { p_puts("usage: gkld [-o out] [-bt n] [-bd n] [-bb n] [-bz n] [-U] [-Lname] [-G] file.o65 ...\n"); return 2; }

    for (i = 0; i < g_nf; i++) load_info(i);
    if (g_errors) return 1;
    for (i = 0; i < g_nf; i++) {                                         /* new addresses, segment by segment, in file order */
        struct file *f = &g_f[i];
        if (f->align) { p_error("unsupported: alignment requirements in ", f->name); return 1; }
        for (k = 0; k < 4; k++) {
            uint32_t b = (uint32_t)g_obase[k] + ntot[k];
            f->nbase[k] = b;
            ntot[k] += f->len[k];
            if ((uint32_t)g_obase[k] + ntot[k] > 0x10000) { p_error("a segment does not fit in 64 KB", NULL); return 1; }
        }
        if ((f->mode & 0x00f0)) mode |= f->mode & 0x00f0;
    }
    for (i = 0; i < g_nu; i++) {                                          /* resolve */
        int gi = glob_find(g_pool + g_u[i].name);
        if (gi >= 0) g_u[i].glob = gi + 1;
    }

    strncpy(g_oname, out, sizeof g_oname - 1);
    ts_name(g_tname, sizeof g_tname, out);
    s_out.fh = p_open_w(out);
    if (s_out.fh < 0 || ts_open(g_tname)) { p_error("cannot create the output file", NULL); return 2; }
    g_last[TEXT] = g_obase[TEXT] - 1;
    g_last[DATA] = g_obase[DATA] - 1;

    sput(&s_out, 1); sput(&s_out, 0); sput(&s_out, 'o'); sput(&s_out, '6'); sput(&s_out, '5'); sput(&s_out, 0);
    sput16(&s_out, mode);
    for (k = 0; k < 4; k++) { sput16(&s_out, g_obase[k]); sput16(&s_out, ntot[k]); }
    sput16(&s_out, 0);
    sput(&s_out, 0);

    for (i = 0; i < g_nf; i++) emit_file(i);

    /* undefined labels that stay undefined: allowed if -U or named with -L */
    for (i = 0; i < g_noutund; i++) {
        const char *nm = g_pool + g_u[g_outund[i]].name;
        int ok = g_undefok;
        for (k = 0; k < g_nextern; k++) if (!strcmp(nm, g_extern[k])) ok = 1;
        if (!ok) { p_error("undefined label: ", nm); unres++; }
    }
    for (i = 0; i < g_nu; i++) {                                         /* also the ones no relocation points to */
        const char *nm = g_pool + g_u[i].name;
        if (!g_u[i].glob && !g_u[i].outidx) {
            int ok = g_undefok;
            for (k = 0; k < g_nextern; k++) if (!strcmp(nm, g_extern[k])) ok = 1;
            if (!ok) { p_error("undefined label: ", nm); unres++; }
        }
    }

    sflush(&s_out);
    ts_close_write();
    if (ts_copy(K_DATA, s_out.fh)) { p_error("cannot reread the temporary file", NULL); return 2; }
    sput16(&s_out, g_noutund);
    for (i = 0; i < g_noutund; i++) {
        const char *nm = g_pool + g_u[g_outund[i]].name;
        while (*nm) sput(&s_out, *nm++);
        sput(&s_out, 0);
    }
    sflush(&s_out);
    if (ts_copy(K_RT, s_out.fh)) { p_error("cannot reread the temporary file", NULL); return 2; }
    sput(&s_out, 0); sflush(&s_out);
    if (ts_copy(K_RD, s_out.fh)) { p_error("cannot reread the temporary file", NULL); return 2; }
    sput(&s_out, 0);
    if (g_noglob) sput16(&s_out, 0);
    else {
        sput16(&s_out, g_ng);
        for (i = 0; i < g_ng; i++) {
            const char *nm = g_pool + g_g[i].name;
            int v = g_g[i].val;
            if (g_g[i].seg >= 2 && g_g[i].seg <= 5) v = v - g_f[g_g[i].file].base[g_g[i].seg - 2] + g_f[g_g[i].file].nbase[g_g[i].seg - 2];
            while (*nm) sput(&s_out, *nm++);
            sput(&s_out, 0);
            sput(&s_out, g_g[i].seg);
            sput16(&s_out, v);
        }
    }
    sflush(&s_out);
    p_close(s_out.fh);
    ts_remove();
    if (g_errors) { p_remove(out); return 1; }
    return 0;
}

/* the GeckOS assembler's messages use these two; the linker only needs the platform layer */
int g_errors_dummy;
