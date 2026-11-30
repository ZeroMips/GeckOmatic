/*
 * Copyright (c) 2026 Dirk Eibach
 * SPDX-License-Identifier: BSD-2-Clause
 *
 * The command line of the boot firmware, after the style of the LiteX BIOS prompt. Addresses are physical (mem.h): BRAM $00000, main RAM $10000
 * (DDR3), the flash window $F0000 (flash_window_set() first). Numbers are hexadecimal.
 */
#include <stdint.h>
#include "boot.h"
#include "floppy.h"
#include "cmd.h"
#include "console.h"
#include "hw.h"
#include "mem.h"
#include "net.h"
#include "spi.h"
#include "timer.h"

#define LINE_MAX 48
#define ARGS_MAX 5
#define NETBOOT_BUF 0x10000UL          /* where `netboot` puts the file: the FAT image of a flash-layout file then lands exactly at its load address 0x50000 */

int key_pressed_within_ms(uint16_t ms)
{
	uint32_t n = (uint32_t)ms * (CONFIG_CLOCK_FREQUENCY / 1000UL), t0 = ticks();
	while (ticks() - t0 < n) {
		if (getc_nb() >= 0)
			return 1;
	}
	return 0;
}

static int hexval(char c)
{
	if (c >= '0' && c <= '9') return c - '0';
	if (c >= 'a' && c <= 'f') return c - 'a' + 10;
	if (c >= 'A' && c <= 'F') return c - 'A' + 10;
	return -1;
}

static int parse(const char *s, uint32_t *v)
{
	int d = hexval(*s);
	if (d < 0)
		return 0;
	*v = 0;
	for (; (d = hexval(*s)) >= 0; s++)
		*v = (*v << 4) | (uint32_t)d;
	return *s == 0;
}

static int streq(const char *a, const char *b)
{
	while (*a && *a == *b) { a++; b++; }
	return *a == *b;
}

static void dump(uint32_t phys, uint32_t len, uint32_t label)
{
	for (uint32_t i = 0; i < len; i += 16) {
		put_hex(label + i, 6);
		puts_(" ");
		for (uint8_t k = 0; k < 16 && i + k < len; k++) {
			putc_(' ');
			put_hex(phys_read8(phys + i + k), 2);
		}
		puts_("\n");
	}
}

static void help(void)
{
	puts_("Available commands:\n");
	puts_("  help                     this list\n");
	puts_("  mr <phys> [len]          read physical memory (hex), BRAM $0, main RAM $10000, flash window $F0000\n");
	puts_("  mw <phys> <byte>         write one byte\n");
	puts_("  crc <phys> <len>         CRC-32 of physical memory\n");
	puts_("  flash_id                 JEDEC ID of the SPI flash\n");
	puts_("  flash_read <off> [len]   hex dump of the flash\n");
	puts_("  flash_crc <off> <len>    CRC-32 of the flash\n");
	puts_("  flash_erase <off> <len>  erase 64 KB sectors (offset >= 200000)\n");
	puts_("  flash_write <phys> <off> <len>  erase, program from physical memory, verify (offset >= 200000)\n");
	puts_("  boot                     boot from the flash\n");
	if (floppy_present())
		puts_("  fboot [file]             load a flash-layout image (default GKFL.BIN) from the FAT12 floppy and boot it\n");
	if (net_present()) {
		puts_("  net [ip mask gw]         show / set the network settings (dotted decimal)\n");
		puts_("  server <ip> [port]       TFTP server (default port 69)\n");
		puts_("  ping <ip>                ICMP echo\n");
		puts_("  tftp <file> <phys>       fetch a file into physical memory (hex)\n");
		puts_("  netboot [file]           fetch a flash-layout image (default gkfl.bin) and boot it\n");
	}
}

