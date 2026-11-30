/*
 * Copyright (c) 2026 Dirk Eibach
 * SPDX-License-Identifier: BSD-2-Clause
 */
#ifndef DDR3_H
#define DDR3_H

#include <stdint.h>

int sdram_init(void);               /* JEDEC init + read leveling; 1 = ok (1 also when the SoC has no DDR3 PHY) */
int memtest(uint16_t blocks);       /* write/read a LFSR sequence over `blocks` 4 KB blocks of main RAM (physical $10000 on) */

#endif
