/*
 * Copyright (c) 2026 Dirk Eibach
 * SPDX-License-Identifier: BSD-2-Clause
 *
 * DDR3 initialization and read leveling of the LiteX ECP5 DDR3 PHY, driven through the DFII CSRs. A port of tools/ddr3_init.py (which is a port of
 * the relevant path of litex/soc/software/liblitedram/sdram.c, non-"fast" variant): ECP5DDRPHY, 2 modules, 8 delays, 4 bitslips, 2 phases
 * (read phase 0, write phase 1), read leveling only. The numbers come from build/<dir>/software/include/generated/sdram_phy.h of the SoC build;
 * if the memory module or the clocks change, check init_sequence() against that header [VERIFY].
 */
#include <stdint.h>
#include "console.h"
#include "ddr3.h"
#include "hw.h"
#include "timer.h"

static uint32_t lfsr32(uint32_t p)                  /* lfsr(32, p) of libbase/lfsr.h, taps 0x80200003 */
{
	uint32_t lsb = p & 1;
	p >>= 1;
	if (lsb)
		p ^= 0x80200003UL;
	return p;
}

#ifdef DDRPHY_DLY_SEL

#define CTRL_SEL      0x01
#define CTRL_CKE      0x02
#define CTRL_ODT      0x04
#define CTRL_RESET_N  0x08
#define CMD_CS        0x01
#define CMD_WE        0x02
#define CMD_CAS       0x04
#define CMD_RAS       0x08
#define CMD_WRDATA    0x10
#define CMD_RDDATA    0x20
#define SOFTWARE      (CTRL_CKE | CTRL_ODT | CTRL_RESET_N)
#define HARDWARE      CTRL_SEL

#define MODULES   2
#define DELAYS    8
#define BITSLIPS  4
#define PHASES    2
#define NBYTES    8                 /* DFII data bytes per phase */
#define WRPHASE   1
#define RDPHASE   0
#define NSEEDS    3

static const uint8_t seeds[NSEEDS] = {42, 84, 36};
static uint8_t prs[NSEEDS][PHASES][NBYTES];     /* the test patterns, generated once */

/* -- DFII access --------------------------------------------------------------------------------------------------------------------------- */

static void command(uint8_t phase, uint8_t cmd)
{
	if (phase) {
		csr_write8(SDRAM_DFII_PI1_COMMAND, cmd);
		csr_write8(SDRAM_DFII_PI1_COMMAND_ISSUE, 1);
	} else {
		csr_write8(SDRAM_DFII_PI0_COMMAND, cmd);
		csr_write8(SDRAM_DFII_PI0_COMMAND_ISSUE, 1);
	}
}

static void address(uint8_t phase, uint16_t addr, uint8_t bank)
{
	if (phase) {
		csr_write32(SDRAM_DFII_PI1_ADDRESS, addr);
		csr_write32(SDRAM_DFII_PI1_BADDRESS, bank);
	} else {
		csr_write32(SDRAM_DFII_PI0_ADDRESS, addr);
		csr_write32(SDRAM_DFII_PI0_BADDRESS, bank);
	}
}

static void control(uint8_t v)
{
	csr_write8(SDRAM_DFII_CONTROL, v);
}

static void mrs(uint8_t reg, uint16_t value)
{
	address(0, value, reg);
	command(0, CMD_RAS | CMD_CAS | CMD_WE | CMD_CS);
}

/* init_sequence() of sdram_phy.h (MT41K64M16, CL=6, CWL=5, BL=8) */
static void init_sequence(void)
{
	address(0, 0, 0);
	control(CTRL_ODT | CTRL_RESET_N);               /* release reset */
	delay_us(2000);
	address(0, 0, 0);
	control(CTRL_CKE | CTRL_ODT | CTRL_RESET_N);    /* CKE high */
	delay_us(2000);
	mrs(2, 0x200);                                  /* MR2, CWL=5 */
	mrs(3, 0x0);                                    /* MR3 */
	mrs(1, 0x6);                                    /* MR1 */
	mrs(0, 0x320);                                  /* MR0, CL=6, BL=8 */
	delay_us(1000);
	address(0, 0x400, 0);                           /* ZQ calibration */
	command(0, CMD_WE | CMD_CS);
	delay_us(1000);
}

