/*
 * Copyright (c) 2026 Dirk Eibach
 * SPDX-License-Identifier: BSD-2-Clause
 *
 * gkasm [-R] [-c] [-XMASM] [-LNAME] [-DNAME=TEXT] [-Idir] -o out.o65 source.a65
 * A 6502 macro assembler in xa65 syntax with o65 output (relocating mode), see docs/PLAN-native-asm.md.
 */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "str.h"
#include "gkasm.h"

extern void out_align(int bits);

static void msg_head(char *b, int max)
{
    scopy(b, max, src_file());
    scat(b, max, ":");
    scat_num(b, max, src_lineno());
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

static int g_verbose;

static int run_pass(int pass, const char *src)
{
    char line[MAXLINE];

    as_begin_pass(pass);
    if (src_open(src)) {
        char b[80];
        b[0] = 0; scat(b, sizeof b, "gkasm: cannot open the source file <"); scat(b, sizeof b, src); scat(b, sizeof b, "> (error "); scat_num(b, sizeof b, -p_lasterr()); scat(b, sizeof b, ")\n");
        p_puts(b);
        return -1;
    }
    while (src_line(line)) as_line(line);
    src_close();
    return 0;
}

int main(int argc, char **argv)
{
    const char *src = NULL, *out = NULL;
    int i, relmode = 0;

    for (i = 1; i < argc; i++) {
        const char *a = argv[i];
        if (a[0] == '-' && a[1]) {
            switch (a[1]) {
            case 'R': relmode = 1; break;
            case 'c': out_objmode(); g_nolink = 1; break;
            case 'v': g_verbose = 1; break;
            case 'X': break;                                          /* -XMASM and friends: accepted */
            case 'L': if (as_declare_import(a + 2)) return 2; break;
            case 'o': out = a[2] ? a + 2 : (i + 1 < argc ? argv[++i] : NULL); break;
            default: p_puts("gkasm: unknown option\n"); return 2;
            }
        } else src = a;
    }
    if (!src || !out || !relmode) {
        p_puts("usage: gkasm -R [-c] [-LNAME] -o out.o65 source.pp   (the source is the output of gkpp)\n");
        return 2;
    }
    if (run_pass(1, src)) return 2;
    if (g_errors) { p_puts("gkasm: errors in pass 1\n"); return 1; }
    if (out_begin(out)) { p_puts("gkasm: cannot create the output file\n"); return 2; }
    out_header();
    if (run_pass(2, src)) { out_abort(); return 2; }
    if (g_errors) { p_puts("gkasm: errors in pass 2\n"); out_abort(); return 1; }
    out_finish();
    if (g_verbose) {
        char b[200];
        b[0] = 0;
        scat(b, sizeof b, "gkasm: "); scat_num(b, sizeof b, g_nsym); scat(b, sizeof b, " symbols (");
        scat_num(b, sizeof b, as_names_used()); scat(b, sizeof b, " of "); scat_num(b, sizeof b, NAMEPOOL); scat(b, sizeof b, " name bytes)\n");
        p_puts(b);
    }
    return 0;
}
