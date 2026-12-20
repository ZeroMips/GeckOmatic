# GeckOS for the LiteX 6502 SoC: kernel, lib6502 and ROM image, built from third_party/GeckOS-V2 with the port in
# arch/litex. Adapted from third_party/GeckOS-V2/arch/csa65/Makefile (Copyright Andre Fachat, GPL-2.0).
#
#   make [CSR_CSV=../build/geckos_step2/csr.csv] [OUT=../build/os]
#
# Needs xa, file65 and reloc65 of xa65 (third_party/xa65, `make -C third_party/xa65/xa`; env.sh puts them on PATH).
# Result in $(OUT): lxkernel.bin, lxlib.bin, lxrom.bin and gecko.load (the load6502 command line / sim --load options).

GECKOS  := $(abspath ../third_party/GeckOS-V2)
ARCH    := $(abspath arch/litex)
TOOLS   := $(abspath ../tools)
OUT     ?= $(abspath ../build/os)
CSR_CSV ?= $(abspath ../build/geckos_step2/csr.csv)
# command line values may be relative to os/
override OUT     := $(abspath $(OUT))
override CSR_CSV := $(abspath $(CSR_CSV))

OSA2KERNEL = 57856	# $e200
LIB6502    = $(shell echo $$(( $(OSA2KERNEL) - 45 * 3 )))
ROMSTART   = 32768	# $8000
LIBSTART   = 51200	# $c800

# Scheduler tick. xa evaluates expressions in 24 bits, so the reload value (clock / tick rate) is computed here, from the
# clock frequency constant of the gateware's csr.csv, and handed to the kernel as a literal.
LX_TICK_HZ ?= 50
LX_CLOCK        = $(shell awk -F, '/^constant,config_clock_frequency,/ {print $$3}' $(CSR_CSV))
LX_TIMER_RELOAD = $(shell echo $$(( $(LX_CLOCK) / $(LX_TICK_HZ) )))

# Physical memory above the BRAM (main RAM = DDR3 on the Versa): 4 KB blocks $10 ... LX_MAIN_RAM_BLOCKS are given to the memory
# manager at startup (0 = BRAM only), the FAT disk image (disk.img) lives from block LX_DISK_BLOCK on. Both need the DDR3 to be
# initialized before the 6502 runs (the simulation has plain RAM instead).
LX_MAIN_RAM_BLOCKS ?= 64
LX_DISK_BLOCK      ?= 80	# $50
DISK_ADDR           = $(shell echo $$(( $(LX_DISK_BLOCK) * 4096 )))
DISK_FORMAT        ?= 360	# mformat -f: 360 (KB) floppy = 90 blocks
# Second RAM range for the kernel: the main RAM above the disk image up to block $ED ($EE-$EF are the Ethernet MAC SRAM). 0 blocks without a disk
# build, or when LX_MAIN_RAM_BLOCKS = 0 (BRAM only).
LX_DISK_BLOCKS     ?= $(shell echo $$(( ($(DISK_FORMAT) * 1024 + 4095) / 4096 )))
LX_RAM2_FIRST      ?= $(shell echo $$(( $(LX_DISK_BLOCK) + $(LX_DISK_BLOCKS) )))
# The floppy reader (gateware --with-floppy, CSR floppy_read) adds drive d: (arch/litex/devices/drv_floppy.a65); its DMA writes the sectors of a track into three physical blocks taken from the top of the second RAM range
LX_FLOPPY ?= $(shell grep -q '^csr_register,floppy_read,' $(CSR_CSV) && echo 1)
LX_FLOPPY_BLOCK    ?= 235	# $EB: three blocks (the track cache, 18 sectors)
LX_RAM2_END        ?= $(if $(LX_FLOPPY),$(LX_FLOPPY_BLOCK),238)	# $EE, or the floppy's block
LX_RAM2_BLOCKS     ?= $(if $(and $(filter lsh,$(LX_SHELL)),$(filter-out 0,$(LX_MAIN_RAM_BLOCKS))),$(shell echo $$(( $(LX_RAM2_END) - $(LX_RAM2_FIRST) - 1 ))),0)
# The scratch block: the pages of a task's map that it does not own point there (kenv.a65 kgetenv, sbrk), so a write beyond a task's memory
# lands in it instead of in the kernel (block $0f, the default without the second RAM range). The block right below LX_RAM2_END, not managed.
LX_SCRATCH_BLOCK   ?= $(if $(filter-out 0,$(LX_RAM2_BLOCKS)),$(shell echo $$(( $(LX_RAM2_END) - 1 ))),15)
# What runs on the console (device 0): lsh (shell, loaded from the disk) or mon (ROM-resident monitor, no disk needed)
LX_SHELL           ?= lsh

