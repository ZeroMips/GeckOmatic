# Xoboing (Boing ball demo for Xosera) for the 6502, llvm-mos. Usage:
#   make -C demos/xoboing OUT=../../build/xoboing
# Produces $(OUT)/xoboing.bin (loaded at $0200), $(OUT)/vectors.bin (at $FFF8), $(OUT)/xoboing.load (the --load list for sim/sim_geckos.py and
# tools/load6502.py). The host tools generate.c (bitmap, ball tiles, palettes, copper program) and rlepack.c run on the build machine.
# The SDK is installed by setup/setup.sh into deps/llvm-mos-sdk.

ROOT    ?= $(abspath ../..)
SDK     ?= $(ROOT)/deps/llvm-mos-sdk/llvm-mos
CC       = $(SDK)/bin/mos-common-clang
OBJCOPY  = $(SDK)/bin/llvm-objcopy
SIZE     = $(SDK)/bin/llvm-size
OUT     ?= $(ROOT)/build/xoboing
override OUT := $(abspath $(OUT))
HOSTCC  ?= gcc

# NMOS 6502 code (the soft core, later the W65C02S)
CFLAGS   = -Os -mcpu=mos6502 -Wall -Wextra -I$(CURDIR) $(CFLAGS_EXTRA)
LDFLAGS  = -T $(CURDIR)/xoboing.ld -linit-stack -lzero-bss -lcopy-data -lcopy-zp-data

ASSETS = bg_real tiles palettes copperlist

all: $(OUT)/xoboing.bin $(OUT)/vectors.bin $(OUT)/xoboing.load

$(OUT):
	mkdir -p $(OUT)

$(OUT)/generate: generate.c xosera_m68k_defs.h layout.h | $(OUT)
	$(HOSTCC) -O -Wall generate.c -o $@ -lm

$(OUT)/rlepack: rlepack.c | $(OUT)
	$(HOSTCC) -O -Wall rlepack.c -o $@

# generate writes its files into the current directory
$(OUT)/bg_real.bin: $(OUT)/generate
	cd $(OUT) && ./generate > generate.log

$(OUT)/tiles.bin $(OUT)/palettes.bin $(OUT)/copperlist.bin: $(OUT)/bg_real.bin

$(OUT)/%.rle: $(OUT)/%.bin $(OUT)/rlepack
	$(OUT)/rlepack $< $@

$(OUT)/assets.c: $(addprefix $(OUT)/,$(addsuffix .rle,$(ASSETS))) bin2c.py
	python3 bin2c.py bg_bitmap=$(OUT)/bg_real.rle ball_tiles=$(OUT)/tiles.rle palettes=$(OUT)/palettes.rle copperlist=$(OUT)/copperlist.rle > $@

$(OUT)/xoboing.elf: xoboing.c physics.c $(OUT)/assets.c layout.h xoboing.ld
	$(CC) $(CFLAGS) $(LDFLAGS) xoboing.c physics.c $(OUT)/assets.c -o $@
	$(SIZE) $@

$(OUT)/xoboing.bin: $(OUT)/xoboing.elf
	$(OBJCOPY) -O binary --only-section=.text --only-section=.rodata --only-section=.data --gap-fill=0 $< $@
	python3 -c "import sys;d=open(sys.argv[1],'rb').read();open(sys.argv[1],'wb').write(d+bytes(-len(d)%4))" $@

$(OUT)/vectors.bin: $(OUT)/xoboing.elf
	$(OBJCOPY) -O binary --only-section=.vectors $< $@

$(OUT)/xoboing.load: $(OUT)/xoboing.bin $(OUT)/vectors.bin
	echo "--load $(OUT)/xoboing.bin@512 --load $(OUT)/vectors.bin@65528" > $@

# the GeckOS program (o65, typed as `xoboing`): make -C demos/xoboing gk OUT=../../build/xoboing
gk: $(OUT)/gk/xoboing

$(OUT)/gk/xoboing: xoboing.c physics.c $(OUT)/assets.c layout.h $(ROOT)/sdk/gk.h $(ROOT)/sdk/libgk.s $(ROOT)/sdk/libgk.c
	mkdir -p $(OUT)/gk
	python3 $(ROOT)/tools/gkcc.py xoboing.c physics.c $(OUT)/assets.c -X=-DGECKOS -X=-I$(CURDIR) -o $@

clean:
	rm -rf $(OUT)

.PHONY: all gk clean
