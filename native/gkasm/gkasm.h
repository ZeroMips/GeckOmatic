/*
 * Copyright (c) 2026 Dirk Eibach
 * SPDX-License-Identifier: BSD-2-Clause
 *
 * gkasm: a 6502 macro assembler for GeckOS (xa65 syntax, o65 output), see docs/PLAN-native-asm.md.
 * The same sources build for the host (cc, plat_host.c) and for GeckOS (llvm-mos, plat_gk.c).
 * All table sizes are fixed (no malloc on GeckOS): see the limits below.
 */
#ifndef GKASM_H
#define GKASM_H

#include <stdint.h>
#include <stddef.h>

/* ---- limits (every table is static; running out is an error that names the table) ---- */
#ifndef MAXLINE
#define MAXLINE   512      /* longest logical line (after continuation lines and macro expansion) */
#endif
#ifndef MAXSYM
#define MAXSYM    900      /* symbols */
#endif
#ifndef NAMEPOOL
#define NAMEPOOL  9000     /* bytes of symbol names */
#endif
#ifndef MAXBLK
#define MAXBLK    16       /* depth of .( .) */
#endif
#ifndef MAXUND
#define MAXUND    200      /* undefined (imported) labels used */
#endif

#include "plat.h"

/* ---- segments (xa numbering) ---- */
#define SEG_ABS   0
#define SEG_UNDEF 1
#define SEG_TEXT  2
#define SEG_DATA  3
#define SEG_BSS   4
#define SEG_ZERO  5
#define SEG_MAX   6
#define SEG_UNDEFZP 7

/* relocation type bits (o65), or'ed with the segment in bits 8..11 of an "afl" word */
#define A_ADR   0x8000
#define A_HIGH  0x4000
#define A_LOW   0x2000

#ifdef VAL16
typedef uint16_t val_t;      /* GeckOS build: 16 bit values (32 bit arithmetic costs a lot of code on the 6502) */
#else
typedef int32_t val_t;
#endif

/* ---- errors ---- */
extern int g_errors;
void err_at(const char *fmt, const char *arg);     /* "file:line: message", counts the error */
void warn_at(const char *fmt, const char *arg);
void fatal(const char *msg);

/* ---- source reader (src.c): the preprocessed text of gkpp, with its "#line N file" markers ---- */
int  src_open(const char *file);                   /* 0 on success */
int  src_line(char *out);                          /* next line (comment and white space at the end removed): 1 = got one, 0 = end */
void src_close(void);
const char *src_file(void);
int  src_lineno(void);

/* ---- assembler (asm.c) ---- */
struct asm_opts { int use_cmos; };
extern struct asm_opts g_opts;
void as_begin_pass(int pass);
void as_line(const char *line);
void as_end_pass1(void);
int  as_declare_import(const char *name);
int  as_names_used(void);          /* -Lname */
/* output (o65w.c) */
int  out_begin(const char *name);
void out_header(void);
void out_align(int bits);
void out_objmode(void);
void out_text_byte(uint8_t b);
void out_data_byte(uint8_t b);
void out_reloc(int seg, uint16_t addr, uint16_t afl, uint16_t ulab, uint8_t lowbyte);
int  out_finish(void);
void out_abort(void);                              /* closes and removes the output and the temporary files */

/* segment bookkeeping shared by asm.c and o65w.c */
extern val_t g_pc[SEG_MAX];
extern val_t g_base[SEG_MAX];
extern int   g_segment;
extern int   g_align;
extern int   g_nolink;

/* symbols, needed by the writer for the globals list and the undefined list */
struct sym {
    uint16_t name;     /* offset into the name pool */
    uint8_t  len;
    uint8_t  fl;       /* 0 placeholder (referenced, not defined), 1 defined, 2 import (-L / .import), 3 importzp */
    uint8_t  afl;      /* segment of the value */
    uint16_t blk;      /* block the label lives in (0 = global) */
    uint16_t next;     /* hash chain */
    uint16_t defseq;   /* statement number of the definition in pass 1 */
    uint16_t born;     /* statement number where the symbol was created (in pass 1) */
    uint16_t uidx;     /* index in the undefined list + 1 (0 = none yet) */
    val_t    val;
};
extern struct sym g_sym[MAXSYM];
extern int g_nsym;
extern char g_names[NAMEPOOL];
extern uint16_t g_und[MAXUND];
extern int g_nund;

#endif
