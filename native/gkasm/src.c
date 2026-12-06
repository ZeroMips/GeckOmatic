/*
 * Copyright (c) 2026 Dirk Eibach
 * SPDX-License-Identifier: BSD-2-Clause
 *
 * The line reader of gkasm: the output of gkpp (or a plain source without preprocessor directives). "#line N file" markers
 * give the position in the original source for the messages; ";" comments are removed (strings are respected).
 */
#include <string.h>
#include "gkasm.h"
#include "str.h"

static fh_t g_fh = -1;
static int g_n, g_pos;
static uint8_t g_buf[256];
static char g_file[96];
static int g_lineno;

const char *src_file(void) { return g_file; }
int src_lineno(void) { return g_lineno; }

int src_open(const char *file)
{
    g_fh = p_open_r(file);
    if (g_fh < 0) return -1;
    g_n = g_pos = 0;
    scopy(g_file, sizeof g_file, file);
    g_lineno = 0;
    return 0;
}

void src_close(void) { if (g_fh >= 0) p_close(g_fh); g_fh = -1; }

static int rd_c(void)
{
    if (g_pos >= g_n) {
        g_n = p_read(g_fh, g_buf, sizeof g_buf);
        g_pos = 0;
        if (g_n <= 0) { g_n = 0; return -1; }
    }
    return g_buf[g_pos++];
}

int src_line(char *out)
{
    for (;;) {
        int n = 0, c, got = 0, instr = 0, lit = 0, esc = 0, cut = 0;
        while ((c = rd_c()) >= 0) {
            got = 1;
            if (c == '\n') break;
            if (c == '\r' || cut) continue;
            if (lit) {                                                      /* 'x' or '\x' */
                if (lit == 1) lit = (c == '\\') ? 2 : 3;
                else if (lit == 2) lit = 3;
                else { lit = 0; if (c != '\'') goto normal; }
            } else if (instr) {
                if (esc) esc = 0; else if (c == '\\') esc = 1; else if (c == instr) instr = 0;
            } else if (c == '"') instr = c;
            else if (c == '\'') lit = 1;
            else if (c == ';') { cut = 1; continue; }
normal:
            if (n < MAXLINE - 1) out[n++] = (char)c;
            else if (n == MAXLINE - 1) { err_at("line too long (limit %s)", "MAXLINE"); n++; }
        }
        if (!got) return 0;
        if (n >= MAXLINE) n = MAXLINE - 1;
        while (n > 0 && (out[n - 1] == ' ' || out[n - 1] == '\t')) n--;
        out[n] = 0;
        g_lineno++;
        if (!strncmp(out, "#line ", 6)) {                                   /* position marker of gkpp */
            const char *p = out + 6;
            int v = 0;
            while (*p >= '0' && *p <= '9') v = v * 10 + *p++ - '0';
            while (*p == ' ') p++;
            if (*p) scopy(g_file, sizeof g_file, p);
            g_lineno = v - 1;
            continue;
        }
        if (out[0] == '#' && out[1] >= 'a' && out[1] <= 'z') { err_at("run gkpp first: preprocessor directives are handled there%s", ""); continue; }
        return 1;
    }
}
