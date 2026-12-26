#!/bin/sh
# SPDX-License-Identifier: MIT
# Cross-build of the GBM backend with a CPU-writable cursor (jnr-cursor-gbm.c) for arm64.
# Usage: build.sh [OUTDIR]      default artifacts/graphics-desktop/gbm-cursor
# Needs only .local/toolchain; the two headers in include/ are from Mesa 25.2.8 (src/gbm/main, MIT).
set -eu
HERE=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd); R=$(cd "$HERE/../../.." && pwd)
OUT=${1:-$R/artifacts/graphics-desktop/gbm-cursor}
T=${JNR_TOOLCHAIN:-$R/.local/toolchain}
mkdir -p "$OUT"
export LD_LIBRARY_PATH="$T/usr/lib/x86_64-linux-gnu"
"$T/usr/bin/aarch64-linux-gnu-gcc" --sysroot="$T" -std=gnu11 -O2 -g0 -fPIC -shared -fvisibility=hidden \
	-Wall -Wextra -Werror -ffile-prefix-map="$HERE"=/usr/src/jnr-cursor -I"$HERE/include" \
	-Wl,-z,defs -Wl,-z,relro,-z,now -Wl,-Bsymbolic -Wl,--build-id=sha1 -Wl,-soname,jnr-cursor_gbm.so -s \
	-o "$OUT/jnr-cursor_gbm.so" "$HERE/jnr-cursor-gbm.c"
( cd "$OUT" && sha256sum jnr-cursor_gbm.so )
