#!/bin/sh
# On-device test (run it on the Jetson Nano): EGL on X11 (Xwayland under the running GNOME session) on the NVIDIA R36.4.4
# EGL driver, built-in X11 platform versus the jnr-egl-x11 external platform.
#
# Usage (as root, while the desktop user's GNOME session is up):
#   c05_egl_x11.sh <payload-dir> <run-dir> [desktop-user]
# <payload-dir> is made by c05_build_jnr_egl_x11.sh (on the image: /opt/nano-reborn/sdk-kit/mmg2/c05-payload):
#   libjnr-egl-xcb.so.1, libjnr-egl-xlib.so.1, 15_jnr_xcb.json, 15_jnr_xlib.json, c05_egl_x11_test, SHA256SUMS.
# <run-dir> must not exist and its parent must be traversable by the desktop user (e.g. a fresh
#   /tmp/c05-<id>); every output stays below it.
#
# No system file changes: the platform library is selected per process with LD_LIBRARY_PATH and
# __EGL_EXTERNAL_PLATFORM_CONFIG_DIRS; clients run as the desktop user through runuser with the
# session's DISPLAY/XAUTHORITY. Reads dmesg before/after each step (nvgpu timeouts, MMU faults, oops).
# Prints one "STEP name=... result=PASS|FAIL|BLOCKED|NOT_RUN rc=... reason=... evidence=..." per step.
set -u
P=${1:?payload dir}; RUN=${2:?run dir}; DUSER=${3:-}
[ -e "$RUN" ] && { echo "run dir $RUN exists" >&2; exit 2; }
mkdir "$RUN" && mkdir "$RUN/plat-xcb" "$RUN/plat-xlib" "$RUN/plat-none" || exit 2
FORBID='mesa|gallium|swrast|llvmpipe|libLLVM|_dri\.so|dri_gbm'
oops_re='Oops|BUG:|Internal error|Unable to handle kernel|kernel panic'
RESULTS="" OOPS_IN="" PASSN=0 FAILN=0 BLOCKN=0 NRN=0

result_of() { printf '%s\n' "$RESULTS" | sed -n "s/^$1=//p" | tail -n 1; }
emit() {
	echo "STEP name=$1 result=$2 rc=$3 reason=$4 evidence=$5"
	RESULTS="$RESULTS
$1=$2"
	case "$2" in PASS) PASSN=$((PASSN + 1)) ;; FAIL) FAILN=$((FAILN + 1)) ;;
	BLOCKED) BLOCKN=$((BLOCKN + 1)) ;; NOT_RUN) NRN=$((NRN + 1)) ;; esac
}
step() { # name deps fn ; fn sets REASON/EVID and returns 0 PASS, 1 FAIL, 2 BLOCKED, 3 NOT_RUN
	name=$1 deps=$2 fn=$3
	if [ "$deps" != "-" ]; then
		for d in $deps; do
			r=$(result_of "$d")
			[ "$r" = PASS ] || { emit "$name" BLOCKED - "dependency_${d}_${r:-missing}" -; return; }
		done
	fi
	[ -z "$OOPS_IN" ] || { emit "$name" BLOCKED - "kernel_oops_in_$OOPS_IN" -; return; }
	REASON=ok EVID=-
	dmesg > "$RUN/$name.dmesg.before" 2>/dev/null || : > "$RUN/$name.dmesg.before"
	"$fn" > "$RUN/$name.out" 2>&1
	rc=$?
	dmesg > "$RUN/$name.dmesg.after" 2>/dev/null || : > "$RUN/$name.dmesg.after"
	grep -vxFf "$RUN/$name.dmesg.before" "$RUN/$name.dmesg.after" > "$RUN/$name.dmesg.delta"
	KT="timeouts=$(grep -c 'timed out' "$RUN/$name.dmesg.delta") mmu_faults=$(grep -c 'mmu fault' "$RUN/$name.dmesg.delta")"
	echo "kernel: $KT" >> "$RUN/$name.out"
	ev="run/$name.out,run/$name.dmesg.delta${EVID:+,$EVID}"
	if grep -Eq "$oops_re" "$RUN/$name.dmesg.delta"; then OOPS_IN=$name; emit "$name" FAIL "$rc" kernel_oops_in_dmesg_delta "$ev"
	elif [ "$rc" = 0 ] && [ "$KT" != "timeouts=0 mmu_faults=0" ]; then
		emit "$name" FAIL "$rc" "gpu_$(echo "$KT" | tr ' =' '__')" "$ev"
	else case $rc in
		0) emit "$name" PASS 0 "$REASON" "$ev" ;;
		2) emit "$name" BLOCKED 2 "$REASON" "$ev" ;;
		3) emit "$name" NOT_RUN 3 "$REASON" "$ev" ;;
		*) emit "$name" FAIL "$rc" "$REASON" "$ev" ;;
	esac; fi
}

