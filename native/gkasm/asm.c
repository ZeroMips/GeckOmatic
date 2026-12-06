/*
 * Copyright (c) 2026 Dirk Eibach
 * SPDX-License-Identifier: BSD-2-Clause
 *
 * The assembler core of gkasm: symbols and blocks, expressions (with segment/relocation tracking as in xa65), instruction
 * encoding, pseudo-ops. Two passes over the source: pass 1 builds the symbols and the segment sizes, pass 2 emits the bytes.
 */
#include <string.h>
#include "str.h"
#include <stdio.h>
#include <ctype.h>
#include "gkasm.h"

struct asm_opts g_opts;
int g_errors;

/* ---------------------------------------------------------------- symbols and blocks */
struct sym g_sym[MAXSYM];
int g_nsym;
char g_names[NAMEPOOL];
static int g_ntop;
int as_names_used(void) { return g_ntop; }
#define HASHN 128
static uint16_t g_hash[HASHN];                /* chain heads, index + 1 */
uint16_t g_und[MAXUND];
int g_nund;

static int g_pass;
static uint16_t g_seq;                         /* statement number */
static uint16_t g_bt[MAXBLK + 1];              /* block stack */
static int g_bi;
static uint16_t g_blkcnt;

val_t g_pc[SEG_MAX];
val_t g_base[SEG_MAX] = { 0, 0, 0x1000, 0x0400, 0x4000, 0x0004 };
int g_segment = SEG_TEXT;

static unsigned hashn(const char *s, int len)
{
    unsigned h = 0;
    while (len--) h = h * 31 + (unsigned char)*s++;
    return h & (HASHN - 1);
}

static int in_stack(uint16_t blk)
{
    int i;
    for (i = g_bi; i >= 0; i--) if (g_bt[i] == blk) return 1;
    return 0;
}

/* the newest symbol of that name that lives in a block of the current block stack, or -1 */
static int sym_find(const char *name, int len)
{
    int i = g_hash[hashn(name, len)];
    while (i) {
        struct sym *s = &g_sym[i - 1];
        /* in pass 2 a label is seen as it was in pass 1: the ones created later in the source do not exist yet (xa fixes the label of a reference in pass 1) */
        if (s->len == len && !memcmp(g_names + s->name, name, len) && in_stack(s->blk) && s->born <= g_seq) return i - 1;
        i = s->next;
    }
    return -1;
}

static int sym_new(const char *name, int len, uint16_t blk)
{
    struct sym *s;
    unsigned h;
    if (g_nsym >= MAXSYM) { fatal("symbol table full (limit MAXSYM)"); return -1; }
    if (g_ntop + len + 1 > NAMEPOOL) { fatal("symbol name pool full (limit NAMEPOOL)"); return -1; }
    s = &g_sym[g_nsym];
    memcpy(g_names + g_ntop, name, len);
    g_names[g_ntop + len] = 0;
    s->name = g_ntop;
    g_ntop += len + 1;
    s->len = len;
    s->fl = 0; s->afl = 0; s->blk = blk; s->defseq = 0; s->uidx = 0; s->val = 0; s->born = g_seq;
    h = hashn(name, len);
    s->next = g_hash[h];
    g_hash[h] = ++g_nsym;
    return g_nsym - 1;
}

static void blocks_reset(void) { g_bi = 0; g_bt[0] = 0; g_blkcnt = 0; }

static int block_open(void)
{
    if (g_bi >= MAXBLK - 1) return -1;
    g_bt[++g_bi] = ++g_blkcnt;
    return 0;
}

static int block_close(void)
{
    int i;
    if (!g_bi) return -1;
    for (i = 0; i < g_nsym; i++)                                /* not yet defined labels belong to the outer block now */
        if (!g_sym[i].fl && g_sym[i].blk == g_bt[g_bi]) g_sym[i].blk = g_bt[g_bi - 1];
    g_bi--;
    return 0;
}

int as_declare_import(const char *name)
{
    int i = sym_find(name, strlen(name));
    if (i < 0) i = sym_new(name, strlen(name), 0);
    if (i < 0) return -1;
    g_sym[i].fl = 2;
    g_sym[i].afl = SEG_UNDEF;
    g_sym[i].blk = 0;
    return 0;
}

/* ---------------------------------------------------------------- expressions */
struct ex {
    val_t v;
    uint16_t pfl;          /* relocation type | segment << 8, 0 for a plain value */
    uint16_t lab;          /* undefined label (symbol index + 1) when the value refers to one */
    uint8_t fwd;           /* uses a label that is defined later (or imported): no zero page optimization */
    uint8_t unres;         /* pass 1: the value is not known yet */
};

static const char *g_ep;
static const char *g_emsg;
static char g_earg[48];
static uint8_t g_fundef;
static uint8_t g_fwd, g_unres;
static uint16_t g_lab;

#define P_START 0
static const uint8_t g_prec[18] = { 0, 9, 9, 10, 10, 8, 8, 7, 7, 6, 7, 7, 6, 5, 4, 3, 2, 1 };

static void eerr(const char *m, const char *arg)
{
    if (!g_emsg) {
        g_emsg = m;
        g_earg[0] = 0;
        if (arg) { strncpy(g_earg, arg, sizeof g_earg - 1); g_earg[sizeof g_earg - 1] = 0; }
    }
}