# The LiteEth MAC (gateware --with-ethernet, CSR page ethmac) adds the device eth0 (arch/litex/devices/eth_litex.a65), a SLIP line for slipd
LX_ETH ?= $(shell grep -q '^csr_register,ethmac_sram_writer_slot,' $(CSR_CSV) && echo 1)
XAFLAGS ?=
ifneq ($(LX_ETH),)
XAFLAGS += -DLX_ETH
endif
# The driver's own IP address and gateway (it answers ARP only for that address and passes only IP packets for it to slipd: start slipd
# with the same -i). Comma separated, e.g. LX_ETH_IP=192,168,109,64 LX_ETH_GW=192,168,109,1 (the i9's BIOS address); default 192.168.0.64 / .0.1
ifneq ($(LX_ETH_IP),)
XAFLAGS += -DLX_ETH_IP=$(LX_ETH_IP)
endif
ifneq ($(LX_ETH_GW),)
XAFLAGS += -DLX_ETH_GW=$(LX_ETH_GW)
endif
# Xosera console video1..video4 (devices/con_xosera.a65) and an lsh on video1: the SoC has Xosera (constant xosera_base in csr.csv)
# slipd starts at boot (lx_lsh.a65) with the driver's address (LX_ETH_IP); LX_SLIPD= (empty) leaves it to the user
LX_SLIPD ?= $(LX_ETH)
comma := ,
ifneq ($(LX_SLIPD),)
XAFLAGS += -DLX_SLIPD -DLX_ETH_IPS='"$(if $(LX_ETH_IP),$(subst $(comma),.,$(LX_ETH_IP)),192.168.0.64)"'
endif

LX_XOSERA ?= $(shell grep -q '^constant,xosera_base,' $(CSR_CSV) && echo 1)
ifneq ($(LX_XOSERA),)
XAFLAGS += -DLX_XOSERA
endif
# The Versa's DIP switches and 14 segment display (gateware board_io.py, CSRs board_*) add the device board0 (arch/litex/devices/board_litex.a65)
LX_BOARD ?= $(shell grep -q '^csr_register,board_' $(CSR_CSV) && echo 1)
ifneq ($(LX_BOARD),)
XAFLAGS += -DLX_BOARD
endif
ifneq ($(LX_FLOPPY),)
XAFLAGS += -DLX_FLOPPY -DLX_FLOPPY_BLOCK=$(LX_FLOPPY_BLOCK)
endif
XA   = xa -k -XMASM -DLX_TIMER_RELOAD=$(LX_TIMER_RELOAD) -DLX_MAIN_RAM_BLOCKS=$(LX_MAIN_RAM_BLOCKS) -DLX_DISK_BLOCK=$(LX_DISK_BLOCK) -DLX_RAM2_FIRST=$(LX_RAM2_FIRST) -DLX_RAM2_BLOCKS=$(LX_RAM2_BLOCKS) -DLX_SCRATCH_BLOCK=$(LX_SCRATCH_BLOCK) $(XAFLAGS)
FILE = file65
RELOC = reloc65

# sysapps/init: GeckOS sources include "../../apps/common.a65", relative to a directory two levels below the GeckOS root
# (xa resolves it against the include paths; the csa65 build gets that from its own directory arch/csa65)
INC  = -I$(OUT) -I$(GECKOS) -I$(GECKOS)/include -I$(GECKOS)/sysapps/init
# ROM modules in image order (devices first: device 0 is the console). lx_lsh starts BOOTDRV:lsh ("c:lsh"), the fsfat drive after
# the two fsdev drives, from the disk image; lx_mon is the ROM-resident lmon and needs no disk.
ifeq ($(LX_SHELL),lsh)
PARTS = lx_devices lx_init lx_fsdev lx_fsfat lx_lsh lx_end
else
PARTS = lx_devices lx_init lx_fsdev lx_mon lx_end
endif

