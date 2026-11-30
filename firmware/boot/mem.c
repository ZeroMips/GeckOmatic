/*
 * Copyright (c) 2026 Dirk Eibach
 * SPDX-License-Identifier: BSD-2-Clause
 */
#include "mem.h"
#include "hw.h"

#define MMU        0xeff0u
#define PAGE_SRC   10                        /* CPU $A000 */
#define PAGE_DST   11                        /* CPU $B000 */
#define PAGE_ONE   12                        /* CPU $C000, single bytes */

static volatile uint8_t *map(uint8_t page, uint8_t block)
{
	CSR8(MMU + page) = block;                /* the MMU registers are plain bytes */
	return (volatile uint8_t *)((uintptr_t)page << 12);
}

uint8_t phys_read8(uint32_t phys)
{
	return map(PAGE_ONE, (uint8_t)(phys >> 12))[(uint16_t)phys & 0xfff];
}

void phys_write8(uint32_t phys, uint8_t v)
{
	map(PAGE_ONE, (uint8_t)(phys >> 12))[(uint16_t)phys & 0xfff] = v;
}

void phys_copy(uint32_t dst, uint32_t src, uint32_t len)
{
	while (len) {
		uint16_t so = (uint16_t)src & 0xfff, d_o = (uint16_t)dst & 0xfff;
		uint16_t n = 4096 - (so > d_o ? so : d_o);
		if (n > len)
			n = (uint16_t)len;
		volatile uint8_t *s = map(PAGE_SRC, (uint8_t)(src >> 12)) + so;
		volatile uint8_t *d = map(PAGE_DST, (uint8_t)(dst >> 12)) + d_o;
		for (uint16_t i = 0; i < n; i++)
			d[i] = s[i];
		src += n;
		dst += n;
		len -= n;
	}
}

/* CRC-32 (zlib, polynomial 0xedb88320), a nibble table keeps it small */
uint32_t crc32_update(uint32_t crc, const uint8_t *p, uint16_t len)
{
	static const uint32_t t[16] = {
		0x00000000UL, 0x1db71064UL, 0x3b6e20c8UL, 0x26d930acUL, 0x76dc4190UL, 0x6b6b51f4UL, 0x4db26158UL, 0x5005713cUL,
		0xedb88320UL, 0xf00f9344UL, 0xd6d6a3e8UL, 0xcb61b38cUL, 0x9b64c2b0UL, 0x86d3d2d4UL, 0xa00ae278UL, 0xbdbdf21cUL,
	};
	while (len--) {
		crc ^= *p++;
		crc = (crc >> 4) ^ t[crc & 15];
		crc = (crc >> 4) ^ t[crc & 15];
	}
	return crc;
}

uint32_t phys_crc32(uint32_t phys, uint32_t len)
{
	uint32_t crc = 0xffffffffUL;
	while (len) {
		uint16_t off = (uint16_t)phys & 0xfff;
		uint16_t n = 4096 - off;
		if (n > len)
			n = (uint16_t)len;
		crc = crc32_update(crc, (const uint8_t *)map(PAGE_SRC, (uint8_t)(phys >> 12)) + off, n);
		phys += n;
		len -= n;
	}
	return ~crc;
}

void mem_restore(void)
{
	CSR8(MMU + PAGE_SRC) = PAGE_SRC;
	CSR8(MMU + PAGE_DST) = PAGE_DST;
	CSR8(MMU + PAGE_ONE) = PAGE_ONE;
	CSR8(MMU + 9) = 9;                       /* net.c: MAC transmit SRAM window */
	CSR8(MMU + 13) = 13;                     /* net.c: MAC receive SRAM window */
}

void flash_window_set(uint32_t offset)
{
	CSR8(FLASH_WINDOW) = (uint8_t)(offset >> 16);
}

uint32_t flash_phys(uint32_t offset)
{
	return FLASH_PHYS + (offset & 0xffffUL);
}