# ---- session environment ----
xw_pid() { pgrep -n -u "$DUSER" -f '^/usr/bin/Xwayland(\.jnr-real)?( |$)' || pgrep -n -u "$DUSER" -x Xwayland; }
XDISP="" XAUTH="" UIDN=""
session_env() { # display number and -auth path of the user's Xwayland (only those two arguments are kept)
	xp=$(xw_pid) || return 1
	XDISP=$(tr '\0' '\n' < "/proc/$xp/cmdline" | grep -m1 -E '^:[0-9]+$')
	XAUTH=$(tr '\0' '\n' < "/proc/$xp/cmdline" | sed -n '/^-auth$/{n;p;q}')
	[ -n "$XAUTH" ] || XAUTH=$(ls -t /run/user/"$UIDN"/.mutter-Xwaylandauth.* 2>/dev/null | head -n 1)
	[ -n "$XDISP" ]
}
VENDOR_JSON=$(ls /usr/share/glvnd/egl_vendor.d/10_nvidia.json 2>/dev/null)
as_user() { # [VAR=VAL ...] cmd args : desktop user, session display, NVIDIA-only glvnd vendor
	timeout -k 5 "${LIMIT:-60}" runuser -u "$DUSER" -- env -i PATH=/usr/bin:/bin HOME="/home/$DUSER" XDG_RUNTIME_DIR="/run/user/$UIDN" \
		DISPLAY="$XDISP" ${XAUTH:+XAUTHORITY=$XAUTH} ${VENDOR_JSON:+__EGL_VENDOR_LIBRARY_FILENAMES=$VENDOR_JSON} "$@"
}
maps_of() { # pid label -> run/maps.<label>; prints "forbidden=N nvidia_egl=N jnr=N"
	awk '{print $6}' "/proc/$1/maps" 2>/dev/null | grep '\.so' | sort -u > "$RUN/maps.$2"
	n=$(grep -Ec "$FORBID" "$RUN/maps.$2"); [ -n "$n" ] || n=0
	printf 'forbidden=%s nvidia_egl=%s jnr=%s\n' "$n" \
		"$(grep -c libEGL_nvidia "$RUN/maps.$2")" "$(grep -c 'libjnr-egl-x' "$RUN/maps.$2")"
}
field() { printf '%s\n' "$1" | sed -n "s/.*$2=\([0-9]*\).*/\1/p"; }
probe_run() { # label secs pattern-for-ready [VAR=VAL ...] cmd args -> PR_OUT PR_RC PR_MAPS
	L=$1 S=$2 READY=$3; shift 3
	(LIMIT=$((S + 30)); as_user "$@" > "$RUN/$L.client" 2>&1; echo "rc=$?" >> "$RUN/$L.client") &
	j=$! i=0 PR_MAPS=""
	while [ $i -lt $((S * 10)) ]; do
		cp=$(pgrep -n -u "$DUSER" -f "$PROBE_PAT") && grep -q "$READY" "$RUN/$L.client" 2>/dev/null && {
			PR_MAPS=$(maps_of "$cp" "$L"); break; }
		grep -q '^rc=' "$RUN/$L.client" 2>/dev/null && break
		sleep 0.1; i=$((i + 1))
	done
	wait "$j"
	PR_RC=$(sed -n 's/^rc=//p' "$RUN/$L.client" | tail -n 1)
	cat "$RUN/$L.client"
	echo "maps: ${PR_MAPS:-not_captured}"
}

