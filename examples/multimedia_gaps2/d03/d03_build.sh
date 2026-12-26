#!/bin/sh
# Cross-build the hardware JPEG helper (jnr-jpeg: NvJpegEncoder and libjpeg of NVIDIA's R32.7.6 Multimedia API, buffer
# mode, with the R32 graphics bundle) and the GStreamer plugin that starts it (libgstjnrnvjpeg.so: nvjpegenc and
# nvjpegdec; GLib and GStreamer 1.24 only).
# Usage: d03_build.sh [OUTDIR]     default artifacts/jpeg-helper
# ../inputs.py finds the outputs of the earlier steps (its header names the variables for other places) and checks each
# file by SHA-256 (inputs.sha256).
set -eu
D=$(cd "$(dirname "$0")" && pwd); ROOT=$(cd "$D/../../.." && pwd)
OUT=${1:-$ROOT/artifacts/jpeg-helper}
IN=$(python3 "$D/../inputs.py" jpeg-helper); eval "$IN"
TC=$ROOT/.local/toolchain
rm -rf "$OUT"; mkdir -p "$OUT/obj" "$OUT/lib"; OUT=$(cd "$OUT" && pwd)
CXX="$ROOT/tools/with-env $TC/usr/bin/aarch64-linux-gnu-g++ --sysroot=$TC"
INC="-I$UAPI -I$MMAPI/include -I$MMAPI/include/libjpeg-8b -I$TC/usr/include"
EXIF=$ROOT/examples/camera_exif
MAP="-ffile-prefix-map=$MMAPI=/usr/src/jetson_multimedia_api -ffile-prefix-map=$D=/usr/src/jnr-jpeg -ffile-prefix-map=$UAPI=/usr/src/r32-uapi"
objs=""
for c in NvJpegEncoder NvBuffer NvElement NvElementProfiler NvLogging; do
	$CXX -std=c++11 -O2 $INC $MAP -c "$MMAPI/samples/common/classes/$c.cpp" -o "$OUT/obj/$c.o"
	objs="$objs $OUT/obj/$c.o"
done
$CXX -std=c++11 -O2 -Wall -Wextra $INC $MAP -c "$D/jnr-jpeg.cpp" -o "$OUT/obj/jnr-jpeg.o"
for n in libnvjpeg.so libnvbuf_utils.so:libnvbuf_utils.so.1.0.0 libv4l2.so:libv4l2.so.0; do
	ln -s "$GFX/${n#*:}" "$OUT/lib/${n%%:*}"
done
$CXX -o "$OUT/jnr-jpeg" "$OUT/obj/jnr-jpeg.o" $objs -Wl,--as-needed -Wl,--build-id=sha1 -Wl,--allow-shlib-undefined \
	-Wl,--disable-new-dtags -Wl,-rpath,/opt/nvidia-gfx-r32/current/lib -L"$OUT/lib" -lnvjpeg -lnvbuf_utils -lv4l2 -lpthread
"$ROOT/tools/with-env" $TC/usr/bin/aarch64-linux-gnu-strip --strip-unneeded "$OUT/jnr-jpeg"
PC="PKG_CONFIG_SYSROOT_DIR=$SYSROOT PKG_CONFIG_LIBDIR=$SYSROOT/usr/lib/aarch64-linux-gnu/pkgconfig:$SYSROOT/usr/share/pkgconfig"
CFL=$(env $PC pkg-config --cflags glib-2.0 gstreamer-1.0 gstreamer-video-1.0)
LIBS=$(env $PC pkg-config --libs glib-2.0 gobject-2.0 gstreamer-1.0 gstreamer-video-1.0)
CC="$ROOT/tools/with-env aarch64-linux-gnu-gcc --sysroot=$SYSROOT"
$CC -shared -fPIC -O2 -Wall -Wextra -Wno-unused-parameter -I$EXIF -I$NVINC -ffile-prefix-map=$EXIF=/usr/src/camera_exif -ffile-prefix-map=$D/..=/usr/src/jnr-multimedia -ffile-prefix-map=$D=/usr/src/jnr-jpeg -ffile-prefix-map=$SYSROOT=/ \
	$CFL "$D/gstjnrnvjpeg.c" -o "$OUT/libgstjnrnvjpeg.so" $LIBS -Wl,--no-undefined -Wl,--build-id=sha1 -Wl,-soname,libgstjnrnvjpeg.so
"$ROOT/tools/with-env" aarch64-linux-gnu-strip --strip-unneeded "$OUT/libgstjnrnvjpeg.so"
(cd "$OUT" && sha256sum jnr-jpeg libgstjnrnvjpeg.so)