static void skipsp(void) { while (*g_ep == ' ' || *g_ep == '\t') g_ep++; }
static int idc(int c) { return isalnum((unsigned char)c) || c == '_'; }

static int hexv(int c)
{
    if (c >= '0' && c <= '9') return c - '0';
    if (c >= 'a' && c <= 'f') return c - 'a' + 10;
    if (c >= 'A' && c <= 'F') return c - 'A' + 10;
    return -1;
}

/* operator at g_ep: its number (1..17) and length, 0 if none */
static int get_op(int *len)
{
    const char *p = g_ep;
    *len = 1;
    switch (*p) {
    case '+': return 1;
    case '-': return 2;
    case '*': return 3;
    case '/': return 4;
    case '>':
        if (p[1] == '>') { *len = 2; return 5; }
        if (p[1] == '=') { *len = 2; return 11; }
        if (p[1] == '<') { *len = 2; return 12; }
        return 8;
    case '<':
        if (p[1] == '<') { *len = 2; return 6; }
        if (p[1] == '=') { *len = 2; return 10; }
        if (p[1] == '>') { *len = 2; return 12; }
        return 7;
    case '=':
        if (p[1] == '=') { *len = 2; return 9; }
        if (p[1] == '<') { *len = 2; return 10; }
        if (p[1] == '>') { *len = 2; return 11; }
        return 9;
    case '!': if (p[1] == '=') { *len = 2; return 12; } return 0;
    case '&': if (p[1] == '&') { *len = 2; return 16; } return 13;
    case '^': return 14;
    case '|': if (p[1] == '|') { *len = 2; return 17; } return 15;
    }
    return 0;
}

static val_t do_op(val_t a, val_t b, int o)
{
    switch (o) {
    case 1: return a + b;
    case 2: return a - b;
    case 3: return a * b;
    case 4: if (!b) { eerr("division by zero", NULL); return 0; } return a / b;
    case 5: return b < 16 ? a >> b : 0;
    case 6: return b < 16 ? (val_t)(a << b) : 0;
    case 7: return a < b;
    case 8: return a > b;
    case 9: return a == b;
    case 10: return a <= b;
    case 11: return a >= b;
    case 12: return a != b;
    case 13: return a & b;
    case 14: return a ^ b;
    case 15: return a | b;
    case 16: return a && b;
    case 17: return a || b;
    }
    return 0;
}

static val_t ex_term(int prec, uint8_t *pafl);

static val_t ex_primary(uint8_t *pafl)
{
    val_t v = 0;
    int mf = 1;

    *pafl = 0;
    skipsp();
    while (*g_ep == '-') { mf = -mf; g_ep++; skipsp(); }
    if (*g_ep == '(') {
        g_ep++;
        v = ex_term(P_START, pafl);
        skipsp();
        if (*g_ep != ')') eerr("missing )", NULL); else g_ep++;
    } else if (*g_ep == '$' || *g_ep == '%' || (*g_ep == '&' && g_ep[1] >= '0' && g_ep[1] <= '7') || isdigit((unsigned char)*g_ep)) {
        int base = 10, d, any = 0;
        if (*g_ep == '$') { base = 16; g_ep++; }
        else if (*g_ep == '%') { base = 2; g_ep++; }
        else if (*g_ep == '&') { base = 8; g_ep++; }
        while ((d = hexv(*g_ep)) >= 0 && d < base) { v = v * base + d; g_ep++; any = 1; }
        if (!any) eerr("bad number", NULL);
    } else if (*g_ep == '"' || *g_ep == '\'') {
        char delim = *g_ep++;
        if (*g_ep == '\\' && g_ep[1]) g_ep++;
        v = (unsigned char)*g_ep;
        if (*g_ep) g_ep++;
        if (*g_ep == delim) g_ep++; else eerr("bad character constant", NULL);
    } else if (*g_ep == '*') {
        g_ep++;
        v = g_pc[g_segment];
        *pafl = g_segment;
    } else if (isalpha((unsigned char)*g_ep) || *g_ep == '_') {
        const char *q = g_ep;
        int len, i;
        while (idc(*q)) q++;
        len = q - g_ep;
        i = sym_find(g_ep, len);
        if (i >= 0 && g_sym[i].fl == 1) {
            v = g_sym[i].val;
            *pafl = g_sym[i].afl;
            if (g_sym[i].defseq > g_seq) g_fwd = 1;
        } else if (i >= 0 && g_sym[i].fl == 2 && g_fundef) {          /* imported (-L / .import): value 0, relocated by the linker */
            v = 0;
            *pafl = SEG_UNDEF;
            g_lab = i + 1;
            g_fwd = 1;
        } else if (g_pass == 1) {                                      /* not defined yet: a forward reference */
            if (i < 0 && sym_new(g_ep, len, g_bt[g_bi]) < 0) return 0;
            g_fwd = 1;
            g_unres = 1;
        } else if (g_nolink && g_fundef) {                              /* -c: the label is left to the linker */
            if (i < 0) i = sym_new(g_ep, len, 0);
            if (i < 0) return 0;
            g_sym[i].fl = 2; g_sym[i].afl = SEG_UNDEF; g_sym[i].blk = 0;
            *pafl = SEG_UNDEF;
            g_lab = i + 1;
            g_fwd = 1;
        } else {
            char nm[48];
            scopyn(nm, sizeof nm, g_ep, len > 40 ? 40 : len);
            eerr("label '%s' not defined", nm);
        }
        g_ep = q;
    } else {
        eerr("syntax error in expression", NULL);
    }
    return v * mf;
}

