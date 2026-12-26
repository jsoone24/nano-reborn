#!/bin/sh
# Cross-build nveglglessink from NVIDIA's public R36.4.4 gstegl_src (the plugin files are MIT) with the patches
# in this folder, for Ubuntu 24.04 arm64 / GStreamer 1.24.
# Usage: d05_build_nveglglessink.sh [OUTDIR]     default artifacts/nveglglessink
# The files for the image are in OUTDIR/root. inputs.py fetches the public inputs, finds the outputs of the earlier
# steps (its header names the variables for other places) and checks each file by SHA-256.
set -eu
PD=$(cd "$(dirname "$0")" && pwd); ROOT=$(cd "$PD/../.." && pwd)
OUT=${1:-$ROOT/artifacts/nveglglessink}
IN=$(python3 "$PD/inputs.py" nveglglessink); eval "$IN"
PATCH=$PD/gst-egl-xdg-shell.patch
rm -rf "$OUT"; mkdir -p "$OUT/build"; TOP=$(cd "$OUT" && pwd); OUT=$TOP/build

mkdir -p "$OUT/gen" "$OUT/lib"
tar xjf "$TARBALL" -C "$OUT"
S=$OUT/gstegl_src/gst-egl
patch -d "$OUT/gstegl_src" -p1 --no-backup-if-mismatch < "$PATCH"
# JNR pool fix: the EGLImage buffer pool keeps a transfer-none allocator without a reference;
# without it the default sysmem allocator is over-released at teardown
patch -d "$OUT/gstegl_src" -p1 --no-backup-if-mismatch < "$PD/gst-egl-pool-allocator-ref.patch"
# The element sets EGL_PLATFORM to its window system unless it is set: without it there is no EGL display and no picture.
patch -d "$OUT/gstegl_src" -p1 --no-backup-if-mismatch < "$PD/gst-egl-wayland-egl-platform.patch"
# gstegljitter.c and .h are under NVIDIA's own licence: the build does not use them. jnr_frame_time.h measures the frame
# times for the property "profile". The patch also removes the calls to the CUDA runtime library: the plugin is linked
# with the driver library libcuda.so.1 only
patch -d "$OUT/gstegl_src" -p1 --no-backup-if-mismatch < "$PD/gst-egl-frame-time.patch"
rm -f "$S/ext/eglgles/gstegljitter.c" "$S/ext/eglgles/gstegljitter.h"

for p in "$WP/stable/xdg-shell/xdg-shell.xml" "$WP/stable/presentation-time/presentation-time.xml" "$IVI"; do
	n=$(basename "$p" .xml)
	wayland-scanner client-header "$p" "$OUT/gen/$n-client-protocol.h"
	wayland-scanner private-code "$p" "$OUT/gen/$n-protocol.c"
done

# link-time inputs: NVIDIA's libraries under their link names, in a private folder (never installed)
ln -s "$NVBUFSURFACE" "$OUT/lib/libnvbufsurface.so"
ln -s "$GSTNVEGL" "$OUT/lib/libgstnvegl-1.0.so"
ln -s "$CUDA/lib/stubs/libcuda.so" "$OUT/lib/libcuda.so"

PC="PKG_CONFIG_SYSROOT_DIR=$SYSROOT PKG_CONFIG_LIBDIR=$SYSROOT/usr/lib/aarch64-linux-gnu/pkgconfig:$SYSROOT/usr/share/pkgconfig"
CFL=$(env $PC pkg-config --cflags glib-2.0 gstreamer-1.0 gstreamer-base-1.0 gstreamer-video-1.0 wayland-client wayland-egl)
LIBS=$(env $PC pkg-config --libs glib-2.0 gobject-2.0 gstreamer-1.0 gstreamer-base-1.0 gstreamer-video-1.0 wayland-client wayland-egl)
CC="$ROOT/tools/with-env aarch64-linux-gnu-gcc --sysroot=$SYSROOT"
# The flags of NVIDIA's public Makefile (-DUSE_EGL_TEGRA -DUSE_EGL_WAYLAND, X11 too). egl.c is not compiled in: the
# plugin links libgstnvegl-1.0.so.0, so a process registers the GstEGLImage type once.
# NVOS_IS_L4T selects the Jetson code path in the public gsteglglessink.c (using_nvbufsurf, NvBufSurfaceMapEglImage);
# the public Makefile does not define it. Without it NVMM buffers take the path for PCIe graphics cards.
DEFS="-fPIC -O2 -DHAVE_CONFIG_H -DG_THREADS_MANDATORY -DG_DISABLE_DEPRECATED -DUSE_EGL_TEGRA -DUSE_EGL_WAYLAND -DNVOS_IS_L4T" # USE_EGL_X11 comes from pre-gen config.h
INC="-I$S/pre-gen-source_64 -I$S/gst-libs -I$S/gst-libs/gst/egl -I$S/ext/eglgles -I$OUT/gen -I$PD -I$NVINC -I$CUDA/include"
MAP="-ffile-prefix-map=$PD=/usr/src/jnr-gstegl/nano-reborn -ffile-prefix-map=$OUT=/usr/src/jnr-gstegl -ffile-prefix-map=$SYSROOT=/ -ffile-prefix-map=$NVINC=/usr/src/nvinc -ffile-prefix-map=$CUDA=/usr/local/cuda"
objs=""
for c in ext/eglgles/gstegladaptation.c ext/eglgles/gstegladaptation_egl.c ext/eglgles/gsteglglessink.c \
	ext/eglgles/video_platform_wrapper.c; do
	o=$OUT/$(basename "$c" .c).o
	$CC -c "$S/$c" $DEFS $INC $CFL $MAP -o "$o"
	objs="$objs $o"
done
for n in xdg-shell presentation-time ivi-application; do
	$CC -c "$OUT/gen/$n-protocol.c" -fPIC -O2 $CFL $MAP -o "$OUT/$n-protocol.o"
	objs="$objs $OUT/$n-protocol.o"
done
$CC -shared -o "$OUT/libgstnveglglessink.so" $objs -L"$OUT/lib" -lnvbufsurface -lgstnvegl-1.0 -lGLESv2 -lEGL -lX11 -lm \
	-lcuda $LIBS -Wl,--no-undefined -Wl,--allow-shlib-undefined -Wl,--build-id=sha1 -Wl,-soname,libgstnveglglessink.so
"$ROOT/tools/with-env" aarch64-linux-gnu-strip --strip-unneeded "$OUT/libgstnveglglessink.so"
for d in r36/gst mmg2/d05; do
	install -D -m 644 "$OUT/libgstnveglglessink.so" "$TOP/root/opt/nano-reborn/sdk-kit/$d/libgstnveglglessink.so"
done
sha256sum "$OUT/libgstnveglglessink.so"
