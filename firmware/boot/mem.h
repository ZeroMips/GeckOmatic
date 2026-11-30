/*
 * Copyright (c) 2026 Dirk Eibach
 * SPDX-License-Identifier: BSD-2-Clause
 *
 * Physical memory of the SoC as the 6502 reaches it: 1 MiB in 4 KB blocks through the MMU (gateware/mmu.py): blocks $00-$0F BRAM, $10-$EF main
 * RAM (DDR3), $F0-$FF a 64 KB window of the SPI flash whose position is the local register FLASH_WINDOW (64 KB units). The firmware uses
 * CPU pages 10, 11 and 12 ($A000-$CFFF, part of the area the GeckOS images are loaded to) as windows for these accesses; they are not identity
 * mapped while the firmware runs (mem_restore() before jumping to a loaded image). The firmware itself stays below $8000.
 */
#ifndef MEM_H
#define MEM_H

#include <stdint.h>

#define PHYS_SIZE      0x100000UL
#define FLASH_BLOCK0   0xF0                 /* first physical block of the flash window */
#define FLASH_PHYS     0xF0000UL            /* physical address of the flash window */
#define FLASH_WINDOW   0xef80u              /* local register: 64 KB unit of the flash seen in $F0-$FF */

uint8_t  phys_read8(uint32_t phys);
void     phys_write8(uint32_t phys, uint8_t v);
void     phys_copy(uint32_t dst, uint32_t src, uint32_t len);     /* physical to physical, ranges must not overlap */
uint32_t crc32_update(uint32_t crc, const uint8_t *p, uint16_t len);
uint32_t phys_crc32(uint32_t phys, uint32_t len);
void     mem_restore(void);                                       /* identity map for the pages the firmware used */

/* the flash through the window: offset in the 16 MB flash */
void     flash_window_set(uint32_t offset);                       /* selects the 64 KB unit that contains offset */
uint32_t flash_phys(uint32_t offset);                             /* physical address of that offset after flash_window_set() */

#endif
