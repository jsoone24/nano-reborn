#!/bin/sh
# On-device test: the rebuilt R36 nveglglessink (xdg-shell patch) in the GNOME (mutter) Wayland session.
# Run as the logged-in desktop user over SSH, no sudo:  sh d05_nveglglessink_gnome.sh PLUGIN.so SHA256 [OUTDIR]
# Nothing is installed: the plugin is used from a private overlay directory (symlinks to the edition's R36 SDK
# plugins minus the stock nveglglessink, plus the rebuilt file) with a private registry. Order: non-disruptive
# first; each window run is bounded by timeout. No reboot, no root, no device state change.
set -u
SO=${1:?usage: $0 PLUGIN.so SHA256 [OUTDIR]}
WANT_SHA=${2:?sha256 of the plugin}
OUT=${3:-$(mktemp -d "/var/tmp/jnr-d05-$(date -u +%Y%m%dT%H%M%SZ)-XXXXXX")}
mkdir -p "$OUT/gst" || exit 1
H5=/opt/nvidia-gfx-r36/current
SDK=/opt/nano-reborn/sdk-kit
FORBID='mesa|gallium|swrast|llvmpipe|libLLVM|_dri\.so|dri_gbm'
NOENC="nvv4l2h264enc:NONE,nvv4l2h265enc:NONE,nvv4l2vp8enc:NONE,nvv4l2vp9enc:NONE,nvv4l2av1enc:NONE,nvjpegenc:NONE,nvjpegdec:NONE"
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
# the session's own WAYLAND_DISPLAY (gnome-shell exports it to the user manager); fall back to wayland-0
WD=$(systemctl --user show-environment 2>/dev/null | sed -n 's/^WAYLAND_DISPLAY=//p' | head -n 1)
export WAYLAND_DISPLAY="${WAYLAND_DISPLAY:-${WD:-wayland-0}}"
export XDG_SESSION_TYPE=wayland GST_PLUGIN_FEATURE_RANK="$NOENC"
PASSN=0 FAILN=0 RESULTS=""
emit() { echo "STEP name=$1 result=$2 reason=$3 evidence=$4" | tee -a "$OUT/steps.txt"; RESULTS="$RESULTS $1=$2"
	case $2 in PASS) PASSN=$((PASSN + 1)) ;; FAIL) FAILN=$((FAILN + 1)) ;; esac; }
dep() { case "$RESULTS" in *" $1=PASS"*) return 0 ;; esac; return 1; }
maps_of() { awk '{print $6}' "/proc/$1/maps" 2>/dev/null | grep '\.so' | sort -u; }
STOCK_GSTP="$H5/gst:$SDK/r36/gst"
NEW_GSTP="$H5/gst:$OUT/gst"

# run_sink LABEL GSTP SECONDS PIPELINE... : start gst-launch with WAYLAND_DEBUG, poll maps, wait for exit
run_sink() {
	l=$1 gp=$2 s=$3; shift 3
	env GST_PLUGIN_PATH_1_0="$gp" GST_REGISTRY_1_0="$OUT/registry-$l.bin" GST_DEBUG='*:1,eglglessink*:3' \
		WAYLAND_DEBUG=client timeout "$s" gst-launch-1.0 "$@" > "$OUT/$l.log" 2> "$OUT/$l.wl" &
	pid=$!; egl=0 forb=0 i=0
	# timeout(1) forks gst-launch: sample the child's maps
	while kill -0 "$pid" 2>/dev/null; do
		c=$(pgrep -P "$pid" gst-launch-1.0 | head -n 1)
		if [ -n "$c" ]; then maps_of "$c" > "$OUT/maps.$l.tmp" && [ -s "$OUT/maps.$l.tmp" ] && cp "$OUT/maps.$l.tmp" "$OUT/maps.$l"; fi
		sleep 1; i=$((i + 1))
	done
	wait "$pid"; RC=$?
	[ -e "$OUT/maps.$l" ] || : > "$OUT/maps.$l"
	egl=$(grep -c 'libEGL_nvidia' "$OUT/maps.$l"); forb=$(grep -Ec "$FORBID" "$OUT/maps.$l")
	gzip -f "$OUT/$l.wl"
	echo "$l rc=$RC seconds=$i egl_nvidia=$egl forbidden=$forb"
}
wl() { zcat "$OUT/$1.wl.gz" | grep -c "$2"; }  # stderr: WAYLAND_DEBUG lines and GStreamer/gst-launch errors
gsterr() { zcat "$OUT/$1.wl.gz" | grep -v '^\[' | grep -Ec '^ERROR|[[:space:]]ERROR[[:space:]]|failed'; }
# GLib CRITICAL/WARNING assertions (e.g. teardown refcount) and the sink's g_print NVMM rejections
gstcrit() { { zcat "$OUT/$1.wl.gz"; cat "$OUT/$1.log"; } | grep -v '^\[' |
	grep -Ec -- '-CRITICAL \*\*|-WARNING \*\*|cannot handle|Legacy NVMM'; }