static val_t ex_term(int prec, uint8_t *pafl)
{
    uint8_t afl, nafl = 0;
    val_t v = ex_primary(&afl), w;

    for (;;) {
        int o, len;
        skipsp();
        if (!*g_ep || *g_ep == ')' || *g_ep == ']' || *g_ep == ',' || g_emsg) break;
        o = get_op(&len);
        if (!o) { eerr("syntax error in expression", NULL); break; }
        if (g_prec[o] <= prec) break;
        g_ep += len;
        w = ex_term(g_prec[o], &nafl);
        if (afl || nafl) {                                              /* pointer arithmetic, as xa does it */
            if (afl == nafl && afl != SEG_UNDEFZP && afl != SEG_UNDEF && o == 2) afl = 0;
            else if (((afl && !nafl) || (nafl && !afl)) && o == 1) afl |= nafl;
            else if (afl && !nafl && o == 2) afl |= nafl;
            else {
                if (g_segment != SEG_ABS && g_segment != afl) { eerr("illegal segment arithmetic", NULL); break; }
                afl = 0;
            }
        }
        v = do_op(v, w, o);
    }
    *pafl = afl;
    return v;
}

/* evaluates one expression at *pp (up to a comma, a closing parenthesis or the end); fundef: imported labels are allowed */
static int eval_expr(const char **pp, struct ex *e, int fundef)
{
    uint8_t afl;
    int mode = 0;

    g_ep = *pp;
    g_emsg = NULL;
    g_fundef = fundef; g_fwd = 0; g_unres = 0; g_lab = 0;
    skipsp();
    if (*g_ep == '<') { mode = 1; g_ep++; }
    else if (*g_ep == '>') { mode = 2; g_ep++; }
    e->v = ex_term(P_START, &afl);
    e->pfl = 0;
    if (mode == 1) { if (afl) e->pfl = A_LOW | (afl << 8); e->v &= 255; }
    else if (mode == 2) { if (afl) e->pfl = A_HIGH | (afl << 8) | (e->v & 255); e->v = (e->v >> 8) & 255; }
    else if (afl) e->pfl = A_ADR | (afl << 8);
    e->lab = (afl == SEG_UNDEF) ? g_lab : 0;
    e->fwd = g_fwd;
    e->unres = g_unres;
    *pp = g_ep;
    if (g_emsg) { err_at(g_emsg, g_earg); return -1; }
    return 0;
}

/* ---------------------------------------------------------------- emitting */
static int g_dsb;                                 /* inside .dsb: segment arithmetic is allowed */
int g_align = 1;
int g_nolink;                                    /* -c: labels that are not defined are imported */

static void emit1(uint8_t b)
{
    if (g_pass == 2) {
        if (g_segment == SEG_TEXT) out_text_byte(b);
        else if (g_segment == SEG_DATA) out_data_byte(b);
    }
    g_pc[g_segment]++;
}

static int seg_has_bytes(void) { return g_segment == SEG_TEXT || g_segment == SEG_DATA; }

/* the relocation entry for the l (1 or 2) bytes the next emits write */
static void note_reloc(const struct ex *e, int l)
{
    uint16_t pfl = e->pfl;
    if (g_pass != 2 || !pfl || !seg_has_bytes()) return;
    if (l == 1 && (pfl & 0xe000) == A_ADR) {
        if (((pfl >> 8) & 15) != SEG_ZERO && ((pfl >> 8) & 15) != SEG_UNDEFZP) warn_at("address relocation in a byte value%s", "");
        pfl = (pfl & ~0xe000) | A_LOW;
    }
    out_reloc(g_segment, (uint16_t)g_pc[g_segment], pfl, e->lab, 0);
}

static void emit_val(const struct ex *e, int l)
{
    note_reloc(e, l);
    emit1(e->v & 255);
    if (l == 2) emit1((e->v >> 8) & 255);
}

static const char *skipw(const char *p) { while (*p == ' ' || *p == '\t') p++; return p; }

