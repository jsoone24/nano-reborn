#!/bin/sh
# Test (on an x86_64 build computer, with AddressSanitizer) of eGbmChooseConfigHook from the egl-gbm 1.1.0 tarball, unpatched and patched.
# Expected: unpatched -> ASan heap-buffer-overflow (exit != 0); patched -> RESULT PASS.
# Usage: choose-config-alloc-test.sh <new-output-dir>     (inputs: see build-egl-gbm.sh)
set -u
OUT=${1:?new output dir}
HERE=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
IN=$(python3 "$HERE/../../multimedia_gaps2/inputs.py" egl-gbm) || exit 1; eval "$IN"
[ "$(sha256sum "$TGZ" | cut -d' ' -f1)" = 21e08ec5442eac08ed87d9d1f7fc5aeb86592f4756a3cd264e9c60620b9b8437 ] || { echo "tarball sha mismatch" >&2; exit 1; }
[ ! -e "$OUT" ] || { echo "output dir exists: $OUT" >&2; exit 1; }
mkdir -p "$OUT/orig" "$OUT/patched" "$OUT/inc"
# only the GBM, DRM and EGL headers of the arm64 sysroot: the C library headers are the host's
for h in gbm.h xf86drm.h xf86drmMode.h libdrm EGL KHR; do ln -s "$SYSROOT/usr/include/$h" "$OUT/inc/$h"; done
for h in "$SYSROOT"/usr/include/libdrm/*; do ln -s "$h" "$OUT/inc/" 2>/dev/null; done
tar -xzf "$TGZ" -C "$OUT/orig"; tar -xzf "$TGZ" -C "$OUT/patched"
patch -d "$OUT/patched/egl-gbm-1.1.0" -p1 < "$HERE/0001-choose-config-attrib-count.patch" >/dev/null || exit 1
rc=0
for v in orig patched; do
  S=$OUT/$v/egl-gbm-1.1.0
  gcc -std=gnu99 -O1 -g -fsanitize=address -fno-omit-frame-pointer -I"$S/src" -I"$S/external" \
    -I"$EXTERNAL_PLATFORM" -I"$OUT/inc" \
    "$HERE/choose_config_alloc_test.c" "$S/src/gbm-display.c" "$S/src/gbm-handle.c" "$S/src/gbm-mutex.c" "$S/src/gbm-utils.c" \
    -Wl,--unresolved-symbols=ignore-all -ldl -lpthread -o "$OUT/test-$v" || { echo "STEP build_$v result=FAIL"; rc=1; continue; }
  ASAN_OPTIONS=detect_leaks=0 "$OUT/test-$v" > "$OUT/test-$v.log" 2>&1; e=$?
  echo "$v exit=$e" >> "$OUT/exit.txt"
  if [ $v = orig ]; then
    if [ $e -ne 0 ] && grep -q 'heap-buffer-overflow' "$OUT/test-$v.log" && grep -q 'eGbmChooseConfigHook' "$OUT/test-$v.log"; then
      echo "STEP unpatched_overflow_reproduced result=PASS exit=$e"
    else echo "STEP unpatched_overflow_reproduced result=FAIL exit=$e"; rc=1; fi
  else
    if [ $e -eq 0 ] && grep -q '^RESULT PASS' "$OUT/test-$v.log" && ! grep -q AddressSanitizer "$OUT/test-$v.log"; then
      echo "STEP patched_no_overflow result=PASS"
    else echo "STEP patched_no_overflow result=FAIL exit=$e"; rc=1; fi
  fi
done
exit $rc
