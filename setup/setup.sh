#!/usr/bin/env bash
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
# Fetches the extra pinned dependencies (setup/versions.lock) into deps/ and installs them into the venv of
# third_party/ecp5-pcie-core. Run that repo's setup/install-toolchain.sh and setup/setup.sh first (see CLAUDE.md).
# GECKOS_LOCAL_SRC=/path/to/dev  clones from <path>/<name> (an existing checkout) instead of the network.
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
core="$root/third_party/ecp5-pcie-core"
pip="$core/.venv/bin/pip"
[ -x "$pip" ] || { echo "no $core/.venv: run the ecp5-pcie-core setup first" >&2; exit 1; }
mkdir -p "$root/deps"
git -C "$root" submodule update --init --recursive -q
[ -x "$root/third_party/xa65/xa/xa" ] || make -C "$root/third_party/xa65/xa" >/dev/null
while read -r name url sha _; do
    case "$name" in ''|'#'*) continue ;; esac
    src="$url"
    [ -n "${GECKOS_LOCAL_SRC:-}" ] && [ -d "$GECKOS_LOCAL_SRC/$name/.git" ] && src="$GECKOS_LOCAL_SRC/$name"
    [ -d "$root/deps/$name/.git" ] || git clone -q "$src" "$root/deps/$name"
    git -C "$root/deps/$name" fetch -q origin 2>/dev/null || true
    git -C "$root/deps/$name" checkout -q "$sha"
    echo "$name  $(git -C "$root/deps/$name" rev-parse --short HEAD)"
    "$pip" install -q --no-deps -e "$root/deps/$name"
done < "$root/setup/versions.lock"
# llvm-mos SDK (C compiler for the 6502 boot firmware, firmware/boot): prebuilt release, pinned by version and sha256.
mos_ver="v23.4.0"
mos_sha="0b1dbc8a2b15db88a1a400a687ea24cf1a38548c5ba9fdd61a473e4580ba00c1"
if [ ! -x "$root/deps/llvm-mos-sdk/llvm-mos/bin/mos-common-clang" ]; then
    mkdir -p "$root/deps/llvm-mos-sdk/download"
    tar_file="$root/deps/llvm-mos-sdk/download/llvm-mos-linux.tar.xz"
    if [ ! -f "$tar_file" ]; then
        if command -v gh >/dev/null 2>&1; then
            gh release download "$mos_ver" -R llvm-mos/llvm-mos-sdk -p llvm-mos-linux.tar.xz -D "$root/deps/llvm-mos-sdk/download"
        else
            curl -fL -o "$tar_file" "https://github.com/llvm-mos/llvm-mos-sdk/releases/download/$mos_ver/llvm-mos-linux.tar.xz"
        fi
    fi
    echo "$mos_sha  $tar_file" | sha256sum -c - >/dev/null || { echo "llvm-mos-sdk: wrong checksum for $tar_file" >&2; exit 1; }
    tar -xf "$tar_file" -C "$root/deps/llvm-mos-sdk"
fi
echo "llvm-mos-sdk  $mos_ver"
echo "done. use: source env.sh"
