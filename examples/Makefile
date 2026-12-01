# Builds the example programs with the SDK's Makefile fragment (docs/GECKOS-SDK.md, "Makefiles"):
#   source env.sh                       # once per shell: xa65 and the toolchain on the PATH
#   make -C examples                    # build/<name>.o65 for every program
#   make -C examples run-hello ARGS="a b"      # boot the simulation and run one (about a minute)
#   make -C examples floppy             # build/floppy.img with the programs (docs/FLOPPY.md)
PROGS      = hello args mycat printf hellos ged
hello_ARGS = a b
mycat_ARGS = board.txt
include ../sdk/gk.mk
