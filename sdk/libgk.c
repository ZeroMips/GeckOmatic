/* C side of the GeckOS runtime: start-up (argument parsing), I/O on top of lib6502, the hooks of llvm-mos's libc. */
#include "gk.h"
#include <stdlib.h>

int main(int argc, char **argv);

#define GK_MAXARGS 16
static char *gk_argv[GK_MAXARGS + 1];

/* called by crt0 with the argument block: program name, 0, argument, 0, ..., 0 */
#ifdef GK_DEBUG
#define TRACE(c) gk_trace(c)
#else
#define TRACE(c)
#endif

void __gk_crt(const char *a) {
    int argc = 0;
    TRACE('P');
    while (*a && argc < GK_MAXARGS) {
        gk_argv[argc++] = (char *)a;
        while (*a++)
            ;
    }
    gk_argv[argc] = 0;
    TRACE('M');
    int r = main(argc, gk_argv);
    TRACE('X');
    gk_exit(r);
}

/* The display device is opened through fsdev, so it cannot see who opened it: the program sends "S" and its task, the device
 * then sends SIG_USR1 to that task at every vertical blank (os/arch/litex/devices/disp_xosera.a65). The device reads its stream from
 * the timer tick: the first signal comes within a tick (20 ms). */
int gk_frame_start(char fd) {
    int r = __gk_frame_sig();
    if (r < 0)
        return r;
    if ((r = gk_putc(fd, 'S')) < 0 || (r = gk_putc(fd, gk_getpid())) < 0)
        return r;
    return 0;
}

/* A frame that begins between the test and gk_pause() does not wake the task (the kernel only wakes a task that is already paused):
 * it then sleeps one frame longer, the next vertical blank wakes it. */
void gk_wait_frames(unsigned char n) {
    unsigned end = gk_frames() + n;
    while ((int)(gk_frames() - end) < 0)
        gk_pause();
}

int gk_read(int fd, void *buf, unsigned len) {
    struct gk_iov v = {buf, len};
    int r = __gk_fread(fd, &v);
    unsigned got = len - v.len;
    if (r < 0 && got == 0)
        return r == GK_E_EOF ? 0 : r;
    return got;
}

int gk_write(int fd, const void *buf, unsigned len) {
    struct gk_iov v = {(void *)buf, len};
    int r = __gk_fwrite(fd, &v);
    unsigned put = len - v.len;
    if (r < 0 && put == 0)
        return r;
    return put;
}

/* the console wants CR LF */
int putchar(int c) {
    if (c == '\n' && gk_putc(GK_STDOUT, '\r') < 0)
        return -1;
    return gk_putc(GK_STDOUT, c) < 0 ? -1 : c;
}

int getchar(void) {
    int c = gk_getc(GK_STDIN);
    return c < 0 ? -1 : c;
}

void exit(int code) {
    gk_exit(code);
}
