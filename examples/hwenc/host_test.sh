#!/bin/sh
# PC test of jnr-hwenc.c and gstjnrhwenc.c with software encoders behind the names of the R32 elements (mock_r32_plugin.c).
# No NVIDIA file is used, except the two public headers that jnr_nvmm.h reads.
#   host_test.sh OUTDIR
# Variables: NVINC  folder with nvbufsurface.h and nvbufsurftransform.h (Jetson Multimedia API R36.4.4)
#            HOSTROOT  folder with the unpacked amd64 Ubuntu packages gstreamer1.0-plugins-bad, libgstreamer-plugins-bad1.0-0,
#                      libx264-164 and libx264-dev    FFROOT  an unpacked ffmpeg with its libraries, for the checks
# The PC needs gcc, pkg-config, the GStreamer 1.24 development files, gstreamer1.0-plugins-good and libx265-dev.
set -eu
OUT=${1:?usage: $0 OUTDIR}; D=$(cd "$(dirname "$0")" && pwd); GAPS=$D/../multimedia_gaps2
: "${NVINC:?}" "${HOSTROOT:?}" "${FFROOT:?}"
L=/usr/lib/x86_64-linux-gnu; P=$OUT/r32; ID=gfx-r32-test
rm -rf "$OUT"; mkdir -p "$P/$ID/lib" "$P/$ID/gst" "$P/libexec/gst-system" "$P/libexec/egl-external-platform.d" "$OUT/plugins" "$OUT/sys" "$OUT/nv" "$OUT/home"
OUT=$(cd "$OUT" && pwd); P=$OUT/r32
G=$(pkg-config --cflags --libs gstreamer-1.0 gstreamer-video-1.0 gstreamer-base-1.0)
ln -s $ID "$P/current"
ln -s $L/gstreamer-1.0/libgstcoreelements.so "$P/libexec/gst-system/"
cp "$HOSTROOT$L/gstreamer-1.0/libgstvideoparsersbad.so" $L/gstreamer-1.0/libgstrawparse.so "$P/$ID/gst/"
cp "$HOSTROOT$L/libx264.so.164" "$HOSTROOT$L"/libgstcodecparsers-1.0.so.0 "$P/$ID/lib/"
W="-O2 -Wall -Wextra"
gcc $W -Werror -DJNR_G3_ID="\"$ID\"" -DR32_PREFIX="\"$P\"" -DLOADER='"/lib64/ld-linux-x86-64.so.2"' -Wl,--disable-new-dtags,-rpath,"$P/current/lib" \
	"$D/jnr-hwenc.c" -o "$P/libexec/jnr-hwenc" -ldl
gcc -shared -fPIC $W -Wno-unused-parameter -DMOCK_LOG="\"$OUT/mock.log\"" -I"$HOSTROOT/usr/include" "$D/mock_r32_plugin.c" -o "$P/$ID/gst/libgstmockr32.so" \
	$G "$HOSTROOT$L/libx264.so.164" -lx265 -Wl,--no-undefined
gcc -shared -fPIC $W ${SAN:-} -DHELPER="\"$P/libexec/jnr-hwenc\"" -I"$NVINC" -I"$GAPS" "$D/gstjnrhwenc.c" -o "$OUT/plugins/libgstjnrhwenc.so" $G -Wl,--no-undefined
for t in '' TRANSFORM; do
	n=libnvbufsurface.so.1.0.0; [ -z "$t" ] || n=libnvbufsurftransform.so.1.0.0
	gcc -shared -fPIC $W -Wno-unused-parameter ${t:+-DTRANSFORM} -I"$NVINC" "$GAPS/mock_nvbufsurface.c" -o "$OUT/nv/$n"
