/*
 * Copyright (c) 2026 Dirk Eibach
 * SPDX-License-Identifier: BSD-2-Clause
 *
 * The preprocessor of gkpp (stage 1 of the native assembler): logical lines (continuation lines, comments removed), #include,
 * #define (with arguments), #undef, #if/#ifdef/#ifndef/#else/#endif, #echo/#print/#error. Same language as xa65's preprocessor,
 * except that #if and #print only know constants (no labels, no program counter): the assembler state is not here.
 */
#include <string.h>

#include <stdio.h>
#include "gkpp.h"

#ifndef XPOOL
#define XPOOL (24 * MAXLINE)
#endif
#define MAXPARAM 8
#define MAXXDEPTH 10


/* ---------------------------------------------------------------- file stack */
struct inc {
    fh_t fh;
    char name[96];
    int lineno;
    uint16_t pos, len;
    uint8_t in_block;                 /* inside a block comment */
    uint8_t cond0;                    /* #if depth when the file was opened */
    char buf[256];
};
static struct inc g_inc[MAXINC];
static int g_ninc;
static char g_incdir[MAXINCDIR][INCDIRLEN];
static int g_nincdir;
static char g_raw[MAXLINE];
static char g_ebuf[MAXLINE];
static int g_lstart;
int pp_linestart(void) { return g_lstart + 1; }

const char *pp_file(void) { return g_ninc ? g_inc[g_ninc - 1].name : "(none)"; }
int pp_lineno(void) { return g_ninc ? g_inc[g_ninc - 1].lineno : 0; }
void pp_add_incdir(const char *d) { if (g_nincdir < MAXINCDIR) { scopy(g_incdir[g_nincdir++], INCDIRLEN, d); } }

static int rd_c(struct inc *f)
{
    if (f->pos >= f->len) {
        int n = p_read(f->fh, f->buf, sizeof f->buf);
        if (n <= 0) return -1;
        f->len = n;
        f->pos = 0;
    }
    return (unsigned char)f->buf[f->pos++];
}

/*
 * One logical line of a file: continuation lines joined, comments removed, strings untouched.
 * Returns 0 at the end of the file (even if no newline ended the last line, a last line comes first).
 */
static int rd_logical(struct inc *f, char *out, int max)
{
    int n = 0, c, instr = 0, got = 0, esc = 0, lit = 0;

    for (;;) {
        c = rd_c(f);
        if (c < 0) { if (!got) return 0; break; }
        got = 1;
        if (c == '\r') continue;
        if (c == '\n') {
            f->lineno++;
            if (n > 0 && out[n - 1] == '\\' && !instr) {            /* continuation: the line goes on, a space for the break */
                out[n - 1] = ' ';
                continue;
            }
            break;
        }
        if (f->in_block) {                                              /* skip up to the end of the block comment */
            if (c == '*') {
                int d = rd_c(f);
                if (d == '/') { f->in_block = 0; if (n < max - 1) out[n++] = ' '; }
                else if (d >= 0) { f->pos--; }
            }
            continue;
        }
        if (lit) {                                                      /* inside 'x' or '\x': nothing in it is special */
            if (lit == 1) lit = (c == '\\') ? 2 : 3;
            else if (lit == 2) lit = 3;
            else { lit = 0; if (c != '\'') goto normal; }
        } else if (instr) {
            if (esc) esc = 0; else if (c == '\\') esc = 1; else if (c == '"') instr = 0;
        } else if (c == '"') {
            instr = 1;
        } else if (c == '\'') {
            lit = 1;
        } else if (c == ';') {                                          /* comment up to the end of the line */
            while ((c = rd_c(f)) >= 0 && c != '\n') ;
            f->lineno++;
            break;
        } else if (c == '/') {
            int d = rd_c(f);
            if (d == '*') { f->in_block = 1; continue; }
            if (d == '/') {
                while ((c = rd_c(f)) >= 0 && c != '\n') ;
                f->lineno++;
                break;
            }
            if (d >= 0) f->pos--;
        }
normal:
        if (n < max - 1) out[n++] = (char)c;
        else if (n == max - 1) { err_at("line too long (limit %s bytes)", "MAXLINE"); n++; }
    }
    if (n >= max) n = max - 1;
    out[n] = 0;
    return 1;
}

