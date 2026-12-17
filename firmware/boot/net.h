/*
 * Copyright (c) 2026 Dirk Eibach
 * SPDX-License-Identifier: BSD-2-Clause
 *
 * Network in the boot firmware: the LiteEth MAC (CSR page ethmac, SRAM slots in the physical blocks $EE (receive, 2 x 2 KB) and $EF (transmit)),
 * ARP (one entry), IPv4 without fragments, ICMP echo, UDP and a TFTP client (RFC 1350, 512 byte blocks, no options). Frames are built and read
 * in place in the MAC SRAM through two CPU pages (net_init() maps them, mem_restore() undoes it). Addresses are physical (mem.h).
 */
#ifndef NET_H
#define NET_H

#include <stdint.h>

#ifndef NET_IP
#define NET_IP     192,168,109,64          /* defaults, change with the `net` command */
#endif
#ifndef NET_MASK
#define NET_MASK   255,255,252,0
#endif
#ifndef NET_GW
#define NET_GW     192,168,108,1
#endif
#ifndef NET_SERVER
#define NET_SERVER 192,168,108,190         /* the TFTP server (the development PC) */
#endif

int  net_present(void);                                    /* 1 if the SoC has the MAC (csr.h) */
void net_config(const uint8_t ip[4], const uint8_t mask[4], const uint8_t gw[4]);
void net_server(const uint8_t ip[4], uint16_t port);
void net_show(void);                                       /* addresses, link, MAC counters */
void net_phy_setup(void);                                  /* PHY settings at power-up (B50612D: prefer master, see net.c) */
int  net_link_wait(uint16_t ms);                           /* waits for the PHY link; 1 if up */
int  net_ping(const uint8_t ip[4]);                        /* 1 if answered (prints the time) */
uint32_t net_tftp_get(const char *name, uint32_t phys);    /* file from the TFTP server into physical memory; returns its length, 0 on failure */
int  parse_ip(const char *s, uint8_t out[4]);              /* dotted decimal */

#endif
