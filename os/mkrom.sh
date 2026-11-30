#!/bin/sh
#
# Build the GeckOS ROM image: relocate the .o65 modules one after the other to ROMSTART and concatenate the text
# segments. Adapted from third_party/GeckOS-V2/arch/csa65/mkcsarom.sh (Copyright Andre Fachat, GPL-2.0).
#
#   mkrom.sh out.bin a.o65 b.o65 ...        (reloc65 and file65 from xa65 on PATH)

set -e

OUT="$1"
shift 1

# ROMSTART
next_bt="-bt 32768"

rm -f "${OUT}"

for i in "$@"; do
	i=${i%.o65}
	echo "i=$i"
	# reloc to ROM location
	reloc65 $next_bt -o "$i-reloc.o65" "$i.o65"
	# get start of next binary
	# only map text segment, zero/data/bss are done using MMU mapping
	next_bt=$(file65 -P "$i-reloc.o65" | sed -e 's/-bd.*//g')
	# extract binary
	reloc65 -xt -o "$i" "$i-reloc.o65"
	cat "$i" >> "${OUT}"
done
