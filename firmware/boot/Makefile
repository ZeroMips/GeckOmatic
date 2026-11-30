# Boot firmware for the 6502 (llvm-mos). Usage:
#   make -C firmware/boot CSR_CSV=../../build/geckos_step5/csr.csv OUT=../../build/boot
# Produces $(OUT)/boot.bin (loaded at $0200), $(OUT)/vectors.bin (at $FFF8) and $(OUT)/boot.load (the --load list for tools/load6502.py and
# sim/sim_geckos.py). The SDK is installed by setup/setup.sh into deps/llvm-mos-sdk.

ROOT    ?= $(abspath ../..)
SDK     ?= $(ROOT)/deps/llvm-mos-sdk/llvm-mos
CC       = $(SDK)/bin/mos-common-clang
OBJCOPY  = $(SDK)/bin/llvm-objcopy
SIZE     = $(SDK)/bin/llvm-size
CSR_CSV ?= $(ROOT)/build/geckos_step5/csr.csv
OUT     ?= $(ROOT)/build/boot
override OUT := $(abspath $(OUT))
GIT_SHA ?= $(shell git -C $(ROOT) rev-parse --short=8 HEAD 2>/dev/null || echo unknown)
LITEX_SHA ?= $(shell awk '$$1=="litex" {print substr($$3,1,8)}' $(ROOT)/third_party/ecp5-pcie-core/setup/versions.lock)
# NMOS 6502 code runs on the soft core and later on the W65C02S.
MEMTEST_BLOCKS ?= 64     # 4 KB blocks of main RAM tested at boot (64 = 256 KiB, about 1.5 s on the Versa; the simulation uses 2)
# bytes of the SPI flash: 16 MB on the Versa (N25Q128A), 0x800000 on the Colorlight i9 (W25Q64JV)
FLASH_SIZE ?= 0x1000000
CFLAGS   = -DMEMTEST_BLOCKS=$(MEMTEST_BLOCKS) -DFLASH_SIZE=$(FLASH_SIZE)UL -Os -mcpu=mos6502 -Wall -Wextra -I$(OUT) -DGIT_SHA='"$(GIT_SHA)"' -DLITEX_GIT_SHA='"$(LITEX_SHA)"' $(CFLAGS_EXTRA)
LDFLAGS  = -T $(CURDIR)/boot.ld -linit-stack -lzero-bss -lcopy-data -lcopy-zp-data   # the mos-common target links no startup initialization by itself

SRCS = main.c console.c ddr3.c timer.c mem.c spi.c boot.c cmd.c net.c floppy.c

all: $(OUT)/boot.bin $(OUT)/vectors.bin $(OUT)/boot.load

$(OUT):
	mkdir -p $(OUT)

$(OUT)/csr.h: $(CSR_CSV) | $(OUT)
	python3 $(ROOT)/tools/csr2inc.py $< --format c > $@

$(OUT)/boot.elf: $(SRCS) console.h ddr3.h timer.h mem.h spi.h boot.h cmd.h net.h floppy.h hw.h boot.ld $(OUT)/csr.h
	$(CC) $(CFLAGS) $(LDFLAGS) $(SRCS) -o $@
	$(SIZE) $@

# everything that is loaded below $8000, as one file from $0200
$(OUT)/boot.bin: $(OUT)/boot.elf
	$(OBJCOPY) -O binary --only-section=.text --only-section=.rodata --only-section=.data --gap-fill=0 $< $@
	python3 -c "import sys;d=open(sys.argv[1],'rb').read();open(sys.argv[1],'wb').write(d+bytes(-len(d)%4))" $@

$(OUT)/vectors.bin: $(OUT)/boot.elf
	$(OBJCOPY) -O binary --only-section=.vectors $< $@

$(OUT)/boot.load: $(OUT)/boot.bin $(OUT)/vectors.bin
	echo "--load $(OUT)/boot.bin@512 --load $(OUT)/vectors.bin@65528" > $@

clean:
	rm -f $(OUT)/boot.elf $(OUT)/boot.bin $(OUT)/vectors.bin $(OUT)/boot.load $(OUT)/csr.h

.PHONY: all clean
