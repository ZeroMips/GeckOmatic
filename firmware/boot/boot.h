/*
 * Copyright (c) 2026 Dirk Eibach
 * SPDX-License-Identifier: BSD-2-Clause
 */
#ifndef BOOT_H
#define BOOT_H

#include <stdint.h>

int  flash_has_boot_table(void);       /* 1 if the flash answers and holds a GKFL boot table at 0x200000 */
int  boot_ram(uint32_t phys);          /* the same from a flash-layout file in physical memory (tftp'd); returns 0 if that is not possible */
int  boot_floppy(const char *name);    /* the same from a flash-layout file (default name GKFL.BIN) in the root directory of the FAT12 floppy in the drive; returns 0 if that is not possible */
int  boot_flash(void);                 /* load the images of the boot table and jump to the kernel; returns 0 if that is not possible */

#endif
