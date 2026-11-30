/*
 * Copyright (c) 2026 Dirk Eibach
 * SPDX-License-Identifier: BSD-2-Clause
 */
#ifndef FLOPPY_H
#define FLOPPY_H

#include <stdint.h>

int      floppy_present(void);                              /* 1 if the gateware has the floppy reader (CSR floppy_*) */
uint32_t floppy_load(const char *name, uint32_t dst, uint32_t max);   /* file `name` (8.3, any case: "GKFL.BIN") of the FAT12 disk in the drive -> physical memory dst; returns its size, 0 if it failed (prints why) */
void     floppy_off(void);                                  /* motor off */

#endif
