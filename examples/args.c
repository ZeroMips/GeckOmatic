#include <stdio.h>
#include "gk.h"

/* shows the argument block GeckOS hands to the program, without printf */
extern char *__gk_argp;

static void hex(unsigned char v) {
    const char *d = "0123456789abcdef";
    putchar(d[v >> 4]);
    putchar(d[v & 15]);
}

int main(int argc, char **argv) {
    unsigned char *p = (unsigned char *)__gk_argp;
    putchar('c'); putchar('='); putchar('0' + argc); putchar(' ');
    putchar('p'); putchar('='); hex((unsigned)p >> 8); hex((unsigned)p & 255); putchar('\n');
    for (int i = 0; i < 16; i++) { hex(p[i]); putchar(' '); }
    putchar('\n');
    for (int i = 0; i < argc; i++) { puts(argv[i]); }
    return 0;
}
