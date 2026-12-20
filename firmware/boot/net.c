/*
 * Copyright (c) 2026 Dirk Eibach
 * SPDX-License-Identifier: BSD-2-Clause
 *
 * Network in the boot firmware, see net.h. The MAC SRAM is reached through two CPU pages: $D000 maps the receive block ($EE: slot 0 at +0,
 * slot 1 at +2048), $9000 the transmit block ($EF, only slot 0 is used). A frame starts at the beginning of its slot; the bytes are in
 * wire order (the 6502 sees the SRAM like the GeckOS driver does).
 */
#include <stdint.h>
#include "net.h"
#include "console.h"
#include "hw.h"
#include "mem.h"
#include "timer.h"

#ifndef ETHMAC_SRAM_WRITER_SLOT

int  net_present(void) { return 0; }
void net_config(const uint8_t ip[4], const uint8_t mask[4], const uint8_t gw[4]) { (void)ip; (void)mask; (void)gw; }
void net_server(const uint8_t ip[4], uint16_t port) { (void)ip; (void)port; }
void net_show(void) {}
void net_phy_setup(void) {}
int  net_link_wait(uint16_t ms) { (void)ms; return 0; }
int  net_ping(const uint8_t ip[4]) { (void)ip; return 0; }
uint32_t net_tftp_get(const char *name, uint32_t phys) { (void)name; (void)phys; return 0; }

#else

#define MMU_REG     0xeff0u
#define RX_PAGE     13
#define TX_PAGE     9
#define RX_BLOCK    0xee
#define TX_BLOCK    0xef
#define RX_PHYS     0xee000UL                    /* physical address of the receive SRAM (for phys_copy) */
#define RXWIN       ((volatile uint8_t *)0xd000)
#define TX          ((volatile uint8_t *)0x9000)
#define SLOT_SIZE   2048

#define EV_NONE     0
#define EV_UDP      1
#define EV_ECHO     2

#define MS(n)       ((uint32_t)(n) * (CONFIG_CLOCK_FREQUENCY / 1000UL))

static uint8_t my_ip[4]   = { NET_IP };
static uint8_t my_mask[4] = { NET_MASK };
static uint8_t my_gw[4]   = { NET_GW };
static uint8_t srv_ip[4]  = { NET_SERVER };
static uint16_t srv_port  = 69;
static const uint8_t my_mac[6] = { 0x02, 0x47, 0x45, 0x43, 0x4b, 0x30 };       /* "GECK0", like the GeckOS driver */

static uint8_t  nh_valid, nh_mac[6], want_ip[4];
static uint8_t  inited, held;
static volatile uint8_t *rxp;
static uint16_t rxlen, ipid;

/* the last UDP datagram for us / the last echo reply */
static uint8_t  u_sip[4];
static uint16_t u_sport, u_dport, u_len;
static uint32_t u_phys;                           /* physical address of its data (in the receive SRAM) */
static uint16_t echo_seq;

static uint16_t get16(const volatile uint8_t *p) { return ((uint16_t)p[0] << 8) | p[1]; }
static void put16(volatile uint8_t *p, uint16_t v) { p[0] = (uint8_t)(v >> 8); p[1] = (uint8_t)v; }
static void putn(volatile uint8_t *d, const volatile uint8_t *s, uint8_t n) { while (n--) *d++ = *s++; }
static int eqn(const volatile uint8_t *a, const volatile uint8_t *b, uint8_t n) { while (n--) if (*a++ != *b++) return 0; return 1; }

static uint16_t csum(const volatile uint8_t *p, uint16_t n)
{
	uint32_t s = 0;
	for (uint16_t i = 0; i + 1 < n; i += 2)
		s += get16(p + i);
	if (n & 1)
		s += (uint32_t)p[n - 1] << 8;
	while (s >> 16)
		s = (s & 0xffff) + (s >> 16);
	return (uint16_t)~s;
}

