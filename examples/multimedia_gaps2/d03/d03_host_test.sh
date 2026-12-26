#!/bin/sh
# PC test of the jnr-jpeg protocol: the plugin source built natively for x86-64 against the host GStreamer
# 1.24, with HELPER pointing at a libjpeg mock that speaks the jnr-jpeg protocol and applies its start-up checks.
# Tests: helper start through the private loader, framing, stride handling (350x286), caps negotiation, ranks,
# a refused helper start, the other samplings, memory:NVMM through ../mock_nvbufsurface.c, the properties. No NVJPG and
# no NVIDIA code run; NVINC names the folder of NVIDIA's public headers nvbufsurface.h and nvbufsurftransform.h.
# Usage: NVINC=DIR d03_host_test.sh OUTDIR TESTDATA_JPEG
set -eu
OUT=${1:?usage: $0 OUTDIR JPEG}; JPG=${2:?}
: "${NVINC:?the folder of nvbufsurface.h}"
D=$(cd "$(dirname "$0")" && pwd)
rm -rf "$OUT"; mkdir -p "$OUT/plugins" "$OUT/nv"
MOCK=$OUT/mock-jnr-jpeg
gcc -O2 -Wall -Wextra -DSELF="\"$MOCK\"" "$D/mock_jnr_jpeg.c" -o "$MOCK" -ljpeg
gcc -O2 -Wall "$D/gst_run.c" -o "$OUT/gst_run" $(pkg-config --cflags --libs gstreamer-1.0)
gcc -shared -fPIC -O2 -Wall -Wextra -Wno-unused-parameter -DHELPER="\"$MOCK\"" -DLOADER="\"/lib64/ld-linux-x86-64.so.2\"" \
	-I"$D/../../camera_exif" -I"$NVINC" "$D/gstjnrnvjpeg.c" -o "$OUT/plugins/libgstjnrnvjpeg.so" $(pkg-config --cflags --libs gstreamer-1.0 gstreamer-video-1.0) -Wl,--no-undefined
gcc -shared -fPIC -O2 -Wall -I"$NVINC" "$D/../mock_nvbufsurface.c" -o "$OUT/nv/libnvbufsurface.so.1.0.0"
gcc -shared -fPIC -O2 -Wall -DTRANSFORM -I"$NVINC" "$D/../mock_nvbufsurface.c" -o "$OUT/nv/libnvbufsurftransform.so.1.0.0"
gcc -shared -fPIC -O2 -Wall -I"$NVINC" -I"$D/.." "$D/../mock_nvmm_plugin.c" -o "$OUT/plugins/libgstmocknvmm.so" \
	$(pkg-config --cflags --libs gstreamer-1.0 gstreamer-video-1.0 gstreamer-base-1.0)
