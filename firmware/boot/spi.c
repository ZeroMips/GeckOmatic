/*
 * Copyright (c) 2026 Dirk Eibach
 * SPDX-License-Identifier: BSD-2-Clause
 */
#include "spi.h"
#include "console.h"
#include "hw.h"
#include "mem.h"
#include "timer.h"

#ifdef SPIFLASH_MASTER_CS

#define CMD_WREN 0x06
#define CMD_RDSR 0x05
#define CMD_RDID 0x9f
#define CMD_PP   0x02
#define CMD_SE   0xd8

/* one transfer of `bits` (<= 32) bits, single line, MSB first; the value is right aligned */
static uint32_t xfer(uint32_t value, uint8_t bits)
{
	csr_write32(SPIFLASH_MASTER_PHYCONFIG, (uint32_t)bits | (1UL << 8) | (1UL << 16));     /* len, width 1, mask 1 (DQ0 output) */
	csr_write32(SPIFLASH_MASTER_RXTX, value);
	while (!(csr_read8(SPIFLASH_MASTER_STATUS) & 2))                                      /* rx ready */
		;
	return csr_read32(SPIFLASH_MASTER_RXTX);
}

static void drain(void)
{
	while (csr_read8(SPIFLASH_MASTER_STATUS) & 2)
		(void)csr_read32(SPIFLASH_MASTER_RXTX);
}

static void cs(uint8_t on)
{
	csr_write8(SPIFLASH_MASTER_CS, on);
}

uint32_t flash_id(void)
{
	drain();
	cs(1);
	xfer(CMD_RDID, 8);
	uint32_t id = xfer(0, 8) & 0xff;
	id = (id << 8) | (xfer(0, 8) & 0xff);
	id = (id << 8) | (xfer(0, 8) & 0xff);
	cs(0);
	return id;
}

uint8_t flash_status(void)
{
	drain();
	cs(1);
	xfer(CMD_RDSR, 8);
	uint8_t sr = (uint8_t)xfer(0, 8);
	cs(0);
	return sr;
}

/* The status register is polled after CS went high: the flash needs a moment to start the operation and set WIP (the slow USB host tool never
 * sees this). Without the delay the next write enable and page program arrive while the flash is busy and are ignored. */
static void wait_ready(void)
{
	delay_us(20);
	while (flash_status() & 1)
		;
}

static void write_enable(void)
{
	drain();
	cs(1);
	xfer(CMD_WREN, 8);
	cs(0);
}

void flash_erase_sector(uint32_t addr)
{
	write_enable();
	drain();
	cs(1);
	xfer(CMD_SE, 8);
	xfer(addr & 0xffffffUL, 24);
	cs(0);
	wait_ready();
}

void flash_program_page(uint32_t addr, const uint8_t *data, uint16_t len)
{
	write_enable();
	drain();
	cs(1);
	xfer(CMD_PP, 8);
	xfer(addr & 0xffffffUL, 24);
	for (uint16_t i = 0; i < len; i += 4)
		xfer(((uint32_t)data[i] << 24) | ((uint32_t)data[i + 1] << 16) | ((uint32_t)data[i + 2] << 8) | data[i + 3], 32);
	cs(0);
	wait_ready();
}

#else   /* no flash in this SoC (the Verilator simulation) */

uint32_t flash_id(void) { return 0; }
uint8_t  flash_status(void) { return 0; }
void     flash_erase_sector(uint32_t addr) { (void)addr; }
void     flash_program_page(uint32_t addr, const uint8_t *data, uint16_t len) { (void)addr; (void)data; (void)len; }

#endif

static uint8_t page_buf[FLASH_PAGE];

int flash_write_from_phys(uint32_t offset, uint32_t phys_src, uint32_t len)
{
	if (offset < FLASH_BOOT_OFFSET || offset + len > FLASH_SIZE || (len & 3)) {
		puts_("flash_write: offset must be in the boot area (>= 0x200000), inside the flash, and the length a multiple of 4\n");
		return 0;
	}
	uint32_t crc_ref = phys_crc32(phys_src, len);
	for (uint32_t a = offset & ~(FLASH_SECTOR - 1); a < offset + len; a += FLASH_SECTOR) {
		flash_erase_sector(a);
		putc_('e');
	}
	uint32_t done = 0;
	while (done < len) {
		uint16_t n = FLASH_PAGE - (uint16_t)((offset + done) & (FLASH_PAGE - 1));
		if (n > len - done)
			n = (uint16_t)(len - done);
#ifdef FLASH_DEBUG
		putc_('c');
#endif
		phys_copy((uint32_t)(uintptr_t)page_buf, phys_src + done, n);    /* the firmware's RAM is identity mapped BRAM */
#ifdef FLASH_DEBUG
		putc_('p');
#endif
		flash_program_page(offset + done, page_buf, n);
		done += n;
#ifdef FLASH_DEBUG
		putc_('d');
#endif
		if ((done & 0xfff) == 0)
			putc_('.');
	}
	puts_("\n");
	return flash_crc32(offset, len) == crc_ref;
}

void flash_read_to_phys(uint32_t offset, uint32_t phys_dst, uint32_t len)
{
	while (len) {
		uint32_t n = 0x10000UL - (offset & 0xffff);
		if (n > len)
			n = len;
		flash_window_set(offset);
		phys_copy(phys_dst, flash_phys(offset), n);
		offset += n;
		phys_dst += n;
		len -= n;
	}
}

uint32_t flash_crc32(uint32_t offset, uint32_t len)
{
	uint32_t crc = 0xffffffffUL;
	uint8_t buf[64];
	while (len) {
		uint16_t n = len > sizeof buf ? (uint16_t)sizeof buf : (uint16_t)len;
		if ((offset & 0xffff) + n > 0x10000UL)
			n = (uint16_t)(0x10000UL - (offset & 0xffff));
		flash_window_set(offset);
		phys_copy((uint32_t)(uintptr_t)buf, flash_phys(offset), n);
		crc = crc32_update(crc, buf, n);
		offset += n;
		len -= n;
	}
	return ~crc;
}
