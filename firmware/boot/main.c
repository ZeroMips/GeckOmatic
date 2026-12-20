/*
 * Copyright (c) 2026 Dirk Eibach
 * SPDX-License-Identifier: BSD-2-Clause
 *
 * Boot firmware for the 6502 in the GeckOS SoC: the counterpart of the LiteX BIOS (docs/BIOS-on-6502.md). Stage 1: splash, SoC information and
 * the section layout of the BIOS; DDR3 initialization, memory test and the boot sources follow.
 */
#include <stdint.h>
#include "console.h"
#include "boot.h"
#include "floppy.h"
#include "cmd.h"
#include "ddr3.h"
#include "timer.h"
#include "hw.h"
#include "net.h"

#ifndef MEMTEST_BLOCKS
#define MEMTEST_BLOCKS 64     /* 256 KiB: the BIOS tests 2 MiB, the 6502 needs about 1.5 s for this */
#endif
#ifndef BUILD_DATE
#define BUILD_DATE __DATE__ " " __TIME__
#endif
#ifndef GIT_SHA
#define GIT_SHA "unknown"
#endif
#ifndef LITEX_GIT_SHA
#define LITEX_GIT_SHA "unknown"
#endif

static const char splash[] =
	"\n"
	"\033[1m        __   _ __      _  __\033[0m\n"
	"\033[1m       / /  (_) /____ | |/_/\033[0m\n"
	"\033[1m      / /__/ / __/ -_)>  <\033[0m\n"
	"\033[1m     /____/_/\\__/\\__/_/|_|\033[0m\n"
	"\033[1m   Build your hardware, easily!\033[0m\n"
	"\n"
	" (c) Copyright 2012-2026 Enjoy-Digital\n"
	" (c) Copyright 2007-2015 M-Labs\n"
	" GeckOS boot firmware for the 6502 (c) 2026 Dirk Eibach\n"
	"\n";

static void info(const char *key, uint8_t tabs)
{
	puts_("\033[1m");
	puts_(key);
	puts_("\033[0m:");
	while (tabs--)
		putc_('\t');
}

int main(void)
{
	puts_(splash);
	puts_(" BIOS built on " BUILD_DATE "\n");
	puts_("\n");
	puts_(" LiteX git sha1: " LITEX_GIT_SHA "\n");
	puts_(" GeckOS git sha1: " GIT_SHA "\n");
	puts_(" SoC: " CONFIG_IDENTIFIER "\n");
	puts_("\n");

	section("SoC");
	info("CPU", 2);
	puts_("MOS 6502 (verilog-6502) @ ");
	put_dec(CONFIG_CLOCK_FREQUENCY / 1000000UL);
	puts_("MHz sys clock\n");
	info("BUS", 2);
	puts_("wishbone 32-bit (CPU: 8-bit data, 16-bit address, 1MiB physical)\n");
	info("CSR", 2);
	puts_("32-bit data\n");
	info("SRAM", 2);
	put_size(BRAM6502_SIZE);
	puts_("\n");
#ifdef SPIFLASH_MODULE_TOTAL_SIZE
	info("FLASH", 2);
	put_size(SPIFLASH_MODULE_TOTAL_SIZE);
	puts_("\n");
#endif
#ifdef MAIN_RAM_SIZE
	info("MAIN-RAM", 1);
	put_size(MAIN_RAM_SIZE);
	puts_("\n");
#endif
	puts_("\n");

	section("Initialization");
	uint8_t ok = sdram_init();
	if (ok)
		ok = memtest(MEMTEST_BLOCKS);
	puts_("\n");
	if (!ok) {
		puts_("Memory initialization failed\n");
		for (;;)
			;
	}

	section("Boot");
	timer_begin();
	net_phy_setup();                                   /* after timer_begin (sdram_init stops the timer): waits for the PHY after power-up */
	int have = flash_has_boot_table(), skip = 0;
	if (have) {
		puts_("Booting from flash in 2 s, press a key for the prompt...\n");
		if (!key_pressed_within_ms(2000)) {
			boot_flash();
			puts_("Boot from flash failed\n");
		} else {
			skip = 1;
		}
	} else {
		puts_("No boot table in the flash\n");
	}
	if (!skip && floppy_present()) {
		puts_("Trying the floppy (GKFL.BIN)...\n");
		boot_floppy("gkfl.bin");
	}
	if (!skip)
		puts_("No boot medium found\n");
	prompt();
	for (;;)
		;
}

/* NMI and IRQ are not used by the boot firmware. */
__attribute__((interrupt_norecurse)) void isr(void)
{
}