T=$RUN/bin/c05_egl_x11_test
s_preflight() {
	EVID=run/payload.sha256
	[ "$(id -u)" = 0 ] || { REASON=needs_root_for_dmesg_and_runuser; return 2; }
	[ -n "$DUSER" ] || DUSER=$(ps -o user= -p "$(pgrep -n -x gnome-shell)" 2>/dev/null | tr -d ' ')
	[ -n "$DUSER" ] || { REASON=no_gnome_shell_running; return 2; }
	UIDN=$(id -u "$DUSER") || { REASON=unknown_user; return 2; }
	echo "user=$DUSER uid=$UIDN vendor_json=${VENDOR_JSON:-none}"
	(cd "$P" && sha256sum -c SHA256SUMS) > "$RUN/payload.sha256" 2>&1 || { REASON=payload_hash_mismatch; return 1; }
	cat "$RUN/payload.sha256"
	# a private copy readable by the desktop user (the run dir is the only write location)
	mkdir -p "$RUN/bin" && cp "$P"/libjnr-egl-xcb.so.1 "$P"/libjnr-egl-xlib.so.1 "$P"/c05_egl_x11_test "$RUN/bin/" || return 1
	cp "$P/15_jnr_xcb.json" "$RUN/plat-xcb/" && cp "$P/15_jnr_xlib.json" "$RUN/plat-xlib/" || return 1
	chmod -R a+rX "$RUN"
	runuser -u "$DUSER" -- test -x "$T" || { REASON=run_dir_not_readable_by_$DUSER; return 2; }
	session_env || { REASON=no_xwayland_of_$DUSER; return 2; }
	echo "display=$XDISP xauthority=$( [ -n "$XAUTH" ] && [ -e "$XAUTH" ] && echo present || echo missing)"
	as_user sh -c 'command -v xdpyinfo >/dev/null && xdpyinfo -queryExtensions | grep -E "DRI3|Present|NV-GLX|GLX"' \
		> "$RUN/x-ext.txt" 2>&1; cat "$RUN/x-ext.txt"
	REASON=xwayland_${XDISP#:}_payload_verified
}
PROBE_PAT=c05_egl_x11_test
check_probe() { # expect_platform_lib(jnr|none) [min_presented] : evaluates the last probe_run
	case "$PR_RC" in 0) ;; *)
		r=$(grep -m1 -oE 'C05 (get_display|egl_initialize|choose_config|create_window_surface|make_current|swap)=FAIL' "$RUN/$L.client" | sed 's/C05 //; s/=FAIL//')
		REASON=${r:-client}_failed_rc_${PR_RC:-none}; return 1 ;; esac
	grep -q '^C05 egl_vendor=NVIDIA' "$RUN/$L.client" || { REASON=egl_vendor_not_nvidia; return 1; }
	[ -n "$PR_MAPS" ] || { REASON=maps_not_captured; return 1; }
	[ "$(field "$PR_MAPS" forbidden)" = 0 ] || { REASON=mesa_object_in_client; return 1; }
	[ "$(field "$PR_MAPS" nvidia_egl)" -gt 0 ] || { REASON=client_not_on_libEGL_nvidia; return 1; }
	if [ "$1" = jnr ]; then [ "$(field "$PR_MAPS" jnr)" -gt 0 ] || { REASON=jnr_platform_not_mapped; return 1; }; fi
	fps=$(sed -n 's/^C05 swaps=.*fps=\([0-9.]*\).*/\1/p' "$RUN/$L.client")
	rb=$(sed -n 's/^C05 readback_first=\([0-9,]*\) .*/\1/p' "$RUN/$L.client")
	REASON=nvidia_gles_on_x11_readback_${rb:-none}_fps_${fps:-none}
	if [ "$1" = jnr ]; then check_present "${2:-1}" || return 1; REASON=${REASON}_$PRESENT; fi
}
# The client's readback only proves that the client rendered. A jnr step passes only with zero X errors / failed imports and Present completions for
# (almost) every presented frame, from jnr's own "stats destroy" counters (JNR_EGL_X11_STATS=1).
STATS_RE='^jnr-egl-x11: stats '
check_present() { # [min_presented] : evaluates the jnr stats/X-error evidence of the last probe_run
	f=$RUN/$L.client
	nerr=$(grep -c 'X error (error' "$f"); nfail=$(grep -c 'DRI3 pixmap import failed' "$f")
	st=$(grep "$STATS_RE" "$f" | tail -n 1)
	ok=$(field "$st" imports_ok) bad=$(field "$st" imports_failed)
	pre=$(field "$st" presented) cpl=$(field "$st" completed)
	mods=$(printf '%s\n' "$st" | sed -n 's/.*modifiers=\([^ ]*\).*/\1/p')
	mod=$(grep -m1 -o 'modifier 0x[0-9a-f]* stride' "$f" | sed 's/modifier //; s/ stride//')
	[ "$nerr" = 0 ] && [ "$nfail" = 0 ] && [ "${bad:-0}" = 0 ] || {
		REASON=dri3_import_failed_x_errors_${nerr}_failed_${nfail}_stats_${bad:-none}_modifier_${mod:-none}; return 1; }
	[ -n "$st" ] || { REASON=no_jnr_present_stats_line; return 1; }
	[ "${ok:-0}" -gt 0 ] && [ "${pre:-0}" -ge "${1:-1}" ] || { REASON=presented_${pre:-none}_imports_${ok:-none}; return 1; }
	# at most 2 frames may still be in flight at destroy (mailbox + one pending vblank)
	[ "${cpl:-0}" -ge 1 ] && [ $((pre - cpl)) -le 2 ] || { REASON=present_complete_${cpl:-none}_of_${pre}; return 1; }
	PRESENT=presented_${pre}_completed_${cpl}_modifier_${mod:-none}_${mods}
}
s_builtin_x11() { # baseline: the driver's own X11 platform, no external platform offered
	EVID=run/builtin_x11.client,run/maps.builtin_x11
	probe_run builtin_x11 30 'C05 swaps=' EGL_PLATFORM=x11 __EGL_EXTERNAL_PLATFORM_CONFIG_DIRS=$RUN/plat-none \
		JNR_C05_HOLD_MS=1500 "$T" xlib 120
	check_probe none
}
s_jnr_xcb() {
	EVID=run/jnr_xcb.client,run/maps.jnr_xcb
	probe_run jnr_xcb 30 'C05 swaps=' LD_LIBRARY_PATH=$RUN/bin __EGL_EXTERNAL_PLATFORM_CONFIG_DIRS=$RUN/plat-xcb \
		JNR_EGL_X11_DEBUG=1 JNR_C05_HOLD_MS=1500 "$T" xcb 120
	check_probe jnr 100
}
s_jnr_xlib() {
	EVID=run/jnr_xlib.client,run/maps.jnr_xlib
	probe_run jnr_xlib 30 'C05 swaps=' EGL_PLATFORM=x11 LD_LIBRARY_PATH=$RUN/bin \
		__EGL_EXTERNAL_PLATFORM_CONFIG_DIRS=$RUN/plat-xlib JNR_EGL_X11_DEBUG=1 JNR_C05_HOLD_MS=1500 "$T" xlib 120
	check_probe jnr 100
}
s_jnr_legacy() { # eglGetDisplay(Display *) as es2gears_x11 / eglut use it
	EVID=run/jnr_legacy.client,run/maps.jnr_legacy
	probe_run jnr_legacy 30 'C05 swaps=' EGL_PLATFORM=x11 LD_LIBRARY_PATH=$RUN/bin \
		__EGL_EXTERNAL_PLATFORM_CONFIG_DIRS=$RUN/plat-xlib JNR_EGL_X11_DEBUG=1 JNR_C05_HOLD_MS=1500 "$T" legacy 120
	check_probe jnr 100
}
s_jnr_driver_modifier() { # consumer modifier chosen by the driver (block-linear expected) instead of LINEAR
	EVID=run/jnr_driver_modifier.client,run/maps.jnr_driver_modifier
	probe_run jnr_driver_modifier 30 'C05 swaps=' LD_LIBRARY_PATH=$RUN/bin __EGL_EXTERNAL_PLATFORM_CONFIG_DIRS=$RUN/plat-xcb \
		JNR_EGL_X11_MODIFIERS=driver JNR_EGL_X11_DEBUG=1 JNR_C05_HOLD_MS=1500 "$T" xcb 120
	check_probe jnr 100
}
s_jnr_long() { # 1800 swaps at the session refresh: image release/reuse, no leak or stall
	EVID=run/jnr_long.client,run/maps.jnr_long
	probe_run jnr_long 120 'C05 swaps=' LD_LIBRARY_PATH=$RUN/bin __EGL_EXTERNAL_PLATFORM_CONFIG_DIRS=$RUN/plat-xcb \
		JNR_EGL_X11_STATS=1 JNR_C05_HOLD_MS=500 "$T" xcb 1800
	check_probe jnr 1700 || return 1
	n=$(sed -n 's/^C05 swaps=\([0-9]*\) .*/\1/p' "$RUN/$L.client")
	[ "$n" = 1800 ] || { REASON=swaps_${n:-none}_of_1800; return 1; }
}
s_jnr_unaligned() { # es2gears' 300x300 window geometry (default auto modifier list)
	EVID=run/jnr_unaligned.client,run/maps.jnr_unaligned
	probe_run jnr_unaligned 30 'C05 swaps=' EGL_PLATFORM=x11 LD_LIBRARY_PATH=$RUN/bin \
		__EGL_EXTERNAL_PLATFORM_CONFIG_DIRS=$RUN/plat-xlib JNR_EGL_X11_DEBUG=1 JNR_C05_WIN=300x300 \
		JNR_C05_HOLD_MS=1500 "$T" legacy 120
	check_probe jnr 100
}
s_diag_linear() { # a diagnostic: LINEAR consumer; BadAlloc is expected
	EVID=run/diag_linear.client
	probe_run diag_linear 30 'C05 swaps=' LD_LIBRARY_PATH=$RUN/bin __EGL_EXTERNAL_PLATFORM_CONFIG_DIRS=$RUN/plat-xcb \
		JNR_EGL_X11_MODIFIERS=linear JNR_EGL_X11_DEBUG=1 JNR_C05_HOLD_MS=500 "$T" xcb 30
	e=$(grep -m1 -o 'X error (error [0-9]* major [0-9]* minor [0-9]*)' "$RUN/$L.client" | tr -c 'a-zA-Z0-9\n' _)
	st=$(grep "$STATS_RE" "$RUN/$L.client" | tail -n 1)
	if [ -n "$e" ]; then REASON=informational_linear_import_rejected_${e}
	elif [ "$(field "$st" completed)" -gt 0 ] 2>/dev/null; then REASON=informational_linear_imports_and_presents
	else REASON=informational_linear_inconclusive_rc_${PR_RC:-none}; fi
	return 0
}
# es2gears (mesa-demos eglut) has no frame-count option and prints its FPS line every 5 s
# with stdio, which is fully buffered into the log pipe. A plain kill would lose that line, and the
# 'FPS' readiness pattern would never match. So the run is bounded
# and line-buffered: stdbuf -oL (coreutils, inherited through timeout), SIGINT after ES2_SECS,
# and timeout's 124 (the bound was reached while the client was still running) maps to exit 0.
ES2_SECS=12
ES2RUN='timeout -k 3 -s INT "$0" stdbuf -oL -eL es2gears_x11; r=$?; echo "es2gears_bounded_run rc=$r bound=${0}s"
[ "$r" = 124 ] && exit 0; exit "$r"'
es2_run() { # label ready-pattern [VAR=VAL ...] -> probe_run of the bounded es2gears
	l=$1 rdy=$2; shift 2
	command -v stdbuf > /dev/null || { REASON=stdbuf_missing; return 2; }
	PROBE_PAT='^es2gears_x11( |$)'
	probe_run "$l" $((ES2_SECS + 10)) "$rdy" "$@" sh -c "$ES2RUN" "$ES2_SECS"
	PROBE_PAT=c05_egl_x11_test
	grep -q 'failed to initialize' "$RUN/$L.client" && { REASON=eglut_failed_to_initialize; return 1; }
	grep -q '^es2gears_bounded_run rc=124 ' "$RUN/$L.client" || {
		REASON=es2gears_not_running_at_bound_$(sed -n 's/^es2gears_bounded_run rc=\([0-9]*\).*/\1/p' "$RUN/$L.client")_rc_${PR_RC:-none}
		return 1; }
	[ "$PR_RC" = 0 ] || { REASON=es2gears_wrapper_rc_${PR_RC:-none}; return 1; }
	fps=$(sed -n 's/.*= *\([0-9.]*\) FPS.*/\1/p' "$RUN/$L.client" | sort -n | tail -n 1)
	return 0
}
s_es2gears_jnr() { # the stock demo client, unmodified
	EVID=run/es2gears_jnr.client,run/maps.es2gears_jnr
	command -v es2gears_x11 > /dev/null || { REASON=es2gears_x11_not_installed; return 3; }
	# ready = jnr's first PresentCompleteNotify (stderr, unbuffered), not es2gears' 5 s FPS line
	es2_run es2gears_jnr 'first PresentCompleteNotify' EGL_PLATFORM=x11 LD_LIBRARY_PATH=$RUN/bin \
		__EGL_EXTERNAL_PLATFORM_CONFIG_DIRS=$RUN/plat-xlib JNR_EGL_X11_DEBUG=1 || return $?
	[ -n "$PR_MAPS" ] || { REASON=maps_not_captured; return 1; }
	[ "$(field "$PR_MAPS" forbidden)" = 0 ] || { REASON=mesa_object_in_client; return 1; }
	[ "$(field "$PR_MAPS" jnr)" -gt 0 ] || { REASON=jnr_platform_not_mapped; return 1; }
	# es2gears never calls eglDestroySurface before SIGINT: judge on the last periodic stats line
	# (every 256 presents); the FPS value is informational
	check_present 256 || return 1
	REASON=es2gears_x11_on_jnr_xlib_fps_${fps:-none}_$PRESENT
}
s_es2gears_builtin() {
	EVID=run/es2gears_builtin.client
	command -v es2gears_x11 > /dev/null || { REASON=es2gears_x11_not_installed; return 3; }
	es2_run es2gears_builtin 'FPS' EGL_PLATFORM=x11 __EGL_EXTERNAL_PLATFORM_CONFIG_DIRS=$RUN/plat-none || return $?
	[ -n "$fps" ] || { REASON=no_fps_line; return 1; }
	REASON=builtin_es2gears_fps_$fps
}

step preflight - s_preflight
step builtin_x11 preflight s_builtin_x11
step es2gears_builtin preflight s_es2gears_builtin
step jnr_xcb preflight s_jnr_xcb
step jnr_xlib preflight s_jnr_xlib
step jnr_legacy preflight s_jnr_legacy
step jnr_unaligned jnr_xlib s_jnr_unaligned
step diag_linear jnr_xcb s_diag_linear
step es2gears_jnr jnr_xlib s_es2gears_jnr
step jnr_driver_modifier jnr_xcb s_jnr_driver_modifier
step jnr_long jnr_xcb s_jnr_long
echo "SUMMARY pass=$PASSN fail=$FAILN blocked=$BLOCKN not_run=$NRN run=$RUN"