static void net_init(void)
{
	if (inited)
		return;
	CSR8(MMU_REG + RX_PAGE) = RX_BLOCK;
	CSR8(MMU_REG + TX_PAGE) = TX_BLOCK;
	csr_write8(ETHMAC_SRAM_WRITER_EV_PENDING, 1);      /* drop whatever arrived before */
	inited = 1;
}

int net_present(void) { return 1; }

void net_config(const uint8_t ip[4], const uint8_t mask[4], const uint8_t gw[4])
{
	putn(my_ip, ip, 4);
	putn(my_mask, mask, 4);
	putn(my_gw, gw, 4);
	nh_valid = 0;
}

void net_server(const uint8_t ip[4], uint16_t port)
{
	putn(srv_ip, ip, 4);
	srv_port = port;
}

static void put_ip(const uint8_t *ip)
{
	for (uint8_t i = 0; i < 4; i++) {
		put_dec(ip[i]);
		if (i < 3)
			putc_('.');
	}
}

int parse_ip(const char *s, uint8_t out[4])
{
	for (uint8_t i = 0; i < 4; i++) {
		uint16_t v = 0;
		if (*s < '0' || *s > '9')
			return 0;
		while (*s >= '0' && *s <= '9') {
			v = v * 10 + (uint16_t)(*s++ - '0');
			if (v > 255)
				return 0;
		}
		out[i] = (uint8_t)v;
		if (i < 3 && *s++ != '.')
			return 0;
	}
	return *s == 0;
}

/* ---- receive -------------------------------------------------------------------------------------------------------------------------- */

static void rx_release(void)
{
	if (held) {
		csr_write8(ETHMAC_SRAM_WRITER_EV_PENDING, 1);
		held = 0;
	}
}

#if defined(ETHPHY_FIXED_STATUS)
#define PHY_STATUS() ETHPHY_FIXED_STATUS           /* a PHY without in-band status (Colorlight i9): the build says what the link is (0x0d: up, 1000 Mbit/s, full duplex) */
#elif defined(ETHPHY_RX_INBAND_STATUS)
#define PHY_STATUS() csr_read8(ETHPHY_RX_INBAND_STATUS)
#elif defined(ETHPHY_RX_SPEED_STATUS)
#define PHY_STATUS() (csr_read8(ETHPHY_RX_SPEED_STATUS) | 8)   /* LiteEth with_rx_clk_speed_detect: speed from the RX clock, no duplex bit (full assumed) */
#else
#define PHY_STATUS() 0x0b                          /* the simulation's PHY model has no status: report a 100 Mbit/s full duplex link */
#endif
static int link_up(void) { return PHY_STATUS() & 1; }

/* ---- PHY management (MDIO, bit-banged through the ethphy_mdio CSRs of gateware/rgmii_speed.py) ---------------------------------------- */
#ifdef ETHPHY_MDIO_W
#define MDIO_MDC 1
#define MDIO_OE  2
#define MDIO_DO  4

static uint8_t mdio_clk(uint8_t v)                        /* one MDC clock with MDIO_OE/MDIO_DO as given; returns the sampled MDIO */
{
	csr_write8(ETHPHY_MDIO_W, v);
	csr_write8(ETHPHY_MDIO_W, v | MDIO_MDC);
	return csr_read8(ETHPHY_MDIO_R) & 1;
}

static void mdio_bits(uint16_t v, uint8_t n)
{
	while (n--)
		mdio_clk(MDIO_OE | (((v >> n) & 1) ? MDIO_DO : 0));
}

static void mdio_head(uint8_t op, uint8_t phy, uint8_t reg)   /* preamble, ST 01, OP (2 bits), PHYAD, REGAD */
{
	mdio_bits(0xffff, 16);
	mdio_bits(0xffff, 16);
	mdio_bits(((4 | op) << 10) | ((uint16_t)phy << 5) | reg, 14);
}

