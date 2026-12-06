# gkld for the host: make -C native/gkld host   (output: native/gkld/build/gkld)
CC ?= cc
CFLAGS ?= -O1 -g -Wall -Wextra -Wno-unused-parameter
host: build/gkld
build/gkld: gkld.c ../gkasm/plat.h ../gkasm/plat_host.c ../gkasm/str.c
	mkdir -p build
	$(CC) $(CFLAGS) -o $@ gkld.c ../gkasm/plat_host.c ../gkasm/str.c ../gkasm/tmps.c
clean:
	rm -rf build
