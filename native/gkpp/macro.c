/*
 * Copyright (c) 2026 Dirk Eibach
 * SPDX-License-Identifier: BSD-2-Clause
 *
 * Macros of gkpp, at the level of text lines:
 *
 *     .macro NAME p1, p2        ; definition: the lines up to .endmacro (or .endm) are kept as text
 *     lda #\p1                  ; \p1 or \1 is the first argument, \@ a number that is different for every expansion
 *     sta \p2
 *     .endmacro
 *     NAME 5, $10               ; call, arguments separated by commas (not inside quotes or parentheses)
 *     label NAME 5, $10         ; a label in front of a call is fine
 *
 * .exitm leaves the expansion. Macros may call macros (MAXMDEPTH deep). A macro name must not be an instruction mnemonic.
 */
#include <string.h>
#include "gkpp.h"

#define MAXMPARAM 8
struct mac { uint16_t name; uint16_t body; uint8_t nlen, np; uint16_t pname[MAXMPARAM]; };
static struct mac g_mac[MAXMAC];
static int g_nmac;
static char g_mpool[MACPOOL];
static int g_mtop;
static int g_rec = -1;                          /* macro being recorded, or -1 */
static int g_rec_skip;                          /* a definition with an error: its lines are skipped */
static uint16_t g_expn;                         /* expansion counter (\@) */
static uint8_t g_exitm;
static char g_mline[MAXMDEPTH + 1][MAXLINE];    /* statement text per depth */
static char g_mbody[MAXMDEPTH + 1][MAXLINE];    /* substituted body line per depth */
static char g_margs[MAXMDEPTH + 1][MAXLINE / 2];

static const char g_mn[] = "adcandaslbccbcsbeqbitbmibnebplbrabrkbvcbvsclcclcldcliclvcmpcpxcpydecdexdeyeorincinxinyjmpjsrldaldxldylsrnoporaphaphpphxphyplaplpplxplyrolrorrtirtssbcsecsedseistastxstystztaxtaytrbtsbtsxtxatxstya";

