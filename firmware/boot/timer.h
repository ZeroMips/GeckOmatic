/*
 * Copyright (c) 2026 Dirk Eibach
 * SPDX-License-Identifier: BSD-2-Clause
 *
 * Time base: LiteX timer0 as a free running down counter at the system clock (GeckOS reprograms the timer when it starts).
 */
#ifndef TIMER_H
#define TIMER_H

#include <stdint.h>

void     timer_begin(void);
void     timer_end(void);
uint32_t ticks(void);                  /* system clock ticks since timer_begin() */
void     delay_us(uint16_t us);

#endif
