# Build against the kernel headers of the host:
#   make KDIR=../../deps/kernel-headers/6.12.10-arch1-1/build      (see README.md for how the headers are prepared)
obj-m += geckos_dma.o

KDIR ?= /lib/modules/$(shell uname -r)/build

all:
	$(MAKE) -C $(KDIR) M=$(CURDIR) modules

clean:
	$(MAKE) -C $(KDIR) M=$(CURDIR) clean