static int idc(int c) { return (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9') || c == '_'; }
static const char *skipw(const char *p) { while (*p == ' ' || *p == '\t') p++; return p; }

static int is_mnemonic(const char *w, int len)
{
    int i, k;
    if (len != 3) return 0;
    for (i = 0; g_mn[i]; i += 3) {
        for (k = 0; k < 3; k++) {
            char c = w[k];
            if (c >= 'A' && c <= 'Z') c += 'a' - 'A';
            if (c != g_mn[i + k]) break;
        }
        if (k == 3) return 1;
    }
    return 0;
}

static int mac_find(const char *w, int len)
{
    int i;
    for (i = 0; i < g_nmac; i++)
        if (g_mac[i].nlen == len && !memcmp(g_mpool + g_mac[i].name, w, len)) return i;
    return -1;
}

void mac_init(void) { g_nmac = 0; g_mtop = 0; g_rec = -1; g_rec_skip = 0; g_expn = 0; g_exitm = 0; }
int mac_open(void) { return g_rec >= 0 || g_rec_skip; }

static void begin(const char *rest)
{
    const char *p = skipw(rest);
    int len = 0, np = 0;
    struct mac *m;

    if (mac_open()) { err_at("macro definitions cannot be nested%s", ""); return; }
    while (idc(p[len])) len++;
    if (!len) { err_at("missing macro name%s", ""); g_rec_skip = 1; return; }
    if (is_mnemonic(p, len) || mac_find(p, len) >= 0) { err_at("macro name is an instruction or defined twice%s", ""); g_rec_skip = 1; return; }
    if (g_nmac >= MAXMAC) { err_at("too many macros (limit %s)", "MAXMAC"); g_rec_skip = 1; return; }
    m = &g_mac[g_nmac];
    if (g_mtop + len + 1 > MACPOOL) { err_at("macro pool full (limit %s)", "MACPOOL"); g_rec_skip = 1; return; }
    m->name = g_mtop; m->nlen = len;
    memcpy(g_mpool + g_mtop, p, len); g_mpool[g_mtop + len] = 0; g_mtop += len + 1;
    p = skipw(p + len);
    while (*p) {
        int k = 0;
        if (np >= MAXMPARAM || !idc(*p)) { err_at("bad macro parameter list%s", ""); g_rec_skip = 1; return; }
        if (g_mtop + 40 > MACPOOL) { err_at("macro pool full (limit %s)", "MACPOOL"); g_rec_skip = 1; return; }
        m->pname[np++] = g_mtop;
        while (idc(p[k])) g_mpool[g_mtop++] = p[k++];
        g_mpool[g_mtop++] = 0;
        p = skipw(p + k);
        if (*p == ',') p = skipw(p + 1);
    }
    m->np = np;
    m->body = g_mtop;
    g_rec = g_nmac;
}

static void end_def(void)
{
    if (g_rec >= 0) {
        if (g_mtop + 1 > MACPOOL) err_at("macro pool full (limit %s)", "MACPOOL");
        else g_mpool[g_mtop++] = 0;                                      /* the end of the body */
        g_nmac++;
    }
    g_rec = -1;
    g_rec_skip = 0;
}

static void record(const char *line)
{
    const char *p = skipw(line);
    int n;
    if (!strncmp(p, ".endmacro", 9) || !strncmp(p, ".endm", 5)) { end_def(); return; }
    if (g_rec >= 0) {
        n = strlen(p);
        if (g_mtop + n + 2 > MACPOOL) { err_at("macro pool full (limit %s)", "MACPOOL"); g_rec = -1; g_rec_skip = 1; return; }
        memcpy(g_mpool + g_mtop, p, n);
        g_mtop += n;
        g_mpool[g_mtop++] = '\n';
    }
}

static void line_d(const char *line, int depth);

/* the arguments: split at top level commas into buf, returns the count or -1 */
static int split_args(const char *p, char *buf, int size, const char **argv)
{
    int n = 0, used = 0;
    p = skipw(p);
    if (!*p) return 0;
    for (;;) {
        int lev = 0, instr = 0, k = 0;
        argv[n] = buf + used;
        while (*p && (instr || lev > 0 || *p != ',')) {
            if (*p == '"' || *p == '\'') { if (!instr) instr = *p; else if (instr == *p) instr = 0; }
            else if (!instr && *p == '(') lev++;
            else if (!instr && *p == ')') lev--;
            if (used + k + 2 >= size) { err_at("macro arguments too long%s", ""); return -1; }
            buf[used + k++] = *p++;
        }
        while (k > 0 && (buf[used + k - 1] == ' ' || buf[used + k - 1] == '\t')) k--;
        buf[used + k++] = 0;
        used += k;
        n++;
        if (n >= MAXMPARAM + 1) { err_at("too many macro arguments%s", ""); return -1; }
        if (*p == ',') { p = skipw(p + 1); continue; }
        break;
    }
    return n;
}

static void call(int mi, const char *argtext, int depth)
{
    struct mac *m = &g_mac[mi];
    const char *argv[MAXMPARAM + 1];
    int na;
    const char *b;
    uint16_t id;

    if (depth >= MAXMDEPTH) { err_at("macros nested too deep (limit %s)", "MAXMDEPTH"); return; }
    na = split_args(argtext, g_margs[depth], sizeof g_margs[depth], argv);
    if (na < 0) return;
    if (na != m->np) { err_at("wrong number of arguments for the macro %s", g_mpool + m->name); return; }
    id = ++g_expn;
    b = g_mpool + m->body;
    while (*b && !g_exitm) {
        const char *e = strchr(b, '\n');
        char *o = g_mbody[depth];
        int n = 0;
        const char *q;
        if (!e) break;
        for (q = b; q < e; ) {
            if (*q == '\\' && q + 1 < e) {
                const char *s = NULL;
                int k;
                q++;
                if (*q >= '1' && *q <= '9') { k = *q - '1'; if (k < na) s = argv[k]; else err_at("no such macro argument%s", ""); q++; }
                else if (*q == '@') {
                    char num[8];
                    num[0] = 0; scat_num(num, sizeof num, id); q++;
                    for (k = 0; num[k] && n < MAXLINE - 1; k++) o[n++] = num[k];
                    continue;
                } else if (idc(*q)) {
                    int l = 0;
                    while (q + l < e && idc(q[l])) l++;
                    for (k = 0; k < m->np; k++)
                        if ((int)strlen(g_mpool + m->pname[k]) == l && !memcmp(g_mpool + m->pname[k], q, l)) { s = argv[k]; break; }
                    if (k < m->np) q += l;
                    else { if (n < MAXLINE - 1) o[n++] = '\\'; continue; }
                } else { if (n < MAXLINE - 1) o[n++] = '\\'; continue; }
                for (; s && *s && n < MAXLINE - 1; s++) o[n++] = *s;
            } else if (n < MAXLINE - 1) o[n++] = *q++;
            else { err_at("macro line too long (limit %s)", "MAXLINE"); break; }
        }
        o[n] = 0;
        line_d(o, depth + 1);
        b = e + 1;
    }
    g_exitm = 0;
}

/* one statement (no colon outside quotes): a macro call, a macro directive, or a plain line */
static void statement(const char *s, int depth)
{
    const char *p = skipw(s), *w = p;
    int wl;

    if (!*p) return;
    if (*p == '.') {
        p++;
        while (idc(*p)) p++;
        wl = p - w;
        if (wl == 6 && !strncmp(w, ".macro", 6)) { begin(p); return; }
        if (wl == 6 && !strncmp(w, ".exitm", 6)) { if (!depth) err_at(".exitm outside a macro%s", ""); else g_exitm = 1; return; }
        if (wl == 8 && !strncmp(w, ".include", 8)) {
            char fn[96];
            int k = 0;
            const char *q = skipw(p);
            if (*q != '"') { err_at("bad .include%s", ""); return; }
            q++;
            while (*q && *q != '"' && k < 95) fn[k++] = *q++;
            fn[k] = 0;
            pp_include(fn);
            return;
        }
        if ((wl == 9 && !strncmp(w, ".endmacro", 9)) || (wl == 5 && !strncmp(w, ".endm", 5))) { err_at(".endmacro without .macro%s", ""); return; }
        out_line(s);
        return;
    }
    while (idc(*p)) p++;
    wl = p - w;
    if (wl > 0 && wl < 64) {
        int mi = mac_find(w, wl);
        if (mi >= 0) { call(mi, p, depth); return; }
        if (!is_mnemonic(w, wl) && *p && (*p == ' ' || *p == '\t')) {            /* label macro */
            const char *q = skipw(p), *w2 = q;
            int l2;
            while (idc(*q)) q++;
            l2 = q - w2;
            if (l2 > 0 && l2 < 64 && (mi = mac_find(w2, l2)) >= 0) {
                char lab[64];
                scopyn(lab, sizeof lab, w, wl);
                out_line(lab);
                call(mi, q, depth);
                return;
            }
        }
    }
    out_line(s);
}

static void line_d(const char *line, int depth)
{
    char *buf = g_mline[depth], *s, *t;
    int instr = 0;

    if (mac_open()) { record(line); return; }
    scopy(buf, MAXLINE, line);
    s = buf;
    for (t = buf; ; t++) {
        if (*t == '"' || *t == '\'') { if (!instr) instr = *t; else if (instr == *t) instr = 0; }
        else if (*t == '\\' && instr && t[1]) t++;
        if ((*t == ':' && !instr) || !*t) {
            int last = !*t;
            *t = 0;
            statement(s, depth);
            if (last || g_exitm) break;
            if (mac_open()) { record(t + 1); break; }                     /* a definition began in this line */
            s = t + 1;
        }
    }
}

int mac_line(const char *line)
{
    int e = g_errors;
    line_d(line, 0);
    return g_errors == e;
}