# ---- 0: preconditions (session, editions' R36 SDK, plugin hash) ----
h=$(sha256sum "$SO" | cut -d' ' -f1)
if [ "$h" != "$WANT_SHA" ]; then emit D05X.precheck FAIL "plugin_sha_${h}_ne_expected" -
elif [ ! -S "$XDG_RUNTIME_DIR/$WAYLAND_DISPLAY" ]; then emit D05X.precheck BLOCKED "no_wayland_socket_$WAYLAND_DISPLAY(no_GNOME_session)" -
elif [ ! -e "$SDK/r36/gst/libgstnveglglessink.so" ] || [ ! -d "$H5/gst" ]; then emit D05X.precheck BLOCKED no_edition_r36_sdk_plugins -
else
	{ uname -r; cat /etc/nano-reborn/edition.json 2>/dev/null | head -c 400; echo; echo "WAYLAND_DISPLAY=$WAYLAND_DISPLAY";
	  pgrep -a gnome-shell | cut -c1-80; sha256sum "$SDK/r36/gst/libgstnveglglessink.so" "$SO"; } > "$OUT/precheck.txt" 2>&1
	for f in "$SDK"/r36/gst/*.so; do [ "$(basename "$f")" = libgstnveglglessink.so ] || ln -sf "$f" "$OUT/gst/"; done
	cp "$SO" "$OUT/gst/libgstnveglglessink.so"
	emit D05X.precheck PASS "gnome_wayland_socket_plugin_sha_ok" precheck.txt
fi

# ---- 1: the overlay resolves nveglglessink to the rebuilt file ----
if dep D05X.precheck; then
	GST_PLUGIN_PATH_1_0="$NEW_GSTP" GST_REGISTRY_1_0="$OUT/registry-inspect.bin" gst-inspect-1.0 nveglglessink > "$OUT/inspect.txt" 2>&1
	if grep -q "Filename.*$OUT/gst/libgstnveglglessink.so" "$OUT/inspect.txt" && grep -q 'ivisurf-id' "$OUT/inspect.txt"; then
		emit D05X.inspect PASS overlay_filename_is_rebuilt_plugin inspect.txt
	else emit D05X.inspect FAIL overlay_does_not_resolve_rebuilt_plugin inspect.txt; fi
else emit D05X.inspect BLOCKED dependency_D05X.precheck -; fi

# ---- 2: stock R36 sink under mutter (shows why the rebuild is needed: the stock plugin finds no shell protocol that mutter offers) ----
if dep D05X.precheck; then
	r=$(run_sink stock "$STOCK_GSTP" 20 -q videotestsrc num-buffers=60 ! nvvidconv ! 'video/x-raw(memory:NVMM),format=RGBA' ! nveglglessink winsys=wayland)
	echo "$r" > "$OUT/stock.summary"
	if [ "$(wl stock "Can't find compositor or shell")" -gt 0 ] && [ "$(wl stock 'wl_registry@.*global.*"wl_shell"')" = 0 ] \
		&& [ "$(wl stock 'wl_registry@.*global.*"xdg_wm_base"')" -gt 0 ]; then
		emit D05X.stock_witness PASS stock_sink_finds_no_wl_shell_ivi_mutter_offers_xdg_wm_base stock.log,stock.wl.gz
	else emit D05X.stock_witness FAIL "stock_behaviour_differs_from_root_cause($r)" stock.log,stock.wl.gz; fi
else emit D05X.stock_witness BLOCKED dependency_D05X.precheck -; fi

# ---- 3: rebuilt sink, NVMM input, 300 frames ----
check_xdg() { # label -> reason or empty when every protocol and vendor check holds
	l=$1 rc=$2 egl=$3 forb=$4
	[ "$rc" = 0 ] || { echo "rc_$rc"; return; }
	[ "$egl" -gt 0 ] || { echo maps_no_libEGL_nvidia; return; }
	[ "$forb" = 0 ] || { echo maps_mesa_loaded; return; }
	[ "$(wl "$l" 'xdg_wm_base@[0-9]*\.get_xdg_surface')" -gt 0 ] || { echo no_get_xdg_surface; return; }
	[ "$(wl "$l" 'xdg_surface@[0-9]*\.get_toplevel')" -gt 0 ] || { echo no_xdg_toplevel; return; }
	[ "$(wl "$l" 'xdg_surface@[0-9]*\.ack_configure')" -gt 0 ] || { echo no_ack_configure; return; }
	[ "$(wl "$l" 'wl_display@1\.error')" = 0 ] || { echo wayland_protocol_error; return; }
	[ "$(wl "$l" 'wl_shell_surface')" = 0 ] || { echo used_wl_shell; return; }
	[ "$(gsterr "$l")" = 0 ] || { echo gst_error_on_stderr; return; }
	[ "$(gstcrit "$l")" = 0 ] || { echo glib_critical_or_nvmm_reject_on_stderr; return; }
	echo ""
}
run_case() { # step label pipeline...
	st=$1 l=$2; shift 2
	if ! dep D05X.inspect; then emit "$st" BLOCKED dependency_D05X.inspect -; return; fi
	r=$(run_sink "$l" "$NEW_GSTP" 60 "$@"); echo "$r" > "$OUT/$l.summary"
	rc=$(echo "$r" | sed -n 's/.* rc=\([0-9]*\).*/\1/p'); egl=$(echo "$r" | sed -n 's/.*egl_nvidia=\([0-9]*\).*/\1/p')
	forb=$(echo "$r" | sed -n 's/.*forbidden=\([0-9]*\).*/\1/p')
	why=$(check_xdg "$l" "$rc" "$egl" "$forb")
	pings=$(wl "$l" 'xdg_wm_base@[0-9]*\.ping'); pongs=$(wl "$l" 'xdg_wm_base@[0-9]*\.pong')
	echo "pings=$pings pongs=$pongs" >> "$OUT/$l.summary"
	[ "$pings" = "$pongs" ] || why=${why:-ping_${pings}_pong_${pongs}}
	if [ -z "$why" ]; then emit "$st" PASS "xdg_toplevel_nvidia_egl_rc0_pings_answered_${pongs}" "$l.log,$l.wl.gz,maps.$l,$l.summary"
	else emit "$st" FAIL "$why" "$l.log,$l.wl.gz,maps.$l,$l.summary"; fi
}
run_case D05X.xdg_nvmm xdg-nvmm -q videotestsrc num-buffers=300 ! nvvidconv ! 'video/x-raw(memory:NVMM),format=RGBA' ! nveglglessink winsys=wayland
# ---- 4: system-memory input (the CPU upload path of the same sink) ----
run_case D05X.xdg_sysmem xdg-sys -q videotestsrc num-buffers=300 ! video/x-raw,format=RGBA,width=640,height=480 ! nveglglessink winsys=wayland
# ---- 5: longer run (~30 s at 30 fps) so mutter's ping interval is exercised; pings must be answered ----
run_case D05X.xdg_long xdg-long -q videotestsrc num-buffers=900 is-live=true ! nvvidconv ! 'video/x-raw(memory:NVMM),format=RGBA' ! nveglglessink winsys=wayland

# summary: the test passes when the rebuilt sink passes under GNOME; stock_witness does not count
f=""; o=""
for s in D05X.inspect D05X.xdg_nvmm D05X.xdg_sysmem D05X.xdg_long; do
	case "$RESULTS" in *" $s=PASS"*) ;; *" $s=FAIL"*) f="$f+$s" ;; *) o="$o+$s" ;; esac
done
if [ -n "$f" ]; then emit D05X FAIL "failed$f" steps.txt; elif [ -n "$o" ]; then emit D05X BLOCKED "open$o" steps.txt
else emit D05X PASS rebuilt_nveglglessink_xdg_shell_under_gnome steps.txt; fi
echo "OUT=$OUT pass=$PASSN fail=$FAILN"
