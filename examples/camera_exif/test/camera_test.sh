#!/bin/sh
# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Nano Reborn contributors
# Host test: the patched nvarguscamerasrc with a camera behind the public Argus headers (argus_mock.cpp).
# Usage: camera_test.sh OUTDIR SOURCE_DIR INCLUDE_DIR...
#   SOURCE_DIR    gst-nvarguscamera of the R32.7.6 public sources, with the patches of the target nvarguscamerasrc-r32 of
#                 scripts/public_edition/build_nvidia_lgpl.py applied in their order
#   INCLUDE_DIR   the public headers: argus/include first, then the ones for nvbuf_utils.h and gstnvdsbufferpool.h
set -eu
OUT=$1; S=$2; shift 2
D=$(cd "$(dirname "$0")" && pwd)
rm -rf "$OUT"; mkdir -p "$OUT/plugins"
python3 -I "$D/argus_stubs.py" "$1" > "$OUT/argus_stubs.h"
I="-I$OUT -I$D/.. -I$S"; for n in "$@"; do I="$I -I$n"; done
P=$(pkg-config --cflags --libs gstreamer-1.0 gstreamer-base-1.0 gstreamer-video-1.0 gstreamer-allocators-1.0)
# a start lock and a service socket of its own: the test does not wait for a camera program of this computer
L="-DNVARGUS_START_LOCK=\"$OUT/start.lock\" -DNVARGUS_SOCKET_PATH=\"$OUT/argus_socket\""
# shellcheck disable=SC2086
g++ -std=c++17 -shared -fPIC -g -O1 $L $I "$D/argus_mock.cpp" "$S"/*.cpp -o "$OUT/plugins/libgstnvarguscamerasrc.so" $P -lpthread \
	-Wl,--no-undefined 2> "$OUT/build.log" || { grep -E 'error|undefined' "$OUT/build.log" | head -30; exit 1; }
# shellcheck disable=SC2086
gcc -Wall -Wextra -I"$D/.." "$D/camera_test.c" -o "$OUT/camera_test" $P
export GST_PLUGIN_PATH_1_0="$OUT/plugins" GST_REGISTRY_1_0="$OUT/registry.bin"
n=0
C='! video/x-raw(memory:NVMM),width=1920,height=1080,framerate=30/1 ! fakesink name=s sync=false'
check() { if [ "$2" = "$3" ]; then echo "STEP name=$1 result=PASS"; else echo "STEP name=$1 result=FAIL ($2, want $3)"; n=1; fi; }
"$OUT/camera_test" "nvarguscamerasrc num-buffers=30 $C" > "$OUT/with.log" 2>&1 || true
W='analog=2.500 isp=1.250 lux=320.0 wall=1 camera=mock_imx219 A02$'
check frames "$(grep -c '^FRAME' "$OUT/with.log")" 30
check values "$(grep -c "^FRAME.* exposure=8000000 .*$W" "$OUT/with.log")" 30
# each frame has its own values, not the ones of a buffer that the pool gave again
check own_values "$(sed -n 's/^FRAME sensor=\([0-9]*\) .* iso=\([0-9]*\) .*/\1 \2/p' "$OUT/with.log" |
	awk '($1 - 1000000000) / 33333333 == $2 - 200 && $2 > last { last = $2; n++ } END { print n + 0 }')" 30
check end "$(grep '^END' "$OUT/with.log")" 'END 0'
MOCK_NO_METADATA=1 "$OUT/camera_test" "nvarguscamerasrc num-buffers=5 $C" > "$OUT/without.log" 2>&1 || true
check without_metadata "$(grep -c '^FRAME sensor=0 exposure=0 iso=0 .* wall=1 camera=mock_imx219 A02$' "$OUT/without.log")" 5
exit $n