/* -- PHY delay/bitslip actions --------------------------------------------------------------------------------------------------------- */

static void action(uint8_t module, uint16_t csr)
{
	csr_write32(DDRPHY_DLY_SEL, 1u << module);      /* sdram_select */
	csr_write8(csr, 1);
	csr_write32(DDRPHY_DLY_SEL, 0);                 /* sdram_deselect: sync all DQSBUFMs (toggle all PAUSE lines) */
	csr_write32(DDRPHY_DLY_SEL, 0xff);
	csr_write32(DDRPHY_DLY_SEL, 0);
}

static void rst_delay(uint8_t m)   { action(m, DDRPHY_RDLY_DQ_RST); }
static void inc_delay(uint8_t m)   { action(m, DDRPHY_RDLY_DQ_INC); }
static void rst_bitslip(uint8_t m) { action(m, DDRPHY_RDLY_DQ_BITSLIP_RST); }
static void inc_bitslip(uint8_t m) { action(m, DDRPHY_RDLY_DQ_BITSLIP); }

/* -- test pattern (sdram_write_read_check_test_pattern) -------------------------------------------------------------------------------- */

static uint8_t popcount8(uint8_t x)
{
	uint8_t n = 0;
	while (x) {
		n += x & 1;
		x >>= 1;
	}
	return n;
}

static void make_patterns(void)
{
	for (uint8_t s = 0; s < NSEEDS; s++) {
		uint32_t prv = seeds[s];
		for (uint8_t p = 0; p < PHASES; p++)
			for (uint8_t i = 0; i < NBYTES; i++) {
				uint8_t value = 0;
				for (uint8_t bit = 0; bit < 8; bit++) {
					prv = lfsr32(prv);
					value |= (uint8_t)(prv & 1) << bit;
				}
				prs[s][p][i] = value;
			}
	}
}

/* the 64-bit CSR: most significant word at the lowest address; bytes[0..3] are the low word (little endian) */
static void write_wrdata(uint8_t phase, const uint8_t *b)
{
	uint16_t a = phase ? SDRAM_DFII_PI1_WRDATA : SDRAM_DFII_PI0_WRDATA;
	csr_write32(a, (uint32_t)b[4] | ((uint32_t)b[5] << 8) | ((uint32_t)b[6] << 16) | ((uint32_t)b[7] << 24));
	csr_write32(a + 4, (uint32_t)b[0] | ((uint32_t)b[1] << 8) | ((uint32_t)b[2] << 16) | ((uint32_t)b[3] << 24));
}

static void read_rddata(uint8_t phase, uint8_t *b)
{
	uint16_t a = phase ? SDRAM_DFII_PI1_RDDATA : SDRAM_DFII_PI0_RDDATA;
	uint32_t hi = csr_read32(a), lo = csr_read32(a + 4);
	for (uint8_t i = 0; i < 4; i++) {
		b[i] = (uint8_t)(lo >> (8 * i));
		b[4 + i] = (uint8_t)(hi >> (8 * i));
	}
}

static uint8_t test_pattern(uint8_t module, uint8_t seed)
{
	uint8_t errors = 0;

	address(0, 0, 0);                               /* activate row 0, bank 0 */
	command(0, CMD_RAS | CMD_CS);
	for (uint8_t p = 0; p < PHASES; p++)
		write_wrdata(p, prs[seed][p]);
	address(WRPHASE, 0, 0);
	command(WRPHASE, CMD_CAS | CMD_WE | CMD_CS | CMD_WRDATA);
	csr_write8(DDRPHY_BURSTDET_CLR, 1);
	address(RDPHASE, 0, 0);                         /* read it back */
	command(RDPHASE, CMD_CAS | CMD_CS | CMD_RDDATA);
	address(0, 0, 0);                               /* precharge */
	command(0, CMD_RAS | CMD_WE | CMD_CS);

	uint8_t pebo = module, nebo = module + NBYTES / 2;
	for (uint8_t p = 0; p < PHASES; p++) {
		uint8_t tst[NBYTES];
		read_rddata(p, tst);
		errors += popcount8(prs[seed][p][pebo] ^ tst[pebo]);
		errors += popcount8(prs[seed][p][nebo] ^ tst[nebo]);
	}
	if (!((csr_read8(DDRPHY_BURSTDET_SEEN) >> module) & 1))
		errors++;
	return errors;
}

