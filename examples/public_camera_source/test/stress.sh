#!/bin/bash
# stress.sh OUT_DIR ROUNDS: life time of the frame data and the buffers at a stop, in a build with AddressSanitizer
O=$1; H=$(cd "$(dirname "$0")" && pwd); bad=0
export GST_REGISTRY_1_0=$O/registry.bin GST_REGISTRY_FORK=no GST_PLUGIN_SYSTEM_PATH_1_0=$O/plugins GST_PLUGIN_PATH_1_0= ASAN_OPTIONS=detect_leaks=0
ln -sf "$(pkg-config --variable=pluginsdir gstreamer-1.0)/libgstcoreelements.so" "$O/plugins/"
C='! video/x-raw(memory:NVMM),width=1920,height=1080,format=NV12,framerate=30/1 !'
t() { n=$1; shift; f=0; for i in $(seq $R); do
  setsid python3 -I "$H/mock_service.py" "$O/argus_socket" $SERVICE > "$O/s.log" 2>&1 & SP=$!; until grep -qs ready "$O/s.log"; do sleep 0.02; done
  timeout -k 1 60 "$O/run_pipeline" "$@" > "$O/st-$n-$i.log" 2>&1; rc=$?
  kill -9 $SP; wait $SP 2>/dev/null; rm -f "$O/s.log" "$O/argus_socket"
  if grep -q 'AddressSanitizer:\|META.*FAIL' "$O/st-$n-$i.log" || [ $rc -gt 100 ] || ! grep -q STOPPED "$O/st-$n-$i.log"; then f=$((f+1)); k=$O/st-$n-$i.log; fi; done
  echo "$n: $f of $R runs bad"; [ $f = 0 ] || { bad=1; grep -A6 'AddressSanitizer:\|^freed by' $k | cut -c1-150 | head -24; grep 'RESULT\|META' $k; }; }
R=$2
t restart "nvarguscamerasrc num-buffers=5 $C fakesink sync=false" 20 1
MOCK_TRANSFORM_MS=50 t slow_copy "nvarguscamerasrc num-buffers=5 $C fakesink sync=false" 20 1
MOCK_TRANSFORM_MS=50 t slow_copy_app_stop "nvarguscamerasrc $C fakesink sync=false" 1 1
MOCK_TRANSFORM_MS=50 t slow_copy_timeout "nvarguscamerasrc timeout=1 $C fakesink sync=false" 20 1
t pool_empty "nvarguscamerasrc $C queue max-size-buffers=0 max-size-time=0 max-size-bytes=0 ! identity sleep-time=300000 ! fakesink sync=false" 2 1
SERVICE='--crash-after 1' MOCK_TRANSFORM_MS=50 t slow_copy_loss "nvarguscamerasrc $C fakesink sync=false" 20
SERVICE='--crash-after 1' t pool_empty_loss "nvarguscamerasrc $C queue max-size-buffers=0 max-size-time=0 max-size-bytes=0 ! identity sleep-time=300000 ! fakesink sync=false" 20
echo "bad=$bad"
