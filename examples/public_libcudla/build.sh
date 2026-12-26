#!/bin/sh
# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Nano Reborn contributors
# Usage: build.sh OUTPUT_FOLDER
# CC selects the arm64 C compiler; the default is aarch64-linux-gnu-gcc, with the C library of .local/toolchain when
# scripts/bootstrap-user-tools.py has made that folder.
set -eu
here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
out=$1; mkdir -p "$out"
if [ -z "${CC:-}" ]; then
    CC=aarch64-linux-gnu-gcc
    if [ -d "$here/../../.local/toolchain" ]; then CC="$CC --sysroot=$(cd "$here/../../.local/toolchain" && pwd)"; fi
fi
$CC -std=c11 -O2 -Wall -Wextra -Werror -fPIC -fvisibility=hidden -shared \
    -Wl,-soname,libcudla.so.1 -Wl,-z,defs -Wl,-z,relro -Wl,-z,now -Wl,--default-symver \
    -ffile-prefix-map="$here"=. -o "$out/libcudla.so.1.0.0" "$here/src/cudla_nodev.c"
ln -sfn libcudla.so.1.0.0 "$out/libcudla.so.1"
ln -sfn libcudla.so.1 "$out/libcudla.so"
