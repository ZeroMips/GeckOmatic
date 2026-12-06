# gkpp for the host: make -C native/gkpp host   (output: native/gkpp/build/gkpp, and gkpp16 with the 16 bit values of the GeckOS build)
CC ?= cc
CFLAGS ?= -O1 -g -Wall -Wextra -Wno-unused-parameter
SRC = main.c pp.c macro.c ceval.c ../gkasm/str.c ../gkasm/plat_host.c
HDR = gkpp.h ../gkasm/plat.h ../gkasm/str.h
host: build/gkpp build/gkpp16
build/gkpp: $(SRC) $(HDR)
	mkdir -p build
	$(CC) $(CFLAGS) -o $@ $(SRC)
build/gkpp16: $(SRC) $(HDR)
	mkdir -p build
	$(CC) $(CFLAGS) -DVAL16 -o $@ $(SRC)
clean:
	rm -rf build
