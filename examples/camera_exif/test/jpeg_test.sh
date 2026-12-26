#!/bin/sh
# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Nano Reborn contributors
# Host tests of the EXIF block: jnr_exif.h alone, nvjpegenc (R32.7.6 source with gst-jpeg-r32-exif.patch) and the photo path of
# nvgstcapture-1.0 (R32.7.6 source with the patches of examples/public_camera_app). No NVIDIA library: nvjpeg_stub.c takes the
# place of the JPEG library, and the photo path runs without a pipeline.
# Usage: jpeg_test.sh OUTDIR GSTJPEG_SRC NVGSTAPPS_SRC      (the unpacked and patched folders)
set -eu
OUT=${1:?usage: $0 OUTDIR GSTJPEG_SRC NVGSTAPPS_SRC}; S=$2; A=$3/nvgst_sample_apps/nvgstcapture-1.0
D=$(cd "$(dirname "$0")" && pwd)
rm -rf "$OUT"; mkdir -p "$OUT/plugins"; OUT=$(cd "$OUT" && pwd)
P=$(pkg-config --cflags --libs gstreamer-1.0 gstreamer-base-1.0 gstreamer-video-1.0 gstreamer-pbutils-1.0)
J=$S/gst-jpeg/gst-jpeg-1.0
SAN="-fsanitize=address,undefined -fno-sanitize-recover=undefined"
# shellcheck disable=SC2086
gcc -g -Wall -Wextra $SAN "$D/exif_test.c" -o "$OUT/exif_test" $P
# shellcheck disable=SC2086
gcc -shared -fPIC -g -O1 -w -DHAVE_CONFIG_H -DUSE_TARGET_TEGRA -I"$J/.nvtegra/pre-gen-source_64" -I"$J/gst-libs" -I"$S/nv_headers" -I"$D/.." \
	"$J/ext/jpeg/gstjpeg.c" "$J/ext/jpeg/gstjpegenc.c" "$J/ext/jpeg/gstjpegdec.c" "$D/nvjpeg_stub.c" -o "$OUT/plugins/libgstnvjpeg.so" $P -Wl,--no-undefined
# shellcheck disable=SC2086
gcc -g -w $SAN -I"$D/.." -I"$A" "$D/photo_test.c" "$A/nvgst_x11_common.c" -o "$OUT/photo_test" $P -lX11 -lXext -ldl -lm
export GST_PLUGIN_PATH_1_0="$OUT/plugins" GST_REGISTRY_1_0="$OUT/registry.bin" ASAN_OPTIONS=detect_leaks=0 STUB_JPEG="$OUT/plain.jpg"
unset DISPLAY || true
fail=0
step() { n=$1; shift; if "$@" > "$OUT/$n.log" 2>&1; then echo "STEP name=$n result=PASS"; else echo "STEP name=$n result=FAIL ($(tail -1 "$OUT/$n.log"))"; fail=1; fi; }
tags() { # FILE 'python expression on e': the tags of FILE
	python3 -I "$D/exif_dump.py" "$1" | python3 -I -c 'import json, sys; e = json.load(sys.stdin)["exif"]; print(e); sys.exit(not eval("(" + sys.argv[1] + ")"))' "$2"
}
step block "$OUT/exif_test" block "$OUT/block.jpg"
step other_elements_copy_the_data "$OUT/exif_test" plain "$OUT/other.jpg" "videoconvertscale ! video/x-raw,format=NV12,width=160,height=120 ! jpegenc"
# a JPEG file without EXIF: remove the block of the file above
python3 -I - "$OUT/other.jpg" "$OUT/plain.jpg" << 'PY'
import struct, sys
d = open(sys.argv[1], 'rb').read()
assert d[2:4] == b'\xff\xe1' and d[6:12] == b'Exif\0\0'
open(sys.argv[2], 'wb').write(d[:2] + d[4 + struct.unpack('>H', d[4:6])[0]:])
PY
step nvjpegenc "$OUT/exif_test" pipe "$OUT/enc.jpg" "videoconvertscale ! video/x-raw,format=I420,width=160,height=120 ! nvjpegenc"
step nvjpegenc_tags tags "$OUT/enc.jpg" 'e["Software"] == "nvjpegenc" and e["Model"] == "imx219_rear" and e["ExposureTime"] == "1/60" and
e["PhotographicSensitivity"] == 200 and (e["PixelXDimension"], e["PixelYDimension"]) == (160, 120) and e["SubSecTimeOriginal"] == "678"'
for m in meta plain usb; do
	mkdir "$OUT/$m"
	step "nvgstcapture_$m" "$OUT/photo_test" "$OUT/plain.jpg" "$m" "$OUT/$m"
	for f in photo snapshot; do
		case $m in
		meta) want='e["Model"] == "mock_imx219" and e["ExposureTime"] == "1/125" and e["PhotographicSensitivity"] == 200' ;;
		*) want='"Model" not in e and "ExposureTime" not in e and "DateTimeOriginal" in e' ;;
		esac
		step "nvgstcapture_${m}_$f" tags "$(echo "$OUT/$m/$f"_*.jpg)" "e['Software'] == 'nvgstcapture-1.0' and $want"
	done
done
# a photo that has a block already keeps it
mkdir "$OUT/twice"
step nvgstcapture_existing_block "$OUT/photo_test" "$OUT/enc.jpg" plain "$OUT/twice"
step nvgstcapture_existing_block_same sh -c "cmp '$OUT/enc.jpg' '$OUT'/twice/photo_*.jpg"
exit $fail
