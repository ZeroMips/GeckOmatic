#!/bin/sh
# Runs on the Futro (root, from the directory futro_push.sh filled): checks python and the litex client/server imports (the litex and migen trees
# are in lib/, pinned like third_party/ecp5-pcie-core/setup/versions.lock) and the card.
set -e
cd "$(dirname "$0")"
command -v python3 >/dev/null || { echo "python3 is missing: pacman --config <archive snapshot> -S python python-pyserial python-yaml python-requests python-packaging (docs/HARDWARE.md)"; exit 1; }
python3 --version
PYTHONPATH="$PWD/lib/litex:$PWD/lib/migen" python3 -c "import litex.tools.litex_server, litex.tools.litex_client; print('litex client and server import: ok')"
echo
echo "the card (Lattice vendor 1204, device ec11) must show up after a cold boot with the bitstream in the SPI flash:"
if command -v lspci >/dev/null; then
    lspci -nn -d 1204:ec11 || true
    lspci -nn -d 1204:ec11 | grep -q . && echo "-> found" || echo "-> NOT found: cold boot with the bitstream in the flash and jumper J4 on pins 3 and 5 (docs/HARDWARE.md); the BIOS hides the root port otherwise"
else
    echo "lspci is missing (pacman -S pciutils)"
fi
