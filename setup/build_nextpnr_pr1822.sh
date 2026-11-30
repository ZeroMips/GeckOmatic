#!/bin/bash
# nextpnr-ecp5 at the commit of the OSS CAD Suite 2026-10-30 (9691ce8c) plus the diff of YosysHQ/nextpnr PR #1822 ("ecp5: preserve fabric-capable
# global clocks"): clock-only nets take globals 8-15, so a design can have more than 8 global clock nets, and a net that gets no global line is an
# error instead of a silently dead clock (issue #1821). Result: deps/bin/nextpnr-ecp5 (static), put first on the PATH by env.sh.
# Needs cmake, ninja, g++, libboost-all-dev, libeigen3-dev, python3 headers, git, network. Takes about 15 minutes.
# Written from the commands of the session that produced the binary used so far; as a script it has not been re-run.
set -e
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SUITE="${OSS_CAD_SUITE:-$ROOT/third_party/ecp5-pcie-core/toolchain/oss-cad-suite}"   # for the Trellis database (share/trellis/database)
W="$ROOT/deps/nextpnr-build"
mkdir -p "$W" "$ROOT/deps/bin"
cd "$W"
[ -d prjtrellis ] || git clone -q https://github.com/YosysHQ/prjtrellis.git
[ -d nextpnr ]    || git clone -q https://github.com/YosysHQ/nextpnr.git
(cd nextpnr && git checkout -q 9691ce8c && git submodule update -q --init --recursive)
# libtrellis with the Python module (the chip database generator needs pytrellis), database from the OSS CAD Suite
cmake -G Ninja -S prjtrellis/libtrellis -B bt -DCMAKE_BUILD_TYPE=Release -DCMAKE_INSTALL_PREFIX="$W/inst" -DBUILD_PYTHON=ON -DBUILD_SHARED=ON -DCURRENT_GIT_VERSION=x
cmake --build bt -j"$(nproc)"
cmake --install bt
rm -rf "$W/inst/share/trellis/database"
ln -s "$SUITE/share/trellis/database" "$W/inst/share/trellis/database"
# nextpnr with the PR applied (the diff is kept in deps/bin/nextpnr-pr1822.diff; or: gh pr diff 1822 --repo YosysHQ/nextpnr)
DIFF="$ROOT/deps/bin/nextpnr-pr1822.diff"
[ -f "$DIFF" ] || curl -sSL https://github.com/YosysHQ/nextpnr/pull/1822.diff -o "$DIFF"
(cd nextpnr && git apply "$DIFF")
cmake -G Ninja -S nextpnr -B bn -DARCH=ecp5 -DCMAKE_BUILD_TYPE=Release -DTRELLIS_INSTALL_PREFIX="$W/inst" -DTRELLIS_LIBDIR="$W/inst/lib/trellis" \
      -DBUILD_GUI=OFF -DBUILD_PYTHON=OFF -DBUILD_TESTS=OFF
cmake --build bn -j"$(nproc)"
cp bn/nextpnr-ecp5 "$ROOT/deps/bin/nextpnr-ecp5"
echo "built $ROOT/deps/bin/nextpnr-ecp5"
