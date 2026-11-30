/*
 * Copyright (c) 2026 Dirk Eibach
 * SPDX-License-Identifier: BSD-2-Clause
 *
 * Access to the LiteX CSRs as the 6502 sees them (gateware/csr_window.py): every CSR is a 32-bit word at a 4-byte aligned address, little endian.
 * A read of byte 0 latches the whole word (the other bytes come from the latch: always read byte 0 first); a write goes to bytes 0-2 (latch) and
 * byte 3 last, which commits the word. csr.h is generated from csr.csv (tools/csr2inc.py --format c) by the Makefile.
 */
#ifndef HW_H
#define HW_H

#include <stdint.h>
#include "csr.h"

#define CSR8(a) (*(volatile uint8_t *)(uintptr_t)(a))

static inline uint8_t csr_read8(uint16_t a)               /* low byte only (flags, small registers) */
{
	return CSR8(a);
}

static inline uint32_t csr_read32(uint16_t a)
{
	uint32_t v = CSR8(a);                                 /* byte 0 first: latches the word */
	v |= (uint32_t)CSR8(a + 1) << 8;
	v |= (uint32_t)CSR8(a + 2) << 16;
	v |= (uint32_t)CSR8(a + 3) << 24;
	return v;
}

static inline void csr_write8(uint16_t a, uint8_t v)      /* 8-bit register: byte 0 and the commit */
{
	CSR8(a) = v;
	CSR8(a + 3) = v;
}

static inline void csr_write32(uint16_t a, uint32_t v)
{
	CSR8(a) = (uint8_t)v;
	CSR8(a + 1) = (uint8_t)(v >> 8);
	CSR8(a + 2) = (uint8_t)(v >> 16);
	CSR8(a + 3) = (uint8_t)(v >> 24);                     /* commits */
}

#endif
