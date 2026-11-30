#!/bin/bash
# Copies what the Futro needs to run the busscope web UI (Screen tab, memory, CSRs, console ...) over PCIe: this repo's tools, the pinned
# litex and migen trees (pure Python), the csr.csv of the bitstream that is running. The Futro (Arch Linux) has no rsync: tar through ssh.
# Python and its libraries come from pacman (python python-pyserial python-yaml python-requests python-packaging; the Futro's pacman is
# from January 2025, install from the Arch Linux Archive snapshot of its last upgrade, see docs/HARDWARE.md, not a partial upgrade).
#
#   tools/futro_push.sh root@<futro> [csr.csv] [remote dir]
#   ssh root@<futro> 'cd geckos-view && sh setup.sh'                  (checks python, the litex imports and the card)
#   ssh -L 8780:localhost:8780 root@<futro> 'cd geckos-view && sh run.sh'      then http://localhost:8780 on this machine
#
# The csr.csv must belong to the bitstream that is running in the FPGA (default: the newest build/geckos_*/csr.csv, usually wrong: pass it).
# DEST may also be a local directory (the script is tested that way).
set -e
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DEST="${1:?usage: futro_push.sh root@host [csr.csv] [remote dir]}"
CSV="${2:-$(ls -t "$ROOT"/build/geckos_*/csr.csv 2>/dev/null | head -1)}"
DIR="${3:-geckos-view}"
[ -f "$CSV" ] || { echo "no csr.csv: pass one (build/<soc>/csr.csv)"; exit 1; }
PCIE="$ROOT/third_party/ecp5-pcie-core/deps"
[ -d "$PCIE/litex" ] && [ -d "$PCIE/migen" ] || { echo "run setup/setup.sh first (deps of ecp5-pcie-core)"; exit 1; }

STAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE"' EXIT
mkdir -p "$STAGE/tools" "$STAGE/gateware" "$STAGE/lib"
cp "$ROOT"/tools/*.py "$ROOT"/tools/busscope_ui.html "$STAGE/tools/"
cp "$ROOT/gateware/bus_trace_fmt.py" "$STAGE/gateware/"
cp "$CSV" "$STAGE/csr.csv"
cp "$ROOT/tools/futro_setup.sh" "$STAGE/setup.sh"
cp "$ROOT/tools/futro_run.sh" "$STAGE/run.sh"
for d in litex migen; do
    mkdir -p "$STAGE/lib/$d"
    (cd "$PCIE/$d" && tar --exclude=.git --exclude=__pycache__ --exclude='*.pyc' -cf - .) | tar -C "$STAGE/lib/$d" -xf -
done

if [[ "$DEST" == *@* || "$DEST" == *:* ]]; then
    tar -C "$STAGE" -cf - . | ssh -o StrictHostKeyChecking=accept-new "$DEST" "rm -rf '$DIR' && mkdir -p '$DIR' && tar -C '$DIR' -xf -"
else
    rm -rf "$DEST" && mkdir -p "$DEST" && tar -C "$STAGE" -cf - . | tar -C "$DEST" -xf -
fi
echo "pushed to $DEST${DIR:+ ($DIR)} (csr.csv: $CSV)"
