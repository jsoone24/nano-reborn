#!/bin/sh
# SPDX-License-Identifier: MIT
# PC test: the nvarguscamerasrc bridge plugin and its helper's frame sink built natively for x86-64 with ARGUS_RUN
# pointing at mock_argus_run.py, plus the LD_AUDIT guard built for host paths. No NVIDIA code and no camera run.
# Usage: argus_host_test.sh OUTDIR
# GStreamer 1.24 comes from pkg-config. "python3 -m nano_reborn_sdk.hostgst OUTDIR" (from scripts/) runs this test with the
# packages pinned in manifests/host-gst.lock.json; JNR_GST_PLUGINS then names their plugin directory.
set -eu
OUT=${1:?usage: $0 OUTDIR}
D=$(cd "$(dirname "$0")" && pwd)
rm -rf "$OUT"; mkdir -p "$OUT/plugins" "$OUT/sys"
MOCK=$OUT/mock-argus-run
# ARGUS_RUN is an sh shim (as the real runner is sh) that hands its own inherited SigIgn/SigBlk to the
# python mock (python3 ignores SIGPIPE itself, so a python-side witness would be vacuous)
cp "$D/mock_argus_run.py" "$OUT/mock_argus_run.py"
cat > "$MOCK" << EOF
#!/bin/sh
MOCK_SIGIGN=\$(sed -n 's/^SigIgn:[[:space:]]*//p' /proc/\$\$/status) MOCK_SIGBLK=\$(sed -n 's/^SigBlk:[[:space:]]*//p' /proc/\$\$/status) exec python3 -I "$OUT/mock_argus_run.py" "\$@"
EOF
chmod 755 "$MOCK"
CF="-O2 -Wall -Wextra -Wno-unused-parameter -Werror -I$D/../../../camera_exif"
GST=$(pkg-config --cflags --libs gstreamer-1.0 gstreamer-base-1.0 gstreamer-video-1.0)
# the island frame sink; the bridge's FRAME_SINK_SO access() check points at it
FS=$OUT/plugins/libgstjnrfdsink.so
# shellcheck disable=SC2046,SC2086
gcc -shared -fPIC $CF "$D/jnrfdsink.c" -o "$FS" $(pkg-config --cflags --libs gstreamer-1.0 gstreamer-base-1.0) -Wl,--no-undefined
# shellcheck disable=SC2086
gcc -shared -fPIC $CF -DARGUS_RUN="\"$MOCK\"" -DFRAME_SINK_SO="\"$FS\"" "$D/gstjnrargus.c" -o "$OUT/plugins/libgstjnrargus.so" $GST -Wl,--no-undefined
mkdir -p "$OUT/mock-nvvidconv"
# shellcheck disable=SC2086
gcc -shared -fPIC $CF "$D/mock_nvvidconv.c" -o "$OUT/mock-nvvidconv/libgstmocknvvidconv.so" $GST
# shellcheck disable=SC2046
gcc -O2 -Wall "$D/gst_run.c" -o "$OUT/gst_run" $(pkg-config --cflags --libs gstreamer-1.0)
ln -s "${JNR_GST_PLUGINS:-$(pkg-config --variable=pluginsdir gstreamer-1.0)}/libgstcoreelements.so" "$OUT/sys/"
export GST_PLUGIN_PATH_1_0="$OUT/plugins" GST_PLUGIN_SYSTEM_PATH_1_0="$OUT/sys" GST_REGISTRY_1_0="$OUT/registry.bin" GST_REGISTRY_FORK=no
export MOCK_LOG="$OUT/mock.log"
R=$OUT/gst_run
fail=0 n=0
step() {
	s=$1; shift; n=$((n + 1))
	if "$@" > "$OUT/$s.log" 2>&1; then echo "STEP name=$s result=PASS"; else echo "STEP name=$s result=FAIL ($(tail -1 "$OUT/$s.log"))"; fail=$((fail + 1)); fi
}
frames() { # FILE N SIZE: N frames of the mock pattern
	python3 -I - "$@" << 'PY'
import sys
d, n, size = open(sys.argv[1], 'rb').read(), int(sys.argv[2]), int(sys.argv[3])
base = bytes(range(251)) * (size // 251 + 2)
exp = b''.join(base[(k * 7) % 251:(k * 7) % 251 + size] for k in range(n))
sys.exit(0 if d == exp else 'got %d bytes, expected %d; equal=%s' % (len(d), len(exp), d == exp))
PY
}
step rank_bin sh -c "$R --rank nvarguscamerasrc | grep -q 'rank=0 plugin=jnrargus'"
step rank_raw sh -c "$R --rank jnrargussrc | grep -q 'rank=0 plugin=jnrargus'"
step stock_props sh -c "$R --props nvarguscamerasrc > $OUT/props.txt && for p in sensor-id sensor-mode wbmode saturation \
	exposurecompensation aelock awblock tnr-mode tnr-strength ee-mode ee-strength aeantibanding exposuretimerange gainrange \
	ispdigitalgainrange timeout silent num-buffers; do grep -qx \"\$p\" $OUT/props.txt || { echo missing \$p; exit 1; }; done"
# raw I420 640x480: 5 exact frames, helper stdout ("GST_ARGUS:") kept out of the frame stream
step raw_i420 "$R" "nvarguscamerasrc num-buffers=5 ! video/x-raw,format=I420,width=640,height=480,framerate=30/1 ! filesink location=$OUT/i420.raw"
step raw_i420_bytes frames "$OUT/i420.raw" 5 460800
step raw_i420_cmd sh -c "grep -v ^EXIT $MOCK_LOG | tail -1 | grep -qF 'num-buffers=5 ! video/x-raw(memory:NVMM),format=NV12,width=640,height=480,framerate=30/1 ! nvvidconv ! video/x-raw,format=I420,width=640,height=480 ! jnrfdsink fd=3 sync=false capture-data=true'"
# the capture data of each frame is on its buffer; data that is no struct jnr_capture ends the stream with an error
# shellcheck disable=SC2086
gcc $CF "$D/../../../camera_exif/test/camera_test.c" -o "$OUT/camera_test" $GST
step capture_data sh -c "$OUT/camera_test 'nvarguscamerasrc num-buffers=4 ! video/x-raw,width=64,height=48 ! fakesink name=s' > $OUT/cd.txt; \
	[ \$? = 0 ] && [ \"\$(sed -n 's/^FRAME sensor=\([0-9]*\) exposure=\([0-9]*\) iso=\([0-9]*\) analog=2.000 isp=1.000 lux=50.0 wall=1 camera=mock\$/\1,\2,\3/p' $OUT/cd.txt | tr '\n' ' ')\" = \
	'1000,1000000,100 1001,2000000,101 1002,3000000,102 1003,4000000,103 ' ]"
step capture_data_bad sh -c "MOCK_BAD_DATA=1 $R 'nvarguscamerasrc num-buffers=9 ! video/x-raw,width=64,height=48 ! fakesink' | grep -q 'helper ended after 2 frames'"
# no caps: the stock default 1920x1080 30 fps NV12
step default_caps "$R" "nvarguscamerasrc num-buffers=2 ! filesink location=$OUT/nv12.raw"
step default_caps_cmd sh -c "grep -v ^EXIT $MOCK_LOG | tail -1 | grep -qF 'format=NV12,width=1920,height=1080,framerate=30/1 ! nvvidconv ! video/x-raw,format=NV12,width=1920,height=1080'"
step default_caps_bytes frames "$OUT/nv12.raw" 2 3110400
step bgrx "$R" "nvarguscamerasrc num-buffers=3 ! video/x-raw,format=BGRx,width=320,height=240 ! filesink location=$OUT/bgrx.raw"
step bgrx_bytes frames "$OUT/bgrx.raw" 3 307200
# stock properties: only non-default values reach the helper; a malformed range is dropped, never passed on
step props_pass "$R" "nvarguscamerasrc sensor-id=1 sensor-mode=2 wbmode=0 aelock=true saturation=1.5 exposuretimerange=\"34000 358733000\" gainrange=\"1 ! fakesink\" num-buffers=1 ! video/x-raw,width=64,height=48 ! fakesink"
step props_cmd sh -c "grep -v ^EXIT $MOCK_LOG | tail -1 | grep -qF 'sensor-id=1 sensor-mode=2 wbmode=0 saturation=1.5 aelock=true exposuretimerange=\"34000 358733000\" num-buffers=1 !' && ! grep -v ^EXIT $MOCK_LOG | tail -1 | grep -q gainrange"
# stock NVMM pipeline shape: the bin inserts the edition nvvidconv (here mock_nvvidconv.c) and keeps the size
step nvmm_caps env GST_PLUGIN_PATH_1_0="$OUT/plugins:$OUT/mock-nvvidconv" "$R" \
	"nvarguscamerasrc num-buffers=4 ! video/x-raw(memory:NVMM),width=640,height=480,framerate=30/1 ! fakesink"
step nvmm_cmd sh -c "grep -v ^EXIT $MOCK_LOG | tail -1 | grep -qF 'format=NV12,width=640,height=480,framerate=30/1 ! nvvidconv ! video/x-raw,format=NV12,width=640,height=480'"
rm -f "$OUT/registry.bin"
step nvmm_without_nvvidconv sh -c "$R \"nvarguscamerasrc num-buffers=1 ! video/x-raw(memory:NVMM),width=64,height=48 ! fakesink\" | grep -q \"memory:NVMM output needs the edition's nvvidconv\""
# helper failure (no daemon): an element error naming nvargus-daemon, not a silent EOS
step helper_fail sh -c "MOCK_FAIL=1 $R 'nvarguscamerasrc ! fakesink' | grep -q 'nvargus-daemon'"
# a helper that lives and sends nothing more: an element error after T_DATA_MS (2 s here), not an endless wait
mkdir -p "$OUT/plugins-limit"
# shellcheck disable=SC2086
gcc -shared -fPIC $CF -DT_DATA_MS=2000 -DARGUS_RUN="\"$MOCK\"" -DFRAME_SINK_SO="\"$FS\"" "$D/gstjnrargus.c" -o "$OUT/plugins-limit/libgstjnrargus.so" $GST -Wl,--no-undefined
step no_data_limit sh -c "t0=\$(date +%s); o=\$(MOCK_SILENT=5 GST_PLUGIN_PATH_1_0=$OUT/plugins-limit GST_REGISTRY_1_0=$OUT/registry-limit.bin $R \
	'nvarguscamerasrc ! video/x-raw,width=64,height=48 ! fakesink' 2>&1); rc=\$?; t1=\$(date +%s); [ \$rc = 1 ] && [ \$((t1 - t0)) -le 8 ] && \
	printf '%s\n' \"\$o\" | grep -q 'no data for 2 seconds. The stream has ended after 5 frames'"
# live stop: no num-buffers, the pipeline is stopped after 2 s; the helper gets SIGINT and exits within the grace time
step live_stop sh -c "t0=\$(date +%s); $R --timeout 2 'nvarguscamerasrc ! video/x-raw,width=64,height=48 ! fakesink'; rc=\$?; t1=\$(date +%s); \
	[ \$rc = 3 ] && [ \$((t1 - t0)) -le 6 ] && tail -1 $MOCK_LOG | grep -q '^EXIT 0 SIGINT'"
# start and stop of the helper (wd_teardown_host.py): it runs in its own session/process group with SIGINT at SIG_DFL, an
# empty mask and PIPE/TERM/HUP ignored; helper_stop sends no signal before the first byte (it closes the read end), at most
# one SIGINT (none if SigCgt shows the watch consumed), then closes the read end at T_EOS, then SIGKILL. An orphaned
# helper ends by jnrfdsink's EOS; a stalled EOS ends by the sink's 1 s fallback ERROR (0x100).
WD=$D/wd_teardown_host.py
# LD_PRELOAD for the client only (it unsets itself before the helper is spawned), see wd_preload.c
gcc -shared -fPIC $CF "$D/wd_preload.c" -o "$OUT/wd_preload.so" -ldl
export WD_PRELOAD="$OUT/wd_preload.so"
step wd_pg_sigint_helper_one_sigint python3 -I "$WD" pg "$R" "$OUT/wd-pg.mock"
step wd_client_sig_ign_helper_default python3 -I "$WD" ign "$R" "$OUT/wd-ign.mock"
step wd_client_sigint_blocked_helper_unblocked python3 -I "$WD" block "$R" "$OUT/wd-block.mock"
step wd_helper_dispositions_pipe_term_hup_ignored_int_default python3 -I "$WD" disp "$R" "$OUT/wd-disp.mock"
step wd_prestream_stop_no_signal_eos_0x0 python3 -I "$WD" prestream "$R" "$OUT/wd-prestream.mock"
step wd_cclient_orphan_eos_0x0 python3 -I "$WD" cclient "$R" "$OUT/wd-cclient.mock"
step wd_forkkill_orphan_eos_0x0 python3 -I "$WD" forkkill "$R" "$OUT/wd-forkkill.mock"
step wd_external_sigint_consumed_no_second python3 -I "$WD" extint "$R" "$OUT/wd-extint.mock"
step wd_cgroup_sigterm_handler_client_0x0 python3 -I "$WD" termh "$R" "$OUT/wd-termh.mock"
step wd_cgroup_sigterm_default_client_orphan_eos_0x0 python3 -I "$WD" termd "$R" "$OUT/wd-termd.mock"
step wd_eos_deadline_monotonic_while_writing python3 -I "$WD" deadline "$R" "$OUT/wd-deadline.mock"
step wd_eos_stall_epipe_rung_0x100 python3 -I "$WD" eosstall "$R" "$OUT/wd-eosstall.mock"
step wd_eos_stall_silent_sigkill_rung python3 -I "$WD" silent "$R" "$OUT/wd-silent.mock"
step wd_prestream_silent_sigkill_t_pre python3 -I "$WD" presilent "$R" "$OUT/wd-presilent.mock"
step wd_crash_sigsegv_orphan_eos_0x0 python3 -I "$WD" crash "$R" "$OUT/wd-crash.mock"
step wd_sigcgt_unreadable_one_sigint python3 -I "$WD" sigcgtna "$R" "$OUT/wd-sigcgtna.mock"
step wd_probe_unread_bytes_streaming python3 -I "$WD" probe "$R" "$OUT/wd-probe.mock"
step wd_orphan_never_writes_alive_10s python3 -I "$WD" orphansilent "$R" "$OUT/wd-orphansilent.mock"
# s9: a systemd user unit (sh > LOG 2>&1, cgroup SIGTERM); its negative control runs a bridge built with -DFRAME_SINK=fdsink
mkdir -p "$OUT/plugins-fdsink" "$OUT/plugins-nosink"
# shellcheck disable=SC2086
gcc -shared -fPIC $CF -DARGUS_RUN="\"$MOCK\"" -DFRAME_SINK='"fdsink"' "$D/gstjnrargus.c" -o "$OUT/plugins-fdsink/libgstjnrargus.so" $GST -Wl,--no-undefined
# shellcheck disable=SC2086
gcc -shared -fPIC $CF -DARGUS_RUN="\"$MOCK\"" -DFRAME_SINK_SO="\"$OUT/no-such-sink.so\"" "$D/gstjnrargus.c" -o "$OUT/plugins-nosink/libgstjnrargus.so" $GST -Wl,--no-undefined
step s9_termd_no_error_lines python3 -I "$WD" s9 "$R" "$OUT/wd-s9.mock"
step s9_negative_control_fdsink env GST_PLUGIN_PATH_1_0="$OUT/plugins-fdsink" GST_REGISTRY_1_0="$OUT/registry-fdsink.bin" \
	python3 -I "$WD" s9ctl "$R" "$OUT/wd-s9ctl.mock"
line_once() { # N: a line the helper prints on stdout (MOCK_LINE) reaches the live client exactly once: mid-stream, on
	# the EOF path (num-buffers) and on the SIGINT path (helper_stop), each N times
	i=0
	while [ "$i" -lt "$1" ]; do
		i=$((i + 1))
		for v in mid exit sigint; do
			if [ "$v" = sigint ]; then
				o=$(MOCK_LINE=$v "$R" --timeout 1 'nvarguscamerasrc ! video/x-raw,width=64,height=48 ! fakesink' 2>&1) && rc=0 || rc=$?
				want=3
			else
				o=$(MOCK_LINE=$v "$R" 'nvarguscamerasrc num-buffers=10 ! video/x-raw,width=64,height=48 ! fakesink' 2>&1) && rc=0 || rc=$?
				want=0
			fi
			c=$(printf '%s\n' "$o" | grep -c '^HELPER_LINE ') || true
			if [ "$rc" != "$want" ] || [ "$c" != 1 ]; then
				echo "run $i $v: rc=$rc (want $want) helper lines=$c (want 1)"
				return 1
			fi
		done
	done
	echo "helper_line_live_once n=$1 x (mid, exit, sigint): exactly one each"
}
L=${JNR_ARGUS_TEST_LOOPS:-1}
step helper_line_live_once line_once "$L"
step real_error_forwarded sh -c "o=\$(MOCK_FAIL=1 $R 'nvarguscamerasrc ! fakesink' 2>&1); [ \$? = 1 ] && printf '%s\n' \"\$o\" | grep -q 'GST_ARGUS: mock failure (no daemon)' && printf '%s\n' \"\$o\" | grep -q 'nvargus-daemon'"
step missing_sink_plugin_start_error sh -c "GST_PLUGIN_PATH_1_0=$OUT/plugins-nosink GST_REGISTRY_1_0=$OUT/registry-nosink.bin $R 'nvarguscamerasrc ! fakesink' | grep -q 'frame sink plugin $OUT/no-such-sink.so missing'"
# --no-fault: a helper that crashes dies by SIGSEGV, fd 3 reaches EOF and the client gets "Argus island helper died
# (signal 11)" within 1 s of the crash. The negative control (-DHELPER_NO_FAULT=0) models gst-launch's fault handler, which
# keeps spinning with fd 3 open: no error, the client times out.
mkdir -p "$OUT/plugins-fault"
# shellcheck disable=SC2086
gcc -shared -fPIC $CF -DARGUS_RUN="\"$MOCK\"" -DFRAME_SINK_SO="\"$FS\"" -DHELPER_NO_FAULT=0 "$D/gstjnrargus.c" -o "$OUT/plugins-fault/libgstjnrargus.so" $GST -Wl,--no-undefined
segv_check() { # nofault|control [PLUGIN_DIR]: MOCK_SEGV=20 through gst_run --timeout 4
	python3 -I - "$1" "$R" "$MOCK_LOG.sig" "${2:-}" "$OUT" << 'PY'
import os, re, subprocess, sys, time
mode, run, sig, pdir, out = sys.argv[1:6]
env = {**os.environ, 'MOCK_SEGV': '20'}
if pdir:
    env.update(GST_PLUGIN_PATH_1_0=pdir, GST_REGISTRY_1_0=out + '/registry-' + mode + '.bin')
n0 = len(open(sig).read().splitlines()) if os.path.exists(sig) else 0
t0 = time.time()
p = subprocess.run([run, '--timeout', '4', 'nvarguscamerasrc ! video/x-raw,width=64,height=48 ! fakesink'],
                   env=env, capture_output=True, text=True, timeout=60)
t1 = time.time()
o = p.stdout + p.stderr
lines = open(sig).read().splitlines()[n0:]
sv = [l for l in lines if l.startswith('SEGV ')]
ts = float(re.search(r't=([\d.]+)', sv[0]).group(1)) if sv else None
died = 'Argus island helper died (signal 11)' in o
spin = 'Spinning.' in o
rec = 'mode=%s rc=%s segv=%s client_after_crash=%s total=%.2f died=%s spinning=%s' % (
    mode, p.returncode, sv, '-' if ts is None else '%.2f' % (t1 - ts), t1 - t0, died, spin)
print(rec)
if mode == 'nofault':
    ok = p.returncode == 1 and sv == [sv[0]] and 'nofault=1' in sv[0] and died and not spin and t1 - ts <= 1.0
else:
    ok = p.returncode == 3 and len(sv) == 1 and 'nofault=0' in sv[0] and spin and not died and 'ERROR' not in p.stdout
sys.exit(0 if ok else 'FAIL ' + rec)
PY
}
step helper_argv_no_fault sh -c "$R 'nvarguscamerasrc num-buffers=1 ! fakesink' > /dev/null && grep -v ^EXIT $MOCK_LOG | tail -1 | grep -q '^gst-launch-1.0 -q -e --no-fault nvarguscamerasrc sensor-id=0 '"
step helper_sigsegv_died_error_within_1s segv_check nofault
step helper_sigsegv_negative_control_spins segv_check control "$OUT/plugins-fault"
for s in wd_cclient_orphan_eos_0x0 wd_forkkill_orphan_eos_0x0 wd_cgroup_sigterm_default_client_orphan_eos_0x0 \
	wd_crash_sigsegv_orphan_eos_0x0 wd_orphan_never_writes_alive_10s s9_termd_no_error_lines s9_negative_control_fdsink; do
	grep '^RECORD ' "$OUT/$s.log" || true # measured orphan values on stdout
done
# JNR_ARGUS_TEST_LOOPS=N > 1 repeats each orphan case N times (and the helper line cases above); every run must pass; LOOP
# lines give the status and ERROR-line distributions
wd_loop() { # MODE N
	: > "$OUT/loop-$1.txt"
	k=0 nbad=0
	while [ "$k" -lt "$2" ]; do
		k=$((k + 1))
		python3 -I "$WD" "$1" "$R" "$OUT/wd-loop-$1.mock" > "$OUT/loop-$1-cur.log" 2>&1 || { nbad=$((nbad + 1)); cat "$OUT/loop-$1-cur.log" >> "$OUT/loop-$1-fail.log"; }
		grep '^RECORD ' "$OUT/loop-$1-cur.log" >> "$OUT/loop-$1.txt" || true
	done
	echo "loop $1 n=$2 failed=$nbad"
	[ "$nbad" = 0 ]
}
if [ "$L" -gt 1 ]; then
	for m in cclient forkkill termd crash s9; do
		n0=$n
		step "loop_${m}_x$L" wd_loop "$m" "$L"
		n=$n0 # the loops do not count as steps
		echo "LOOP $m n=$L $(sed -n 's/.* helper_status=\([^ ]*\) .* err_lines=\([0-9]*\) tail=\([A-Za-z]*\).*/status=\1 err_lines=\2 tail=\3/p' "$OUT/loop-$m.txt" | sort | uniq -c | tr -s ' ' | tr '\n' ';')"
	done
fi
# a missing runner is still the explicit start error (env would make it exit 127, "0 frames")
mkdir -p "$OUT/plugins-norun"
# shellcheck disable=SC2086
gcc -shared -fPIC $CF -DARGUS_RUN="\"$OUT/no-such-runner\"" -DFRAME_SINK_SO="\"$FS\"" "$D/gstjnrargus.c" -o "$OUT/plugins-norun/libgstjnrargus.so" $GST -Wl,--no-undefined
step wd_missing_runner_start_error sh -c "GST_PLUGIN_PATH_1_0=$OUT/plugins-norun GST_REGISTRY_1_0=$OUT/registry-norun.bin $R 'nvarguscamerasrc ! fakesink' | grep -q 'cannot start the Argus island helper $OUT/no-such-runner'"
# a missing HELPER_ENV is a spawn error naming it; an env that exits 125 (no --ignore-signal) is named
mkdir -p "$OUT/plugins-noenv" "$OUT/plugins-env125"
printf '#!/bin/sh\nexit 125\n' > "$OUT/env125"; chmod 755 "$OUT/env125"
# shellcheck disable=SC2086
gcc -shared -fPIC $CF -DARGUS_RUN="\"$MOCK\"" -DHELPER_ENV="\"$OUT/no-such-env\"" -DFRAME_SINK_SO="\"$FS\"" "$D/gstjnrargus.c" -o "$OUT/plugins-noenv/libgstjnrargus.so" $GST -Wl,--no-undefined
# shellcheck disable=SC2086
gcc -shared -fPIC $CF -DARGUS_RUN="\"$MOCK\"" -DHELPER_ENV="\"$OUT/env125\"" -DFRAME_SINK_SO="\"$FS\"" "$D/gstjnrargus.c" -o "$OUT/plugins-env125/libgstjnrargus.so" $GST -Wl,--no-undefined
step wd_missing_env_spawn_error sh -c "GST_PLUGIN_PATH_1_0=$OUT/plugins-noenv GST_REGISTRY_1_0=$OUT/registry-noenv.bin $R 'nvarguscamerasrc ! fakesink' | grep -q 'cannot spawn $OUT/no-such-env for the Argus island helper'"
step wd_env_exit125_named sh -c "GST_PLUGIN_PATH_1_0=$OUT/plugins-env125 GST_REGISTRY_1_0=$OUT/registry-env125.bin $R 'nvarguscamerasrc ! fakesink' | grep -q 'exit 125-127: the helper did not start'"
# jnrfdsink itself, in a real GStreamer pipeline (the mock helper above only models it): it writes the stream unchanged, and
# a reader that goes away ends the pipeline with EOS (gst_run 0). The negative control is fdsink: ERROR (gst_run 1).
sink_epipe() { # SINK: read 1 MiB of an endless stream, then close the pipe
	python3 -I - "$1" "$R" << 'PY'
import os, signal, subprocess, sys
r, w = os.pipe()
signal.signal(signal.SIGPIPE, signal.SIG_IGN)
p = subprocess.Popen([sys.argv[2], '--timeout', '20', 'fakesrc sizetype=fixed sizemax=65536 filltype=zero ! %s fd=%d sync=false' % (sys.argv[1], w)],
                     pass_fds=(w,), restore_signals=False, stdout=subprocess.PIPE, text=True)
os.close(w)
n = 0
while n < 1 << 20:
    n += len(os.read(r, 65536))
os.close(r)
out = p.communicate(timeout=30)[0]
print('rc=%d %s' % (p.returncode, out.strip()))
sys.exit(p.returncode)
PY
}
sink_control() { sink_epipe fdsink | grep -q "^rc=1 ERROR Could not write to resource"; }
step jnrfdsink_bytes sh -c "$R 'filesrc location=$OUT/i420.raw ! jnrfdsink fd=9 sync=false' 9> $OUT/sink.raw && cmp $OUT/i420.raw $OUT/sink.raw"
step jnrfdsink_reader_gone_eos sink_epipe jnrfdsink
step jnrfdsink_negative_control_fdsink sink_control
# ---- LD_AUDIT guard (host paths): island/R32 prefixes are test directories
G=$OUT/guard; mkdir -p "$G/opt/island/lib" "$G/opt/r32/lib" "$G/opt/r36/lib" "$G/usr/tegra-egl"
# shellcheck disable=SC2086
gcc -shared -fPIC $CF -DISLAND="\"$G/opt/island/\"" -DR32="\"$G/opt/r32/\"" -DOPT_ROOT="\"$G/opt/\"" -DTEGRA_EGL="\"$G/usr/tegra-egl/libEGL_nvidia.so.0\"" \
	"$D/jnr-argus-guard.c" -o "$G/opt/island/lib/jnr-argus-guard.so"
gcc -O2 -Wall "$D/guard_probe.c" -o "$G/probe" -ldl
echo 'int jnr_fake(void) { return 1; }' > "$G/fake.c"
for d in opt/r32/lib opt/r36/lib usr/tegra-egl; do gcc -shared -fPIC "$G/fake.c" -o "$G/$d/libnvrm_fake.so"; done
cp "$G/usr/tegra-egl/libnvrm_fake.so" "$G/usr/tegra-egl/libEGL_nvidia.so.0"
cp "$G/opt/r36/lib/libnvrm_fake.so" "$G/opt/r36/lib/libplain.so"
mkdir -p "$G/usr/lib"; cp "$G/opt/r36/lib/libnvrm_fake.so" "$G/usr/lib/libnvidia-fake.so"
GA="LD_AUDIT=$G/opt/island/lib/jnr-argus-guard.so"
step guard_search_skips_r36 sh -c "env $GA LD_LIBRARY_PATH=$G/opt/r36/lib:$G/opt/r32/lib $G/probe libnvrm_fake.so | grep -qx 'LOADED $G/opt/r32/lib/libnvrm_fake.so'"
step guard_control_no_audit sh -c "env LD_LIBRARY_PATH=$G/opt/r36/lib:$G/opt/r32/lib $G/probe libnvrm_fake.so | grep -qx 'LOADED $G/opt/r36/lib/libnvrm_fake.so'"
step guard_absolute_r36_exits_97 sh -c "env $GA $G/probe $G/opt/r36/lib/libnvrm_fake.so 2> $G/err; [ \$? = 97 ] && grep -q 'JNR_ARGUS_GUARD=forbidden $G/opt/r36/lib/libnvrm_fake.so' $G/err"
step guard_opt_non_nvidia_refused sh -c "env $GA $G/probe $G/opt/r36/lib/libplain.so 2> /dev/null; [ \$? = 97 ]"
step guard_tegra_egl_allowed sh -c "env $GA $G/probe $G/usr/tegra-egl/libEGL_nvidia.so.0 | grep -q LOADED"
step guard_nvidia_outside_refused sh -c "env $GA $G/probe $G/usr/lib/libnvidia-fake.so 2> /dev/null; [ \$? = 97 ]"
echo "argus_host_test: steps=$n failed=$fail"
[ "$fail" = 0 ]
