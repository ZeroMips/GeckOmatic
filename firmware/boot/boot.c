/*
 * Copyright (c) 2026 Dirk Eibach
 * SPDX-License-Identifier: BSD-2-Clause
 *
 * Boot from the SPI flash: the table at flash offset 0x200000 (tools/flash_layout.py: magic GKFL, version 1, entries of 32 bytes: name[12],
 * flash offset, length, physical load address, flags, pad) lists the images. Entries with a physical address are copied there (BRAM for the
 * ROM modules, library and kernel, main RAM for the FAT disk image); then the CPU jumps through the reset vector the kernel image carries.
 */
#include <stdint.h>
#include "boot.h"
#include "floppy.h"
#include "console.h"
#include "hw.h"
#include "mem.h"
#include "spi.h"

#define TABLE_MAX_ENTRIES 8

static uint8_t table[8 + 32 * TABLE_MAX_ENTRIES];

static uint32_t le32(const uint8_t *p)
{
	return (uint32_t)p[0] | ((uint32_t)p[1] << 8) | ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}

static int read_table(void)
{
	flash_read_to_phys(FLASH_BOOT_OFFSET, (uint32_t)(uintptr_t)table, sizeof table);
	return table[0] == 'G' && table[1] == 'K' && table[2] == 'F' && table[3] == 'L' && table[4] == 1 && table[5] == 0;
}

int flash_has_boot_table(void)
{
	uint32_t id = flash_id();                   /* 0x20ba18 (N25Q128A), 0xef4017 (W25Q64JV): any part that answers; 0 and 0xffffff mean no flash */
	return id != 0 && id != 0xffffffUL && id != 0xffffUL && read_table();
}

/* Loads the images of `table` and jumps to the kernel. ram_base = 0: the images are read from the flash; otherwise the whole boot data (a file in the
 * layout of the flash at 0x200000: tools/flash_image.py) is in physical memory at ram_base and an image at flash offset X is at ram_base + X - 0x200000. */
static int run_table(uint32_t ram_base)
{
	uint8_t count = table[6];
	if (count > TABLE_MAX_ENTRIES)
		count = TABLE_MAX_ENTRIES;
	uint8_t have_kernel = 0;
	for (uint8_t i = 0; i < count; i++) {
		const uint8_t *e = table + 8 + 32 * i;
		uint32_t off = le32(e + 12), len = le32(e + 16), phys = le32(e + 20), flags = le32(e + 24);
		if (!phys || !len)
			continue;                                   /* read through the flash window by the OS, not copied */
		puts_("  ");
		for (uint8_t k = 0; k < 12 && e[k]; k++)
			putc_((char)e[k]);
		puts_(ram_base ? ": ram 0x" : ": flash 0x"); put_hex(ram_base ? ram_base + off - FLASH_BOOT_OFFSET : off, 6); puts_(" -> 0x"); put_hex(phys, 5); puts_(", "); put_size(len); puts_("\n");
		if (!ram_base)
			flash_read_to_phys(off, phys, len);
		else if (ram_base + off - FLASH_BOOT_OFFSET != phys)          /* the FAT image can already be where it belongs */
			phys_copy(phys, ram_base + off - FLASH_BOOT_OFFSET, len);
		if (flags & 1)
			have_kernel = 1;
	}
	if (!have_kernel) {
		puts_("no kernel image in the boot table\n");
		return 0;
	}
	puts_("Booting...\n");
	while (!csr_read8(UART_TXEMPTY))                    /* let the last characters out */
		;
	mem_restore();
	__asm__ volatile("jmp (0xfffc)");
	for (;;)
		;
}

int boot_flash(void)
{
	if (!flash_has_boot_table())
		return 0;
	return run_table(0);
}

int boot_ram(uint32_t phys)
{
	for (uint16_t i = 0; i < sizeof table; i++)
		table[i] = phys_read8(phys + i);
	if (!(table[0] == 'G' && table[1] == 'K' && table[2] == 'F' && table[3] == 'L' && table[4] == 1 && table[5] == 0)) {
		puts_("no GKFL boot table at the start of the file\n");
		return 0;
	}
	return run_table(phys);
}

#define FLOPPY_BUF 0x10000UL                   /* like `netboot`: the FAT image of a flash-layout file lands at its load address 0x50000 */
#define FLOPPY_MAX 0xd8000UL                   /* up to the FAT cache at 0xE8000 (floppy.c) */

int boot_floppy(const char *name)
{
	if (!floppy_present()) {
		puts_("this gateware has no floppy reader\n");
		return 0;
	}
	if (!floppy_load(name, FLOPPY_BUF, FLOPPY_MAX))
		return 0;
	return boot_ram(FLOPPY_BUF);
}
