#!/bin/sh
# usage: odiff.sh source.a65 [options]: assemble with xa and gkasm, show the differences (hex dumps)
src="$(realpath "$1")"; shift; here="$(dirname "$(realpath "$0")")"
d=$(mktemp -d)
dir=$(dirname "$src")
(cd "$dir" && xa -XMASM -R -c -I"$here/../../third_party/GeckOS-V2/include" "$@" "$(basename "$src")" -o "$d/xa.o65")
(cd "$dir" && "$here/../gkasm/build/gkasm" -R -c -XMASM "$@" -o "$d/gk.o65" "$(basename "$src")")
xxd "$d/xa.o65" > "$d/xa.hex"; xxd "$d/gk.o65" > "$d/gk.hex"
diff "$d/xa.hex" "$d/gk.hex" && echo SAME
file65 -v "$d/xa.o65" > "$d/xa.txt" 2>&1; file65 -v "$d/gk.o65" > "$d/gk.txt" 2>&1
diff "$d/xa.txt" "$d/gk.txt"
