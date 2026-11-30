// SPDX-License-Identifier: GPL-2.0
/*
 * geckos_dma: frame DMA of the GeckOS SoC on the ECP5 Versa (PCI 1204:ec11).
 *
 * The bitstream (--with-frame-dma, gateware/frame_dma.py) has a scanout capture that grabs the Xosera frame into DDR3 and a sender that streams it into a LitePCIe
 * DMA writer. This driver owns the host side of that: it allocates the frame buffer (dma_alloc_coherent under a 32-bit DMA mask: the descriptors are 32 bit, and the
 * kernel decides where the memory is, also on machines whose RAM is remapped above 4 GB), programs the writer's scatter-gather table (one descriptor per frame slot,
 * loop mode), and exposes /dev/geckos0 to read the frames (mmap) and trigger them (ioctl). The card is quiet unless the device is open: the DMA writer is disabled
 * and the table is cleared on close (also when the process dies), on removal and at shutdown, so the card never writes into memory that was freed.
 *
 * The CSR offsets are generated from the bitstream's csr.csv (tools/gen_driver_header.py); the probe checks that the table registers behave like the ones it expects.
 */

#include <linux/delay.h>
#include <linux/dma-mapping.h>
#include <linux/fs.h>
#include <linux/io.h>
#include <linux/kref.h>
#include <linux/mm.h>
#include <linux/miscdevice.h>
#include <linux/module.h>
#include <linux/mutex.h>
#include <linux/pci.h>
#include <linux/uaccess.h>

#include "geckos_csr.h"
#include "geckos_dma.h"

#define DRV_NAME   "geckos_dma"
#define BAR0_SIZE  0x20000
#define SEND_TIMEOUT_MS 1000
#define IDLE_TIMEOUT_MS 200

#define STATUS_BUSY 0x1
#define STATUS_DONE 0x2

/* One descriptor of the LitePCIe scatter-gather table: 64 bit value, high word first: bits 31:0 address, 55:32 length, 56 irq_disable, 57 last_disable. */
#define DESC_HI(len)  ((u32)((len) | (1u << 24) | (1u << 25)))
#define DESC_HI_MASK  0x03ffffffu

struct geckos {
	struct kref ref;               /* the driver binding and every open file */
	struct pci_dev *pdev;
	void __iomem *bar;             /* valid until the binding ends (devres) */
	void *buf;
	dma_addr_t buf_dma;
	size_t buf_bytes;
	struct mutex lock;
	bool open;
	bool dead;                     /* the device was unbound: the card, the buffer and the registers are gone */
	struct address_space *mapping; /* of the device node, to zap the user mappings when the buffer goes */
	u32 sent;
	struct miscdevice misc;
};

static struct geckos *gk;         /* one card */
static DEFINE_MUTEX(gk_lock);     /* protects gk against open() racing the removal */

static void geckos_free(struct kref *ref)
{
	kfree(container_of(ref, struct geckos, ref));
}

static inline u32 rd(struct geckos *g, u32 off) { return ioread32(g->bar + off); }
static inline void wr(struct geckos *g, u32 off, u32 v) { iowrite32(v, g->bar + off); }

/* Stops the writer and clears the table. The sender may be in the middle of a frame (it pushes into the writer's FIFO): give it the time to finish first. */
static void geckos_quiesce(struct geckos *g)
{
	unsigned long end = jiffies + msecs_to_jiffies(IDLE_TIMEOUT_MS);

	while ((rd(g, GECKOS_FRAMEDMA_STATUS) & STATUS_BUSY) && time_before(jiffies, end))
		usleep_range(200, 500);
	wr(g, GECKOS_FRAMEDMA_WRITER_ENABLE, 0);
	wr(g, GECKOS_FRAMEDMA_WRITER_TABLE_RESET, 1);
	wr(g, GECKOS_FRAMEDMA_WRITER_TABLE_LOOP_PROG_N, 0);
}

