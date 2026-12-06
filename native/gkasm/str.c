/*
 * Copyright (c) 2026 Dirk Eibach
 * SPDX-License-Identifier: BSD-2-Clause
 *
 * The few string helpers gkasm and gkld use instead of snprintf (the libc printf is 8 KB of code on the 6502).
 */
#include "str.h"

/* copies at most n characters of src (n < 0: all) into dst of size max, always terminated; returns the length */
int scopyn(char *dst, int max, const char *src, int n)
{
    int i = 0;
    if (max <= 0) return 0;
    while (src[i] && (n < 0 || i < n) && i < max - 1) { dst[i] = src[i]; i++; }
    dst[i] = 0;
    return i;
}

int scopy(char *dst, int max, const char *src) { return scopyn(dst, max, src, -1); }

int scat(char *dst, int max, const char *src)
{
    int n = 0;
    while (dst[n]) n++;
    return n + scopyn(dst + n, max - n, src, -1);
}

int scatn(char *dst, int max, const char *src, int len)
{
    int n = 0;
    while (dst[n]) n++;
    return n + scopyn(dst + n, max - n, src, len);
}

/* decimal text of v appended to dst */
void scat_num(char *dst, int max, unsigned v)
{
    char t[6];
    int i = 0;
    do { t[i++] = '0' + v % 10; v /= 10; } while (v && i < 5);
    {
        char o[8];
        int k = 0;
        while (i) o[k++] = t[--i];
        o[k] = 0;
        scat(dst, max, o);
    }
}

void scat_hex(char *dst, int max, unsigned v)
{
    char t[5], o[6];
    int i = 0, k = 0;
    do { t[i++] = "0123456789abcdef"[v & 15]; v >>= 4; } while (v && i < 4);
    while (i) o[k++] = t[--i];
    o[k] = 0;
    scat(dst, max, o);
}

/* fmt with at most one %s, replaced by arg */
void sfmt1(char *dst, int max, const char *fmt, const char *arg)
{
    int n = 0;
    while (*fmt && n < max - 1) {
        if (fmt[0] == '%' && fmt[1] == 's') {
            n += scopyn(dst + n, max - n, arg ? arg : "", -1);
            fmt += 2;
        } else dst[n++] = *fmt++;
    }
    dst[n] = 0;
}
