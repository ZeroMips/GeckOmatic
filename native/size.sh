#!/bin/sh
# usage: native/size.sh gkpp|gkasm|gkld : links the program with a big memory region (the real link fails above 47666 bytes) and prints the sizes
ROOT=$(cd "$(dirname "$0")/.." && pwd)
SDK=$ROOT/deps/llvm-mos-sdk/llvm-mos/bin
T=${TMPDIR:-/tmp}/gksize.$$; mkdir -p $T
sed 's/LENGTH = 0xC000/LENGTH = 0x30000/' $ROOT/sdk/gk.ld > $T/gk.ld
cd $ROOT/native
case "$1" in
gkpp) SRC="gkpp/main.c gkpp/pp.c gkpp/macro.c gkpp/ceval.c gkasm/str.c gkasm/plat_gk.c"; DEFS=$(make -s print-gkpp-defs) ;;
gkasm) SRC="gkasm/main.c gkasm/src.c gkasm/asm.c gkasm/o65w.c gkasm/str.c gkasm/tmps.c gkasm/plat_gk.c"; DEFS=$(make -s print-gkasm-defs) ;;
gkld) SRC="gkld/gkld.c gkasm/str.c gkasm/tmps.c gkasm/plat_gk.c"; DEFS=$(make -s print-gkld-defs) ;;
esac
$SDK/mos-common-clang ${CF:--Oz}  -mcpu=mos6502 -w -I$ROOT/sdk -nostartfiles -T $T/gk.ld $ROOT/sdk/crt0.S $ROOT/sdk/libgk.s $ROOT/sdk/libgk.c $SRC $DEFS -o $T/x.elf || exit 1
$SDK/llvm-size $T/x.elf
[ -n "$2" ] && $SDK/llvm-nm -S --size-sort $T/x.elf | tail -$2
rm -rf $T