# Programs on the disk (relocatable o65 files for lib6502). lsh first: it is what the ROM starts.
APPS_LSH    = lsh
APPS_FILE   = ls mkdir rmdir rm mv chkdsk format
APPS_FILTER = cat more hexdump wc
APPS_SYS    = ps kill lsmem ontty
# The rest of GeckOS' own distribution (dist/Makefile "osabase"): the shell monitor, BASIC, the test program; the network clients with the IP stack.
APPS_MORE   = lmon basic testcon
APPS_INET   = $(if $(LX_ETH),httpd telnet tlogin)
# The IP stack of GeckOS (SLIP over the device eth0, see arch/litex/devices/eth_litex.a65): only with the Ethernet MAC.
#   slipd    telnet, http, echo/discard/chargen, ping, lib6502 sockets      slipmind  ping and lib6502 sockets only
APPS_NET    = $(if $(LX_ETH),slipd slipmind)
APPS        = $(APPS_LSH) $(APPS_FILE) $(APPS_FILTER) $(APPS_SYS) $(APPS_MORE) $(APPS_NET) $(APPS_INET)

all: $(OUT)/lxrom.bin $(OUT)/lxkernel.bin $(OUT)/lxlib.bin $(OUT)/gecko.load

$(OUT):
	mkdir -p $(OUT)

# 6502 addresses of the LiteX CSRs, from the csr.csv of the gateware build
$(OUT)/csr.i65: $(CSR_CSV) | $(OUT)
	python3 $(TOOLS)/csr2inc.py $< --format xa > $@

# the 14 segment font of the display (device board0)
$(OUT)/seg14.i65: $(TOOLS)/seg14.py | $(OUT)
	python3 $< > $@

SRCS = $(wildcard $(ARCH)/*.i65 $(ARCH)/kernel/*.a65 $(ARCH)/devices/*.a65 $(ARCH)/lib6502/*.a65 $(ARCH)/sysapps/fs/fsfat/*.a65) $(OUT)/csr.i65 $(OUT)/seg14.i65

# xa runs in the arch directory so that its files override the ones of GeckOS (kernel/kinit.a65, config.i65, ...)
$(OUT)/lxkernel.o65: $(ARCH)/lxkernel.a65 $(SRCS)
	@echo "Building kernel at $$(printf '0x%X' $(OSA2KERNEL)) (with gap at E800-EFFF)"
	cd $(ARCH) && $(XA) $(INC) -P $(OUT)/lxkernel.lst -R -bt $(OSA2KERNEL) -bz 8 -bd 768 -bb 2048 \
		-DSPLITKENV=61440 -l $(OUT)/lxkernel.lab -o $@ lxkernel.a65
	$(FILE) $@

$(OUT)/lxkernel.bin: $(OUT)/lxkernel.o65
	$(RELOC) -xt -o $@ $<

$(OUT)/lxlib.o65: $(ARCH)/lxlib.a65 $(SRCS)
	@echo "Building lib6502 at $$(printf '0x%X' $(LIBSTART))"
	cd $(ARCH) && $(XA) $(INC) -R -bt $(LIBSTART) -bz 8 -bd 768 -bb 1536 \
		-DOSA2KERNEL=$(OSA2KERNEL) -DLIB6502=$(LIB6502) -DROMSTART=$(LIBSTART) \
		-l $(OUT)/lxlib.lab -o $@ lxlib.a65
	$(FILE) $@

$(OUT)/lxlib.bin: $(OUT)/lxlib.o65
	$(RELOC) -xt -o $@ $<

# ROM modules, assembled for $8000; mkrom.sh relocates them one after the other
$(OUT)/lx_devices.o65: $(ARCH)/lx_devices.a65 $(SRCS)
	cd $(ARCH) && $(XA) $(INC) -R -bt $(ROMSTART) -bz 200 -bd 1800 -bb 3300 \
		-DOSA2KERNEL=$(OSA2KERNEL) -DROMSTART=$(ROMSTART) -l $(OUT)/lx_devices.lab -o $@ lx_devices.a65
	$(FILE) $@
	@# the device data ($$0708 up) must end below the kernel's bss at $$0800
	@end=$$($(FILE) $@ | sed -n 's/.*data segment @ $$[0-9a-f]* - $$\([0-9a-f]*\).*/\1/p'); \
	 if [ $$((0x$$end)) -gt $$((0x0800)) ]; then echo "lx_devices: data ends at \$$$$end, beyond \$$0800 (the kernel's bss)"; rm -f $@; exit 1; fi

