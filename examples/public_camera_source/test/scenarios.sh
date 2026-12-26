#!/bin/bash
# scenarios.sh OUT_DIR [QEMU...]: run the plugin of OUT_DIR against the dummy service; one line per check
O=$1; shift; RUN=("$@"); H=$(cd "$(dirname "$0")" && pwd)
PD=${PD:-$(pkg-config --variable=pluginsdir gstreamer-1.0)}
export GST_REGISTRY_1_0=$O/registry.bin GST_REGISTRY_FORK=no GST_PLUGIN_SYSTEM_PATH_1_0=$O/plugins GST_PLUGIN_PATH_1_0=
ln -sf "$PD/libgstcoreelements.so" "$O/plugins/"
P='nvarguscamerasrc ! video/x-raw(memory:NVMM),width=1920,height=1080,format=NV12,framerate=30/1 ! fakesink sync=false'
fail=0
service() { setsid python3 -I "$H/mock_service.py" "$O/argus_socket" "$@" > "$O/service.log" 2>&1 & SP=$!; for _ in $(seq 100); do grep -q ready "$O/service.log" 2>/dev/null && break; sleep 0.05; done; }
stop() { kill -9 $SP 2>/dev/null; wait $SP 2>/dev/null; rm -f "$O/argus_socket" "$O/service.log"; }
run() { timeout -k 1 75 "${RUN[@]}" "$O/run_pipeline" "$@" > "$O/$N.log" 2>&1; rc=$?; }
check() { if eval "$2"; then echo "PASS $N: $1"; else echo "FAIL $N: $1"; fail=$((fail + 1)); fi; grep -c 'AddressSanitizer:' $O/$N.log | sed -n '/^0/!s/^/     ASAN reports: /p'; ! grep -q '^META.*FAIL' $O/$N.log || { echo "FAIL $N: capture data"; fail=$((fail + 1)); }; sed -n 's/^\(RESULT\|STOPPED\|META\)/     \1/p' "$O/$N.log"; [ $rc -lt 124 ] || echo "     killed by the test after 75 s"; }
N=normal; service; run "${P/nvarguscamerasrc/nvarguscamerasrc num-buffers=20}" 20
check 'EOS, exit 0, session destroyed' '[ $rc = 0 ] && grep -q "session destroyed" $O/$N.log && grep -q "provider destroyed" $O/$N.log'; stop
N=timeout_property; service; run "${P/nvarguscamerasrc/nvarguscamerasrc timeout=2}" 20
check 'EOS after the set duration' '[ $rc = 0 ]'; stop
N=twice; service; run "${P/nvarguscamerasrc/nvarguscamerasrc num-buffers=5}" 20 1
check 'the same element runs two times' '[ $rc = 0 ] && [ $(grep -c "RESULT eos" $O/$N.log) = 2 ]'; stop
N=no_service; rm -f "$O/argus_socket"; run "$P" 20
check 'ERROR when no service runs' '[ $rc = 1 ]'
N=service_dies; service --crash-after 1; run "$P" 20
check 'ERROR that names the service' '[ $rc = 1 ] && grep -q "RESULT error.*nvargus-daemon) stopped" $O/$N.log'; stop
export MOCK_AFTER_LOSS=block
N=service_dies_calls_block; service --crash-after 1; run "$P" 20
check 'ERROR and a stop, although every library call blocks' '[ $rc = 1 ] && grep -q STOPPED $O/$N.log'; stop
N=service_dies_timed; service --crash-after 1; run "${P/nvarguscamerasrc/nvarguscamerasrc timeout=30}" 20
check 'ERROR also with the timeout property' '[ $rc = 1 ] && grep -q STOPPED $O/$N.log'; stop
N=service_dies_two_cameras; service --crash-after 1; run "$P nvarguscamerasrc sensor-id=0 ! fakesink sync=false" 20
check 'ERROR with two sources in one program' '[ $rc = 1 ] && grep -q STOPPED $O/$N.log'; stop
N=service_dies_in_start; service --no-answer --crash-after 1; run "$P" 20
check 'ERROR when the service dies while a session starts' '[ $rc = 1 ] && grep -q STOPPED $O/$N.log'; stop
N=restart_after_loss; service --crash-after 1; run "$P" 20 1
check 'the second start in the same program gives an ERROR at once' '[ $rc = 1 ] && [ $(grep -c "RESULT error" $O/$N.log) = 2 ]'; stop
N=service_dies_long_wait; service --crash-after 1; MOCK_LONG_EVENTS=20 run "$P" 20
check 'ERROR at once; stop waits for the running event wait (3 s), not longer' '[ $rc = 1 ] && grep -Eq "RESULT error after [01]\." $O/$N.log && grep -Eq "STOPPED in [0-3]\." $O/$N.log'; stop
unset MOCK_AFTER_LOSS
N=service_silent; service; MOCK_IDLE_AFTER=10 run "$P" 20
check 'ERROR when frames stop and the service lives' '[ $rc = 1 ]'; stop
N=service_hangs_in_start; service --no-answer; run "$P" 6
check 'stop returns although a call never returns' '[ $rc = 3 ] && grep -q STOPPED $O/$N.log'; stop
N=service_hangs_no_frame; service --no-answer; run "$P" 40
check 'ERROR after 30 s without a first frame' '[ $rc = 1 ] && grep -q "RESULT error after 3[01].*no frame" $O/$N.log'; stop
N=two_programs; service --crash-on-overlap --first-frame-ms 700
( timeout 40 "${RUN[@]}" "$O/run_pipeline" "${P/nvarguscamerasrc/nvarguscamerasrc num-buffers=20}" 25 > "$O/other.log" 2>&1; echo $? > "$O/other.rc" ) &
OP=$!; run "${P/nvarguscamerasrc/nvarguscamerasrc num-buffers=20}" 25; wait $OP
check 'two programs start at one moment, the service lives, both get frames' '[ $rc = 0 ] && [ $(cat $O/other.rc) = 0 ] && ! grep -q overlap $O/service.log'
sed 's/^/     /' "$O/service.log"; stop
N=lock_holder_killed; service --first-frame-ms 5000
timeout -s KILL 1.5 "${RUN[@]}" "$O/run_pipeline" "$P" 20 > /dev/null 2>&1; stop; service; run "${P/nvarguscamerasrc/nvarguscamerasrc num-buffers=5}" 20
check 'a killed program leaves no lock behind' '[ $rc = 0 ] && ! grep -q "No start lock" $O/$N.log'; stop
echo "failed: $fail"
