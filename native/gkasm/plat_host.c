/* Host platform layer for gkasm (stdio). */
#include <stdio.h>
#include <string.h>
#include "gkasm.h"

#define MAXF 16
static FILE *fp[MAXF];

static fh_t slot(FILE *f)
{
    int i;
    if (!f) return -1;
    for (i = 0; i < MAXF; i++)
        if (!fp[i]) { fp[i] = f; return i; }
    fclose(f);
    return -1;
}
fh_t p_open_r(const char *name) { return slot(fopen(name, "rb")); }
fh_t p_open_w(const char *name) { return slot(fopen(name, "wb")); }
int p_read(fh_t f, void *buf, unsigned n)
{
    size_t r = fread(buf, 1, n, fp[f]);
    if (r == 0 && ferror(fp[f])) return -1;
    return (int)r;
}
int p_write(fh_t f, const void *buf, unsigned n) { return fwrite(buf, 1, n, fp[f]) == n ? 0 : -1; }
void p_close(fh_t f) { if (f >= 0 && fp[f]) { fclose(fp[f]); fp[f] = NULL; } }
void p_remove(const char *name) { remove(name); }
int p_lasterr(void) { return 0; }
void p_puts(const char *s) { fputs(s, stderr); }