static uint16_t mdio_read(uint8_t phy, uint8_t reg)
{
	uint16_t v = 0;
	mdio_head(2, phy, reg);
	mdio_clk(0);                                           /* turnaround: one clock, then the PHY drives */
	for (uint8_t i = 0; i < 16; i++)
		v = (uint16_t)(v << 1) | mdio_clk(0);
	return v;
}

static void mdio_write(uint8_t phy, uint8_t reg, uint16_t v)
{
	mdio_head(1, phy, reg);
	mdio_bits(2, 2);                                       /* turnaround 10 */
	mdio_bits(v, 16);
	mdio_clk(0);
}

static int is_b50612d(uint8_t phy) { return mdio_read(phy, 2) == 0x0362 && (mdio_read(phy, 3) & 0xfff0) == 0x5e60; }

/* The Colorlight i9's B50612D loses most frames at 1000 Mbit/s when the 1000BASE-T autonegotiation makes it the clock slave (seen with a
 * USB RTL8153 on a direct cable: 60-100 % ping loss as slave, the link partner reporting "remote receiver not OK"; 0 % as master, every time;
 * docs/COLORLIGHT-I9.md). Declaring it a multiport device (register 9 bit 10) makes it win the master/slave resolution against a single-port
 * device (a PC) and still negotiate normally with a switch. Set on both PHY addresses (MDC/MDIO are shared); autonegotiation is restarted
 * only when the bit was not set yet, so a warm reboot keeps the link. After power-up (or an ethphy_crg_reset pulse) the PHY does not answer
 * on MDIO for a while and kept its default (multiport off) when this ran without waiting: wait up to 500 ms for PHY 0 to answer. */
__attribute__((always_inline)) inline void net_phy_setup(void)
{
	uint8_t wait = 100;                                    /* 100 x 5 ms for PHY 0; PHY 1 shares its reset */
	for (uint8_t phy = 0; phy < 2; phy++) {
		while (!is_b50612d(phy)) {
			if (phy || !--wait)
				goto next;
			for (uint8_t j = 0; j < 250; j++)
				delay_us(20);                          /* 20 as in spi.c: a second constant would link a 32-bit multiply */
		}
		uint16_t g = mdio_read(phy, 9);
		if (!(g & 0x0400)) {
			mdio_write(phy, 9, g | 0x0400);
			mdio_write(phy, 0, mdio_read(phy, 0) | 0x1200);   /* autonegotiation on and restart */
		}
	next:;
	}
}

static int phy_link(void)                                  /* the PHY's own link bit (an unlinked B50612D still sends a 125 MHz RX clock) */
{
	for (uint8_t phy = 0; phy < 2; phy++) {
		mdio_read(phy, 1);                                 /* BMSR link is latched low: the second read is the current state */
		if (mdio_read(phy, 1) & 4)
			return 1;
	}
	return 0;
}
#else
void net_phy_setup(void) {}
static int phy_link(void) { return 1; }
#endif

static void tx_wait(void)
{
	uint32_t t0 = ticks();
	while (!(csr_read8(ETHMAC_SRAM_READER_READY) & 1) && ticks() - t0 < MS(50))
		;
}

static void tx_send(uint16_t len)
{
	while (len < 60)
		TX[len++] = 0;                                  /* minimum frame without FCS */
	csr_write8(ETHMAC_SRAM_READER_SLOT, 0);
	csr_write32(ETHMAC_SRAM_READER_LENGTH, len);
	csr_write8(ETHMAC_SRAM_READER_START, 1);
}

static void eth_hdr(const volatile uint8_t *dst, uint16_t type)
{
	putn(TX, dst, 6);
	putn(TX + 6, my_mac, 6);
	put16(TX + 12, type);
}