static void run(char *argv[], uint8_t argc)
{
	uint32_t a = 0, b = 0, c = 0;
	const char *cmd = argv[0];

	if (streq(cmd, "help") || streq(cmd, "?")) {
		help();
	} else if (streq(cmd, "mr") && argc >= 2 && parse(argv[1], &a)) {
		b = 0x40;
		if (argc >= 3 && !parse(argv[2], &b))
			goto usage;
		dump(a, b, a);
	} else if (streq(cmd, "mw") && argc == 3 && parse(argv[1], &a) && parse(argv[2], &b)) {
		phys_write8(a, (uint8_t)b);
	} else if (streq(cmd, "crc") && argc == 3 && parse(argv[1], &a) && parse(argv[2], &b)) {
		put_hex(phys_crc32(a, b), 8);
		puts_("\n");
	} else if (streq(cmd, "flash_id")) {
		puts_("JEDEC ID "); put_hex(flash_id(), 6); puts_("\n");
	} else if (streq(cmd, "flash_read") && argc >= 2 && parse(argv[1], &a)) {
		b = 0x40;
		if (argc >= 3 && !parse(argv[2], &b))
			goto usage;
		flash_window_set(a);
		if ((a & 0xffff) + b > 0x10000UL)
			b = 0x10000UL - (a & 0xffff);                 /* one 64 KB window at a time */
		dump(flash_phys(a), b, a);
	} else if (streq(cmd, "flash_crc") && argc == 3 && parse(argv[1], &a) && parse(argv[2], &b)) {
		put_hex(flash_crc32(a, b), 8);
		puts_("\n");
	} else if (streq(cmd, "flash_erase") && argc == 3 && parse(argv[1], &a) && parse(argv[2], &b)) {
		if (a < FLASH_BOOT_OFFSET || (a & (FLASH_SECTOR - 1)) || (b & (FLASH_SECTOR - 1)) || a + b > FLASH_SIZE) {
			puts_("offset and length must be multiples of 10000, offset >= 200000, inside the flash\n");
		} else {
			for (c = a; c < a + b; c += FLASH_SECTOR) {
				flash_erase_sector(c);
				putc_('e');
			}
			puts_("\n");
		}
	} else if (streq(cmd, "flash_write") && argc == 4 && parse(argv[1], &a) && parse(argv[2], &b) && parse(argv[3], &c)) {
		puts_(flash_write_from_phys(b, a, c) ? "flash_write OK (CRC verified)\n" : "flash_write FAILED\n");
	} else if (net_present() && streq(cmd, "net")) {
		uint8_t ip[4], mask[4], gw[4];
		if (argc == 4 && parse_ip(argv[1], ip) && parse_ip(argv[2], mask) && parse_ip(argv[3], gw))
			net_config(ip, mask, gw);
		else if (argc != 1)
			goto usage;
		net_show();
	} else if (net_present() && streq(cmd, "server") && argc >= 2) {
		uint8_t ip[4];
		uint16_t port = 69;
		if (!parse_ip(argv[1], ip))
			goto usage;
		if (argc >= 3) {
			port = 0;
			for (const char *d = argv[2]; *d >= '0' && *d <= '9'; d++)
				port = port * 10 + (uint16_t)(*d - '0');
		}
		net_server(ip, port);
	} else if (net_present() && streq(cmd, "ping") && argc == 2) {
		uint8_t ip[4];
		if (!parse_ip(argv[1], ip))
			goto usage;
		net_ping(ip);
	} else if (net_present() && streq(cmd, "tftp") && argc == 3 && parse(argv[2], &a)) {
		b = net_tftp_get(argv[1], a);
		if (b) {
			puts_("\n"); put_dec(b); puts_(" bytes, CRC-32 "); put_hex(phys_crc32(a, b), 8); puts_("\n");
		}
	} else if (net_present() && streq(cmd, "netboot")) {
		const char *file = argc >= 2 ? argv[1] : "gkfl.bin";
		if (net_tftp_get(file, NETBOOT_BUF)) {
			puts_("\n");
			boot_ram(NETBOOT_BUF);
		}
	} else if (floppy_present() && streq(cmd, "fboot")) {
		boot_floppy(argc >= 2 ? argv[1] : "gkfl.bin");
	} else if (streq(cmd, "boot")) {
		if (!boot_flash())
			puts_("no boot table in the flash\n");
	} else {
		puts_("unknown command or wrong arguments, try help\n");
	}
	return;
usage:
	puts_("wrong arguments, try help\n");
}

void prompt(void)
{
	char line[LINE_MAX + 1];
	uint8_t n = 0;

	puts_("\n\033[92;1mlitex\033[0m> ");
	for (;;) {
		int ch = getc_nb();
		if (ch < 0)
			continue;
		if (ch == '\r' || ch == '\n') {
			char *argv[ARGS_MAX];
			uint8_t argc = 0, in_word = 0;
			puts_("\n");
			line[n] = 0;
			for (uint8_t i = 0; i < n; i++) {
				if (line[i] == ' ') {
					line[i] = 0;
					in_word = 0;
				} else if (!in_word && argc < ARGS_MAX) {
					argv[argc++] = &line[i];
					in_word = 1;
				}
			}
			if (argc)
				run(argv, argc);
			n = 0;
			puts_("\n\033[92;1mlitex\033[0m> ");
		} else if ((ch == 0x7f || ch == 8) && n) {
			n--;
			puts_("\b \b");
		} else if (ch >= ' ' && ch < 0x7f && n < LINE_MAX) {
			line[n++] = (char)ch;
			putc_((char)ch);
		}
	}
}
