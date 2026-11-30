/*
 * Copyright (c) 2026 Dirk Eibach
 * SPDX-License-Identifier: BSD-2-Clause
 *
 * Boot from a PC floppy: the reader of the gateware (gateware/floppy.py, docs/FLOPPY.md) and a read-only FAT12 reader that loads one file of the root directory into physical memory.
 * The gateware reads whole tracks by DMA into main RAM (read-track mode): a staging area of three blocks ($EB-$ED, 18 sectors); the sectors of the file are copied from there. Same cache as the GeckOS driver
 * (os/arch/litex/devices/drv_floppy.a65): one track/head and a mask of the sectors that arrived; sectors the track read missed are read singly.
 * The FAT (at most 9 sectors) is copied to main RAM at FAT_PHYS and read from there (a cluster chain jumps between the data and the FAT: the track cache holds only one track).
 */
#include "floppy.h"
#include "console.h"
#include "hw.h"
#include "mem.h"

#ifdef FLOPPY_TRACKMASK

#define STAGE_BLK   0xEB                        /* physical blocks $EB-$ED: the track buffer (DMA target) */
#define STAGE_PHYS  0xEB000UL
#define FAT_PHYS    0xE8000UL                   /* the FAT, up to 9 sectors */
#define SPINUP_MS   1500
#define READ_MS     450
#define TRACK_MS    1000

static uint8_t motor, hd, side;
static uint8_t c_valid, c_trk, c_head;
static uint8_t c_mask[3];                       /* sectors of the cached track that arrived: bit sec-1 */
static uint8_t spt, heads, spc;                 /* geometry from the boot sector */
static uint16_t rsvd, spf, rootsec;
static uint16_t data_lba, root_lba;            /* logical sectors: a floppy has at most 2880 */

int floppy_present(void)
{
	return 1;
}

static uint16_t ms(void)
{
	uint16_t v = CSR8(FLOPPY_MS);
	return v | (uint16_t)CSR8(FLOPPY_MS + 1) << 8;
}

static void drive_set(void)
{
	csr_write8(FLOPPY_DRIVE, motor | (uint8_t)(side << 1) | (uint8_t)(hd << 2));
}

static uint8_t wait_step(void)                  /* 1 if the stepper became idle within 4 s */
{
	uint16_t t0 = ms();
	while (csr_read8(FLOPPY_STEPSTATUS) & 1)
		if ((uint16_t)(ms() - t0) > 4000)
			return 0;
	return 1;
}

static uint8_t recal(void)
{
	csr_write8(FLOPPY_RECAL, 1);
	return wait_step();
}

static uint8_t seek(uint8_t trk)
{
	if (!(csr_read8(FLOPPY_STEPSTATUS) & 2) && !recal())      /* position unknown */
		return 0;
	csr_read8(FLOPPY_STEPSTATUS);
	if (CSR8(FLOPPY_STEPSTATUS + 1) != trk) {
		csr_write8(FLOPPY_SEEK, trk);
		if (!wait_step())
			return 0;
		return CSR8(FLOPPY_STEPSTATUS + 1) == trk;
	}
	return 1;
}

static uint8_t motor_on(void)                   /* 1 if the motor runs (two index pulses within SPINUP_MS), else off again */
{
	if (motor)
		return 1;
	c_valid = 0;
	motor = 1;
	drive_set();
	uint8_t idx = csr_read8(FLOPPY_INDEX_COUNT);
	uint16_t t0 = ms();
	while ((uint8_t)(csr_read8(FLOPPY_INDEX_COUNT) - idx) < 2)
		if ((uint16_t)(ms() - t0) > SPINUP_MS) {
			motor = 0;
			drive_set();
			return 0;
		}
	return 1;
}

void floppy_off(void)
{
	motor = 0;
	c_valid = 0;
	drive_set();
}

static uint8_t finish(void)                     /* wait for the end of a read; the status */
{
	uint16_t t0 = ms();
	uint8_t st;
	for (;;) {
		st = csr_read8(FLOPPY_STATUS);
		if ((st & 3) == 2)
			return st;
		if ((uint16_t)(ms() - t0) > 3000)
			return 0;
	}
}

static uint8_t has(uint8_t sec)
{
	return c_mask[(sec - 1) >> 3] & (uint8_t)(1 << ((sec - 1) & 7));
}