done
gcc -shared -fPIC $W -Wno-unused-parameter -I"$NVINC" -I"$GAPS" "$GAPS/mock_nvmm_plugin.c" -o "$OUT/plugins/libgstmocknvmm.so" $G
gcc $W "$GAPS/d03/gst_run.c" -o "$OUT/gst_run" $G; gcc $W -Wno-unused-parameter "$D/host_test_app.c" -o "$OUT/app" $G
for p in coreelements videotestsrc videoconvertscale isomp4 matroska; do ln -s "$L/gstreamer-1.0/libgst$p.so" "$OUT/sys/"; done
ln -s "$P/$ID/gst/libgstvideoparsersbad.so" "$OUT/sys/"
export HOME="$OUT/home" GST_PLUGIN_PATH_1_0="$OUT/plugins" GST_PLUGIN_SYSTEM_PATH_1_0="$OUT/sys" GST_REGISTRY_1_0="$OUT/registry.bin" GST_REGISTRY_FORK=no
export LD_LIBRARY_PATH="$OUT/nv:$P/current/lib"
unset XDG_CACHE_HOME || true
FFL=$FFROOT$L:$FFROOT$L/pulseaudio:$FFROOT$L/blas:$FFROOT$L/lapack
ff() { LD_LIBRARY_PATH=$FFL "$FFROOT/usr/bin/$1" -v error "$@" 2>&1; }
fail=0
step() { n=$1; shift; if "$@" > "$OUT/$n.log" 2>&1; then echo "PASS $n"; else echo "FAIL $n: $(tail -n 2 "$OUT/$n.log" | cut -c1-300)"; fail=1; fi; }
R=$OUT/gst_run; A=$OUT/app; H=$P/libexec/jnr-hwenc
psnr() { # ENCODED CODEC SOURCE FORMAT W H FRAMES LIMIT: decode with ffmpeg, compare all frames
	LD_LIBRARY_PATH=$FFL "$FFROOT/usr/bin/ffmpeg" -y -v error -i "$1" -f rawvideo -pix_fmt "$4" "$1.raw" || return 1
	python3 -I - "$1.raw" "$3" "$7" "$8" "$4" "$5" "$6" <<'PY'
import math, sys
a, b = (open(x, 'rb').read() for x in sys.argv[1:3])
n, lim, fmt, w, h = int(sys.argv[3]), float(sys.argv[4]), sys.argv[5], int(sys.argv[6]), int(sys.argv[7])
r4 = lambda x: (x + 3) & ~3
planes = [(w, h), (w, h // 2)] if fmt == 'nv12' else [(w, h), (w // 2, h // 2), (w // 2, h // 2)]
tight = sum(x * y for x, y in planes); padded = sum(r4(x) * y for x, y in planes)
if len(a) != n * tight or len(b) != n * padded: sys.exit('sizes %d %d, expected %d frames' % (len(a), len(b), n))
worst = 99.0
for f in range(n):
    i, j, e = f * tight, f * padded, 0
    for pw, ph in planes:
        for y in range(ph):
            e += sum((p - q) ** 2 for p, q in zip(a[i:i + pw], b[j:j + pw])); i += pw; j += r4(pw)
    worst = min(worst, 99.0 if not e else 10 * math.log10(255 * 255 * tight / e))
print('worst frame %.2f dB (limit %s)' % (worst, lim)); sys.exit(worst < lim)
PY
}
probe() { # FILE FIELD=VALUE...
	f=$1; shift; o=$(LD_LIBRARY_PATH=$FFL "$FFROOT/usr/bin/ffprobe" -v error -count_frames -select_streams v:0 -show_streams "$f"); echo "$o"
	for x in "$@"; do echo "$o" | grep -qx "$x" || { echo "missing $x"; return 1; }; done
}
logged() { echo "$1"; tail -n 60 "$OUT/mock.log"; grep -q -- "$1" "$OUT/mock.log"; }

step names sh -c "$R --rank nvv4l2h264enc | grep -q plugin=jnrhwenc && $R --rank nvv4l2h265enc | grep -q plugin=jnrhwenc && $R --rank jnrh264enc && $R --rank jnrh265enc"
# the program alone: a plain stream, without --framed
$R "videotestsrc num-buffers=10 ! video/x-raw,format=I420,width=320,height=240,framerate=30/1 ! filesink location=$OUT/a.i420" > /dev/null
step plain_stream sh -c "$H --codec h264 --width 320 --height 240 --fps 30 --bitrate 2000000 < $OUT/a.i420 > $OUT/plain.264"
step plain_stream_ok probe "$OUT/plain.264" width=320 height=240 nb_read_frames=10
# rows without padding at a width that is no multiple of 8
for f in I420:yuv420p:i420 NV12:nv12:nv12; do
	g=${f%%:*}; q=${f#*:}; h=${q#*:}; q=${q%:*}
	"$R" "videotestsrc num-buffers=5 pattern=ball ! video/x-raw,format=$g,width=350,height=286,framerate=30/1 ! filesink location=$OUT/$h.pad" > /dev/null
	python3 -I - "$OUT/$h.pad" "$OUT/$h.tight" "$g" <<'PY'
import sys
d = open(sys.argv[1], 'rb').read(); o = open(sys.argv[2], 'wb'); i = 0
planes = [(352, 350, 286)] + ([(352, 350, 143)] if sys.argv[3] == 'NV12' else [(176, 175, 143)] * 2)
while i < len(d):
    for s, w, n in planes:
        for y in range(n): o.write(d[i:i + w]); i += s
PY
	step "plain_tight_$h" sh -c "$H --codec h264 --format $h --width 350 --height 286 --fps 30 --bitrate 6000000 < $OUT/$h.tight > $OUT/$h.264"
	step "plain_tight_${h}_psnr" psnr "$OUT/$h.264" h264 "$OUT/$h.pad" "$q" 350 286 5 30
done
step plain_pipeline_text grep -qF 'JNR_HWENC_PIPELINE=fdsrc fd=0 ! rawvideoparse format=i420 width=320 height=240 framerate=30/1 ! nvvidconv ! video/x-raw(memory:NVMM),format=I420 ! nvv4l2h264enc bitrate=2000000 insert-sps-pps=true ! h264parse ! fdsink' "$OUT/plain_stream.log"
step bad_profile sh -c "$H --codec h265 --width 320 --height 240 --fps 30 --profile high < /dev/null; test \$? = 64"
# elements: both codecs and formats, sizes with and without row padding, every property
for c in h264 h265; do for f in I420 NV12; do for wh in 640x480 350x286; do
	w=${wh%x*}; h=${wh#*x}; n=${c}_${f}_$wh; q=$(echo $f | tr IN in | tr CV cv); [ $f = NV12 ] && q=nv12 || q=yuv420p
	step "$n" $R "videotestsrc num-buffers=20 pattern=ball ! video/x-raw,format=$f,width=$w,height=$h,framerate=30/1 ! tee name=t t. ! queue ! filesink location=$OUT/$n.src \
		t. ! queue ! nvv4l2${c}enc bitrate=6000000 ! ${c}parse ! filesink location=$OUT/$n.$c"
	step "${n}_psnr" psnr "$OUT/$n.$c" $c "$OUT/$n.src" $q "$w" "$h" 20 30
done; done; done
step nvmm $R "videotestsrc num-buffers=20 pattern=ball ! video/x-raw,format=NV12,width=640,height=480,framerate=30/1 ! tee name=t t. ! queue ! filesink location=$OUT/nvmm.src \
	t. ! queue ! mocknvup ! video/x-raw(memory:NVMM),format=NV12 ! nvv4l2h264enc bitrate=6000000 ! h264parse ! filesink location=$OUT/nvmm.264"
step nvmm_psnr psnr "$OUT/nvmm.264" h264 "$OUT/nvmm.src" nv12 640 480 20 30
step nvmm_r32_refused sh -c "JNR_GFX_GENERATION=r32.7.6 $R 'videotestsrc num-buffers=5 ! mocknvup ! nvv4l2h264enc ! fakesink'; test \$? = 1"
step properties $R "videotestsrc num-buffers=5 ! video/x-raw,width=320,height=240,framerate=30000/1001 ! nvv4l2h264enc bitrate=1500000 iframeinterval=15 idrinterval=45 profile=4 \
	control-rate=0 peak-bitrate=3000000 preset-level=3 vbv-size=100000 EnableTwopassCBR=true maxperf-enable=true insert-sps-pps=true ! h264parse ! filesink location=$OUT/prop.264"
step properties_seen logged 'h264 320x240 .* fps=30000/1001 bitrate=1500000 iframeinterval=15 idrinterval=45 profile=4 control-rate=0 peak=3000000 preset=3 vbv=100000 two=1 max=1 headers=1'
for x in baseline:0 main:2 high:4; do
	step "profile_${x%:*}" $R "videotestsrc num-buffers=5 ! video/x-raw,width=320,height=240,framerate=30/1 ! nvv4l2h264enc profile=${x#*:} ! video/x-h264,profile=${x%:*} ! filesink location=$OUT/p.264"
	step "profile_${x%:*}_seen" logged "profile=${x#*:} "
done
step profile_high_stream probe "$OUT/p.264" profile=High
step no_framerate $R "videotestsrc num-buffers=5 ! video/x-raw,width=320,height=240,framerate=0/1 ! nvv4l2h264enc ! fakesink"
step mp4 $R "videotestsrc num-buffers=60 ! video/x-raw,width=1280,height=720,framerate=30/1 ! nvv4l2h264enc bitrate=8000000 iframeinterval=15 ! h264parse ! qtmux ! filesink location=$OUT/v.mp4"
step mp4_ok probe "$OUT/v.mp4" width=1280 nb_read_frames=60 r_frame_rate=30/1
step mkv_h265 $R "videotestsrc num-buffers=60 ! video/x-raw,width=1280,height=720,framerate=30/1 ! nvv4l2h265enc ! h265parse ! matroskamux ! filesink location=$OUT/v.mkv"
step mkv_ok probe "$OUT/v.mkv" codec_name=hevc nb_read_frames=60
# behaviour while it runs
V='video/x-raw,format=I420,width=640,height=480,framerate=30/1'
step live $A live "videotestsrc num-buffers=120 is-live=true pattern=snow ! $V ! nvv4l2h264enc name=e bitrate=4000000 iframeinterval=1000 ! fakesink name=s"
step live_bitrate sh -c "cat $OUT/live.log; awk '{for(i=1;i<=NF;i++){split(\$i,a,\"=\");v[a[1]]=a[2]}} END{exit !(v[\"frames\"]==120 && v[\"rest\"]*3 < v[\"first60\"]*2 && v[\"bitrate\"]==200000)}' $OUT/live.log"
step live_idr sh -c "grep -q 'keys=0,5[0-9],' $OUT/live.log"
step pause $A pause "videotestsrc num-buffers=60 is-live=true ! $V ! nvv4l2h264enc name=e ! fakesink name=s"
# the live test source itself skips a frame around a pause: compare with the same pipeline without an encoder
"$A" pause "videotestsrc num-buffers=60 is-live=true ! $V ! identity name=e ! fakesink name=s" > "$OUT/pause.ref" 2>/dev/null
step pause_all sh -c "test \"\$(grep -o 'frames=[0-9]*' $OUT/pause.log)\" = \"\$(grep -o 'frames=[0-9]*' $OUT/pause.ref)\""
step stop $A stop "videotestsrc is-live=true ! $V ! nvv4l2h264enc name=e ! fakesink name=s"
step flush $A flush "videotestsrc num-buffers=90 ! $V ! nvv4l2h264enc name=e ! fakesink name=s sync=true"
step caps $A caps "videotestsrc num-buffers=60 is-live=true ! videoscale ! videoconvert ! capsfilter name=c caps=video/x-raw,format=I420,width=320,height=240 ! nvv4l2h264enc name=e ! fakesink name=s"
step caps_all grep -q 'frames=60 ' "$OUT/caps.log"
step caps_restart logged 'h264 640x480 NV12'
step killed $A kill "videotestsrc is-live=true ! $V ! nvv4l2h264enc name=e ! fakesink name=s"
step killed_text grep -q 'hardware encoder program .* ended by a signal' "$OUT/killed.log"
step hang $A hang "videotestsrc is-live=true ! $V ! nvv4l2h264enc name=e ! fakesink name=s"
# the program hangs when only the end of the stream is left: small frames all fit in the socket
step hang_at_end $A hang "videotestsrc num-buffers=14 is-live=true ! video/x-raw,format=I420,width=32,height=32,framerate=10/1 ! nvv4l2h264enc name=e ! fakesink name=s"
step two_at_once $R "videotestsrc num-buffers=60 ! $V ! tee name=t t. ! queue ! nvv4l2h264enc ! fakesink t. ! queue ! nvv4l2h265enc ! fakesink"
rm "$P/current"; ln -s other "$P/current"
step no_bundle sh -c "$R 'videotestsrc num-buffers=5 ! nvv4l2h264enc ! fakesink' | grep -q 'did not find the R32 driver bundle'"
rm "$P/current"; ln -s $ID "$P/current"
exit $fail
