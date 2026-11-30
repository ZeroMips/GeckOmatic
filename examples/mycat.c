/* A small cat for GeckOS in C: prints the files named on the command line (gk_open / gk_read, no printf). Try: tools/gkrun.py examples/mycat.c --cmd "mycat board.txt" */
#include <stdio.h>
#include "gk.h"

int main(int argc, char **argv) {
    char buf[64];
    if (argc < 2) {
        puts("usage: mycat file ...");
        return 1;
    }
    for (int i = 1; i < argc; i++) {
        int fd = gk_open(argv[i], GK_OPEN_RD);
        if (fd < 0) {
            printf("%s: cannot open (error %d)\n", argv[i], fd);
            continue;
        }
        int n;
        while ((n = gk_read(fd, buf, sizeof buf)) > 0)
            for (int k = 0; k < n; k++)
                putchar(buf[k]);
        gk_close(fd);
    }
    return 0;
}
