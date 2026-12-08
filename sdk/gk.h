/* GeckOS C API (sdk/libgk.s, sdk/libgk.c): the lib6502 calls a C program needs, as plain functions. Results are `int`: >= 0 is the value, < 0 the GeckOS error code (GK_E_*).
 * printf, puts, getchar ... of the llvm-mos libc work on the console (standard output goes to stream GK_STDOUT, '\n' is sent as CR LF).
 * main() may be `int main(void)` or `int main(int argc, char **argv)`: argc/argv come from the argument block lib6502 passes to the program (the program name is argv[0]); the return value is the exit code. */
#ifndef GK_H
#define GK_H

#define GK_STDIN  0xfd
#define GK_STDOUT 0xfe
#define GK_STDERR 0xff

#define GK_OPEN_RD 0
#define GK_OPEN_WR 1
#define GK_OPEN_RW 2
#define GK_OPEN_AP 3

#define GK_FC_RENAME 16
#define GK_FC_DELETE 17
#define GK_FC_MKDIR  18
#define GK_FC_RMDIR  19

#define GK_E_NOTIMP  (-1)
#define GK_E_NOMEM   (-4)
#define GK_E_EOF     (-10)
#define GK_E_FNOFIL  (-36)
#define GK_E_FLOCKED (-41)           /* a file that was just closed stays locked for a moment: retry (gk_yield) */

struct gk_iov {
    void *buf;
    unsigned len;
};

int gk_putc(char fd, char c);
int gk_getc(char fd);
int gk_getc_nb(char fd);                             /* does not block: the byte, GK_E_EOF, or another error if nothing is there yet */
int gk_open(const char *name, char mode);
int gk_close(char fd);
int gk_read(int fd, void *buf, unsigned len);       /* bytes read (0 at the end of the file) or an error */
int gk_write(int fd, const void *buf, unsigned len);
int gk_fcmd(char op, const char *names);             /* GK_FC_*: names is "name",0 (rename: "name",0,"new name without drive or directory",0); 0 or an error */
void gk_exit(char code) __attribute__((noreturn));
void gk_yield(void);
void gk_trace(char c);                               /* debugging: a letter straight to the console UART, no operating system involved */

int __gk_fread(char fd, struct gk_iov *iov);
int __gk_fwrite(char fd, struct gk_iov *iov);


#endif
