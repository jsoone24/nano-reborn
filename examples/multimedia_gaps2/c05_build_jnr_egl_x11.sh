#!/bin/sh
# Cross-build the jnr-egl-x11 EGL external platform (xcb and xlib) and its test client for Ubuntu 24.04 arm64.
# Usage: c05_build_jnr_egl_x11.sh [OUTDIR]     default artifacts/egl-x11
# The files for the image are in OUTDIR/root. inputs.py fetches and checks the inputs; only the Ubuntu index
# (scripts/fetch-ubuntu-index.py) and the cross compiler (scripts/bootstrap-user-tools.py) have to be there.
set -eu
E=$(cd "$(dirname "$0")" && pwd); ROOT=$(cd "$E/../.." && pwd)
OUT=${1:-$ROOT/artifacts/egl-x11}
IN=$(python3 "$E/inputs.py" egl-x11); eval "$IN"
rm -rf "$OUT"; mkdir -p "$OUT/build"; OUT=$(cd "$OUT" && pwd); B=$OUT/build
CC="$ROOT/tools/with-env aarch64-linux-gnu-gcc --sysroot=$SYSROOT"
CF="-std=gnu99 -O2 -g0 -Wall -Wextra -Wno-unused-parameter -D_GNU_SOURCE \
 -ffile-prefix-map=$ROOT=/jnr -ffile-prefix-map=$SYSROOT=/ -I$EXTERNAL_PLATFORM"
# the sysroot folder first: its libc.so linker script, not the one of the cross compiler
LF="-L$SYSROOT/usr/lib/aarch64-linux-gnu -Wl,--build-id=sha1"
SO="-shared -fPIC -fvisibility=hidden -Wl,-z,defs"
$CC $CF $SO $LF -Wl,-soname,libjnr-egl-xcb.so.1 -o "$B/libjnr-egl-xcb.so.1" "$E/jnr_egl_x11.c" \
  -lxcb -lxcb-present -lxcb-dri3 -lpthread
$CC $CF $SO $LF -DJNR_XLIB -Wl,-soname,libjnr-egl-xlib.so.1 -o "$B/libjnr-egl-xlib.so.1" "$E/jnr_egl_x11.c" \
  -lX11 -lX11-xcb -lxcb -lxcb-present -lxcb-dri3 -lpthread
$CC $CF $LF -o "$B/c05_egl_x11_test" "$E/c05_egl_x11_test.c" -lEGL -lGLESv2 -lX11 -lX11-xcb -lxcb
KIT=/opt/nano-reborn/sdk-kit
P=$OUT/root$KIT/mmg2/c05-payload; X=$OUT/root$KIT/egl-x11
mkdir -p "$P" "$X/lib" "$X/json"
for p in xcb xlib; do
	install -m 644 "$B/libjnr-egl-$p.so.1" "$X/lib/"
	install -m 644 "$B/libjnr-egl-$p.so.1" "$P/"
	printf '{"file_format_version":"1.0.0","ICD":{"library_path":"libjnr-egl-%s.so.1"}}\n' $p > "$P/15_jnr_$p.json"
	printf '{"file_format_version":"1.0.0","ICD":{"library_path":"%s"}}\n' "$KIT/egl-x11/lib/libjnr-egl-$p.so.1" > "$X/json/15_jnr_$p.json"
done
install -m 755 "$B/c05_egl_x11_test" "$P/"
( cd "$P" && sha256sum libjnr-egl-xcb.so.1 libjnr-egl-xlib.so.1 c05_egl_x11_test 15_jnr_xcb.json 15_jnr_xlib.json > SHA256SUMS && cat SHA256SUMS )
