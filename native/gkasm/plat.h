/* The platform layer shared by gkasm and gkld: plat_host.c (stdio) and plat_gk.c (GeckOS). */
#ifndef GK_PLAT_H
#define GK_PLAT_H

/* ---- platform (plat_host.c, plat_gk.c) ---- */
typedef int fh_t;                                  /* >= 0 is a handle */
fh_t p_open_r(const char *name);                   /* < 0 on failure */
fh_t p_open_w(const char *name);                   /* creates, replaces an existing file */
int  p_read(fh_t f, void *buf, unsigned n);        /* bytes read, 0 at the end, < 0 on error */
int  p_write(fh_t f, const void *buf, unsigned n); /* 0 on success */
void p_close(fh_t f);
void p_remove(const char *name);
int  p_lasterr(void);                              /* the error code of the last failed open */
void p_puts(const char *s);                        /* messages: stderr on the host, the console on GeckOS */


#endif
