/* printf with numbers and strings (the libc of the llvm-mos SDK works on the console): tools/gkrun.py examples/printf.c --cmd "printf" */
#include <stdio.h>
#include "gk.h"

int main(void) {
    printf("string %s, char %c, decimal %d, unsigned %u, hex %04x, long %ld\n", "text", 'x', -42, 65535u, 0xbeef, 123456L);
    return 0;
}
