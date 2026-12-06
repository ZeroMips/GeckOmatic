/* how many files can be open at the same time, depending on how much of the 47 KB the program itself uses */
#include <stdio.h>
#include <string.h>
#include "gk.h"

static volatile char big[BIGSZ + 1];

int main(void)
{
    int fd[10], i, n = 0;
    char name[8];
    big[BIGSZ] = 1;
    for (i = 0; i < 10; i++) {
        name[0] = 't'; name[1] = '0' + i; name[2] = '.'; name[3] = 'x'; name[4] = 0;
        gk_fcmd(GK_FC_DELETE, name);
        fd[i] = gk_open(name, GK_OPEN_WR);
        if (fd[i] < 0) { printf("big %d: file %d fails: %d\n", BIGSZ, i, fd[i]); break; }
        n++;
    }
    printf("big %d: %d files open\n", BIGSZ, n);
    for (i = 0; i < n; i++) gk_close(fd[i]);
    for (i = 0; i < 10; i++) { name[0] = 't'; name[1] = '0' + i; name[2] = '.'; name[3] = 'x'; name[4] = 0; gk_fcmd(GK_FC_DELETE, name); }
    return 0;
}
