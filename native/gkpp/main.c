/*
 * Copyright (c) 2026 Dirk Eibach
 * SPDX-License-Identifier: BSD-2-Clause
 *
 * gkpp [-DNAME=TEXT] [-Idir] -o out.pp source.a65
 * Stage 1 of the native assembler: #include, #define, #if, .macro. The output has plain assembler lines for gkasm, with
 * "#line N file" markers so that gkasm names the position in the original source in its messages.
 */
#include <stdlib.h>
#include <string.h>
#include "gkpp.h"

int g_errors;
static fh_t g_out = -1;
static char g_obuf[256];
static int g_on;
static int g_asm_line;                    /* the line number gkasm will give the next output line */
static char g_asm_file[96];
static int g_start;                       /* first line of the source line being processed */
static int g_marked;

static void put(const char *s, int n)
{
    while (n > 0) {
        int k = n < (int)sizeof g_obuf - g_on ? n : (int)sizeof g_obuf - g_on;
        memcpy(g_obuf + g_on, s, k);
        g_on += k; s += k; n -= k;
        if (g_on == (int)sizeof g_obuf) {
            if (p_write(g_out, g_obuf, g_on)) { p_puts("gkpp: write error\n"); exit(2); }
            g_on = 0;
        }
    }
}

static void puts_nl(const char *s) { put(s, strlen(s)); put("\n", 1); }

void out_line(const char *s)
{
    if (!g_marked) {                                                    /* the position of this source line, if gkasm would not know it */
        g_marked = 1;
        if (g_asm_line != g_start || strcmp(g_asm_file, pp_file())) {
            char m[140];
            scopy(m, sizeof m, "#line "); scat_num(m, sizeof m, g_start); scat(m, sizeof m, " "); scat(m, sizeof m, pp_file());
            puts_nl(m);
            g_asm_line = g_start;
            scopy(g_asm_file, sizeof g_asm_file, pp_file());
        }
    }
    puts_nl(s);
    g_asm_line++;
}

static void msg_head(char *b, int max)
{
    scopy(b, max, pp_file());
    scat(b, max, ":");
    scat_num(b, max, pp_lineno());
    scat(b, max, ": ");
}

void err_at(const char *fmt, const char *arg)
{
    static char b[200], m[160];
    sfmt1(m, sizeof m, fmt, arg);
    msg_head(b, sizeof b);
    scat(b, sizeof b, m);
    scat(b, sizeof b, "\n");
    p_puts(b);
    g_errors++;
}

void warn_at(const char *fmt, const char *arg)
{
    static char b[200], m[160];
    sfmt1(m, sizeof m, fmt, arg);
    msg_head(b, sizeof b);
    scat(b, sizeof b, "warning: ");
    scat(b, sizeof b, m);
    scat(b, sizeof b, "\n");
    p_puts(b);
}

void fatal(const char *msg)
{
    static char b[200];
    msg_head(b, sizeof b);
    scat(b, sizeof b, "fatal: ");
    scat(b, sizeof b, msg);
    scat(b, sizeof b, "\n");
    p_puts(b);
    exit(2);
}

extern int pp_linestart(void);

int main(int argc, char **argv)
{
    const char *src = NULL, *out = NULL;
    char line[MAXLINE];
    int i, verbose = 0;

    pp_init();
    mac_init();
    for (i = 1; i < argc; i++) {
        const char *a = argv[i];
        if (a[0] == '-' && a[1]) {
            switch (a[1]) {
            case 'D': pp_define_cmdline(a + 2); break;
            case 'I': if (a[2]) pp_add_incdir(a + 2); else if (i + 1 < argc) pp_add_incdir(argv[++i]); break;
            case 'o': out = a[2] ? a + 2 : (i + 1 < argc ? argv[++i] : NULL); break;
            case 'X': case 'R': case 'c': break;                          /* xa options that mean nothing here */
            case 'v': verbose = 1; break;
            default: p_puts("gkpp: unknown option\n"); return 2;
            }
        } else src = a;
    }
    if (!src || !out) { p_puts("usage: gkpp [-DNAME=TEXT] [-Idir] -o out.pp source.a65\n"); return 2; }
    if (pp_open(src)) { p_puts("gkpp: cannot open the source file\n"); return 2; }
    g_out = p_open_w(out);
    if (g_out < 0) { p_puts("gkpp: cannot create the output file\n"); return 2; }
    while (pp_line(line)) {
        g_start = pp_linestart();
        g_marked = 0;
        mac_line(line);
    }
    pp_close_all();
    if (mac_open()) err_at("unterminated .macro at the end of the source%s", "");
    if (!pp_depth_ok()) err_at("unclosed #if at the end of the source%s", "");
    if (g_on && p_write(g_out, g_obuf, g_on)) { p_puts("gkpp: write error\n"); return 2; }
    p_close(g_out);
    if (g_errors) { p_remove(out); return 1; }
    if (verbose) {
        int nd = 0, np = 0;
        char b[100];
        pp_stats(&nd, &np);
        b[0] = 0; scat(b, sizeof b, "gkpp: "); scat_num(b, sizeof b, nd); scat(b, sizeof b, " #defines ("); scat_num(b, sizeof b, np);
        scat(b, sizeof b, " of "); scat_num(b, sizeof b, DEFPOOL); scat(b, sizeof b, " bytes)\n");
        p_puts(b);
    }
    return 0;
}