static void set_has(uint8_t sec)
{
	c_mask[(sec - 1) >> 3] |= (uint8_t)(1 << ((sec - 1) & 7));
}

static uint8_t read_one(uint8_t trk, uint8_t head, uint8_t sec)    /* one sector into its slot of the staging area: 1 if it has a good CRC */
{
	uint8_t slot = sec - 1;
	csr_write32(FLOPPY_TARGET, (uint32_t)trk | (uint32_t)head << 8 | (uint32_t)sec << 16);
	csr_write32(FLOPPY_DMA, (uint32_t)(STAGE_BLK + (slot >> 3)) | (uint32_t)(slot & 7) << 8);
	csr_write32(FLOPPY_TIMEOUT, READ_MS);
	csr_write8(FLOPPY_READ, 1);
	return (finish() & 4) != 0;
}

static void read_track(uint8_t trk, uint8_t head)
{
	csr_write32(FLOPPY_TARGET, (uint32_t)trk | (uint32_t)head << 8 | 1UL << 16);
	csr_write32(FLOPPY_DMA, STAGE_BLK);
	csr_write32(FLOPPY_TIMEOUT, TRACK_MS);
	csr_write8(FLOPPY_NSEC, spt);
	csr_write8(FLOPPY_READ, 2);
	finish();
	CSR8(FLOPPY_TRACKMASK);                     /* byte 0 latches the word */
	c_mask[0] = CSR8(FLOPPY_TRACKMASK);         /* (the read above was the latch; the next three come from it) */
	c_mask[1] = CSR8(FLOPPY_TRACKMASK + 1);
	c_mask[2] = CSR8(FLOPPY_TRACKMASK + 2);
}

/* sector `sec` (1-based) of track/head into the staging area: 1 on success */
static uint8_t get_sector(uint8_t trk, uint8_t head, uint8_t sec)
{
	if (c_valid && c_trk == trk && c_head == head && has(sec))
		return 1;
	if (!motor_on())
		return 0;
	side = head;
	drive_set();
	if (!seek(trk))
		return 0;
	if (!(c_valid && c_trk == trk && c_head == head)) {
		c_valid = 1;
		c_trk = trk;
		c_head = head;
		c_mask[0] = c_mask[1] = c_mask[2] = 0;
		read_track(trk, head);
		putc_('.');
	}
	for (uint8_t tries = 4; tries; tries--) {
		if (has(sec))
			return 1;
		if (tries == 2 && !(recal() && seek(trk)))
			return 0;
		if (read_one(trk, head, sec))
			set_has(sec);
	}
	return has(sec) != 0;
}

/* logical sector -> the staging area, physical address of its 512 bytes in *src; 0 if it cannot be read */
static uint8_t get_lba(uint16_t lba, uint32_t *src)
{
	uint16_t per_trk = (uint16_t)spt * heads;
	uint8_t trk = (uint8_t)(lba / per_trk);
	uint16_t r = lba % per_trk;
	uint8_t head = (uint8_t)(r / spt), sec = (uint8_t)(r % spt) + 1;
	if (!get_sector(trk, head, sec))
		return 0;
	*src = STAGE_PHYS + ((uint32_t)(sec - 1) << 9);
	return 1;
}

static uint16_t le16(uint32_t phys)
{
	return phys_read8(phys) | (uint16_t)phys_read8(phys + 1) << 8;
}

/* the boot sector: data rate (HD, then DD) and the geometry; 0 if it does not look like a FAT12 disk */
static uint8_t mount(void)
{
	if (!motor_on()) {
		puts_("no disk in the floppy drive (no index pulses)\n");
		return 0;
	}
	hd = 1;
	side = 0;
	spt = 18;                                   /* the track read is not used yet: the sector slot only */
	drive_set();
	if (!recal())
		return 0;
	if (!read_one(0, 0, 1)) {
		hd = 0;
		drive_set();
		if (!read_one(0, 0, 1)) {
			puts_("the boot sector of the floppy is unreadable\n");
			return 0;
		}
	}
	uint16_t bps = le16(STAGE_PHYS + 11), root_ent = le16(STAGE_PHYS + 17), tot = le16(STAGE_PHYS + 19);
	spc = phys_read8(STAGE_PHYS + 13);
	rsvd = le16(STAGE_PHYS + 14);
	spf = le16(STAGE_PHYS + 22);
	spt = (uint8_t)le16(STAGE_PHYS + 24);
	heads = (uint8_t)le16(STAGE_PHYS + 26);
	uint8_t nfats = phys_read8(STAGE_PHYS + 16);
	if (bps != 512 || !spc || !tot || spt == 0 || spt > 18 || heads == 0 || heads > 2 || spf == 0 || spf > 9 || nfats == 0 || nfats > 2) {
		puts_("not a FAT12 floppy\n");
		return 0;
	}
	root_lba = rsvd + nfats * spf;
	rootsec = (uint16_t)(root_ent / 16);
	data_lba = root_lba + rootsec;
	c_valid = 0;
	for (uint8_t i = 0; i < spf; i++) {         /* the FAT to main RAM */
		uint32_t src;
		if (!get_lba(rsvd + i, &src)) {
			puts_("FAT unreadable\n");
			return 0;
		}
		phys_copy(FAT_PHYS + ((uint32_t)i << 9), src, 512);
	}
	return 1;
}