$(OUT)/lx_init.o65: $(ARCH)/lx_init.a65 $(SRCS)
	cd $(ARCH) && $(XA) $(INC) -R -bt $(ROMSTART) -bz 48 -bd 912 -bb 960 \
		-DOSA2KERNEL=$(OSA2KERNEL) -DLIB6502=$(LIB6502) -DROMSTART=$(ROMSTART) -o $@ lx_init.a65
	$(FILE) $@

$(OUT)/lx_fsdev.o65: $(ARCH)/lx_fsdev.a65 $(SRCS)
	cd $(ARCH) && $(XA) $(INC) -R -bt $(ROMSTART) -bz 64 -bd 768 -bb 2048 \
		-DOSA2KERNEL=$(OSA2KERNEL) -DROMSTART=$(ROMSTART) -o $@ lx_fsdev.a65
	$(FILE) $@

# fsfat: the FAT file system task. data/bss are in the task's own RAM (P_RAM = 8 KB): check the end of bss in the file65 output.
$(OUT)/lx_fsfat.o65: $(ARCH)/lx_fsfat.a65 $(SRCS)
	cd $(ARCH) && $(XA) $(INC) -R -bt $(ROMSTART) -bz 16 -bd 768 -bb 2048 \
		-DOSA2KERNEL=$(OSA2KERNEL) -DROMSTART=$(ROMSTART) -l $(OUT)/lx_fsfat.lab -o $@ lx_fsfat.a65
	$(FILE) $@

$(OUT)/lx_mon.o65: $(ARCH)/lx_mon.a65 $(SRCS)
	cd $(ARCH) && $(XA) $(INC) -I$(GECKOS)/apps/lmon -R -bt $(ROMSTART) -bz 64 -bd 768 -bb 2048 \
		-DOSA2KERNEL=$(OSA2KERNEL) -DROMSTART=$(ROMSTART) -o $@ lx_mon.a65
	$(FILE) $@

$(OUT)/lx_lmon.o65: $(ARCH)/lx_lmon.a65 $(SRCS)
	cd $(ARCH) && $(XA) $(INC) -R -bt $(ROMSTART) -bz 64 -bd 768 -bb 2048 -o $@ lx_lmon.a65
	$(FILE) $@

$(OUT)/lx_lsh.o65: $(ARCH)/lx_lsh.a65 $(SRCS)
	cd $(ARCH) && $(XA) $(INC) -R -bt $(ROMSTART) -bz 64 -bd 768 -bb 2048 -o $@ lx_lsh.a65
	$(FILE) $@

$(OUT)/lx_end.o65: $(ARCH)/lx_end.a65 $(SRCS)
	cd $(ARCH) && $(XA) $(INC) -R -bt $(ROMSTART) -bz 64 -bd 768 -bb 2048 -o $@ lx_end.a65
	$(FILE) $@

$(OUT)/lxrom.bin: $(foreach p,$(PARTS),$(OUT)/$(p).o65) mkrom.sh
	./mkrom.sh $@ $(foreach p,$(PARTS),$(OUT)/$(p).o65)
	@# the ROM modules must end below lib6502 (it fills LIBSTART up to the kernel): a longer image overwrites the library and the kernel hangs scanning the modules
	@size=$$(stat -c %s $@); if [ $$size -gt $$(( $(LIBSTART) - $(ROMSTART) )) ]; then echo "lxrom.bin: $$size bytes, only $$(( $(LIBSTART) - $(ROMSTART) )) fit below lib6502"; rm -f $@; exit 1; fi

# Programs for the disk, built from the GeckOS sources (the sources are relative to their own directories).
$(OUT)/bin:
	mkdir -p $@

# lsh with line editing and a command line history: its readline replaced by arch/litex/apps/lsh-history.patch (GeckOS-V2 stays unmodified)
$(OUT)/lsh_hist.a65: $(GECKOS)/apps/lsh/lsh.a65 $(ARCH)/apps/lsh-history.patch | $(OUT)
	patch -s -o $@ $(GECKOS)/apps/lsh/lsh.a65 $(ARCH)/apps/lsh-history.patch

$(foreach a,$(APPS_LSH),$(OUT)/bin/$(a)): $(OUT)/bin/%: $(OUT)/lsh_hist.a65 | $(OUT)/bin
	cd $(GECKOS)/apps/lsh && xa -XCA65 -I$(GECKOS)/include -R -LOSA2KERNEL -LLIB6502 $(OUT)/lsh_hist.a65 -o $@

