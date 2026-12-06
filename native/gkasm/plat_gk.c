/*
 * Copyright (c) 2026 Dirk Eibach
 * SPDX-License-Identifier: BSD-2-Clause
 *
 * The GeckOS platform layer of gkasm and gkld (sdk/gk.h): files through gk_open/gk_read/gk_write, messages to the console.
 */
#include <string.h>
#include "gk.h"
#include "plat.h"

static int g_lasterr;
int p_lasterr(void) { return g_lasterr; }

static int open_retry(const char *name, char mode)
{
    int fd, tries = 0;
    do {
        fd = gk_open(name, mode);
        if (fd != GK_E_FLOCKED && fd != GK_E_FNOFIL) break;   /* a file that was just closed is locked for a moment: -41, or -36 ("not found") when it is reopened at once; a missing file gives -96 */
        gk_yield();
    } while (++tries < 200);
    return fd;
}

fh_t p_open_r(const char *name) { int fd = open_retry(name, GK_OPEN_RD); if (fd < 0) g_lasterr = fd; return fd < 0 ? -1 : fd; }

fh_t p_open_w(const char *name)
{
    int fd, tries = 0;
    do {
        gk_fcmd(GK_FC_DELETE, name);                         /* GK_OPEN_WR creates a new file and fails if it exists */
        fd = gk_open(name, GK_OPEN_WR);
        if (fd != GK_E_FLOCKED && fd != -38) break;
        gk_yield();
    } while (++tries < 50);
    if (fd < 0) g_lasterr = fd;
    return fd < 0 ? -1 : fd;
}

int p_read(fh_t f, void *buf, unsigned n)
{
    int r = gk_read(f, buf, n);
    return r == GK_E_EOF ? 0 : r;
}

int p_write(fh_t f, const void *buf, unsigned n)
{
    const char *p = buf;
    while (n) {
        int r = gk_write(f, p, n);
        if (r <= 0) return -1;
        p += r;
        n -= r;
    }
    return 0;
}

void p_close(fh_t f) { if (f >= 0) gk_close(f); }

void p_remove(const char *name) { gk_fcmd(GK_FC_DELETE, name); }

void p_puts(const char *s)                                   /* the console wants CR LF */
{
    while (*s) {
        const char *e = strchr(s, '\n');
        if (!e) { gk_write(GK_STDERR, s, strlen(s)); return; }
        if (e > s) gk_write(GK_STDERR, s, e - s);
        gk_write(GK_STDERR, "\r\n", 2);
        s = e + 1;
    }
}