static uint16_t fat_next(uint16_t c)            /* FAT12 */
{
	uint16_t off = c + (c >> 1);
	uint16_t v = phys_read8(FAT_PHYS + off) | (uint16_t)phys_read8(FAT_PHYS + off + 1) << 8;
	return (c & 1) ? v >> 4 : v & 0xfff;
}

static uint8_t upper(uint8_t c)
{
	return (c >= 'a' && c <= 'z') ? c - 32 : c;
}

uint32_t floppy_load(const char *name, uint32_t dst, uint32_t max)
{
	uint8_t want[11];
	uint8_t i = 0, k = 0;
	for (; i < 11; i++)
		want[i] = ' ';
	for (i = 0; name[i] && name[i] != '.' && k < 8; i++)
		want[k++] = upper((uint8_t)name[i]);
	if (name[i] == '.')
		for (i++, k = 8; name[i] && k < 11; i++)
			want[k++] = upper((uint8_t)name[i]);
	if (!mount()) {
		floppy_off();
		return 0;
	}
	uint16_t cluster = 0;
	uint32_t size = 0;
	for (uint16_t s = 0; s < rootsec && !cluster; s++) {
		uint32_t src;
		if (!get_lba(root_lba + s, &src)) {
			puts_("root directory unreadable\n");
			floppy_off();
			return 0;
		}
		for (uint8_t e = 0; e < 16; e++) {
			uint32_t p = src + ((uint32_t)e << 5);
			uint8_t first = phys_read8(p), j;
			if (first == 0) {
				s = rootsec;
				break;
			}
			if (first == 0xe5 || (phys_read8(p + 11) & 0x18))
				continue;
			for (j = 0; j < 11 && phys_read8(p + j) == want[j]; j++)
				;
			if (j == 11) {
				cluster = le16(p + 26);
				size = (uint32_t)le16(p + 28) | (uint32_t)le16(p + 30) << 16;
				break;
			}
		}
	}
	if (!cluster || !size) {
		puts_("file not found on the floppy: "); puts_(name); puts_("\n");
		floppy_off();
		return 0;
	}
	if (size > max) {
		puts_("file too big: "); put_size(size); puts_("\n");
		floppy_off();
		return 0;
	}
	puts_("floppy: "); puts_(name); puts_(", "); put_size(size); puts_("\n");
	uint32_t left = size, to = dst;
	while (left && cluster >= 2 && cluster < 0xff0) {
		uint16_t lba = data_lba + (cluster - 2) * spc;
		for (uint8_t i2 = 0; i2 < spc && left; i2++) {
			uint32_t src;
			if (!get_lba(lba + i2, &src)) {
				puts_("\nread error\n");
				floppy_off();
				return 0;
			}
			uint16_t n = left > 512 ? 512 : (uint16_t)left;
			phys_copy(to, src, n);
			to += n;
			left -= n;
		}
		cluster = fat_next(cluster);
	}
	floppy_off();
	puts_("\n");
	if (left) {
		puts_("the file is shorter than its directory entry says\n");
		return 0;
	}
	return size;
}

#else   /* no floppy reader in this gateware */

int floppy_present(void)
{
	return 0;
}

uint32_t floppy_load(const char *name, uint32_t dst, uint32_t max)
{
	(void)name; (void)dst; (void)max;
	return 0;
}

void floppy_off(void)
{
}

#endif
