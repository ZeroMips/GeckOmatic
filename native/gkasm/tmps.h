/* One temporary file that carries several byte streams (kinds 0..3) as tagged records: a GeckOS program can have only four files open at once. */
#ifndef GK_TMPS_H
#define GK_TMPS_H
#include <stdint.h>
#include "plat.h"
int  ts_open(const char *name);                    /* creates the file; 0 on success */
void ts_put(int kind, uint8_t b);
void ts_close_write(void);                         /* flushes every kind and closes */
int  ts_copy(int kind, fh_t out);                  /* appends the bytes of one kind to the open file out; 0 on success */
void ts_remove(void);
void ts_name(char *dst, int max, const char *out);   /* NAME.EXT -> NAME.tmp */
#endif