static uint16_t run_test_pattern(uint8_t module)
{
	uint16_t errors = 0;
	for (uint8_t s = 0; s < NSEEDS; s++)
		errors += test_pattern(module, s);
	return errors;
}

/* -- read leveling ---------------------------------------------------------------------------------------------------------------------- */

static uint32_t scan_module(uint8_t module, char *line)
{
	const uint16_t max_errors = NSEEDS * (8 * PHASES * NBYTES / MODULES);
	uint32_t score = 0;

	rst_delay(module);
	for (uint8_t i = 0; i < DELAYS; i++) {
		uint16_t errors = run_test_pattern(module);
		score += (errors == 0) * (uint32_t)max_errors * DELAYS + (max_errors - errors);
		line[i] = errors == 0 ? '0' : (errors < 10 ? '1' : 'x');
		inc_delay(module);
	}
	line[DELAYS] = 0;
	return score;
}

/* delay window search and centering; returns 1 if a window was found and the middle works */
static uint8_t center_module(uint8_t module, uint8_t *mid, uint8_t *range)
{
	int8_t delay = 0, working = 0, last_working;
	int8_t delay_min = -1, delay_max, cur_delay_min;
	uint16_t errors = 1;

	rst_delay(module);
	for (;;) {                                      /* smallest working delay */
		errors = run_test_pattern(module);
		last_working = working;
		working = errors == 0;
		if (working && last_working && delay_min < 0) {
			delay_min = delay - 1;                  /* delay on edges can be spotty */
			break;
		}
		delay++;
		if (delay >= DELAYS)
			break;
		inc_delay(module);
	}
	delay_max = delay_min;
	cur_delay_min = delay_min;
	for (;;) {                                      /* largest working delay range */
		errors = run_test_pattern(module);
		working = errors == 0;
		if (working) {
			if (delay - cur_delay_min > delay_max - delay_min) {
				delay_min = cur_delay_min;
				delay_max = delay;
			}
		} else {
			cur_delay_min = delay + 1;
		}
		delay++;
		if (delay >= DELAYS)
			break;
		inc_delay(module);
	}
	if (delay_max < 0)
		delay_max = delay;
	int8_t m = (int8_t)(((delay_min + delay_max) / 2) % DELAYS);
	if (m < 0)
		m += DELAYS;
	*mid = (uint8_t)m;
	*range = (uint8_t)((delay_max - delay_min) / 2);
	errors = 1;
	if (delay_min >= 0) {
		for (uint8_t retries = 8; retries; retries--) {     /* set the delay and check, give up after 8 tries */
			rst_delay(module);
			for (uint8_t i = 0; i < m; i++)
				inc_delay(module);
			errors = run_test_pattern(module);
			if (errors == 0)
				break;
		}
	}
	return delay_min >= 0 && errors == 0;
}

static void put_delays(uint8_t ok, uint8_t mid, uint8_t range)
{
	if (!ok) {
		puts_("delays: -");
		return;
	}
	puts_("delays: ");
	put_dec(mid / 10); put_dec(mid % 10);
	puts_("+-");
	put_dec(range / 10); put_dec(range % 10);
}

