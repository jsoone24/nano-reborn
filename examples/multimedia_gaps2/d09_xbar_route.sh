#!/bin/sh
# On-device test of the direct XBAR route ADMAIF1 -> ADMAIF2 (APE card), root cause check.
# Run as root (sudo) on the Nano with the APE card present. No reboot, no
# module load/unload, no DT change. Mixer state and snd_soc_tegra_pcm.wait_time_ms are restored.
#
# Hypothesis:
#   ADMAIF -> XBAR -> ADMAIF has no I2S/DMIC clock, so it is paced only by the two DMAs.
#   * playback started alone drains at memory speed (aplay "underrun", ends early);
#   * a capture started before its playback peer gets no period within the upstream
#     tegra_pcm 500 ms wait_time -> -EIO (stock R32 4.9: 10 s core default).
# Steps (independent unless stated):
#   D09X.pre            APE card, ADMAIF2 Mux control, wait_time_ms param presence (kernel patch 0091)
#   D09X.pacing         aplay of 6 s into ADMAIF2 Mux=ADMAIF1 with no capture: wall time < 4 s = unpaced
#   D09X.late_500       capture first, playback 1.0 s later, wait_time 500 ms: expected EIO
#   D09X.tight_500      capture first, playback 0.1 s later, wait_time 500 ms: full pattern CRC match
#   D09X.late_stock     capture first, playback 1.0 s later, wait_time_ms=10000 (needs kernel patch 0091): CRC match
#   D09X.i2s4_control   I2S4 internal loopback regression (paced path), CRC match
#   D09X.restore        mixer state and wait_time_ms identical to before
set -u
OUT=${OUT:-$(mktemp -d "/var/tmp/d09x-$(date -u +%Y%m%dT%H%M%SZ)-XXXXXX")}
mkdir -p "$OUT" && cd "$OUT" || exit 2
CARD=APE
PARAM=/sys/module/snd_soc_tegra_pcm/parameters/wait_time_ms
st() { echo "STEP name=$1 result=$2 reason=$3"; }
echo "D09X start $(date -u +%FT%TZ) kernel=$(uname -r) out=$OUT"

if ! aplay -l 2>/dev/null | grep -q "card .*$CARD"; then
	st D09X.pre BLOCKED no_APE_card
	for s in pacing late_500 tight_500 late_stock i2s4_control restore; do st D09X.$s BLOCKED D09X.pre_failed; done
	exit 0
fi
alsactl -f before.state store $CARD || { st D09X.pre FAIL alsactl_store; exit 1; }
HAVE_PARAM=0; P0=
[ -w "$PARAM" ] && { HAVE_PARAM=1; P0=$(cat "$PARAM"); }
amixer -c $CARD cget name='ADMAIF2 Mux' > /dev/null 2>&1 || { st D09X.pre FAIL no_ADMAIF2_Mux; exit 1; }
st D09X.pre PASS "ape_card_ok_wait_time_param=${HAVE_PARAM}_value=${P0:-absent}"

