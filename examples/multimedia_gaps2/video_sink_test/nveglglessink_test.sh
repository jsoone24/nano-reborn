#!/bin/sh
# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Nano Reborn contributors
# Host test of the property "profile" of nveglglessink: the R32.7.6 source with our patch is built for this computer and
# draws with Mesa's OpenGL ES (shim.c). The R36.4.4 plugin has the same code (gst-egl-frame-time.patch), but it includes the
# CUDA runtime headers, so it is not built here.
# Usage: nveglglessink_test.sh OUTDIR SOURCE_DIR INCLUDE_DIR
#   SOURCE_DIR   gstegl_src/gst-egl of the R32.7.6 public sources, with gst-egl-r32-frame-time-no-cudart.patch applied
#   INCLUDE_DIR  a folder with cuda.h, cudaGL.h, the R32.7.6 nvbufsurface.h and the Wayland client headers
set -eu
OUT=${1:?usage: $0 OUTDIR SOURCE_DIR INCLUDE_DIR}; S=$2; INC=$3
D=$(cd "$(dirname "$0")" && pwd)
rm -rf "$OUT"; mkdir -p "$OUT/plugins"
gcc -O2 -Wall -Wextra -I"$D/.." "$D/frame_time_test.c" -o "$OUT/frame_time_test" -lm
gcc -shared -fPIC -O2 -Wall "$D/shim.c" -o "$OUT/libshim.so" -Wl,--no-as-needed -lGLESv2 -ldl
# shellcheck disable=SC2046
gcc -O2 -Wall "$D/run.c" -o "$OUT/run" $(pkg-config --cflags --libs gstreamer-1.0)
E=$S/ext/eglgles
# shellcheck disable=SC2046
gcc -shared -fPIC -g -O1 -DHAVE_CONFIG_H -DG_THREADS_MANDATORY -DUSE_EGL_TEGRA -DUSE_EGL_WAYLAND -I"$S/pre-gen-source_64" \
	-I"$S/gst-libs" -I"$S/gst-libs/gst/egl" -I"$E" -I"$D/.." -I"$INC" "$E/gstegladaptation.c" "$E/gstegladaptation_egl.c" \
	"$E/gsteglglessink.c" "$E/video_platform_wrapper.c" "$S/gst-libs/gst/egl/egl.c" -o "$OUT/plugins/libgstnveglglessink.so" \
	-L"$OUT" -lshim -Wl,-rpath,"$OUT" -lGLESv2 $(pkg-config --cflags --libs gstreamer-1.0 gstreamer-base-1.0 gstreamer-video-1.0) \
	-lm -Wl,--no-undefined 2> "$OUT/build.log" || { cat "$OUT/build.log"; exit 1; }
export GST_PLUGIN_PATH_1_0="$OUT/plugins" GST_REGISTRY_1_0="$OUT/registry.bin" LIBGL_ALWAYS_SOFTWARE=1
P='videotestsrc num-buffers=91 is-live=true ! video/x-raw,format=I420,width=320,height=240,framerate=30/1 ! nveglglessink'
fail=0
step() { n=$1; shift; if "$@"; then echo "STEP name=$n result=PASS"; else echo "STEP name=$n result=FAIL"; fail=1; fi; }
step calculation "$OUT/frame_time_test"
"$OUT/run" "$P profile=1" > "$OUT/on.log" 2>&1 || true
"$OUT/run" "$P" > "$OUT/off.log" 2>&1 || true
# 91 frames at 30 per second; some may be dropped on a busy computer
step values awk '/^--------Frames measured = /{n=$4} /^--------Mean time/{m=$(NF-1)} /^--------Average jitter/{a=$(NF-1)}
	/^--------Highest/{h=$(NF-1)} END {print "frames", n, "mean", m, "jitter", a, "highest", h
	exit !(n >= 60 && n <= 91 && m > 32000 && m < 45000 && a > 0 && h >= a)}' "$OUT/on.log"
step silent_without_profile sh -c "! grep -q 'Jitter\|Frames measured' '$OUT/off.log' && grep -q winsys '$OUT/off.log'"
exit $fail