static void arp_send(uint8_t op, const volatile uint8_t *tmac, const volatile uint8_t *tip)
{
	static const uint8_t bcast[6] = { 0xff, 0xff, 0xff, 0xff, 0xff, 0xff }, zero[6] = { 0, 0, 0, 0, 0, 0 };
	tx_wait();
	eth_hdr(op == 1 ? bcast : tmac, 0x0806);
	put16(TX + 14, 1);                                  /* Ethernet */
	put16(TX + 16, 0x0800);
	TX[18] = 6;
	TX[19] = 4;
	put16(TX + 20, op);
	putn(TX + 22, my_mac, 6);
	putn(TX + 28, my_ip, 4);
	putn(TX + 32, op == 1 ? zero : tmac, 6);
	putn(TX + 38, tip, 4);
	tx_send(42);
}

static void echo_reply(void)
{
	uint8_t ihl = (rxp[14] & 15) * 4;
	uint16_t n = get16(rxp + 16) - ihl;                 /* ICMP length */
	if (n > 1400)
		return;
	tx_wait();
	eth_hdr(rxp + 6, 0x0800);
	volatile uint8_t *p = TX + 14;
	p[0] = 0x45; p[1] = 0;
	put16(p + 2, 20 + n); put16(p + 4, ipid++); put16(p + 6, 0);
	p[8] = 64; p[9] = 1; put16(p + 10, 0);
	putn(p + 12, my_ip, 4);
	putn(p + 16, rxp + 26, 4);
	put16(p + 10, csum(p, 20));
	putn(TX + 34, rxp + 14 + ihl, (uint8_t)(n > 255 ? 255 : n));      /* the common ping sizes fit; longer ones are cut */
	if (n > 255)
		for (uint16_t i = 255; i < n; i++)
			TX[34 + i] = rxp[14 + ihl + i];
	TX[34] = 0;                                         /* echo reply */
	put16(TX + 36, 0);
	put16(TX + 36, csum(TX + 34, n));
	tx_send(34 + n);
}

/* Handles one received frame. EV_UDP leaves the frame held (u_* describe it); call net_poll() again or rx_release() when done with it. */
static uint8_t net_poll(void)
{
	rx_release();
	if (!(csr_read8(ETHMAC_SRAM_WRITER_EV_PENDING) & 1))
		return EV_NONE;
	uint8_t slot = csr_read8(ETHMAC_SRAM_WRITER_SLOT) & 1;
	rxlen = (uint16_t)csr_read32(ETHMAC_SRAM_WRITER_LENGTH);
	rxp = RXWIN + (slot ? SLOT_SIZE : 0);
	held = 1;
	uint8_t ev = EV_NONE;
	static const uint8_t bcast[6] = { 0xff, 0xff, 0xff, 0xff, 0xff, 0xff };
	if (rxlen >= 42 && (eqn(rxp, my_mac, 6) || eqn(rxp, bcast, 6))) {
		uint16_t type = get16(rxp + 12);
		if (type == 0x0806 && get16(rxp + 20) <= 2 && eqn(rxp + 38, my_ip, 4)) {
			if (get16(rxp + 20) == 1)
				arp_send(2, rxp + 22, rxp + 28);                      /* request for us: answer */
			if (eqn(rxp + 28, want_ip, 4)) {                           /* the address we are resolving */
				putn(nh_mac, rxp + 22, 6);
				nh_valid = 1;
			}
		} else if (type == 0x0800 && (rxp[14] >> 4) == 4 && !(get16(rxp + 20) & 0x3fff) && eqn(rxp + 30, my_ip, 4)
		           && !csum(rxp + 14, (rxp[14] & 15) * 4)) {
			uint8_t ihl = (rxp[14] & 15) * 4, proto = rxp[23];
			volatile uint8_t *q = rxp + 14 + ihl;
			if (proto == 1 && q[0] == 8) {
				echo_reply();
			} else if (proto == 1 && q[0] == 0 && get16(q + 6) == echo_seq) {
				putn(u_sip, rxp + 26, 4);
				ev = EV_ECHO;
			} else if (proto == 17 && get16(q + 4) >= 8) {
				putn(u_sip, rxp + 26, 4);
				u_sport = get16(q);
				u_dport = get16(q + 2);
				u_len = get16(q + 4) - 8;
				u_phys = RX_PHYS + (slot ? SLOT_SIZE : 0) + 14 + ihl + 8;
				ev = EV_UDP;
			}
		}
	}
	if (ev != EV_UDP)
		rx_release();
	return ev;
}