/* ---------------------------------------------------------------- #define table */
struct def { uint16_t off; uint8_t nlen; int8_t np; };
static struct def g_def[MAXDEF];
static int g_ndef;
static char g_dpool[DEFPOOL];
static int g_dtop;

static int g_ncond;
static int g_xtop;
void pp_init(void) { g_ndef = 0; g_dtop = 0; g_ninc = 0; g_ncond = 0; g_xtop = 0; }
void pp_stats(int *ndef, int *dpool) { if (g_ndef > *ndef) *ndef = g_ndef; if (g_dtop > *dpool) *dpool = g_dtop; }

static int isid0(int c) { return (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || c == '_'; }
static int isid(int c) { return isid0(c) || (c >= '0' && c <= '9'); }
static int issp(int c) { return c == ' ' || c == '\t'; }

static int def_find(const char *s, int len)
{
    int i;
    for (i = g_ndef - 1; i >= 0; i--)
        if (g_def[i].nlen == len && g_def[i].np != -2 && !memcmp(g_dpool + g_def[i].off, s, len)) return i;
    return -1;
}

/* name [params] body from "text": text points at the name */
static void def_add(const char *p)
{
    const char *q = p;
    int len, np = -1, i;
    char *d;

    if (!isid0(*q)) { err_at("bad #define: %s", p); return; }
    while (isid(*q)) q++;
    len = q - p;
    if (g_ndef >= MAXDEF) { err_at("too many #defines (limit %s)", "MAXDEF"); return; }
    d = g_dpool + g_dtop;
    if (g_dtop + len + 3 > DEFPOOL) { err_at("#define pool full (limit %s)", "DEFPOOL"); return; }
    memcpy(d, p, len);
    g_def[g_ndef].off = g_dtop;
    g_def[g_ndef].nlen = len;
    d += len;
    *d++ = 0;
    if (*q == '(') {                                                    /* macro function */
        np = 0;
        q++;
        for (;;) {
            while (issp(*q)) q++;
            if (*q == ')') { q++; break; }
            if (!isid0(*q) || np >= MAXPARAM) { err_at("bad parameter list in #define %s", p); return; }
            while (isid(*q)) { if (d - g_dpool >= DEFPOOL - 2) { err_at("#define pool full (limit %s)", "DEFPOOL"); return; } *d++ = *q++; }
            *d++ = 0;
            np++;
            while (issp(*q)) q++;
            if (*q == ',') q++;
        }
    }
    while (issp(*q)) q++;
    i = strlen(q);
    while (i > 0 && issp(q[i - 1])) i--;
    if ((d - g_dpool) + i + 1 > DEFPOOL) { err_at("#define pool full (limit %s)", "DEFPOOL"); return; }
    memcpy(d, q, i);
    d[i] = 0;
    g_def[g_ndef].np = np;
    g_ndef++;
    g_dtop = (d - g_dpool) + i + 1;
}

void pp_define_cmdline(const char *s)
{
    char buf[128];
    const char *eq = strchr(s, '=');
    if (eq) { scopyn(buf, sizeof buf, s, (int)(eq - s)); scat(buf, sizeof buf, " "); scat(buf, sizeof buf, eq + 1); }
    else { scopy(buf, sizeof buf, s); scat(buf, sizeof buf, " 1"); }
    def_add(buf);
}

/* ---------------------------------------------------------------- expansion */
static char g_xpool[XPOOL];
static int g_xtop;

static char *xalloc(int n)
{
    char *p;
    if (g_xtop + n > XPOOL) return NULL;
    p = g_xpool + g_xtop;
    g_xtop += n;
    return p;
}

/* append to out (size max), position *n; returns 0 on overflow */
static int put(char *out, int *n, int max, char c)
{
    if (*n >= max - 1) return 0;
    out[(*n)++] = c;
    return 1;
}

static int expand(const char *in, char *out, int *n, int max, int depth);

static int expand_args(const char *body, const char *params, int np, char **args, char *out, int *n, int max, int depth)
{
    /* substitute the parameter names in the body by the (already expanded) arguments, into a work buffer, then rescan it */
    char *w = xalloc(MAXLINE);
    int wn = 0, i, k, ok = 1;
    const char *p = body;

    if (!w) { err_at("macro nesting too deep (%s)", "XPOOL"); return 0; }
    while (*p) {
        if (*p == '"') {
            do { if (!put(w, &wn, MAXLINE, *p)) ok = 0; p++; } while (*p && *p != '"');
            if (*p) { put(w, &wn, MAXLINE, *p); p++; }
        } else if (isid0(*p) && !(p > body && (isid(p[-1]) || p[-1] == '$'))) {
            const char *q = p, *pn = params;
            while (isid(*q)) q++;
            for (k = 0; k < np; k++) {
                if ((int)strlen(pn) == q - p && !memcmp(pn, p, q - p)) break;
                pn += strlen(pn) + 1;
            }
            if (k < np) { for (i = 0; args[k][i]; i++) if (!put(w, &wn, MAXLINE, args[k][i])) ok = 0; }
            else for (i = 0; p + i < q; i++) if (!put(w, &wn, MAXLINE, p[i])) ok = 0;
            p = q;
        } else {
            if (!put(w, &wn, MAXLINE, *p)) ok = 0;
            p++;
        }
    }
    w[wn] = 0;
    if (!ok) err_at("macro expansion too long (limit %s)", "MAXLINE");
    return expand(w, out, n, max, depth + 1);
}

static int expand(const char *in, char *out, int *n, int max, int depth)
{
    const char *p = in;
    int save = g_xtop;

    if (depth > MAXXDEPTH) { err_at("#define nesting too deep (%s)", in); return 0; }
    while (*p) {
        if (*p == '"') {                                                /* a string: copy as it is */
            if (!put(out, n, max, *p++)) goto full;
            while (*p) {
                if (*p == '\\' && p[1]) { if (!put(out, n, max, *p++)) goto full; }
                else if (*p == '"') break;
                if (!put(out, n, max, *p++)) goto full;
            }
            if (*p && !put(out, n, max, *p++)) goto full;
        } else if (*p == '\'' && ((p[1] == '\\' && p[3] == '\'') || (p[1] && p[2] == '\''))) {      /* a character constant */
            int k = p[1] == '\\' ? 4 : 3;
            while (k--) if (!put(out, n, max, *p++)) goto full;
        } else if (isid0(*p) && !(p > in && (isid(p[-1]) || p[-1] == '$'))) {
            const char *q = p;
            int d, len;
            while (isid(*q)) q++;
            len = q - p;
            d = def_find(p, len);
            if (d < 0 || g_def[d].np < -1) {
                while (p < q) if (!put(out, n, max, *p++)) goto full;
            } else if (g_def[d].np < 0) {                              /* object-like */
                const char *body = g_dpool + g_def[d].off + len + 1;
                p = q;
                if (!expand(body, out, n, max, depth + 1)) goto bad;
            } else {                                                    /* function-like: needs "(" */
                const char *r = q;
                const char *params = g_dpool + g_def[d].off + len + 1, *body = params;
                char *args[MAXPARAM];
                int na = 0, np = g_def[d].np, k;

                for (k = 0; k < np; k++) body += strlen(body) + 1;
                while (issp(*r)) r++;
                if (*r != '(') {                                        /* not a call */
                    while (p < q) if (!put(out, n, max, *p++)) goto full;
                    continue;
                }
                r++;
                for (;;) {                                              /* split the arguments at top level commas */
                    const char *a = r;
                    int lev = 0;
                    char *raw, *ex;
                    int en = 0;
                    while (*r && (lev > 0 || (*r != ',' && *r != ')'))) {
                        if (*r == '(') lev++;
                        else if (*r == ')') lev--;
                        else if (*r == '"') { r++; while (*r && *r != '"') { if (*r == '\\' && r[1]) r++; r++; } if (!*r) break; }
                        r++;
                    }
                    if (!*r) { err_at("missing ) in call of %s", g_dpool + g_def[d].off); goto bad; }
                    if (na >= MAXPARAM) { err_at("too many arguments (limit %s)", "MAXPARAM"); goto bad; }
                    raw = xalloc(r - a + 1);
                    ex = xalloc(MAXLINE);
                    if (!raw || !ex) { err_at("macro nesting too deep (%s)", "XPOOL"); goto bad; }
                    memcpy(raw, a, r - a);
                    raw[r - a] = 0;
                    k = strlen(raw);
                    while (k > 0 && issp(raw[k - 1])) raw[--k] = 0;
                    for (k = 0; issp(raw[k]); k++) ;
                    if (!expand(raw + k, ex, &en, MAXLINE, depth + 1)) goto bad;
                    ex[en] = 0;
                    args[na++] = ex;
                    if (*r == ')') { r++; break; }
                    r++;
                }
                if (na == 1 && np == 0 && !args[0][0]) na = 0;
                if (na != np) { err_at("wrong number of arguments in call of %s", g_dpool + g_def[d].off); goto bad; }
                p = r;
                if (!expand_args(body, params, np, args, out, n, max, depth)) goto bad;
            }
        } else {
            if (!put(out, n, max, *p++)) goto full;
        }
    }
    g_xtop = save;
    return 1;
full:
    err_at("line too long after #define expansion (limit %s)", "MAXLINE");
bad:
    g_xtop = save;
    return 0;
}

void pp_expand(const char *in, char *out, int max)
{
    int n = 0;
    g_xtop = 0;
    if (!expand(in, out, &n, max, 0)) n = 0;
    out[n] = 0;
}

/* ---------------------------------------------------------------- conditionals */
struct cond { uint8_t active, parent, taken, seen_else; };
static struct cond g_cond[MAXCOND + 1];
static int g_ncond;

int pp_depth_ok(void) { return g_ncond == 0; }

static int emitting(void) { return g_ncond == 0 || g_cond[g_ncond - 1].active; }

static int dir_is(const char *p, const char *name, const char **rest)
{
    int n = strlen(name);
    if (strncmp(p, name, n) || isid(p[n])) return 0;
    p += n;
    while (issp(*p)) p++;
    *rest = p;
    return 1;
}

static void push_cond(int v)
{
    struct cond *c;
    if (g_ncond >= MAXCOND) { err_at("#if nested too deep (limit %s)", "MAXCOND"); return; }
    c = &g_cond[g_ncond];
    c->parent = g_ncond ? g_cond[g_ncond - 1].active : 1;
    g_ncond++;
    c->active = c->parent && v;
    c->taken = c->active;
    c->seen_else = 0;
}



/* pushes an include file (#include and .include) */
int pp_include(const char *fn)
{
    char path[INCDIRLEN + 48];
    fh_t fh;
    struct inc *f;
    int i;

    if (g_ninc >= MAXINC) { err_at("#include nested too deep (limit %s)", "MAXINC"); return -1; }
    fh = p_open_r(fn);
    for (i = 0; fh < 0 && i < g_nincdir; i++) {
        scopy(path, sizeof path, g_incdir[i]); scat(path, sizeof path, "/"); scat(path, sizeof path, fn);
        fh = p_open_r(path);
    }
    if (fh < 0) { err_at("cannot open include file %s", fn); return -1; }
    f = &g_inc[g_ninc++];
    f->fh = fh;
    strncpy(f->name, fn, sizeof f->name - 1);
    f->name[sizeof f->name - 1] = 0;
    f->lineno = 0; f->pos = f->len = 0; f->in_block = 0; f->cond0 = g_ncond;
    return 0;
}

/* returns 1 and a line for the assembler, 0 at the end of all input */
int pp_line(char *out)
{
    for (;;) {
        char *p;
        const char *r;
        struct inc *f;

        if (!g_ninc) return 0;
        f = &g_inc[g_ninc - 1];
        g_lstart = f->lineno;
        if (!rd_logical(f, g_raw, sizeof g_raw)) {
            p_close(f->fh);
            if (g_ncond > f->cond0) warn_at("unclosed #if at the end of %s", f->name);
            g_ninc--;
            continue;
        }
        p = g_raw;
        while (issp(*p)) p++;
        if (*p == '#' && isid0(p[1])) {
            p++;
            if (dir_is(p, "ifdef", &r)) {
                int len = 0; while (isid(r[len])) len++;
                if (emitting()) push_cond(def_find(r, len) >= 0); else push_cond(0);
            } else if (dir_is(p, "ifndef", &r)) {
                int len = 0; while (isid(r[len])) len++;
                if (emitting()) push_cond(def_find(r, len) < 0); else push_cond(0);
            } else if (dir_is(p, "if", &r)) {
                val_t v = 0;
                if (emitting()) {
                    pp_expand(r, g_ebuf, MAXLINE);
                    if (const_eval(g_ebuf, &v)) v = 0;
                    push_cond(v != 0);
                } else push_cond(0);
            } else if (dir_is(p, "else", &r)) {
                if (!g_ncond) err_at("#else without #if%s", "");
                else {
                    struct cond *c = &g_cond[g_ncond - 1];
                    if (c->seen_else) err_at("second #else%s", "");
                    c->seen_else = 1;
                    c->active = c->parent && !c->taken;
                    c->taken = 1;
                }
            } else if (dir_is(p, "endif", &r)) {
                if (!g_ncond) err_at("#endif without #if%s", ""); else g_ncond--;
            } else if (!emitting()) {
                /* all other directives are skipped */
            } else if (dir_is(p, "include", &r)) {
                char fn[96];
                int k = 0;
                char delim = *r == '<' ? '>' : '"';
                if (*r != '"' && *r != '<') { err_at("bad #include: %s", r); continue; }
                r++;
                while (*r && *r != delim && k < 95) fn[k++] = *r++;
                fn[k] = 0;
                pp_include(fn);
            } else if (dir_is(p, "define", &r)) {
                def_add(r);
            } else if (dir_is(p, "undef", &r)) {
                int len = 0, d;
                while (isid(r[len])) len++;
                d = def_find(r, len);
                if (d >= 0) g_def[d].np = -2;                          /* gone */
            } else if (dir_is(p, "echo", &r)) {
                p_puts(r); p_puts("\n");
            } else if (dir_is(p, "print", &r)) {
                val_t v;
                pp_expand(r, g_ebuf, MAXLINE);
                if (!const_eval(g_ebuf, &v)) {
                    char b[48];
                    b[0] = 0; scat(b, sizeof b, " = "); scat_num(b, sizeof b, v); scat(b, sizeof b, " ($"); scat_hex(b, sizeof b, v); scat(b, sizeof b, ")\n");
                    p_puts(r); p_puts(b);
                }
            } else if (dir_is(p, "error", &r)) {
                err_at("%s", r);
                fatal("assembly stopped by #error");
            } else if (dir_is(p, "iflused", &r) || dir_is(p, "ifldef", &r)) {
                err_at("unsupported: #iflused and #ifldef (the preprocessor stage knows no labels)%s", "");
            } else {
                err_at("unknown preprocessor directive: %s", p);
            }
            continue;
        }
        if (!emitting()) continue;
        pp_expand(g_raw, out, MAXLINE);
        return 1;
    }
}

int pp_open(const char *file)
{
    fh_t fh = p_open_r(file);
    struct inc *f;
    if (fh < 0) return -1;
    if (g_ninc) { p_close(fh); return -1; }
    f = &g_inc[g_ninc++];
    f->fh = fh;
    strncpy(f->name, file, sizeof f->name - 1);
    f->name[sizeof f->name - 1] = 0;
    f->lineno = 0; f->pos = f->len = 0; f->in_block = 0; f->cond0 = 0;
    return 0;
}

void pp_close_all(void)
{
    while (g_ninc) p_close(g_inc[--g_ninc].fh);
}