/* ---------------------------------------------------------------- instructions */
enum { M_IMP, M_IMM, M_ZP, M_ZPX, M_ZPY, M_ABS, M_ABX, M_ABY, M_IND, M_INX, M_INY, M_REL, M_ZPI, M_AIX, M_N };
#define N 0xFF
struct mn { char name[4]; uint8_t op[M_N]; };
static const struct mn g_mn[] = {
    { "adc", { N, 0x69, 0x65, 0x75, N, 0x6D, 0x7D, 0x79, N, 0x61, 0x71, N, 0x72, N } },
    { "and", { N, 0x29, 0x25, 0x35, N, 0x2D, 0x3D, 0x39, N, 0x21, 0x31, N, 0x32, N } },
    { "asl", { 0x0A, N, 0x06, 0x16, N, 0x0E, 0x1E, N, N, N, N, N, N, N } },
    { "bcc", { N, N, N, N, N, N, N, N, N, N, N, 0x90, N, N } },
    { "bcs", { N, N, N, N, N, N, N, N, N, N, N, 0xB0, N, N } },
    { "beq", { N, N, N, N, N, N, N, N, N, N, N, 0xF0, N, N } },
    { "bit", { N, 0x89, 0x24, 0x34, N, 0x2C, 0x3C, N, N, N, N, N, N, N } },
    { "bmi", { N, N, N, N, N, N, N, N, N, N, N, 0x30, N, N } },
    { "bne", { N, N, N, N, N, N, N, N, N, N, N, 0xD0, N, N } },
    { "bpl", { N, N, N, N, N, N, N, N, N, N, N, 0x10, N, N } },
    { "bra", { N, N, N, N, N, N, N, N, N, N, N, 0x80, N, N } },
    { "brk", { 0x00, N, N, N, N, N, N, N, N, N, N, N, N, N } },
    { "bvc", { N, N, N, N, N, N, N, N, N, N, N, 0x50, N, N } },
    { "bvs", { N, N, N, N, N, N, N, N, N, N, N, 0x70, N, N } },
    { "clc", { 0x18, N, N, N, N, N, N, N, N, N, N, N, N, N } },
    { "cld", { 0xD8, N, N, N, N, N, N, N, N, N, N, N, N, N } },
    { "cli", { 0x58, N, N, N, N, N, N, N, N, N, N, N, N, N } },
    { "clv", { 0xB8, N, N, N, N, N, N, N, N, N, N, N, N, N } },
    { "cmp", { N, 0xC9, 0xC5, 0xD5, N, 0xCD, 0xDD, 0xD9, N, 0xC1, 0xD1, N, 0xD2, N } },
    { "cpx", { N, 0xE0, 0xE4, N, N, 0xEC, N, N, N, N, N, N, N, N } },
    { "cpy", { N, 0xC0, 0xC4, N, N, 0xCC, N, N, N, N, N, N, N, N } },
    { "dec", { 0x3A, N, 0xC6, 0xD6, N, 0xCE, 0xDE, N, N, N, N, N, N, N } },
    { "dex", { 0xCA, N, N, N, N, N, N, N, N, N, N, N, N, N } },
    { "dey", { 0x88, N, N, N, N, N, N, N, N, N, N, N, N, N } },
    { "eor", { N, 0x49, 0x45, 0x55, N, 0x4D, 0x5D, 0x59, N, 0x41, 0x51, N, 0x52, N } },
    { "inc", { 0x1A, N, 0xE6, 0xF6, N, 0xEE, 0xFE, N, N, N, N, N, N, N } },
    { "inx", { 0xE8, N, N, N, N, N, N, N, N, N, N, N, N, N } },
    { "iny", { 0xC8, N, N, N, N, N, N, N, N, N, N, N, N, N } },
    { "jmp", { N, N, N, N, N, 0x4C, N, N, 0x6C, N, N, N, N, 0x7C } },
    { "jsr", { N, N, N, N, N, 0x20, N, N, N, N, N, N, N, N } },
    { "lda", { N, 0xA9, 0xA5, 0xB5, N, 0xAD, 0xBD, 0xB9, N, 0xA1, 0xB1, N, 0xB2, N } },
    { "ldx", { N, 0xA2, 0xA6, N, 0xB6, 0xAE, N, 0xBE, N, N, N, N, N, N } },
    { "ldy", { N, 0xA0, 0xA4, 0xB4, N, 0xAC, 0xBC, N, N, N, N, N, N, N } },
    { "lsr", { 0x4A, N, 0x46, 0x56, N, 0x4E, 0x5E, N, N, N, N, N, N, N } },
    { "nop", { 0xEA, N, N, N, N, N, N, N, N, N, N, N, N, N } },
    { "ora", { N, 0x09, 0x05, 0x15, N, 0x0D, 0x1D, 0x19, N, 0x01, 0x11, N, 0x12, N } },
    { "pha", { 0x48, N, N, N, N, N, N, N, N, N, N, N, N, N } },
    { "php", { 0x08, N, N, N, N, N, N, N, N, N, N, N, N, N } },
    { "phx", { 0xDA, N, N, N, N, N, N, N, N, N, N, N, N, N } },
    { "phy", { 0x5A, N, N, N, N, N, N, N, N, N, N, N, N, N } },
    { "pla", { 0x68, N, N, N, N, N, N, N, N, N, N, N, N, N } },
    { "plp", { 0x28, N, N, N, N, N, N, N, N, N, N, N, N, N } },
    { "plx", { 0xFA, N, N, N, N, N, N, N, N, N, N, N, N, N } },
    { "ply", { 0x7A, N, N, N, N, N, N, N, N, N, N, N, N, N } },
    { "rol", { 0x2A, N, 0x26, 0x36, N, 0x2E, 0x3E, N, N, N, N, N, N, N } },
    { "ror", { 0x6A, N, 0x66, 0x76, N, 0x6E, 0x7E, N, N, N, N, N, N, N } },
    { "rti", { 0x40, N, N, N, N, N, N, N, N, N, N, N, N, N } },
    { "rts", { 0x60, N, N, N, N, N, N, N, N, N, N, N, N, N } },
    { "sbc", { N, 0xE9, 0xE5, 0xF5, N, 0xED, 0xFD, 0xF9, N, 0xE1, 0xF1, N, 0xF2, N } },
    { "sec", { 0x38, N, N, N, N, N, N, N, N, N, N, N, N, N } },
    { "sed", { 0xF8, N, N, N, N, N, N, N, N, N, N, N, N, N } },
    { "sei", { 0x78, N, N, N, N, N, N, N, N, N, N, N, N, N } },
    { "sta", { N, N, 0x85, 0x95, N, 0x8D, 0x9D, 0x99, N, 0x81, 0x91, N, 0x92, N } },
    { "stx", { N, N, 0x86, N, 0x96, 0x8E, N, N, N, N, N, N, N, N } },
    { "sty", { N, N, 0x84, 0x94, N, 0x8C, N, N, N, N, N, N, N, N } },
    { "stz", { N, N, 0x64, 0x74, N, 0x9C, 0x9E, N, N, N, N, N, N, N } },
    { "tax", { 0xAA, N, N, N, N, N, N, N, N, N, N, N, N, N } },
    { "tay", { 0xA8, N, N, N, N, N, N, N, N, N, N, N, N, N } },
    { "trb", { N, N, 0x14, N, N, 0x1C, N, N, N, N, N, N, N, N } },
    { "tsb", { N, N, 0x04, N, N, 0x0C, N, N, N, N, N, N, N, N } },
    { "tsx", { 0xBA, N, N, N, N, N, N, N, N, N, N, N, N, N } },
    { "txa", { 0x8A, N, N, N, N, N, N, N, N, N, N, N, N, N } },
    { "txs", { 0x9A, N, N, N, N, N, N, N, N, N, N, N, N, N } },
    { "tya", { 0x98, N, N, N, N, N, N, N, N, N, N, N, N, N } },
};
#define NMN ((int)(sizeof g_mn / sizeof g_mn[0]))