/* ---- transmit helpers ------------------------------------------------------------------------------------------------------------------ */

static int same_subnet(const uint8_t *a)
{
	for (uint8_t i = 0; i < 4; i++)
		if ((a[i] ^ my_ip[i]) & my_mask[i])
			return 0;
	return 1;
}

static int resolve(const uint8_t *dst)
{
	const uint8_t *nh = same_subnet(dst) ? dst : my_gw;
	if (nh_valid && eqn(want_ip, nh, 4))
		return 1;
	putn(want_ip, nh, 4);
	nh_valid = 0;
	for (uint8_t tries = 0; tries < 3 && !nh_valid; tries++) {
		arp_send(1, 0, nh);
		uint32_t t0 = ticks();
		while (!nh_valid && ticks() - t0 < MS(700))
			net_poll();
	}
	return nh_valid;
}

static uint16_t ip_hdr(uint8_t proto, const uint8_t *dst, uint16_t payload)
{
	tx_wait();
	eth_hdr(nh_mac, 0x0800);
	volatile uint8_t *p = TX + 14;
	p[0] = 0x45; p[1] = 0;
	put16(p + 2, 20 + payload); put16(p + 4, ipid++); put16(p + 6, 0);
	p[8] = 64; p[9] = proto; put16(p + 10, 0);
	putn(p + 12, my_ip, 4);
	putn(p + 16, dst, 4);
	put16(p + 10, csum(p, 20));
	return 34 + payload;
}

static void udp_send(const uint8_t *dst, uint16_t sport, uint16_t dport, uint16_t n)    /* the data is already at TX + 42 */
{
	uint16_t len = ip_hdr(17, dst, 8 + n);
	put16(TX + 34, sport);
	put16(TX + 36, dport);
	put16(TX + 38, 8 + n);
	put16(TX + 40, 0);                                  /* checksum optional in IPv4 */
	tx_send(len);
}

/* ---- public ---------------------------------------------------------------------------------------------------------------------------- */

int net_link_wait(uint16_t ms)
{
	net_init();
	uint32_t t0 = ticks();
	while (!link_up() || !phy_link()) {
		if (ticks() - t0 > MS(ms))
			return 0;
	}
	return 1;
}

void net_show(void)
{
	net_init();
	puts_("IP "); put_ip(my_ip); puts_("  mask "); put_ip(my_mask); puts_("  gateway "); put_ip(my_gw); puts_("\n");
	puts_("server "); put_ip(srv_ip); puts_(":"); put_dec(srv_port); puts_("\n");
	uint8_t st = PHY_STATUS();
	if (st & 1) {
		static const char *const speed[] = { "10", "100", "1000", "?" };
		puts_("link up, "); puts_(speed[(st >> 1) & 3]); puts_(" Mbit/s, "); puts_((st & 8) ? "full" : "half"); puts_(" duplex\n");
	} else {
		puts_("link down\n");
	}
#ifdef ETHMAC_RX_DATAPATH_PREAMBLE_ERRORS
	puts_("rx preamble errors "); put_dec(csr_read32(ETHMAC_RX_DATAPATH_PREAMBLE_ERRORS));
	puts_(", crc errors "); put_dec(csr_read32(ETHMAC_RX_DATAPATH_CRC_ERRORS)); puts_("\n");
#endif
}

