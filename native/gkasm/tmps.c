/*
 * Copyright (c) 2026 Dirk Eibach
 * SPDX-License-Identifier: BSD-2-Clause
 */
#include "tmps.h"
#include "str.h"

#define KINDS 4
#define KBUF 64
static fh_t g_tf = -1;
static char g_tfname[100];
static struct { uint8_t n; uint8_t buf[KBUF]; } g_k[KINDS];

static void kflush(int kind)
{
    uint8_t hdr[2];
    if (!g_k[kind].n) return;
    hdr[0] = kind; hdr[1] = g_k[kind].n;
    if (p_write(g_tf, hdr, 2) || p_write(g_tf, g_k[kind].buf, g_k[kind].n)) { p_puts("write error on the temporary file\n"); }
    g_k[kind].n = 0;
}

int ts_open(const char *name)
{
    int i;
    scopy(g_tfname, sizeof g_tfname, name);
    for (i = 0; i < KINDS; i++) g_k[i].n = 0;
    g_tf = p_open_w(name);
    return g_tf < 0 ? -1 : 0;
}

void ts_put(int kind, uint8_t b)
{
    if (g_k[kind].n == KBUF) kflush(kind);
    g_k[kind].buf[g_k[kind].n++] = b;
}

void ts_close_write(void)
{
    int i;
    for (i = 0; i < KINDS; i++) kflush(i);
    p_close(g_tf);
    g_tf = -1;
}

int ts_copy(int kind, fh_t out)
{
    fh_t f = p_open_r(g_tfname);
    uint8_t hdr[2], buf[KBUF];
    if (f < 0) return -1;
    while (p_read(f, hdr, 2) == 2) {
        int n = hdr[1], got = 0, r;
        while (got < n && (r = p_read(f, buf + got, n - got)) > 0) got += r;
        if (got != n) { p_close(f); return -1; }
        if (hdr[0] == kind && p_write(out, buf, n)) { p_close(f); return -1; }
    }
    p_close(f);
    return 0;
}

void ts_remove(void)
{
    if (g_tf >= 0) { p_close(g_tf); g_tf = -1; }
    p_remove(g_tfname);
}

/* the name of the temporary file: the output name with its extension replaced by .tmp (8.3 names have one dot) */
void ts_name(char *dst, int max, const char *out)
{
    int n = scopy(dst, max, out), i;
    for (i = n; i > 0 && dst[i - 1] != '/' && dst[i - 1] != ':'; i--)
        if (dst[i - 1] == '.') { dst[i - 1] = 0; break; }
    scat(dst, max, ".tmp");
}
