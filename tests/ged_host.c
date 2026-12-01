/* Host shim for the GeckOS SDK calls ged.c uses (tests/test_ged.py): the console is stdin/stdout, files are plain files, gk_fcmd works on host paths. */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <fcntl.h>
#include "gk.h"

int gk_getc(char fd) {
    unsigned char c;
    if (read(0, &c, 1) != 1)
        return GK_E_EOF;
    return c;
}
int gk_open(const char *n, char mode) {
    int fd;
    if (mode == GK_OPEN_RD)
        fd = open(n, O_RDONLY);
    else
        fd = open(n, O_WRONLY | O_CREAT | O_EXCL, 0644);   /* like fsfat: writing needs a new file */
    if (fd < 0)
        return mode == GK_OPEN_RD ? -96 : -38;       /* fsfat: -96 for a missing file */
    return fd;
}
int gk_close(char fd) { return close(fd); }
int gk_read(int fd, void *b, unsigned n) { return read(fd, b, n); }
int gk_write(int fd, const void *b, unsigned n) {
    if (fd == GK_STDOUT)
        fd = 1;
    return write(fd, b, n);
}
void gk_exit(char c) { exit(c); }
void gk_yield(void) {}
int gk_fcmd(char op, const char *names) {
    if (op == GK_FC_DELETE)
        return unlink(names) ? -96 : 0;
    if (op == GK_FC_RENAME) {
        char to[512];
        const char *slash = strrchr(names, '/');
        const char *second = names + strlen(names) + 1;
        size_t d = slash ? slash - names + 1 : 0;
        memcpy(to, names, d);
        strcpy(to + d, second);
        return rename(names, to) ? -44 : 0;
    }
    return -1;
}
