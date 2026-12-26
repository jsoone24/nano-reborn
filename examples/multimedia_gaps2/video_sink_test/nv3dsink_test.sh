#!/bin/sh
# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Nano Reborn contributors
# Host test of nv3dsink: the patched source is built for this computer and draws with Mesa's OpenGL ES (shim.c: no X
# server, no NVIDIA library, no graphics card). The pictures are compared with the test pattern.
# Usage: nv3dsink_test.sh OUTDIR SOURCE_DIR INCLUDE_DIR
#   SOURCE_DIR   gst-plugins-nv-video-sinks of the R36.4.4 public sources, with gst-nv3dsink-r36-render-thread.patch applied
#   INCLUDE_DIR  a folder with cuda.h, cudaGL.h and nvbufsurface.h
set -eu
OUT=${1:?usage: $0 OUTDIR SOURCE_DIR INCLUDE_DIR}; S=$2; INC=$3
D=$(cd "$(dirname "$0")" && pwd)
rm -rf "$OUT"; mkdir -p "$OUT/plugins" "$OUT/include"
cp "$INC/cuda.h" "$INC/cudaGL.h" "$INC/nvbufsurface.h" "$OUT/include/"
gcc -shared -fPIC -O2 -Wall "$D/shim.c" -o "$OUT/libshim.so" -Wl,--no-as-needed -lGLESv2 -ldl
gcc -O2 -Wall "$D/run.c" -o "$OUT/run" $(pkg-config --cflags --libs gstreamer-1.0)
# shellcheck disable=SC2046
gcc -shared -fPIC -g -O1 ${SAN:-} -DNV_VIDEO_SINKS_HAS_EGL -DNV_VIDEO_SINKS_HAS_GL -DNV_VIDEO_SINKS_HAS_NV3DSINK -DNV_VIDEO_SINKS_HAS_X11 \
	-I"$S" -I"$S/common" -I"$S/common/egl" -I"$S/common/renderer" -I"$S/common/x11" -I"$D/.." -I"$OUT/include" \
	"$S"/common/*.c "$S"/common/egl/*.c "$S"/common/renderer/*.c "$S/common/x11/display_x11.c" "$S/gstnvvideosinks.c" \
	"$S/nv3dsink/gstnv3dsink.c" "$D/../jnr_x11_window.c" -o "$OUT/plugins/libgstnvvideosinks.so" \
	-L"$OUT" -lshim -Wl,-rpath,"$OUT" -lGLESv2 $(pkg-config --cflags --libs gstreamer-1.0 gstreamer-base-1.0 gstreamer-video-1.0) -lm \
	-Wl,--no-undefined 2> "$OUT/build.log" || { cat "$OUT/build.log"; exit 1; }
export GST_PLUGIN_PATH_1_0="$OUT/plugins" GST_REGISTRY_1_0="$OUT/registry.bin" LIBGL_ALWAYS_SOFTWARE=1
exec python3 -I "$D/check.py" "$OUT"
