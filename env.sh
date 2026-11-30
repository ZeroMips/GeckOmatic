# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
# Source this file:  source env.sh
# OSS CAD Suite + the Python venv with the pinned LiteX/LitePCIe/LiteICLink (third_party/ecp5-pcie-core) and our
# extra dependencies (litedram, litespi), plus the xa65 tools for the GeckOS images.
export GECKOS_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# (the env.sh of ecp5-pcie-core unsets its own helper variables: keep ours in GECKOS_ROOT)
source "$GECKOS_ROOT/third_party/ecp5-pcie-core/env.sh"
# xa65 assembler and tools (built with `make -C third_party/xa65/xa`), needed to build the GeckOS images in os/
[ -d "$GECKOS_ROOT/third_party/xa65/xa" ] && export PATH="$GECKOS_ROOT/third_party/xa65/xa:$PATH"
export PYTHONPATH="$GECKOS_ROOT/gateware${PYTHONPATH:+:$PYTHONPATH}"
# nextpnr-ecp5 with PR YosysHQ/nextpnr#1822 (more than 8 global clock nets, see docs/NETWORKING.md), built by setup/build_nextpnr_pr1822.sh into deps/bin;
# it goes first on the PATH so that LiteX uses it. Without it the stock OSS CAD Suite nextpnr is used (8 global clock nets at most).
[ -x "$GECKOS_ROOT/deps/bin/nextpnr-ecp5" ] && export PATH="$GECKOS_ROOT/deps/bin:$PATH"
