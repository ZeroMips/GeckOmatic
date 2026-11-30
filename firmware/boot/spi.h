/*
 * Copyright (c) 2026 Dirk Eibach
 * SPDX-License-Identifier: BSD-2-Clause
 *
 * SPI flash (Micron N25Q128A13, 16 MB on the Versa; Winbond W25Q64JV, 8 MB on the Colorlight i9) through the LiteSPI master CSRs; the same protocol as tools/spiflash.py and
 * litex/soc/software/liblitespi/spiflash.c. Reads go through the memory mapped window (mem.h).
 */
#ifndef SPI_H
#define SPI_H

#include <stdint.h>

#ifndef FLASH_SIZE
#define FLASH_SIZE        0x1000000UL      /* 16 MB (Versa); the Colorlight i9 has 8 MB: make FLASH_SIZE=0x800000 */
#endif
#define FLASH_SECTOR      0x10000UL        /* 64 KB erase unit (opcode 0xD8) */
#define FLASH_PAGE        256
#define FLASH_BOOT_OFFSET 0x200000UL       /* below this is the FPGA bitstream: never written by the firmware */

uint32_t flash_id(void);                   /* JEDEC ID: 0x20ba18 for the N25Q128A (Versa), 0xef4017 for the W25Q64JV (Colorlight i9) */
uint8_t  flash_status(void);
void     flash_erase_sector(uint32_t addr);
void     flash_program_page(uint32_t addr, const uint8_t *data, uint16_t len);   /* len <= 256, within one page, multiple of 4 */
/* Erase the sectors covering offset..offset+len, program from physical memory, verify by CRC. 1 = ok. Refuses the bitstream area. */
int      flash_write_from_phys(uint32_t offset, uint32_t phys_src, uint32_t len);
void     flash_read_to_phys(uint32_t offset, uint32_t phys_dst, uint32_t len);   /* copy through the window */
uint32_t flash_crc32(uint32_t offset, uint32_t len);

#endif
