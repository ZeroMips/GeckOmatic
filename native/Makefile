# The native assembler and linker (docs/PLAN-native-asm.md).
#
#   make -C native host        gkasm, gkld and gkasm16 for the host (cc): the oracle tests run against these
#   make -C native gk          gkasm and gkld as GeckOS programs (o65), in build/native/ (needs `source env.sh`: llvm-mos, xa)
#   make -C native size        the sizes of the two programs against the limit of 47666 bytes
#   make -C native test        python3 -m pytest tests/test_native_asm.py tests/test_native_ld.py

ROOT    := $(abspath ..)
OUT     ?= $(ROOT)/build/native
GKCC    ?= python3 $(ROOT)/tools/gkcc.py
# table sizes of the GeckOS build: gkpp (the preprocessor and macros), gkasm (the assembler) and gkld (the linker) are three programs because one
# GeckOS program has 47666 bytes for code and data together (everything is static; limits are in gkasm.h): enough for lib6502.i65 and kdefs.i65 (about 300 #defines)
GKDEFS  ?= -X=-DVAL16 -X=-DMAXLINE=256 -X=-DMAXSYM=400 -X=-DNAMEPOOL=4000 -X=-DMAXUND=100 -X=-Wl,--defsym=__gk_stack_size=1536
GKPPDEFS ?= -X=-DVAL16 -X=-DMAXLINE=256 -X=-DMAXDEF=320 -X=-DDEFPOOL=4400 -X=-DXPOOL=1536 -X=-DMAXMDEPTH=3 -X=-DMACPOOL=2048 -X=-DINCBUF=128 -X=-DMAXMAC=24 -X=-DMAXINC=3 -X=-DMAXINCDIR=2 -X=-DINCDIRLEN=64 -X=-Wl,--defsym=__gk_stack_size=1536
GKLDDEFS ?= -X=-DMAXFILES=8 -X=-DLDNAMES=4000 -X=-DMAXGLOB=450 -X=-DMAXUNDS=200 -X=-DTDMAX=8000 -X=-Wl,--defsym=__gk_stack_size=1536
ASMSRC  := gkasm/main.c gkasm/src.c gkasm/asm.c gkasm/o65w.c gkasm/str.c gkasm/tmps.c gkasm/plat_gk.c
PPSRC   := gkpp/main.c gkpp/pp.c gkpp/macro.c gkpp/ceval.c gkasm/str.c gkasm/plat_gk.c
LDSRC   := gkld/gkld.c gkasm/str.c gkasm/tmps.c gkasm/plat_gk.c

host:
	$(MAKE) -C gkpp host
	$(MAKE) -C gkasm host
	$(MAKE) -C gkld host

gk: $(OUT)/gkpp $(OUT)/gkasm $(OUT)/gkld
$(OUT)/gkpp: $(PPSRC) gkpp/gkpp.h gkasm/plat.h gkasm/str.h
	mkdir -p $(OUT)
	$(GKCC) $(PPSRC) -o $@ $(GKPPDEFS) -X=-Oz
$(OUT)/gkasm: $(ASMSRC) gkasm/gkasm.h gkasm/plat.h gkasm/str.h
	mkdir -p $(OUT)
	$(GKCC) $(ASMSRC) -o $@ $(GKDEFS) -X=-Oz
$(OUT)/gkld: $(LDSRC) gkasm/plat.h gkasm/str.h
	mkdir -p $(OUT)
	$(GKCC) $(LDSRC) -o $@ $(GKLDDEFS) -X=-DVAL16 -X=-Oz

size: gk
	@ls -l $(OUT)/gkpp $(OUT)/gkasm $(OUT)/gkld

test: host
	cd $(ROOT) && python3 -m pytest -q tests/test_native_asm.py tests/test_native_ld.py

clean:
	rm -rf $(OUT)
	$(MAKE) -C gkpp clean
	$(MAKE) -C gkasm clean
	$(MAKE) -C gkld clean
print-gkpp-defs:
	@echo $(subst -X=,,$(GKPPDEFS))
print-gkasm-defs:
	@echo $(subst -X=,,$(GKDEFS))
print-gkld-defs:
	@echo $(subst -X=,,$(GKLDDEFS)) -DVAL16
.PHONY: host gk size test clean