static uint8_t read_leveling(void)
{
	char line[DELAYS + 1];
	uint8_t all_ok = 1;

	for (uint8_t module = 0; module < MODULES; module++) {
		uint32_t best_score = 0;
		uint8_t best_bitslip = 0, mid, range, ok;

		rst_bitslip(module);
		for (uint8_t bitslip = 0; bitslip < BITSLIPS; bitslip++) {
			uint32_t score = scan_module(module, line);
			ok = center_module(module, &mid, &range);
			puts_("  m"); put_dec(module); puts_(", b0"); put_dec(bitslip); puts_(": |"); puts_(line); puts_("| ");
			put_delays(ok, mid, range);
			puts_("\n");
			if (score > best_score) {
				best_bitslip = bitslip;
				best_score = score;
			}
			if (bitslip == BITSLIPS - 1)
				break;
			inc_bitslip(module);
		}
		rst_bitslip(module);
		for (uint8_t i = 0; i < best_bitslip; i++)
			inc_bitslip(module);
		ok = center_module(module, &mid, &range);
		puts_("  best: m"); put_dec(module); puts_(", b0"); put_dec(best_bitslip); puts_(" ");
		put_delays(ok, mid, range);
		puts_(ok ? "\n" : " (FAILED)\n");
		all_ok &= ok;
	}
	return all_ok;
}

int sdram_init(void)
{
	timer_begin();
	make_patterns();

	puts_("Initializing SDRAM @0x");
	put_hex(MAIN_RAM_BASE, 8);
	puts_("...\n");
	puts_("Switching SDRAM to software control.\n");
	control(SOFTWARE);
	init_sequence();
	for (uint8_t m = 0; m < MODULES; m++) {
		rst_delay(m);
		rst_bitslip(m);
	}
	puts_("Read leveling:\n");
	uint8_t ok = read_leveling();
	puts_("Switching SDRAM to hardware control.\n");
	control(HARDWARE);
	timer_end();                                    /* leave the timer to the next program */
	return ok;
}

#elif defined(SDRAM_DFII_PI0_COMMAND)   /* an SDR SDRAM PHY (LiteDRAM GENSDRPHY, e.g. the Colorlight i9: M12L64322A, 1:1, CL 2, burst length 1) */

/* The JEDEC SDR init sequence of litedram/init.py get_sdr_phy_init_sequence(), as the build writes it to software/include/generated/sdram_phy.h
 * (tests/test_colorlight.py compares the values): CKE high, precharge all, mode register with DLL reset, precharge all, two auto refreshes, mode register.
 * The mode register is `log2(burst length) + (CL << 4)` = 0x20 for CL 2 and burst length 1; 0x120 adds the DLL reset bit. Change both if the PHY's CL changes. No leveling. */
#define SDR_CTRL_SEL    0x01
#define SDR_CTRL_CKE    0x02
#define SDR_CTRL_ODT    0x04
#define SDR_CTRL_RESET  0x08
#define SDR_CMD_CS      0x01
#define SDR_CMD_WE      0x02
#define SDR_CMD_CAS     0x04
#define SDR_CMD_RAS     0x08
#define SDR_MODE        0x020u
#define SDR_MODE_DLL    0x120u

static void sdr_command(uint16_t addr, uint8_t cmd)
{
	csr_write32(SDRAM_DFII_PI0_ADDRESS, addr);
	csr_write32(SDRAM_DFII_PI0_BADDRESS, 0);
	csr_write8(SDRAM_DFII_PI0_COMMAND, cmd);
	csr_write8(SDRAM_DFII_PI0_COMMAND_ISSUE, 1);
}

int sdram_init(void)
{
	timer_begin();
	puts_("Initializing SDRAM @0x");
	put_hex(MAIN_RAM_BASE, 8);
	puts_("...\n");
	puts_("Switching SDRAM to software control.\n");
	csr_write32(SDRAM_DFII_PI0_ADDRESS, 0);
	csr_write32(SDRAM_DFII_PI0_BADDRESS, 0);
	csr_write8(SDRAM_DFII_CONTROL, SDR_CTRL_CKE | SDR_CTRL_ODT | SDR_CTRL_RESET);       /* CKE high, software control */
	delay_us(500);                                                                      /* the part wants 100-200 us of stable clock first */
	sdr_command(0x400, SDR_CMD_RAS | SDR_CMD_WE | SDR_CMD_CS);                          /* precharge all */
	sdr_command(SDR_MODE_DLL, SDR_CMD_RAS | SDR_CMD_CAS | SDR_CMD_WE | SDR_CMD_CS);     /* mode register, DLL reset */
	delay_us(10);
	sdr_command(0x400, SDR_CMD_RAS | SDR_CMD_WE | SDR_CMD_CS);                          /* precharge all */
	sdr_command(0x000, SDR_CMD_RAS | SDR_CMD_CAS | SDR_CMD_CS);                         /* auto refresh */
	delay_us(10);
	sdr_command(0x000, SDR_CMD_RAS | SDR_CMD_CAS | SDR_CMD_CS);                         /* auto refresh */
	delay_us(10);
	sdr_command(SDR_MODE, SDR_CMD_RAS | SDR_CMD_CAS | SDR_CMD_WE | SDR_CMD_CS);         /* mode register */
	delay_us(10);
	puts_("Switching SDRAM to hardware control.\n");
	csr_write8(SDRAM_DFII_CONTROL, SDR_CTRL_SEL);
	timer_end();                                    /* leave the timer to the next program */
	return 1;
}