static const struct mn *mn_find(const char *w, int len)
{
    char l[4];
    int i, lo = 0, hi = NMN - 1;
    if (len != 3) return NULL;
    for (i = 0; i < 3; i++) l[i] = tolower((unsigned char)w[i]);
    while (lo <= hi) {                                                 /* the table is sorted */
        int mid = (lo + hi) / 2, c = memcmp(l, g_mn[mid].name, 3);
        if (!c) return &g_mn[mid];
        if (c < 0) hi = mid - 1; else lo = mid + 1;
    }
    return NULL;
}

static int is_zp(const struct ex *e)
{
    return !e->fwd && !e->unres && (((e->pfl >> 8) & 15) == 0 || ((e->pfl >> 8) & 15) == SEG_ZERO) && (uint32_t)e->v < 256;
}

/* chooses between the zero page and the absolute mode; xa never uses the zero page for a label defined later */
static int pick(const struct mn *m, int zpm, int abm, const struct ex *e, int force_abs, int force_zp)
{
    int hz = m->op[zpm] != N, ha = abm >= 0 && m->op[abm] != N;
    if (!hz) return ha ? abm : -1;
    if (!ha) return zpm;
    if (force_abs) return abm;
    if (force_zp) return zpm;
    return is_zp(e) ? zpm : abm;
}

static void do_branch(const struct mn *m, const struct ex *e)
{
    int off;
    uint8_t tseg = (e->pfl >> 8) & 15;
    emit1(m->op[M_REL]);
    off = (int16_t)(uint16_t)(e->v - (g_pc[g_segment] + 1));
    if (g_pass == 2) {
        if (e->pfl && tseg != g_segment) { err_at("branch target in another segment%s", ""); off = 0; }
        else if (off < -128 || off > 127) { err_at("branch out of range%s", ""); off = 0; }
    }
    emit1(off & 255);
}

/* the operand forms that start with a parenthesis: (e,x)  (e),y  (e); returns 0 if it is a plain expression like (1+2)*3 */
static int paren_operand(const struct mn *m, const char *p)
{
    struct ex e;
    static char tmp[MAXLINE];
    const char *r, *inner = p + 1, *after, *c;
    int lev = 0, l2 = 0, comma = -1, mode;

    for (r = p; *r; r++) {
        if (*r == '"') { r++; while (*r && *r != '"') r++; if (!*r) return 0; }
        else if (*r == '(') lev++;
        else if (*r == ')' && --lev == 0) break;
    }
    if (*r != ')') return 0;
    after = skipw(r + 1);
    for (c = inner; c < r; c++) {                                      /* the last top level comma inside */
        if (*c == '(') l2++; else if (*c == ')') l2--;
        else if (*c == ',' && !l2) comma = c - inner;
    }
    if (comma >= 0) {                                                  /* (e,x) */
        const char *y = skipw(inner + comma + 1);
        if (!((*y == 'x' || *y == 'X') && skipw(y + 1) == r && !*after)) return 0;
        scopyn(tmp, sizeof tmp, inner, comma);
        mode = m->op[M_INX] != N ? M_INX : (m->op[M_AIX] != N ? M_AIX : -1);
    } else if (!*after) {                                              /* (e) */
        scopyn(tmp, sizeof tmp, inner, (int)(r - inner));
        mode = m->op[M_IND] != N ? M_IND : (m->op[M_ZPI] != N ? M_ZPI : -1);
        if (mode < 0) return 0;
    } else if (*after == ',') {                                        /* (e),y */
        const char *y = skipw(after + 1);
        if (!((*y == 'y' || *y == 'Y') && !y[1])) return 0;
        scopyn(tmp, sizeof tmp, inner, (int)(r - inner));
        mode = M_INY;
        if (m->op[M_INY] == N) { err_at("illegal addressing mode%s", ""); return 1; }
    } else return 0;
    if (mode < 0) { err_at("illegal addressing mode%s", ""); return 1; }
    r = tmp;
    if (eval_expr(&r, &e, 1)) return 1;
    emit1(m->op[mode]);
    emit_val(&e, (mode == M_IND || mode == M_AIX) ? 2 : 1);
    return 1;
}

