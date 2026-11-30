# GeckOS SDK Makefile fragment (docs/GECKOS-SDK.md, section "Makefiles").
#
# A project Makefile:
#
#     GKROOT ?= /path/to/GeckOmatic           # optional: found from the location of this file
#     PROGS   = hello mycat tool                # one o65 program (= one file on the GeckOS disk) per name
#     tool_SRC = tool_main.c tool_util.c util.s # sources of a program; default: <name>.c, else <name>.a65, else <name>.s
#     hello_ARGS = a b                          # arguments `make run` types after the program name
#     include $(GKROOT)/sdk/gk.mk
#
#   make               build all programs: $(OUT)/<name>.o65 (OUT defaults to ./build)
#   make run           boot the simulated SoC and run every program (without arguments unless <name>_ARGS is set)
#   make run-hello ARGS="x y"    run one program (ARGS overrides hello_ARGS); needs `source env.sh` (xa65, llvm-mos paths) of the SDK checkout
#   make shell         interactive: your terminal is the GeckOS console, the programs are on the disk
#   make disk          copy the programs under their disk names (no extension) to $(OUT)/disk/, e.g. for `make -C os EXTRA_DISK_FILES="$(OUT)/disk/*"`
#   make floppy        FAT12 floppy image with the programs: $(OUT)/floppy.img (FLOPPY_FORMAT = 1440 or 720; docs/FLOPPY.md)
#   make clean         remove $(OUT)
#
# Variables (set before the include, or on the command line):
#   OUT            build directory (build)            GKFLAGS       extra options for gkcc.py for every program, e.g. -X=-DDEBUG -X=-Wl,--defsym=__gk_stack_size=512
#   <name>_GKFLAGS the same for one program           <name>_DEPS   extra prerequisites of one program (the *.h of the Makefile's directory are always prerequisites: GK_HDRS)
#   RUN_FILES      other files for the disk of `run`  GKRUN_FLAGS   extra options for gkrun.py (--timeout 400 ...)

GK_MK    := $(lastword $(MAKEFILE_LIST))
GKROOT   ?= $(abspath $(dir $(GK_MK))/..)
PYTHON   ?= python3
GKCC     ?= $(PYTHON) $(GKROOT)/tools/gkcc.py
GKRUN    ?= $(PYTHON) $(GKROOT)/tools/gkrun.py
MKFLOPPY ?= $(PYTHON) $(GKROOT)/tools/mkfloppy.py
OUT      ?= build
FLOPPY_FORMAT ?= 1440
GK_HDRS  ?= $(wildcard *.h)
GK_SDK_FILES := $(wildcard $(GKROOT)/sdk/*.[chsS] $(GKROOT)/sdk/gk.ld) $(GKROOT)/tools/gkcc.py $(GKROOT)/tools/elf2o65.py

ifeq ($(strip $(PROGS)),)
$(error gk.mk: set PROGS (the names of the programs) before including it)
endif

# Default sources: <name>.c, else <name>.a65, else <name>.s
$(foreach p,$(PROGS),$(if $($(p)_SRC),,$(eval $(p)_SRC := $(firstword $(wildcard $(p).c $(p).a65 $(p).s)))))
$(foreach p,$(PROGS),$(if $($(p)_SRC),,$(error gk.mk: no source for program "$(p)": set $(p)_SRC or provide $(p).c, $(p).a65 or $(p).s)))

GK_O65  := $(PROGS:%=$(OUT)/%.o65)
GK_DISK := $(PROGS:%=$(OUT)/disk/%)

.PHONY: all run shell disk floppy clean $(PROGS:%=run-%)
all: $(GK_O65)

define gk_prog
$(OUT)/$(1).o65: $$($(1)_SRC) $$(GK_HDRS) $$($(1)_DEPS) $$(GK_SDK_FILES) $$(MAKEFILE_LIST)
	@mkdir -p $$(dir $$@)
	$$(GKCC) $$($(1)_SRC) -o $$@ $$(GKFLAGS) $$($(1)_GKFLAGS)

$(OUT)/disk/$(1): $(OUT)/$(1).o65
	@mkdir -p $$(dir $$@)
	cp $$< $$@

run-$(1): $(OUT)/$(1).o65
	$$(GKRUN) $$< $$(RUN_FILES) $$(GKRUN_FLAGS) --cmd "$(1) $$(if $$(ARGS),$$(ARGS),$$($(1)_ARGS))"
endef
$(foreach p,$(PROGS),$(eval $(call gk_prog,$(p))))

run: $(GK_O65)
	$(GKRUN) $(GK_O65) $(RUN_FILES) $(GKRUN_FLAGS) $(foreach p,$(PROGS),--cmd "$(p) $($(p)_ARGS)")

shell: $(GK_O65)
	$(GKRUN) $(GK_O65) $(RUN_FILES) $(GKRUN_FLAGS) --shell

disk: $(GK_DISK)

floppy: $(OUT)/floppy.img
$(OUT)/floppy.img: $(GK_DISK) $(RUN_FILES)
	$(MKFLOPPY) --format $(FLOPPY_FORMAT) -o $@ --files $(GK_DISK) $(RUN_FILES)

clean:
	rm -rf $(OUT)