/* Fills the table with one descriptor per slot and switches to loop mode: an executed descriptor is queued again, so frame n lands in slot n mod GECKOS_SLOTS. */
static int geckos_program(struct geckos *g)
{
	int i;

	wr(g, GECKOS_FRAMEDMA_WRITER_ENABLE, 0);
	wr(g, GECKOS_FRAMEDMA_WRITER_TABLE_RESET, 1);
	wr(g, GECKOS_FRAMEDMA_WRITER_TABLE_LOOP_PROG_N, 0);
	for (i = 0; i < GECKOS_SLOTS; i++) {
		u64 addr = (u64)g->buf_dma + (u64)i * GECKOS_FRAME_BYTES;
		u32 hi = DESC_HI(GECKOS_FRAME_BYTES), lo = (u32)addr;

		if (addr >> 32)
			return -EIO;
		wr(g, GECKOS_FRAMEDMA_WRITER_TABLE_VALUE, hi);
		wr(g, GECKOS_FRAMEDMA_WRITER_TABLE_VALUE + 4, lo);
		/* The value CSR reads back what was stored: a table that is wrong would make the card write a frame to a wrong place. */
		if (rd(g, GECKOS_FRAMEDMA_WRITER_TABLE_VALUE) != (hi & DESC_HI_MASK) || rd(g, GECKOS_FRAMEDMA_WRITER_TABLE_VALUE + 4) != lo) {
			dev_err(&g->pdev->dev, "descriptor %d reads back wrong: this driver does not match the bitstream\n", i);
			return -ENODEV;
		}
		wr(g, GECKOS_FRAMEDMA_WRITER_TABLE_WE, 0);
	}
	if (rd(g, GECKOS_FRAMEDMA_WRITER_TABLE_LEVEL) != GECKOS_SLOTS) {
		dev_err(&g->pdev->dev, "descriptor table level %u, expected %d\n", rd(g, GECKOS_FRAMEDMA_WRITER_TABLE_LEVEL), GECKOS_SLOTS);
		return -ENODEV;
	}
	wr(g, GECKOS_FRAMEDMA_WRITER_TABLE_LOOP_PROG_N, 1);
	wr(g, GECKOS_FRAMEDMA_WRITER_ENABLE, 1);
	return 0;
}

static int geckos_open(struct inode *inode, struct file *file)
{
	struct geckos *g;
	int ret = 0;

	mutex_lock(&gk_lock);
	g = gk;
	if (g)
		kref_get(&g->ref);
	mutex_unlock(&gk_lock);
	if (!g)
		return -ENODEV;

	mutex_lock(&g->lock);
	if (g->dead) {
		ret = -ENODEV;
	} else if (g->open || (rd(g, GECKOS_FRAMEDMA_STATUS) & STATUS_BUSY)) {
		ret = -EBUSY;
	} else {
		ret = geckos_program(g);
		if (ret) {
			geckos_quiesce(g);
		} else {
			g->open = true;
			g->sent = 0;
			g->mapping = file->f_mapping;
			file->private_data = g;
		}
	}
	mutex_unlock(&g->lock);
	if (ret)
		kref_put(&g->ref, geckos_free);
	return ret;
}

static int geckos_release(struct inode *inode, struct file *file)
{
	struct geckos *g = file->private_data;

	mutex_lock(&g->lock);
	if (!g->dead)
		geckos_quiesce(g);
	g->open = false;
	mutex_unlock(&g->lock);
	kref_put(&g->ref, geckos_free);
	return 0;
}