static void instruction(const struct mn *m, const char *p)
{
    struct ex e;
    int mode = -1, len;
    int force_abs = 0, force_zp = 0;      /* force_zp: reserved */
    const char *q;

    while (*p == ' ' || *p == '\t') p++;
    if (!*p || ((*p == 'a' || *p == 'A') && !p[1] && m->op[M_IMP] != N && sym_find(p, 1) < 0)) {   /* implied, or the accumulator (unless a label is called a) */
        if (m->op[M_IMP] == N) { err_at("missing operand%s", ""); return; }
        emit1(m->op[M_IMP]);
        return;
    }
    if (*p == '#') {                                                  /* immediate */
        p++;
        if (m->op[M_IMM] == N) { err_at("no immediate mode for this instruction%s", ""); return; }
        if (eval_expr(&p, &e, 1)) return;
        if (g_pass == 2 && (e.v >> 8)) err_at("overflow: the value does not fit in a byte%s", "");
        emit1(m->op[M_IMM]);
        emit_val(&e, 1);
        return;
    }
    if (*p == '!') { force_abs = 1; p++; }
    else if (*p == '`') { err_at("unsupported: the ` prefix%s", ""); return; }

    if (*p == '(' && paren_operand(m, p)) return;                    /* (e,x)  (e),y  (e) */

    q = p;
    if (eval_expr(&q, &e, 1)) return;
    while (*q == ' ' || *q == '\t') q++;
    if (*q == ',') {                                                  /* e,x  e,y */
        q++;
        while (*q == ' ' || *q == '\t') q++;
        if ((*q == 'x' || *q == 'X') && !q[1]) mode = pick(m, M_ZPX, M_ABX, &e, force_abs, force_zp);
        else if ((*q == 'y' || *q == 'Y') && !q[1]) mode = pick(m, M_ZPY, M_ABY, &e, force_abs, force_zp);
        else { err_at("bad index register: %s", q); return; }
        if (mode < 0) { err_at("illegal addressing mode%s", ""); return; }
    } else if (*q) {
        err_at("unexpected text after the operand: %s", q);
        return;
    } else if (m->op[M_REL] != N) {
        do_branch(m, &e);
        return;
    } else {
        mode = pick(m, M_ZP, M_ABS, &e, force_abs, force_zp);
        if (mode < 0) { err_at("illegal addressing mode%s", ""); return; }
    }
    len = (mode == M_ZP || mode == M_ZPX || mode == M_ZPY) ? 1 : 2;
    if (len == 1 && g_pass == 2 && !(e.pfl) && (e.v >> 8)) err_at("overflow: the value does not fit in the zero page%s", "");
    emit1(m->op[mode]);
    emit_val(&e, len);
}

/* ---------------------------------------------------------------- labels */
static void define_label(const char *name, int len, uint16_t blk, const struct ex *e, int redef)
{
    int i = sym_find(name, len);
    struct sym *s;
    (void)redef;
    if (i >= 0) {
        s = &g_sym[i];
        if (s->fl == 1 && g_pass == 1 && !redef) { char nm[48]; scopyn(nm, sizeof nm, name, len); err_at("label '%s' defined twice", nm); return; }
        if (s->fl == 2 || s->fl == 3) { char nm[48]; scopyn(nm, sizeof nm, name, len); err_at("label '%s' is imported and defined", nm); return; }
        if (s->fl == 0) {
            if (s->blk != blk && in_stack(s->blk) && s->blk != g_bt[g_bi]) { /* referenced from an outer block, defined in an inner one */
                char nm[48]; scopyn(nm, sizeof nm, name, len); err_at("label '%s' defined in an inner block after use outside", nm); return;
            }
            s->blk = blk;
        }
    } else {
        i = sym_new(name, len, blk);
        if (i < 0) return;
        s = &g_sym[i];
    }
    if (s->fl != 1) s->defseq = g_seq;                                  /* a redefinition keeps the place of the first definition */
    s->fl = 1;
    s->val = e->v;
    s->afl = (e->pfl >> 8) & 15;
}


/* ---------------------------------------------------------------- statements */

static void trim_end(char *s)
{
    int n = strlen(s);
    while (n > 0 && (s[n - 1] == ' ' || s[n - 1] == '\t')) s[--n] = 0;
}

static void need_end(const char *p)
{
    p = skipw(p);
    if (*p) err_at("unexpected text: %s", p);
}

