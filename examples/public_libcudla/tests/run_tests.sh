#!/bin/sh
# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Nano Reborn contributors
# Builds and runs the unit test.
#   CUDLA_INCLUDE  folder with NVIDIA's public cudla.h (libcudla-dev-11-4)
#   CC             arm64 C compiler
#   RUN            command prefix, for example "qemu-aarch64-static -L ROOTFS";
#                  empty on an arm64 board
set -eu
here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
out=$1; mkdir -p "$out"
CC=${CC:-aarch64-linux-gnu-gcc}; export CC
sh "$here/../build.sh" "$out"
$CC -std=c11 -Wall -Wextra -Werror -I"$CUDLA_INCLUDE" -o "$out/test_api" \
    "$here/test_api.c" -L"$out" -lcudla -Wl,-rpath,'$ORIGIN'
${RUN:-} "$out/test_api"
