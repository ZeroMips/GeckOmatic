#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# Empty 64 KB BRAM image: used when the simulation loads its own images (--load).

def build():
    return bytes(0x10000)
