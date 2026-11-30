#!/bin/sh
# Runs on the Futro: litex_server over PCIe (BAR0) and the busscope web UI on 127.0.0.1:8780 (reach it with an SSH tunnel:
# ssh -L 8780:localhost:8780 root@<futro>). Stops both on Ctrl-C. Needs root (sysfs resource0 of the card).
cd "$(dirname "$0")"
BDF="${1:-$(lspci -n -d 1204:ec11 | head -1 | cut -d' ' -f1)}"
[ -n "$BDF" ] || { echo "card not found (lspci -nn -d 1204:ec11); pass the bus address: sh run.sh 01:00.0"; exit 1; }
BDF="${BDF#0000:}"      # litex_server adds the PCI domain itself
export PYTHONPATH="$PWD/lib/litex:$PWD/lib/migen:$PWD/tools:$PWD/gateware"
python3 -m litex.tools.litex_server --pcie --pcie-bar "$BDF" --bind-ip 127.0.0.1 > litex_server.log 2>&1 &
SRV=$!
trap 'kill $SRV 2>/dev/null' EXIT INT TERM
sleep 2
kill -0 $SRV 2>/dev/null || { echo "litex_server failed:"; cat litex_server.log; exit 1; }
echo "litex_server on $BDF (pid $SRV), busscope on http://127.0.0.1:8780"
grep -q barwin_page csr.csv && BAR0="--bar0 $BDF"      # the bitstream has the BAR0 window: fast reads of the DDR3
python3 tools/busscope.py --csr-csv csr.csv --port 8780 $BAR0