int net_ping(const uint8_t ip[4])
{
	if (!net_link_wait(3000)) {
		puts_("no link\n");
		return 0;
	}
	if (!resolve(ip)) {
		puts_("no ARP reply\n");
		return 0;
	}
	echo_seq++;
	uint16_t len = ip_hdr(1, ip, 8 + 32);
	TX[34] = 8; TX[35] = 0; put16(TX + 36, 0);
	put16(TX + 38, 0x6d65); put16(TX + 40, echo_seq);
	for (uint8_t i = 0; i < 32; i++)
		TX[42 + i] = (uint8_t)('a' + i % 23);
	put16(TX + 36, csum(TX + 34, 40));
	uint32_t t0 = ticks();
	tx_send(len);
	while (ticks() - t0 < MS(2000)) {
		if (net_poll() == EV_ECHO && eqn(u_sip, ip, 4)) {
			puts_("reply from "); put_ip(ip); puts_(": time="); put_dec((ticks() - t0) / (CONFIG_CLOCK_FREQUENCY / 1000UL)); puts_(" ms\n");
			return 1;
		}
	}
	puts_("no reply\n");
	return 0;
}

static void tftp_rrq(const char *name, uint16_t lport)
{
	volatile uint8_t *p = TX + 42;
	uint8_t n = 0;
	put16(p, 1);
	n = 2;
	while (*name && n < 100)
		p[n++] = (uint8_t)*name++;
	p[n++] = 0;
	for (const char *m = "octet"; *m; m++)
		p[n++] = (uint8_t)*m;
	p[n++] = 0;
	udp_send(srv_ip, lport, srv_port, n);
}

static void tftp_ack(uint16_t lport, uint16_t tid, uint16_t blk)
{
	put16(TX + 42, 4);
	put16(TX + 44, blk);
	udp_send(srv_ip, lport, tid, 4);
}

uint32_t net_tftp_get(const char *name, uint32_t phys)
{
	if (!net_link_wait(3000)) {
		puts_("no link\n");
		return 0;
	}
	if (!resolve(srv_ip)) {
		puts_("no ARP reply from the server\n");
		return 0;
	}
	uint16_t lport = 0x8000 | ((uint16_t)ticks() & 0x3fff), tid = 0, expect = 1;
	uint32_t total = 0;
	uint8_t retries = 0;
	tftp_rrq(name, lport);
	uint32_t t0 = ticks();
	for (;;) {
		if (net_poll() == EV_UDP) {
			if (u_dport == lport && eqn(u_sip, srv_ip, 4) && u_len >= 4) {
				if (!tid)
					tid = u_sport;
				if (u_sport == tid) {
					uint16_t op = get16(RXWIN + (u_phys - RX_PHYS)), blk = get16(RXWIN + (u_phys - RX_PHYS) + 2);
					if (op == 3 && blk == expect) {
						uint16_t n = u_len - 4;
						phys_copy(phys, u_phys + 4, n);
						phys += n;
						total += n;
						tftp_ack(lport, tid, blk);
						if (!(blk & 15))
							putc_('.');
						expect++;
						retries = 0;
						t0 = ticks();
						if (n < 512) {
							rx_release();
							return total ? total : 1;
						}
					} else if (op == 3 && blk == expect - 1) {
						tftp_ack(lport, tid, blk);                     /* the server repeated a block: our ACK was lost */
					} else if (op == 5) {
						puts_("\nTFTP error: ");
						for (uint16_t i = 4; i < u_len && i < 64 && RXWIN[(u_phys - RX_PHYS) + i]; i++)
							putc_((char)RXWIN[(u_phys - RX_PHYS) + i]);
						puts_("\n");
						rx_release();
						return 0;
					}
				}
			}
		}
		if (ticks() - t0 > MS(1000)) {
			if (++retries > 5) {
				puts_("\nTFTP timeout\n");
				return 0;
			}
			t0 = ticks();
			if (!tid)
				tftp_rrq(name, lport);
			else
				tftp_ack(lport, tid, expect - 1);
		}
	}
}

#endif