#else   /* no SDRAM PHY in this SoC (the Verilator simulation uses plain RAM) */

int sdram_init(void)
{
	return 1;
}

#endif

/* -- memory test through an MMU window ---------------------------------------------------------------------------------------------------- */

#define MMU           0xeff0u            /* MMU register n maps CPU page n (4 KB) to the physical 4 KB block given */
#define TEST_PAGE     9                  /* CPU $9000-$9FFF, not used by the firmware (the GeckOS images load there later) */
#define TEST_WINDOW   ((volatile uint8_t *)0x9000u)
#define RAM_FIRST     0x10               /* physical block of the start of main RAM ($10000) */

static uint32_t bus_addr(uint16_t block, uint16_t off)
{
	return MAIN_RAM_BASE + ((uint32_t)(block - RAM_FIRST) << 12) + off;
}

int memtest(uint16_t blocks)
{
	uint32_t seed;
	uint16_t errors = 0;

	puts_("Memtest at 0x"); put_hex(MAIN_RAM_BASE, 8); puts_(" ("); put_size((uint32_t)blocks << 12); puts_(")...\n");
	puts_("  Write: 0x"); put_hex(bus_addr(RAM_FIRST, 0), 8); puts_("-0x"); put_hex(bus_addr(RAM_FIRST + blocks, 0), 8); puts_(" "); put_size((uint32_t)blocks << 12); puts_("\n");
	seed = 1;
	for (uint16_t blk = RAM_FIRST; blk < RAM_FIRST + blocks; blk++) {
		CSR8(MMU + TEST_PAGE) = (uint8_t)blk;    /* the MMU registers are plain bytes, not CSR words */
		for (uint16_t i = 0; i < 4096; i += 4) {
			seed = lfsr32(seed);
			TEST_WINDOW[i]     = (uint8_t)seed;
			TEST_WINDOW[i + 1] = (uint8_t)(seed >> 8);
			TEST_WINDOW[i + 2] = (uint8_t)(seed >> 16);
			TEST_WINDOW[i + 3] = (uint8_t)(seed >> 24);
		}
	}
	puts_("   Read: 0x"); put_hex(bus_addr(RAM_FIRST, 0), 8); puts_("-0x"); put_hex(bus_addr(RAM_FIRST + blocks, 0), 8); puts_(" "); put_size((uint32_t)blocks << 12); puts_("\n");
	seed = 1;
	for (uint16_t blk = RAM_FIRST; blk < RAM_FIRST + blocks; blk++) {
		CSR8(MMU + TEST_PAGE) = (uint8_t)blk;
		for (uint16_t i = 0; i < 4096; i += 4) {
			seed = lfsr32(seed);
			uint32_t v = (uint32_t)TEST_WINDOW[i] | ((uint32_t)TEST_WINDOW[i + 1] << 8) | ((uint32_t)TEST_WINDOW[i + 2] << 16) | ((uint32_t)TEST_WINDOW[i + 3] << 24);
			if (v != seed && errors < 0xffff)
				errors++;
		}
	}
	CSR8(MMU + TEST_PAGE) = TEST_PAGE;           /* identity again */
	if (errors) {
		puts_("Memtest failed: "); put_dec(errors); puts_(" errors\n");
		return 0;
	}
	puts_("Memtest OK\n");
	return 1;
}
