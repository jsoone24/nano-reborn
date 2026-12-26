#!/bin/bash
# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Nano Reborn contributors
# Build and run on a PC of nvmpi_close_test.cpp.
#   run_close_test.sh NVMPI_SRC MMAPI NVDESTROY_CPP WORK KIND [CASE...]
# NVMPI_SRC      jetson-nvmpi tree with the project's patches applied
# MMAPI          usr/src/jetson_multimedia_api of nvidia-l4t-jetson-multimedia-api 36.4.4
# NVDESTROY_CPP  the project's nr_nvbufsurf_destroy.cpp
# WORK           scratch folder; each kind is built in WORK/KIND
# KIND           plain | asan | tsan
set -eu
S=$1 M=$2 D=$3 W=$4/$5 K=$5; shift 5
H=$(cd "$(dirname "$0")" && pwd)
F="-O1 -g -w -fPIC -DWITH_NVUTILS -DNVMPI_HAVE_AV1_ENC=0 -I$S/include -I$S/src -I$M/include"
T="-DLIMIT_MS=400"
case $K in
  plain) ;;
  asan) F="$F -fsanitize=address,undefined -fno-sanitize-recover=undefined"; T="$T -DNO_THREAD_FAULT";;
  tsan) F="$F -fsanitize=thread"; T="$T -DNO_THREAD_FAULT";;
  *) echo "unknown KIND: $K" >&2; exit 2;;
esac
R=; [ $K = tsan ] && R="setarch $(uname -m) -R"   # this TSan cannot map its memory with full address randomisation
mkdir -p "$W"
C="$M/samples/common/classes"
SRC="$D $S/vendor/mmapi/NvV4l2ElementPlane.cpp"
for n in NvBuffer NvElement NvElementProfiler NvLogging NvV4l2Element NvVideoDecoder; do SRC="$SRC $C/$n.cpp"; done
for n in init api av1 capture resevent planes pool fd frame codec close; do SRC="$SRC $S/src/nvmpi_dec_$n.cpp"; done
SRC="$SRC $S/src/nvmpi_fd_geometry.cpp $S/src/nvmpi_frame_buffer.cpp $S/src/nvmpi_vic.cpp"
if [ ! -x "$W/test" ]; then
  export F W
  printf '%s\n' $SRC | xargs -P2 -I{} sh -c 'nice g++ -std=c++11 $F -DNVMPI_CLOSE_LIMIT_MS=400 -c {} -o $W/$(basename {} .cpp).o'
  nice g++ $F -shared -Wl,--wrap=access,--wrap=open -o "$W/libnvmpi-test.so" "$W"/*.o -lpthread
  nice g++ -std=c++17 $F $T -rdynamic -o "$W/test" "$H/nvmpi_close_test.cpp" -lpthread -ldl
fi
export ASAN_OPTIONS=detect_leaks=1 TSAN_OPTIONS=halt_on_error=0:exitcode=66:suppressions=$H/tsan.supp UBSAN_OPTIONS=print_stacktrace=1
if [ $# = 0 ]; then
  set -- eos mid early borrow flush hang max unload exit cycles
  [ $K != plain ] || set -- "$@" nothread   # needs the pthread_create replacement, which the sanitizer builds leave out
fi
rc=0
for c in "$@"; do
  timeout 100 $R "$W/test" "$W/libnvmpi-test.so" "$c" >"$W/$c.log" 2>&1 && r=0 || r=$?
  echo "$K $c rc=$r $(grep -E '^(PASS|FAIL [a-z]+$)' "$W/$c.log" | tail -1) sanitizer=$(grep -cE 'ERROR: (Address|Leak)Sanitizer|WARNING: ThreadSanitizer|runtime error' "$W/$c.log" || true)"
  [ $r = 0 ] || rc=1
done
exit $rc