static long geckos_ioctl(struct file *file, unsigned int cmd, unsigned long arg)
{
	struct geckos *g = file->private_data;
	long ret = 0;

	mutex_lock(&g->lock);
	if (g->dead) {
		mutex_unlock(&g->lock);
		return -ENODEV;
	}
	switch (cmd) {
	case GECKOS_IOC_INFO: {
		struct geckos_info info = {
			.slots = GECKOS_SLOTS, .slot_bytes = GECKOS_FRAME_BYTES, .mmap_bytes = GECKOS_SLOTS * GECKOS_FRAME_BYTES, .frames_sent = g->sent,
		};
		if (copy_to_user((void __user *)arg, &info, sizeof(info)))
			ret = -EFAULT;
		break;
	}
	case GECKOS_IOC_SEND: {
		unsigned long end = jiffies + msecs_to_jiffies(SEND_TIMEOUT_MS);
		u32 slot;

		if (rd(g, GECKOS_FRAMEDMA_STATUS) & STATUS_BUSY) {
			ret = -EBUSY;
			break;
		}
		wr(g, GECKOS_FRAMEDMA_START, 1);
		while (!(rd(g, GECKOS_FRAMEDMA_STATUS) & STATUS_DONE)) {
			if (time_after(jiffies, end)) {
				ret = -ETIMEDOUT;
				break;
			}
			usleep_range(100, 300);
		}
		if (ret)
			break;
		/* The card's posted writes are ordered before the completion of that status read: the frame is in memory. */
		dma_rmb();
		slot = g->sent % GECKOS_SLOTS;
		g->sent++;
		if (put_user(slot, (u32 __user *)arg))
			ret = -EFAULT;
		break;
	}
	default:
		ret = -ENOTTY;
	}
	mutex_unlock(&g->lock);
	return ret;
}

static int geckos_mmap(struct file *file, struct vm_area_struct *vma)
{
	struct geckos *g = file->private_data;
	int ret;

	if (vma->vm_flags & VM_WRITE)
		return -EPERM;
	vm_flags_clear(vma, VM_MAYWRITE);
	mutex_lock(&g->lock);
	if (g->dead)
		ret = -ENODEV;
	else if (vma->vm_pgoff || vma_pages(vma) > g->buf_bytes >> PAGE_SHIFT)
		ret = -EINVAL;
	else
		ret = dma_mmap_coherent(&g->pdev->dev, vma, g->buf, g->buf_dma, g->buf_bytes);
	mutex_unlock(&g->lock);
	return ret;
}

static const struct file_operations geckos_fops = {
	.owner          = THIS_MODULE,
	.open           = geckos_open,
	.release        = geckos_release,
	.unlocked_ioctl = geckos_ioctl,
	.compat_ioctl   = geckos_ioctl,
	.mmap           = geckos_mmap,
	.llseek         = noop_llseek,
};

/* The registers behave like the generated offsets say? A table value written in program mode must read back (no DMA is involved: the writer is disabled). */
static int geckos_selftest(struct geckos *g)
{
	wr(g, GECKOS_FRAMEDMA_WRITER_ENABLE, 0);
	wr(g, GECKOS_FRAMEDMA_WRITER_TABLE_RESET, 1);
	wr(g, GECKOS_FRAMEDMA_WRITER_TABLE_LOOP_PROG_N, 0);
	wr(g, GECKOS_FRAMEDMA_WRITER_TABLE_VALUE, 0x03a5a5a5);
	wr(g, GECKOS_FRAMEDMA_WRITER_TABLE_VALUE + 4, 0x5a5a5a5a);
	if (rd(g, GECKOS_FRAMEDMA_WRITER_TABLE_VALUE) != 0x03a5a5a5 || rd(g, GECKOS_FRAMEDMA_WRITER_TABLE_VALUE + 4) != 0x5a5a5a5a)
		return -ENODEV;
	if (rd(g, GECKOS_FRAMEDMA_WRITER_TABLE_LEVEL) != 0 || (rd(g, GECKOS_FRAMEDMA_STATUS) & ~3u))
		return -ENODEV;
	return 0;
}

