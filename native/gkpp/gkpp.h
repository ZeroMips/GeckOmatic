/*
 * Copyright (c) 2026 Dirk Eibach
 * SPDX-License-Identifier: BSD-2-Clause
 *
 * gkpp: the preprocessor and macro stage of the native assembler (docs/PLAN-native-asm.md). It reads xa65 source, handles
 * #include/#define/#if.../.macro and writes plain assembler lines for gkasm. All tables are static.
 */
#ifndef GKPP_H
#define GKPP_H

#include <stdint.h>
#include <stddef.h>
#include "../gkasm/plat.h"
#include "../gkasm/str.h"

#ifndef MAXLINE
#define MAXLINE   512      /* longest logical line (after continuation lines and expansion) */
#endif
#ifndef MAXDEF
#define MAXDEF    400      /* #define entries */
#endif
#ifndef DEFPOOL
#define DEFPOOL   6000     /* bytes of #define names, parameters and bodies */
#endif
#ifndef MAXINC
#define MAXINC    4        /* include depth */
#endif
#ifndef MAXCOND
#define MAXCOND   15       /* depth of #if */
#endif
#ifndef MAXINCDIR
#define MAXINCDIR 4
#endif
#ifndef INCDIRLEN
#define INCDIRLEN 128      /* longest -I directory */
#endif
#ifndef INCBUF
#define INCBUF    256      /* read buffer of an open file */
#endif
#ifndef MAXMAC
#define MAXMAC    48       /* macros */
#endif
#ifndef MACPOOL
#define MACPOOL   2048     /* bytes of macro names, parameters and bodies */
#endif
#ifndef MAXMDEPTH
#define MAXMDEPTH 4        /* macro expansion depth */
#endif

#ifdef VAL16
typedef uint16_t val_t;
#else
typedef int32_t val_t;
#endif

extern int g_errors;
void err_at(const char *fmt, const char *arg);
void warn_at(const char *fmt, const char *arg);
void fatal(const char *msg);

/* pp.c */
void pp_init(void);
void pp_define_cmdline(const char *def);           /* -DNAME=text */
void pp_add_incdir(const char *dir);
int  pp_open(const char *file);                    /* 0 on success */
int  pp_include(const char *file);                 /* push an include file (#include and .include) */
int  pp_line(char *out);                           /* next logical line with the #defines expanded: 1 = got one, 0 = end */
void pp_close_all(void);
int  pp_depth_ok(void);                            /* 0 if #if blocks are still open at the end */
void pp_expand(const char *in, char *out, int max);
void pp_stats(int *ndef, int *dpool);
const char *pp_file(void);
int  pp_lineno(void);
/* ceval.c */
int  const_eval(const char *s, val_t *v);          /* 0 on success; message already given on failure */
/* macro.c */
void mac_init(void);
int  mac_line(const char *line);                   /* returns 1 and calls out_line() for the lines of the source line, 0 on error */
int  mac_open(void);                               /* 1 if a macro definition is still open */
void out_line(const char *s);                      /* main.c: a line for the assembler */

#endif
