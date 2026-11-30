/*
 * Copyright (c) 2026 Dirk Eibach
 * SPDX-License-Identifier: BSD-2-Clause
 */
#ifndef CMD_H
#define CMD_H

void prompt(void);                      /* the "litex>" command line; does not return */
int  key_pressed_within_ms(uint16_t ms); /* 1 if a byte arrived on the UART within the time (and consumes it) */

#endif