static int geckos_probe(struct pci_dev *pdev, const struct pci_device_id *id)
{
	struct geckos *g;
	int ret;

	if (gk)
		return -EBUSY;
	g = kzalloc(sizeof(*g), GFP_KERNEL);
	if (!g)
		return -ENOMEM;
	kref_init(&g->ref);
	g->pdev = pdev;
	mutex_init(&g->lock);
	g->buf_bytes = GECKOS_SLOTS * GECKOS_FRAME_BYTES;

	ret = pcim_enable_device(pdev);
	if (ret)
		goto err_free;
	ret = dma_set_mask_and_coherent(&pdev->dev, DMA_BIT_MASK(32));
	if (ret) {
		dev_err(&pdev->dev, "no 32-bit DMA\n");
		goto err_free;
	}
	g->bar = pcim_iomap(pdev, 0, BAR0_SIZE);
	if (!g->bar) {
		ret = -ENOMEM;
		goto err_free;
	}

	ret = geckos_selftest(g);
	if (ret) {
		dev_err(&pdev->dev, "the CSRs do not match this driver (bitstream without --with-frame-dma, or a different csr.csv)\n");
		goto err_free;
	}
	g->buf = dma_alloc_coherent(&pdev->dev, g->buf_bytes, &g->buf_dma, GFP_KERNEL);
	if (!g->buf) {
		ret = -ENOMEM;
		goto err_free;
	}
	memset(g->buf, 0, g->buf_bytes);
	pci_set_master(pdev);
	pci_set_drvdata(pdev, g);

	g->misc.minor = MISC_DYNAMIC_MINOR;
	g->misc.name  = "geckos0";
	g->misc.fops  = &geckos_fops;
	g->misc.mode  = 0660;
	ret = misc_register(&g->misc);
	if (ret) {
		pci_clear_master(pdev);
		dma_free_coherent(&pdev->dev, g->buf_bytes, g->buf, g->buf_dma);
		goto err_free;
	}
	mutex_lock(&gk_lock);
	gk = g;
	mutex_unlock(&gk_lock);
	dev_info(&pdev->dev, "frame buffer %zu KB at bus address %pad, /dev/geckos0\n", g->buf_bytes >> 10, &g->buf_dma);
	return 0;

err_free:
	kfree(g);
	return ret;
}

static void geckos_stop(struct pci_dev *pdev)
{
	struct geckos *g = pci_get_drvdata(pdev);

	if (!g)
		return;
	mutex_lock(&g->lock);
	if (!g->dead)
		geckos_quiesce(g);
	mutex_unlock(&g->lock);
	pci_clear_master(pdev);
}

static void geckos_remove(struct pci_dev *pdev)
{
	struct geckos *g = pci_get_drvdata(pdev);

	mutex_lock(&gk_lock);
	gk = NULL;
	mutex_unlock(&gk_lock);
	misc_deregister(&g->misc);

	mutex_lock(&g->lock);
	geckos_quiesce(g);
	g->dead = true;                    /* no register or buffer access after this */
	if (g->mapping)
		unmap_mapping_range(g->mapping, 0, 0, 1);   /* user mappings of the buffer die: later accesses get SIGBUS */
	mutex_unlock(&g->lock);
	pci_clear_master(pdev);
	dma_free_coherent(&pdev->dev, g->buf_bytes, g->buf, g->buf_dma);
	kref_put(&g->ref, geckos_free);    /* the binding's reference; open files keep the struct alive until they close */
}

static const struct pci_device_id geckos_ids[] = {
	{ PCI_DEVICE(0x1204, 0xec11) },
	{ }
};
MODULE_DEVICE_TABLE(pci, geckos_ids);

static struct pci_driver geckos_driver = {
	.name     = DRV_NAME,
	.id_table = geckos_ids,
	.probe    = geckos_probe,
	.remove   = geckos_remove,
	.shutdown = geckos_stop,
};
module_pci_driver(geckos_driver);

MODULE_AUTHOR("Dirk Eibach");
MODULE_DESCRIPTION("Frame DMA of the GeckOS SoC on the ECP5 Versa");
MODULE_LICENSE("GPL");
