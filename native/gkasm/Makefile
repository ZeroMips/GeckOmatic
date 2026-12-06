# gkasm for the host: make -C native/gkasm host   (output: native/gkasm/build/gkasm)
# host16 builds with the 16 bit values of the GeckOS build (build/gkasm16): the oracle tests run against both.
CC ?= cc
CFLAGS ?= -O1 -g -Wall -Wextra -Wno-unused-parameter
SRC = main.c src.c asm.c o65w.c str.c tmps.c
HDR = gkasm.h plat.h str.h
host: build/gkasm build/gkasm16
build/gkasm: $(SRC) $(HDR) tmps.h plat_host.c
	mkdir -p build
	$(CC) $(CFLAGS) -o $@ $(SRC) plat_host.c
build/gkasm16: $(SRC) $(HDR) plat_host.c
	mkdir -p build
	$(CC) $(CFLAGS) -DVAL16 -o $@ $(SRC) plat_host.c
clean:
	rm -rf build
