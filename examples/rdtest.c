//
// Copyright (c) 2026 Dirk Eibach
// SPDX-License-Identifier: BSD-2-Clause
//
// Read a file in 1 KB chunks and print its length and a Fletcher style checksum (a read speed and data check of the block drivers, e.g. `rdtest d:blocks.bin`).

#include <stdio.h>
#include <stdlib.h>
#include "gk.h"

static unsigned char buf[1024];

int main(int argc, char **argv) {
    unsigned s1 = 0, s2 = 0, i;
    unsigned long total = 0;
    int fd, n;
    if (argc < 2) {
        printf("usage: rdtest file\n");
        return 1;
    }
    fd = gk_open(argv[1], GK_OPEN_RD);
    if (fd < 0) {
        printf("open error %d\n", fd);
        return 1;
    }
    while ((n = gk_read(fd, buf, sizeof buf)) > 0) {
        for (i = 0; i < (unsigned)n; i++) {
            s1 += buf[i];
            s2 += s1;
        }
        total += n;
    }
    gk_close(fd);
    printf("rdtest: %lu bytes, sum %04x%04x, last read %d\n", total, s2, s1, n);
    return 0;
}