# system plugins through an allow-list: the host's gst-plugins-bad nvcodec also registers a feature "nvjpegdec"
# (CUDA nvJPEG); with two features of one name the first loaded wins, so the test must not see it (the editions
# divert libgstnvcodec.so)
mkdir -p "$OUT/sys"
for p in coreelements videotestsrc jpeg jpegformat videoconvertscale multifile; do ln -s "/usr/lib/x86_64-linux-gnu/gstreamer-1.0/libgst$p.so" "$OUT/sys/"; done
export GST_PLUGIN_PATH_1_0="$OUT/plugins" GST_PLUGIN_SYSTEM_PATH_1_0="$OUT/sys" GST_REGISTRY_1_0="$OUT/registry.bin" GST_REGISTRY_FORK=no
R=$OUT/gst_run; fail=0
step() { n=$1; shift; if "$@" > "$OUT/$n.log" 2>&1; then echo "STEP name=$n result=PASS"; else echo "STEP name=$n result=FAIL ($(tail -1 "$OUT/$n.log"))"; fail=1; fi; }
limited() { # FULL LIMITED: the values of the limited range, which 4:2:2 and 4:4:4 surfaces hold (no full-range ones on the Nano)
	python3 -I -c 'import sys
d = open(sys.argv[1], "rb").read(); n = 352 * 288
f = lambda k: bytes(16 + (v * k + 127) // 255 for v in range(256))
open(sys.argv[2], "wb").write(d[:n].translate(f(219)) + d[n:].translate(f(224)))' "$1" "$2"
}
psnr() { # A B LIMIT [W H]: with W H, both files are GStreamer default-layout I420 frames (row strides rounded up to 4);
	# only the visible pixels are compared, never the padding
	python3 -I - "$@" <<'PY'
import sys, math
a, b, lim = open(sys.argv[1], 'rb').read(), open(sys.argv[2], 'rb').read(), float(sys.argv[3])
if len(a) != len(b) or not a: sys.exit('size %d != %d' % (len(a), len(b)))
def vis(d):
    if len(sys.argv) < 6: return d
    w, h = int(sys.argv[4]), int(sys.argv[5]); cw, ch = (w + 1) // 2, (h + 1) // 2
    r4 = lambda x: (x + 3) & ~3
    planes = [(r4(w), w, h), (r4(cw), cw, ch), (r4(cw), cw, ch)]
    fs = sum(s * n for s, _, n in planes); out = bytearray()
    for f in range(len(d) // fs):
        o = f * fs
        for s, v, n in planes:
            for y in range(n): out += d[o + y * s:o + y * s + v]
            o += s * n
    return bytes(out)
a, b = vis(a), vis(b)
mse = sum((x - y) ** 2 for x, y in zip(a, b)) / len(a)
p = 99.0 if mse == 0 else 10 * math.log10(255 * 255 / mse)
print('PSNR %.2f dB (limit %s)' % (p, lim)); sys.exit(0 if p >= lim else 1)
PY
}
step rank_enc sh -c "$R --rank nvjpegenc | grep -q 'rank=256 plugin=jnrnvjpeg'"
step rank_dec sh -c "$R --rank nvjpegdec | grep -q 'rank=256 plugin=jnrnvjpeg'"
for wh in 352x288 350x286; do
	w=${wh%x*}; h=${wh#*x}
	step "enc_$wh" "$R" "videotestsrc num-buffers=2 pattern=smpte ! video/x-raw,format=I420,width=$w,height=$h ! tee name=t \
		t. ! queue ! filesink location=$OUT/src-$wh.i420 t. ! queue ! nvjpegenc quality=95 ! jpegdec ! video/x-raw,format=I420 ! filesink location=$OUT/rt-$wh.i420"
	step "enc_psnr_$wh" psnr "$OUT/src-$wh.i420" "$OUT/rt-$wh.i420" 30 "$w" "$h"
done
step dec "$R" "filesrc location=$JPG ! jpegparse ! nvjpegdec ! video/x-raw,format=I420 ! filesink location=$OUT/dec.i420"
step dec_ref "$R" "filesrc location=$JPG ! jpegparse ! jpegdec ! video/x-raw,format=I420 ! filesink location=$OUT/ref.i420"
step dec_psnr psnr "$OUT/dec.i420" "$OUT/ref.i420" 30
# a frame with capture data becomes a photo with an EXIF block; a frame without it does not
E=$D/../../camera_exif/test
# shellcheck disable=SC2046
gcc -O2 -Wall -I"$E/.." "$E/exif_test.c" -o "$OUT/exif_test" $(pkg-config --cflags --libs gstreamer-1.0)
step exif "$OUT/exif_test" pipe "$OUT/exif.jpg" "nvjpegenc"
step exif_tags sh -c "python3 -I $E/exif_dump.py $OUT/exif.jpg | grep -q '\"Software\": \"nvjpegenc\"' && $R 'filesrc location=$OUT/exif.jpg ! jpegparse ! jpegdec ! fakesink'"
step no_exif sh -c "$R 'videotestsrc num-buffers=1 ! video/x-raw,format=I420,width=64,height=48 ! nvjpegenc ! filesink location=$OUT/plain.jpg' && [ -s $OUT/plain.jpg ] && ! grep -q Exif $OUT/plain.jpg"
# other input formats of the encoder, in normal memory and as NVMM; the reference is the same picture as I420
S='videotestsrc num-buffers=2 pattern=smpte'; Z='width=352,height=288'
raw() { "$R" "$1" && psnr "$2" "$3" 30; }
"$R" "$S ! video/x-raw,format=I420,$Z ! filesink location=$OUT/i420.ref" > /dev/null
for f in NV12 YV12; do
	step "enc_$f" raw "$S ! video/x-raw,format=I420,$Z ! videoconvert ! video/x-raw,format=$f ! nvjpegenc quality=95 ! jpegdec ! video/x-raw,format=I420 ! filesink location=$OUT/enc_$f.i420" "$OUT/i420.ref" "$OUT/enc_$f.i420"
done
step enc_GRAY8 "$R" "$S ! video/x-raw,format=GRAY8,$Z ! nvjpegenc smoothing=5 idct-method=islow ! jpegdec ! video/x-raw,format=I420 ! fakesink"
export LD_LIBRARY_PATH="$OUT/nv"
for f in NV12 I420; do
	step "enc_nvmm_$f" raw "$S ! video/x-raw,format=I420,$Z ! videoconvert ! video/x-raw,format=$f ! mocknvup ! video/x-raw(memory:NVMM),format=$f ! nvjpegenc quality=95 ! jpegdec ! video/x-raw,format=I420 ! filesink location=$OUT/enc_nvmm_$f.i420" "$OUT/i420.ref" "$OUT/enc_nvmm_$f.i420"
done
# decoder: JPEG files of each sampling to each output format, against the source picture or libjpeg
for j in I420 Y42B Y444 GRAY8; do
	"$R" "$S num-buffers=3 ! video/x-raw,format=$j,$Z ! jpegenc quality=95 ! multifilesink location=$OUT/$j-%d.jpg" > /dev/null
	F="multifilesrc location=$OUT/$j-%d.jpg stop-index=2 caps=image/jpeg,framerate=30/1 ! jpegparse"
	"$R" "$S num-buffers=3 ! video/x-raw,format=$j,$Z ! filesink location=$OUT/$j.ref" > /dev/null
	step "dec_${j}_native" raw "$F ! nvjpegdec ! video/x-raw,format=$j ! filesink location=$OUT/$j.out" "$OUT/$j.ref" "$OUT/$j.out"
	case $j in Y42B | Y444) limited "$OUT/$j.ref" "$OUT/$j.refnv" ;; *) cp "$OUT/$j.ref" "$OUT/$j.refnv" ;; esac
	step "dec_${j}_nvmm" raw "$F ! nvjpegdec ! video/x-raw(memory:NVMM),format=$j ! mocknvdown ! video/x-raw,format=$j ! filesink location=$OUT/$j.nv" "$OUT/$j.refnv" "$OUT/$j.nv"
	"$R" "$F ! jpegdec ! videoconvert ! video/x-raw,format=I420 ! filesink location=$OUT/$j.ref420" > /dev/null
	step "dec_${j}_to_I420" raw "$F ! nvjpegdec ! video/x-raw,format=I420 ! filesink location=$OUT/$j.420" "$OUT/$j.ref420" "$OUT/$j.420"
	step "dec_${j}_to_I420_nvmm" raw "$F ! nvjpegdec ! video/x-raw(memory:NVMM),format=I420 ! mocknvdown ! filesink location=$OUT/$j.nv420" "$OUT/$j.ref420" "$OUT/$j.nv420"
done
F="multifilesrc location=$OUT/Y42B-%d.jpg stop-index=2 caps=image/jpeg,framerate=30/1 ! jpegparse"
"$R" "$S num-buffers=3 ! video/x-raw,format=YUY2,$Z ! filesink location=$OUT/yuy2.ref" > /dev/null
step dec_YUY2 raw "$F ! nvjpegdec ! video/x-raw,format=YUY2 ! filesink location=$OUT/yuy2.out" "$OUT/yuy2.ref" "$OUT/yuy2.out"
step dec_YUY2_nvmm raw "$F ! nvjpegdec ! video/x-raw(memory:NVMM),format=YUY2 ! mocknvdown ! filesink location=$OUT/yuy2.nv" "$OUT/yuy2.ref" "$OUT/yuy2.nv"
step nvmm_surfaces_freed sh -c "! grep -h 'surfaces left' $OUT/*nvmm*.log | grep -v ' 0 surfaces'"
step dec_anything sh -c "$R '$F ! nvjpegdec ! fakesink' && ! grep -q 'surfaces left' $OUT/dec_anything.log"
step perf sh -c "$R '$F ! nvjpegdec Enableperf=true ! nvjpegenc Enableperf=true ! fakesink' | tee /dev/stderr | grep -c 'ms per frame' | grep -qx 2"
# bad frames: a JPEG cut short, five times
head -c 400 "$OUT/I420-0.jpg" > "$OUT/bad.jpg"
B="multifilesrc location=$OUT/bad.jpg num-buffers=5 loop=true caps=image/jpeg,framerate=30/1,width=352,height=288"
step max_errors_default "$R" "$B ! nvjpegdec ! fakesink"
step max_errors_2 sh -c "$R '$B ! nvjpegdec max-errors=2 ! fakesink' | grep -q 'than max-errors allows'"
unset LD_LIBRARY_PATH
step nvmm_without_libraries sh -c "$R '$F ! nvjpegdec ! video/x-raw(memory:NVMM),format=I420 ! fakesink' | grep -q libnvbufsurface.so.1.0.0"
# the mock (like jnr-jpeg) refuses a start outside the private loader: exit 66
step helper_refuses_direct sh -c "JNR_JPEG_LOADER=inhibit-cache $MOCK </dev/null; test \$? = 66"
step helper_refuses_ld_env sh -c "LD_PRELOAD= JNR_JPEG_LOADER=inhibit-cache /lib64/ld-linux-x86-64.so.2 --inhibit-cache --argv0 jnr-jpeg $MOCK </dev/null; test \$? = 66"
# a helper that hangs: the pipeline ends with an error and no helper is left (time limit 10 s, then 2 s to end)
hang() {
  mkdir -p "$OUT/$1"; : > "$OUT/$1/$1"
  timeout -k 5 45 env HOME="$OUT/$1" "$R" "videotestsrc num-buffers=3 ! video/x-raw,format=I420,width=64,height=64 ! nvjpegenc ! fakesink"
  r=$?; rm -f "$OUT/$1/$1"; echo "exit code $r"; [ $r = 1 ] && ! pgrep -f -- "--argv0 jnr-jpeg $MOCK" >/dev/null
}
step helper_hangs_at_start hang hang-start
step helper_hangs_in_a_frame hang hang-frame
exit $fail