$(foreach a,$(APPS_FILE),$(OUT)/bin/$(a)): $(OUT)/bin/%: $(GECKOS)/apps/file/%.a65 $(GECKOS)/apps/common.a65 | $(OUT)/bin
	cd $(GECKOS)/apps/file && xa -I$(GECKOS)/include -R -LLIB6502 $*.a65 -o $@

$(foreach a,$(APPS_FILTER),$(OUT)/bin/$(a)): $(OUT)/bin/%: $(GECKOS)/apps/filter/%.a65 $(GECKOS)/apps/common.a65 | $(OUT)/bin
	cd $(GECKOS)/apps/filter && xa -I$(GECKOS)/include -R -LLIB6502 $*.a65 -o $@

$(foreach a,$(APPS_SYS),$(OUT)/bin/$(a)): $(OUT)/bin/%: $(GECKOS)/sysapps/%.a65 | $(OUT)/bin
	cd $(GECKOS)/sysapps && xa -I$(GECKOS)/include -R -XCA65 -LLIB6502 -LOSA2KERNEL $*.a65 -o $@

$(OUT)/bin/lmon: $(GECKOS)/apps/lmon/lmon.a65 $(wildcard $(GECKOS)/apps/lmon/*.a65) | $(OUT)/bin
	cd $(GECKOS)/apps/lmon && xa -I$(GECKOS)/include -I$(GECKOS) -R -LLIB6502 -LOSA2KERNEL lmon.a65 -o $@

$(OUT)/bin/basic: $(wildcard $(GECKOS)/sysapps/basic/*.a65) $(GECKOS)/apps/common.a65 | $(OUT)/bin
	cd $(GECKOS)/sysapps/basic && XAINPUT=$(GECKOS)/include,$(GECKOS)/arch,$(GECKOS) xa -R -LOSA2KERNEL -LLIB6502 -I$(GECKOS)/include -I$(GECKOS) basic2.a65 -o $@

$(OUT)/bin/testcon: $(GECKOS)/tests/testcon.a65 $(GECKOS)/apps/common.a65 | $(OUT)/bin
	cd $(GECKOS)/tests && xa -I$(GECKOS)/include -I$(GECKOS)/apps -R -LLIB6502 testcon.a65 -o $@

$(foreach a,httpd telnet,$(OUT)/bin/$(a)): $(OUT)/bin/%: $(GECKOS)/apps/inet/%.a65 | $(OUT)/bin
	cd $(GECKOS)/apps/inet && xa -k -I$(GECKOS)/include -R -LLIB6502 $*.a65 -o $@

# tlogin starts the shell with -d c: like the console shells (arch/litex/apps/tlogin-shell.patch; upstream starts plain c:lsh, which finds no commands)
$(OUT)/tlogin.a65: $(GECKOS)/apps/inet/tlogin.a65 $(ARCH)/apps/tlogin-shell.patch | $(OUT)
	patch -s -o $@ $(GECKOS)/apps/inet/tlogin.a65 $(ARCH)/apps/tlogin-shell.patch

$(OUT)/bin/tlogin: $(OUT)/tlogin.a65 | $(OUT)/bin
	cd $(GECKOS)/apps/inet && xa -k -I$(GECKOS)/include -R -LLIB6502 $(OUT)/tlogin.a65 -o $@

# slipd's file-system-over-TCP client (fstcp) connects to FSTCP_SERVER_IP:8090 (default 192.168.0.1) at start and retransmits its SYN for ever when nothing answers: the
# output queue (3 packets) and the buffer pool fill up, "bfree: owncnt zero" and "input buffer overflow!" follow and slipd stops answering (found on the Colorlight i9 with
# a direct cable; the same jam as on the Versa). Off by default; SLIPD_FLAGS='-DFSTCP_SERVER_IP=a,b,c,d' (and no -DNO_FSTCP) has a server.
SLIPD_FLAGS ?= -DNO_FSTCP
# slipd is assembled from a copy with the patches in arch/litex/sysapps/slipd (GeckOS-V2 stays unmodified). rsh-crlf.patch: telnet
# output gets a CR in front of a bare LF (text files, cat), as the serial console and the Xosera console do.
SLIPD_SRC = $(OUT)/slipd_src
SLIPD_PATCHES = $(wildcard $(ARCH)/sysapps/slipd/*.patch)
$(SLIPD_SRC)/main.a65: $(wildcard $(GECKOS)/sysapps/slipd/*.a65) $(GECKOS)/sysapps/slipd/sltcp.def $(SLIPD_PATCHES)
	rm -rf $(SLIPD_SRC).tmp && mkdir -p $(SLIPD_SRC).tmp
	cp $(GECKOS)/sysapps/slipd/*.a65 $(GECKOS)/sysapps/slipd/*.def $(GECKOS)/sysapps/slipd/*.h $(SLIPD_SRC).tmp/
	cd $(SLIPD_SRC).tmp && for p in $(SLIPD_PATCHES); do patch -s -p0 < $$p || exit 1; done
	rm -rf $(SLIPD_SRC) && mv $(SLIPD_SRC).tmp $(SLIPD_SRC)

$(OUT)/bin/slipd: $(SLIPD_SRC)/main.a65 | $(OUT)/bin
	cd $(SLIPD_SRC) && XAINPUT=$(GECKOS)/include xa -k -R -LOSA2KERNEL -LLIB6502 $(SLIPD_FLAGS) main.a65 -o $@

$(OUT)/bin/slipmind: $(SLIPD_SRC)/main.a65 | $(OUT)/bin
	cd $(SLIPD_SRC) && XAINPUT=$(GECKOS)/include xa -k -R -LOSA2KERNEL -LLIB6502 -DNO_WWW -DNO_FSTCP -DNO_TEST -DNO_RSH main.a65 -o $@

# FAT floppy image (mtools) with the programs, loaded at physical address DISK_ADDR. EXTRA_DISK_FILES: more files for the disk (the programs of tools/gkrun.py, docs/GECKOS-DEV.md).
EXTRA_DISK_FILES ?=
# LX_NATIVE=1: the native preprocessor, assembler and linker (native/, docs/PLAN-native-asm.md) on the disk too: gkpp, gkasm, gkld (about 120 KB of the 360 KB)
# and the include files of the SDK assembly (lib6502.i65, kdefs.i65, inet.i65: the symlink lib6502.i65 is copied as a file). The tools are C programs,
# so this needs llvm-mos (`source env.sh`); off by default.
LX_NATIVE      ?=
NATIVE_APPS     = $(if $(LX_NATIVE),gkpp gkasm gkld)
NATIVE_INCS     = lib6502.i65 kdefs.i65 inet.i65
NATIVE_SRCS     = $(wildcard ../native/Makefile ../native/gkpp/*.[ch] ../native/gkasm/*.[ch] ../native/gkld/*.[ch])
$(foreach a,gkpp gkasm gkld,$(OUT)/native/$(a)): $(NATIVE_SRCS)
	$(MAKE) -C ../native gk OUT=$(OUT)/native
$(OUT)/disk.img: $(foreach a,$(APPS),$(OUT)/bin/$(a)) $(foreach a,$(NATIVE_APPS),$(OUT)/native/$(a)) $(EXTRA_DISK_FILES)
	rm -f $@
	mformat -C -i $@ -f $(DISK_FORMAT) -v GECKOS ::
	mcopy -i $@ $(foreach a,$(APPS),$(OUT)/bin/$(a)) ::
	printf 'GECKOS 6502\r\n' > $(OUT)/board.txt
	mcopy -i $@ $(OUT)/board.txt $(GECKOS)/tests/sample.bat ::
	$(if $(EXTRA_DISK_FILES),mcopy -i $@ $(EXTRA_DISK_FILES) ::)
	$(if $(NATIVE_APPS),mcopy -i $@ $(foreach a,$(NATIVE_APPS),$(OUT)/native/$(a)) $(foreach i,$(NATIVE_INCS),$(GECKOS)/include/$(i)) ::)

# What to load where: physical = CPU address (identity map after reset). The kernel image carries the reset vector.
# With the lsh shell the disk image is loaded too (physical address, main RAM).
$(OUT)/gecko.load: $(OUT)/lxrom.bin $(OUT)/lxkernel.bin $(OUT)/lxlib.bin $(if $(filter lsh,$(LX_SHELL)),$(OUT)/disk.img)
	echo "--load $(OUT)/lxrom.bin@$(ROMSTART) --load $(OUT)/lxlib.bin@$(LIBSTART) --load $(OUT)/lxkernel.bin@$(OSA2KERNEL)" \
		"$(if $(filter lsh,$(LX_SHELL)),--load $(OUT)/disk.img@$(DISK_ADDR))" > $@
	@cat $@

clean:
	rm -rf $(OUT)

.PHONY: all clean