/* a list of values for .byt/.word: expressions and (for .byt) strings, separated by commas */
static void data_list(const char *p, int words)
{
    struct ex e;
    for (;;) {
        p = skipw(p);
        if (!*p) { err_at("missing value%s", ""); return; }
        if (!words && (*p == '"' || *p == '\'')) {
            char delim = *p;
            const char *r = p + 1;
            int n = 0;
            while (*r && *r != delim) { if (*r == '\\' && r[1]) r++; r++; n++; }
            if (!*r) { err_at("unterminated string%s", ""); return; }
            if (n == 1 && skipw(r + 1)[0] != '+' && skipw(r + 1)[0] != '-') {     /* a single character is a value like any other */
                goto expr;
            }
            for (r = p + 1; *r != delim; r++) { if (*r == '\\' && r[1]) r++; if (seg_has_bytes()) emit1((unsigned char)*r); else g_pc[g_segment]++; }
            p = r + 1;
        } else {
expr:
            if (eval_expr(&p, &e, 1)) return;
            if (!seg_has_bytes()) g_pc[g_segment] += words ? 2 : 1;
            else emit_val(&e, words ? 2 : 1);
        }
        p = skipw(p);
        if (*p == ',') { p++; continue; }
        break;
    }
    need_end(p);
}

static void do_dsb(const char *p)
{
    struct ex n, f;
    uint32_t i;
    int have_fill = 0;
    p = skipw(p);
    if (eval_expr(&p, &n, 1)) return;
    if (n.unres && g_pass == 1) { err_at(".dsb needs a length that is known in pass 1%s", ""); return; }
    p = skipw(p);
    f.v = 0; f.pfl = 0; f.lab = 0;
    if (*p == ',') { p++; if (eval_expr(&p, &f, 1)) return; have_fill = 1; }
    need_end(p);
    (void)have_fill;
    if ((uint32_t)n.v > 65535) { err_at("bad .dsb length%s", ""); return; }
    for (i = 0; i < (uint32_t)n.v; i++) {
        if (seg_has_bytes()) emit1(f.v & 255); else g_pc[g_segment]++;
    }
}

static void directive(const char *w, int wl, const char *rest)
{
    char d[16];
    int i;
    if (wl >= (int)sizeof d) { err_at("unknown pseudo-op %s", w); return; }
    for (i = 0; i < wl; i++) d[i] = tolower((unsigned char)w[i]);
    d[wl] = 0;
    if (!strcmp(d, ".byt") || !strcmp(d, ".asc") || !strcmp(d, ".aasc") || !strcmp(d, ".byte") || !strcmp(d, ".db")) data_list(rest, 0);
    else if (!strcmp(d, ".word") || !strcmp(d, ".dw")) data_list(rest, 1);
    else if (!strcmp(d, ".dsb") || !strcmp(d, ".dupb") || !strcmp(d, ".blkb")) do_dsb(rest);
    else if (!strcmp(d, ".text") || !strcmp(d, ".code")) { need_end(rest); g_segment = SEG_TEXT; }
    else if (!strcmp(d, ".data")) { need_end(rest); g_segment = SEG_DATA; }
    else if (!strcmp(d, ".bss")) { need_end(rest); g_segment = SEG_BSS; }
    else if (!strcmp(d, ".zero") || !strcmp(d, ".zeropage")) { need_end(rest); g_segment = SEG_ZERO; }
    else if (!strcmp(d, ".(") || !strcmp(d, ".block")) { need_end(rest); if (block_open()) err_at("blocks nested too deep (limit %s)", "MAXBLK"); }
    else if (!strcmp(d, ".)") || !strcmp(d, ".bend") || !strcmp(d, ".endproc")) { need_end(rest); if (block_close()) err_at("block close without open%s", ""); }
    else if (!strcmp(d, ".proc")) { need_end(rest); if (block_open()) err_at("blocks nested too deep (limit %s)", "MAXBLK"); }
    else if (!strcmp(d, ".macro") || !strcmp(d, ".endmacro") || !strcmp(d, ".endm") || !strcmp(d, ".exitm") || !strcmp(d, ".include"))
        err_at("run gkpp first: macros and includes are handled there (%s)", d);
    else if (!strcmp(d, ".align")) {
        struct ex e;
        const char *p = rest;
        if (eval_expr(&p, &e, 0)) return;
        if (e.v != 1 && e.v != 2 && e.v != 4 && e.v != 256) { err_at("illegal alignment%s", ""); return; }
        if (e.v > g_align) g_align = e.v;
        while (g_pc[g_segment] & (e.v - 1)) { if (seg_has_bytes()) emit1(0xEA); else g_pc[g_segment]++; }     /* padded with NOPs, as xa does */
    }
    else if (!strcmp(d, ".listbytes") || !strcmp(d, ".list") || !strcmp(d, ".xlist")) { }
    else if (!strcmp(d, ".org") || !strcmp(d, ".reloc") || !strcmp(d, ".bin") || !strcmp(d, ".fopt") || !strcmp(d, ".end"))
        err_at("unsupported: pseudo-op %s", d);
    else if (!strcmp(d, ".assert")) {
        struct ex e;
        const char *p = rest;
        if (g_pass != 2) return;                                     /* labels defined later are known in pass 2 only */
        if (eval_expr(&p, &e, 0)) return;
        if (!e.v) { char msg[80] = "assertion failed"; p = skipw(p); if (*p == ',') { p = skipw(p + 1); if (*p == '"') { scopy(msg, sizeof msg, p + 1); if (strchr(msg, '"')) *strchr(msg, '"') = 0; } } fatal(msg); }
    }
    else if (!strcmp(d, ".import") || !strcmp(d, ".importzp")) {
        const char *p = rest;
        for (;;) {
            char nm[48];
            int n = 0;
            p = skipw(p);
            while (idc(*p) && n < 47) nm[n++] = *p++;
            nm[n] = 0;
            if (!n) { err_at("bad .import%s", ""); return; }
            if (g_pass == 1 && as_declare_import(nm)) return;
            p = skipw(p);
            if (*p == ',') { p++; continue; }
            break;
        }
        need_end(p);
    }
    else err_at("unknown pseudo-op %s", w);
}

