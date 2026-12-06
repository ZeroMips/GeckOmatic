/* String helpers (str.c) used instead of snprintf. */
#ifndef GK_STR_H
#define GK_STR_H
#include <stdint.h>
int  scopyn(char *dst, int max, const char *src, int n);
int  scopy(char *dst, int max, const char *src);
int  scat(char *dst, int max, const char *src);
int  scatn(char *dst, int max, const char *src, int len);
void scat_num(char *dst, int max, unsigned v);
void scat_hex(char *dst, int max, unsigned v);
void sfmt1(char *dst, int max, const char *fmt, const char *arg);
#endif
