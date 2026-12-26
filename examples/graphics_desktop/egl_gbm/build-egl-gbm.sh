#!/bin/sh
# Cross-build (on the build computer) of egl-gbm 1.1.0 + 0001-choose-config-attrib-count.patch (libnvidia-egl-gbm.so.1) for Noble arm64.
# Replaces the R36.4.4 nvidia-l4t-gbm libnvidia-egl-gbm.so.1.1.0 in the GNOME desktop supplement:
# the 1.1.0 source has an allocation bug in eGbmChooseConfigHook (8-byte heap overflow, see choose-config-alloc-test.sh).
# Inputs (examples/multimedia_gaps2/inputs.py egl-gbm fetches them; sha-checked):
#   tarball  https://codeload.github.com/NVIDIA/egl-gbm/tar.gz/refs/tags/1.1.0 (tag commit 39932b2c...)
#   headers  eglexternalplatform 1.1 interface + an Ubuntu 24.04 arm64 sysroot of the signed package index
#   compiler the locked .local/toolchain aarch64-linux-gnu-gcc 13.3.0 (Ubuntu 24.04 cross)
# Flags: -DNDEBUG (no __FILE__ strings), hidden visibility, DT_SYMBOLIC, SONAME libnvidia-egl-gbm.so.1.
# Usage: build-egl-gbm.sh [OUTDIR]     default artifacts/graphics-desktop/egl-gbm
set -eu
HERE=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd); R=$(cd "$HERE/../../.." && pwd)
OUT=${1:-$R/artifacts/graphics-desktop/egl-gbm}
IN=$(python3 "$R/examples/multimedia_gaps2/inputs.py" egl-gbm); eval "$IN"
T=$R/.local/toolchain
TGZ_SHA=21e08ec5442eac08ed87d9d1f7fc5aeb86592f4756a3cd264e9c60620b9b8437
[ "$(sha256sum "$TGZ" | cut -d' ' -f1)" = "$TGZ_SHA" ] || { echo "tarball sha mismatch" >&2; exit 1; }
rm -rf "$OUT"; mkdir -p "$OUT/src"; OUT=$(cd "$OUT" && pwd)
tar -xzf "$TGZ" -C "$OUT/src"
S=$OUT/src/egl-gbm-1.1.0
patch -d "$S" -p1 < "$HERE/0001-choose-config-attrib-count.patch"
grep -q 'nNewAttribs = (nativeVisualID ? nNewAttribs - 2 : nNewAttribs);' "$S/src/gbm-display.c"
CC="$T/usr/bin/aarch64-linux-gnu-gcc"
export LD_LIBRARY_PATH="$T/usr/lib/x86_64-linux-gnu"
export SOURCE_DATE_EPOCH=1640108267
CF="--sysroot=$SYSROOT -std=gnu99 -O2 -g0 -fPIC -fvisibility=hidden -DNDEBUG -Wall -Werror -Wno-pedantic \
 -ffile-prefix-map=$OUT=/jnr -I$S/external -I$EXTERNAL_PLATFORM -I$SYSROOT/usr/include -I$SYSROOT/usr/include/libdrm"
LF="--sysroot=$SYSROOT -shared -L$SYSROOT/usr/lib/aarch64-linux-gnu -Wl,-rpath-link,$SYSROOT/usr/lib/aarch64-linux-gnu \
 -Wl,--build-id=sha1 -Wl,-z,defs -Wl,-Bsymbolic -Wl,--hash-style=both -Wl,-soname,libnvidia-egl-gbm.so.1"
OBJS=
for f in gbm-platform gbm-display gbm-utils gbm-mutex gbm-handle gbm-surface; do
  $CC $CF -c "$S/src/$f.c" -o "$OUT/$f.o"; OBJS="$OBJS $OUT/$f.o"
done
$CC $LF -o "$OUT/libnvidia-egl-gbm.so.1.symtab" $OBJS -lgbm -ldrm -lpthread -ldl
# stripped; the copy with .symtab stays beside it for debugging
"$T/usr/bin/aarch64-linux-gnu-strip" --strip-all -o "$OUT/libnvidia-egl-gbm.so.1" "$OUT/libnvidia-egl-gbm.so.1.symtab"
rm -f "$OUT"/*.o
$CC --version | head -1 > "$OUT/compiler.txt"
( cd "$OUT" && sha256sum libnvidia-egl-gbm.so.1 libnvidia-egl-gbm.so.1.symtab )
