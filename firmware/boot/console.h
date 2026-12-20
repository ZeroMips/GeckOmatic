/*
 * Copyright (c) 2026 Dirk Eibach
 * SPDX-License-Identifier: BSD-2-Clause
 *
 * Minimal console on the LiteX UART (the crossover UART the host sees): no libc printf (code size).
 */
#ifndef CONSOLE_H
#define CONSOLE_H

#include <stdint.h>

void putc_(char c);                 /* '\n' is sent as CR LF */
void puts_(const char *s);
void tx_flush(void);                 /* wait until the output is out (not when nobody reads it) */
void put_hex(uint32_t v, uint8_t digits);
void put_dec(uint32_t v);
void put_size(uint32_t bytes);      /* 64KiB, 16MiB, ... like litex_print_size() */
int  getc_nb(void);                 /* -1 when no byte is waiting */
void section(const char *name);     /* "--=== name ===--" line, like bios_print_section() */

#endif
