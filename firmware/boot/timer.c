/*
 * Copyright (c) 2026 Dirk Eibach
 * SPDX-License-Identifier: BSD-2-Clause
 */
#include "timer.h"
#include "hw.h"

void timer_begin(void)
{
	csr_write32(TIMER0_EN, 0);
	csr_write32(TIMER0_LOAD, 0xffffffffUL);
	csr_write32(TIMER0_RELOAD, 0xffffffffUL);       /* continuous: a one-shot counter would stop after 2^32 ticks (57 s at 75 MHz) and hang every delay */
	csr_write32(TIMER0_EN, 1);
}

void timer_end(void)
{
	csr_write32(TIMER0_EN, 0);
}

uint32_t ticks(void)
{
	csr_write32(TIMER0_UPDATE_VALUE, 1);
	return 0xffffffffUL - csr_read32(TIMER0_VALUE);
}

void delay_us(uint16_t us)
{
	uint32_t n = (uint32_t)us * (CONFIG_CLOCK_FREQUENCY / 1000000UL);
	uint32_t t0 = ticks();
	while (ticks() - t0 < n)
		;
}
