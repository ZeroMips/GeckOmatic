/* SPDX-License-Identifier: GPL-2.0 WITH Linux-syscall-note */
/* Copyright (c) 2026 Dirk Eibach
 *
 * User space interface of /dev/geckos0 (geckos_dma.ko): the captured Xosera frame from the card's DDR3 frame buffer into host memory.
 *
 *   fd = open("/dev/geckos0", O_RDWR);                       one opener at a time; opening programs and enables the card's DMA writer
 *   buf = mmap(NULL, info.mmap_bytes, PROT_READ, MAP_SHARED, fd, 0);          the frame slots, read only
 *   ioctl(fd, GECKOS_IOC_SEND, &slot);                       send one frame (the capture must have grabbed it), returns the slot it went into
 *   close(fd);                                               stops the DMA writer; also when the process dies
 */
#ifndef GECKOS_DMA_H
#define GECKOS_DMA_H

#include <linux/types.h>
#include <linux/ioctl.h>

#define GECKOS_WIDTH        640
#define GECKOS_HEIGHT       480
#define GECKOS_FRAME_BYTES  (GECKOS_WIDTH * GECKOS_HEIGHT * 2)   /* 0x0RGB, 16 bit per pixel */
#define GECKOS_SLOTS        3

struct geckos_info {
	__u32 slots;
	__u32 slot_bytes;
	__u32 mmap_bytes;     /* length to mmap: slots * slot_bytes */
	__u32 frames_sent;    /* frames sent since the device was opened */
};

#define GECKOS_IOC_MAGIC 'G'
#define GECKOS_IOC_INFO  _IOR(GECKOS_IOC_MAGIC, 1, struct geckos_info)
#define GECKOS_IOC_SEND  _IOR(GECKOS_IOC_MAGIC, 2, __u32)

#endif
