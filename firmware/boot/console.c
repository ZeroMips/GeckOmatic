/*
 * Copyright (c) 2026 Dirk Eibach
 * SPDX-License-Identifier: BSD-2-Clause
 */
#include "console.h"
#include "hw.h"

#define SECTION_WIDTH 42          /* BIOS_SECTION_WIDTH of the LiteX BIOS (bios/helpers.c) */

void putc_(char c)
{
	if (c == '\n')
		putc_('\r');
	while (csr_read8(UART_TXFULL))
		;
	csr_write8(UART_RXTX, (uint8_t)c);
}

void puts_(const char *s)
{
	while (*s)
		putc_(*s++);
}

void put_hex(uint32_t v, uint8_t digits)
{
	while (digits--)
		putc_("0123456789abcdef"[(v >> (4 * digits)) & 15]);
}

void put_dec(uint32_t v)
{
	char buf[10];
	uint8_t n = 0;
	do {
		buf[n++] = '0' + (uint8_t)(v % 10);
		v /= 10;
	} while (v);
	while (n)
		putc_(buf[--n]);
}

void put_size(uint32_t bytes)
{
	static const char unit[] = "KMG";
	uint8_t u = 0;
	if (bytes < 1024) {
		put_dec(bytes);
		puts_("B");
		return;
	}
	bytes >>= 10;
	while (bytes >= 1024 && u < 2) {
		bytes >>= 10;
		u++;
	}
	put_dec(bytes);
	putc_(unit[u]);
	puts_("iB");
}

int getc_nb(void)
{
	if (csr_read8(UART_RXEMPTY))
		return -1;
	uint8_t c = csr_read8(UART_RXTX);
	csr_write8(UART_EV_PENDING, 2);          /* the receive event pops the byte */
	return c;
}

void section(const char *name)
{
	uint8_t n = 0;
	while (name[n])
		n++;
	uint8_t fill = SECTION_WIDTH - n - 6;
	uint8_t left = fill / 2, right = fill - left;
	puts_("--");
	while (left--)
		putc_('=');
	puts_(" \033[1m");
	puts_(name);
	puts_("\033[0m ");
	while (right--)
		putc_('=');
	puts_("--\n");
}
