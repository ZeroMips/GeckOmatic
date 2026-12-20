/* frames [n]: sleeps n (default 5) frames of the display without polling: a:display sends SIG_USR1 at every vertical blank
 * (os/arch/litex/devices/disp_xosera.a65), gk_wait_frames pauses the task until enough of them have arrived. Prints the frames
 * counted. Needs Xosera with its interrupt (gateware: IRQ source XOSERA_IRQ). */
#include <stdio.h>
#include "gk.h"

int main(int argc, char **argv)
{
    unsigned char n = 5;
    if (argc > 1) {
        n = 0;
        for (const char *p = argv[1]; *p >= '0' && *p <= '9'; p++)
            n = n * 10 + (*p - '0');
    }
    int fd = gk_open("a:display", GK_OPEN_WR);
    if (fd < 0) {
        printf("frames: a:display: %d\n", fd);
        return 1;
    }
    int r = gk_frame_start(fd);
    if (r < 0) {
        printf("frames: signal: %d\n", r);
        gk_close(fd);
        return 1;
    }
    gk_wait_frames(n);
    unsigned got = gk_frames();
    gk_close(fd);
    printf("frames %u of %u %s\n", got, n, got >= n ? "ok" : "FAIL");
    return got >= n ? 0 : 1;
}