# pattern: 2 s random S16_LE stereo 48 kHz, plus 0.5 s zero pad so the capture can finish before
# the source stops (a paced-by-DMA capture would otherwise wait for data that never comes).
python3 - <<'PY'
import random, wave
random.seed(4711)
pat = bytes(random.getrandbits(8) for _ in range(48000 * 4 * 2))
open('pattern.raw', 'wb').write(pat)
w = wave.open('play.wav', 'wb'); w.setnchannels(2); w.setsampwidth(2); w.setframerate(48000)
w.writeframes(pat + bytes(48000 * 4 // 2)); w.close()
w = wave.open('long6.wav', 'wb'); w.setnchannels(2); w.setsampwidth(2); w.setframerate(48000)
w.writeframes(bytes(random.getrandbits(8) for _ in range(48000 * 4 * 6))); w.close()
PY
cmp_cap() { # capture.raw -> "match ..." | "nomatch ..."
	python3 - "$1" <<'PY'
import sys, zlib
src = open('pattern.raw', 'rb').read(); cap = open(sys.argv[1], 'rb').read()
i = cap.find(src[:4096])
if i < 0:
    print('nomatch cap_bytes=%d nonzero=%d' % (len(cap), sum(1 for b in cap if b))); sys.exit()
n = 0
while n < len(src) and i + n < len(cap) and cap[i + n] == src[n]: n += 1
print('%s cap_off=%d matched=%d of=%d crc_src=%08x crc_cap=%08x' % ('match' if n == len(src) else 'partial', i, n, len(src),
      zlib.crc32(src), zlib.crc32(cap[i:i + n])))
PY
}
setwait() { [ "$HAVE_PARAM" = 1 ] && echo "$1" > "$PARAM"; }
route_xbar() { amixer -c $CARD cset name='ADMAIF2 Mux' ADMAIF1 > /dev/null; }
restore_mixer() { alsactl -f before.state restore $CARD > /dev/null 2>&1; }
trap 'restore_mixer; setwait "$P0"; exit 130' HUP INT TERM
# capture first, playback after $2 s; 2.25 s of frames (pattern + margin) captured as raw.
run_pair() { # label delay
	l=$1; dmesg > dmesg.$l.before 2>/dev/null
	rm -f cap.$l.raw
	t0=$(date +%s.%N)
	(timeout 20 arecord -D hw:$CARD,1 -t raw -f S16_LE -r 48000 -c 2 -s 108000 --buffer-time=500000 cap.$l.raw > arecord.$l.txt 2>&1; echo "arecord_rc=$?" >> arecord.$l.txt) &
	cp=$!
	sleep "$2"
	timeout 20 aplay -D hw:$CARD,0 play.wav > aplay.$l.txt 2>&1; echo "aplay_rc=$?" >> aplay.$l.txt
	wait $cp
	t1=$(date +%s.%N)
	res=$(cmp_cap cap.$l.raw)
	echo "$l delay=$2 wall=$(awk "BEGIN{printf \"%.2f\", $t1 - $t0}") $(tr '\n' ' ' < arecord.$l.txt) $(tr '\n' ' ' < aplay.$l.txt) | $res"
	dmesg 2>/dev/null | grep -vxFf dmesg.$l.before | grep -iE 'tegra|admaif|ahub|asoc|dma' | tail -n 8
}

# ---- D09X.pacing: playback alone into the XBAR route
route_xbar
t0=$(date +%s.%N); timeout 20 aplay -D hw:$CARD,0 long6.wav > aplay.pacing.txt 2>&1; prc=$?; t1=$(date +%s.%N)
w=$(awk "BEGIN{printf \"%.2f\", $t1 - $t0}"); restore_mixer
echo "pacing aplay_rc=$prc wall=${w}s $(grep -c underrun aplay.pacing.txt)_underrun_lines"
if [ "$prc" = 0 ] && awk "BEGIN{exit !($w < 4)}"; then st D09X.pacing PASS "unpaced_6s_in_${w}s"
elif [ "$prc" = 0 ]; then st D09X.pacing FAIL "paced_${w}s_hypothesis_refuted"
else st D09X.pacing FAIL "aplay_rc_${prc}"; fi

# ---- D09X.late_500: reproduce the original failure under upstream 500 ms
setwait 500; route_xbar; out=$(run_pair late_500 1.0); restore_mixer; echo "$out"
case "$out" in *"| nomatch cap_bytes=0"*) st D09X.late_500 PASS "eio_reproduced_capture_empty_500ms";;
	*"| match"*) st D09X.late_500 FAIL "unexpected_match_hypothesis_refuted";;
	*) st D09X.late_500 FAIL "$(echo "$out" | sed -n 's/.*| //p' | cut -d' ' -f1-3 | tr ' ' '_')";; esac

# ---- D09X.tight_500: same route, playback within the 500 ms window
setwait 500; route_xbar; out=$(run_pair tight_500 0.1); restore_mixer; echo "$out"
case "$out" in *"| match "*) st D09X.tight_500 PASS "admaif1_to_admaif2_crc_$(echo "$out" | sed -n 's/.*crc_cap=\([0-9a-f]*\).*/\1/p')";;
	*) st D09X.tight_500 FAIL "$(echo "$out" | sed -n 's/.*| //p' | cut -d' ' -f1-4 | tr ' ' '_')";; esac

# ---- D09X.late_stock: stock 10 s wait (kernel patch 0091)
if [ "$HAVE_PARAM" = 1 ]; then
	setwait 10000; route_xbar; out=$(run_pair late_stock 1.0); restore_mixer; setwait "$P0"; echo "$out"
	case "$out" in *"| match "*) st D09X.late_stock PASS "stock_wait_10s_crc_$(echo "$out" | sed -n 's/.*crc_cap=\([0-9a-f]*\).*/\1/p')";;
		*) st D09X.late_stock FAIL "$(echo "$out" | sed -n 's/.*| //p' | cut -d' ' -f1-4 | tr ' ' '_')";; esac
else st D09X.late_stock BLOCKED kernel_without_BSP_0091_wait_time_ms; fi

# ---- D09X.i2s4_control: paced path regression
amixer -c $CARD cset name='I2S4 Mux' ADMAIF1 > /dev/null; amixer -c $CARD cset name='I2S4 Loopback' on > /dev/null
amixer -c $CARD cset name='ADMAIF2 Mux' I2S4 > /dev/null
out=$(run_pair i2s4 0.1); restore_mixer; echo "$out"
case "$out" in *"| match "*) st D09X.i2s4_control PASS "i2s4_loopback_crc_$(echo "$out" | sed -n 's/.*crc_cap=\([0-9a-f]*\).*/\1/p')";;
	*) st D09X.i2s4_control FAIL "$(echo "$out" | sed -n 's/.*| //p' | cut -d' ' -f1-4 | tr ' ' '_')";; esac

# ---- D09X.restore
restore_mixer; [ "$HAVE_PARAM" = 1 ] && setwait "$P0"
alsactl -f after.state store $CARD
P1=; [ "$HAVE_PARAM" = 1 ] && P1=$(cat "$PARAM")
if cmp -s before.state after.state && [ "$P0" = "$P1" ]; then st D09X.restore PASS "mixer_identical_wait_time=${P1:-absent}"
else st D09X.restore FAIL "mixer_or_param_differs_${P0}_${P1}"; fi
sha256sum before.state after.state pattern.raw cap.*.raw 2>/dev/null
echo "D09X end $(date -u +%FT%TZ)"
