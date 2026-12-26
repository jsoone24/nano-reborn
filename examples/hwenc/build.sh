#!/bin/sh
# Cross-build the GStreamer plugin with the hardware encoders nvv4l2h264enc and nvv4l2h265enc (gstjnrhwenc.c). It links
# only GLib and GStreamer 1.24; NVIDIA's two NvBufSurface headers are read for the memory:NVMM caps. The program that
# does the encoding, jnr-hwenc, is compiled during the image build (scripts/image/steps.py).
# Usage: build.sh [OUTDIR]     default artifacts/hwenc-plugin
# ../multimedia_gaps2/inputs.py fetches the inputs and checks them by SHA-256.
set -eu
D=$(cd "$(dirname "$0")" && pwd); ROOT=$(cd "$D/../.." && pwd); GAPS=$ROOT/examples/multimedia_gaps2
OUT=${1:-$ROOT/artifacts/hwenc-plugin}
IN=$(python3 "$GAPS/inputs.py" hwenc-plugin); eval "$IN"
rm -rf "$OUT"; mkdir -p "$OUT"; OUT=$(cd "$OUT" && pwd)
PC="PKG_CONFIG_SYSROOT_DIR=$SYSROOT PKG_CONFIG_LIBDIR=$SYSROOT/usr/lib/aarch64-linux-gnu/pkgconfig:$SYSROOT/usr/share/pkgconfig"
CFL=$(env $PC pkg-config --cflags glib-2.0 gstreamer-1.0 gstreamer-video-1.0)
LIBS=$(env $PC pkg-config --libs glib-2.0 gobject-2.0 gstreamer-1.0 gstreamer-video-1.0)
"$ROOT/tools/with-env" aarch64-linux-gnu-gcc --sysroot="$SYSROOT" -shared -fPIC -O2 -Wall -Wextra \
	-ffile-prefix-map="$ROOT/examples"=/usr/src/nano-reborn -ffile-prefix-map="$SYSROOT"=/ $CFL "-I$NVINC" "-I$GAPS" \
	"$D/gstjnrhwenc.c" -o "$OUT/libgstjnrhwenc.so" $LIBS -Wl,--no-undefined -Wl,--build-id=sha1 -Wl,-soname,libgstjnrhwenc.so
"$ROOT/tools/with-env" aarch64-linux-gnu-strip --strip-unneeded "$OUT/libgstjnrhwenc.so"
(cd "$OUT" && sha256sum libgstjnrhwenc.so)