static void statement(char *s)
{
    const char *p = skipw(s);
    const char *w;
    int wl;
    char prefix = 0;
    const struct mn *m;

    if (!*p) return;
    g_seq++;

    if (*p == '*') {                                                   /* * = expr */
        const char *q = skipw(p + 1);
        if (*q == '=') {
            struct ex e;
            q++;
            err_at("unsupported: * = (absolute addresses in a relocatable file)%s", "");
            (void)e;
            return;
        }
    }
    if (*p == '-' || *p == '+' || *p == '&' || *p == '@') prefix = *p++;
    w = p;
    if (*p == '.') {                                                   /* a pseudo-op */
        p++;
        if (*p == '(' || *p == ')') p++; else while (idc(*p)) p++;
        directive(w, p - w, skipw(p));
        return;
    }
    while (idc(*p)) p++;
    wl = p - w;
    if (!wl) { err_at("syntax error: %s", w); return; }
    {
        const char *q = skipw(p);
        if (*q == '=' && q[1] != '=') {                                /* label = expr */
            struct ex e;
            uint16_t blk = prefix == '+' ? 0 : g_bt[g_bi];
            q++;
            if (eval_expr(&q, &e, 0)) return;
            if (e.unres && g_pass == 1) return;                         /* defined in pass 2, when the label is known */
            need_end(q);
            define_label(w, wl, blk, &e, prefix == '-');
            if (e.unres) g_sym[sym_find(w, wl)].defseq = 0xFFFF;
            return;
        }
    }
    {                                                                  /* label += expr (and -= *= /= |= &=) */
        const char *q = skipw(p);
        if (strchr("+-*/|&", *q) && q[1] == '=' && *q) {
            struct ex e;
            int i = sym_find(w, wl);
            char op = *q;
            val_t nv;
            q += 2;
            if (i < 0 || g_sym[i].fl != 1) { err_at("label of a compound assignment is not defined%s", ""); return; }
            if (eval_expr(&q, &e, 0)) return;
            if (e.unres) return;
            nv = op == '+' ? g_sym[i].val + e.v : op == '-' ? g_sym[i].val - e.v : op == '*' ? g_sym[i].val * e.v :
                 op == '/' ? (e.v ? g_sym[i].val / e.v : 0) : op == '|' ? (g_sym[i].val | e.v) : (g_sym[i].val & e.v);
            if (op == '/' && !e.v) { err_at("division by zero%s", ""); return; }
            g_sym[i].val = nv;
            return;
        }
    }
    m = prefix ? NULL : mn_find(w, wl);
    if (m) {
        instruction(m, p);
        return;
    }
    {                                                                  /* a label, maybe followed by an opcode */
        struct ex e;
        uint16_t blk = g_bt[g_bi];
        if (prefix == '+') blk = 0;
        else if (prefix == '&') blk = g_bi > 0 ? g_bt[g_bi - 1] : 0;
        e.v = g_pc[g_segment]; e.pfl = A_ADR | (g_segment << 8); e.lab = 0; e.fwd = e.unres = 0;
        if (g_segment == SEG_ABS) e.pfl = 0;
        define_label(w, wl, blk, &e, prefix == '-');
        p = skipw(p);
        if (*p == ':') p++;
        p = skipw(p);
        if (*p) {                                                      /* an opcode on the same statement */
            static char buf[MAXLINE];
            scopy(buf, sizeof buf, p);
            g_seq--;
            statement(buf);
        }
    }
}

/* splits a line at colons outside strings and runs the statements */
static char g_lbuf[MAXLINE];

void as_line(const char *line)
{
    char *buf = g_lbuf;
    char *s = buf, *t;
    int instr = 0;

    scopy(buf, MAXLINE, line);
    for (t = buf; ; t++) {
        if (*t == '"' || *t == '\'') {
            if (!instr) instr = *t; else if (instr == *t) instr = 0;
        } else if (*t == '\\' && instr && t[1]) {
            t++;
        }
        if ((*t == ':' && !instr) || !*t) {
            int last = !*t;
            *t = 0;
            trim_end(s);
            statement(s);
            if (last) break;
            s = t + 1;
        }
    }
}

void as_begin_pass(int pass)
{
    int i;
    g_pass = pass;
    g_seq = 0;
    blocks_reset();
    for (i = 0; i < SEG_MAX; i++) g_pc[i] = g_base[i];
    g_segment = SEG_TEXT;
    g_dsb = 0;
    (void)g_dsb;
}
