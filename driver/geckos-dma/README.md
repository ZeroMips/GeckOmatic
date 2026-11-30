# geckos_dma: frame DMA kernel driver

Host side of `--with-frame-dma` (PCI `1204:ec11`): the captured Xosera frame goes from the DDR3 frame buffer into host memory by the card's LitePCIe DMA writer.

The driver allocates the frame buffer with `dma_alloc_coherent` under a 32-bit DMA mask (the SoC's descriptors are 32 bit; the kernel picks the address, also on machines
with RAM remapped above 4 GB such as the Futro), programs the writer's scatter-gather table (one descriptor per frame slot, loop mode, readback verified), and
exposes `/dev/geckos0`:

- `open` (one opener at a time) programs and enables the writer; `close` stops it, also when the process dies, so the card never writes into freed memory;
- `mmap` the slots read only; `ioctl(GECKOS_IOC_SEND)` sends one frame and returns the slot it went into (`geckos_dma.h`);
- the card is quiet unless the device is open; removal and shutdown stop it too; an unbound device zaps the user mappings before the buffer is freed.

The CSR offsets in `geckos_csr.h` come from the bitstream's `csr.csv` (`tools/gen_driver_header.py build/<soc>/csr.csv > driver/geckos-dma/geckos_csr.h`) and must match
the bitstream: the probe writes a test value into the descriptor table (writer disabled) and refuses the card if the registers do not behave.

## Build (the Futro has no compiler or headers)

Cross-build on the workstation against the Arch headers of the Futro's exact kernel (`uname -r`: 6.12.10-arch1-1), prepared in `deps/kernel-headers/6.12.10-arch1-1/build`
(the headers package from archive.archlinux.org with two changes to the private copy: `-falign-functions` instead of GCC 14's `-fmin-function-alignment`, and BTF for
modules off in `include/config/auto.conf` but `CONFIG_DEBUG_INFO_BTF_MODULES` defined in `include/generated/autoconf.h`: it changes `struct module`, see
lattice-pcie/docs/hardware-log.md):

    make -C driver/geckos-dma KDIR=$PWD/deps/kernel-headers/6.12.10-arch1-1/build      # geckos_dma.ko, vermagic 6.12.10-arch1-1 SMP preempt mod_unload

## Use

    scp driver/geckos-dma/geckos_dma.ko root@futro:/root/gv/ && ssh root@futro insmod /root/gv/geckos_dma.ko; dmesg | tail -3
    geckos-view --csr-csv csr.csv        # host/geckos-view opens /dev/geckos0
    rmmod geckos_dma
