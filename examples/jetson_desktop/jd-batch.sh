#!/bin/sh
# SPDX-License-Identifier: MIT
# Nano Reborn: on-device test run for the Jetson desktop bundle (JetPack-style desktop apps on the
# Ubuntu 24.04 GNOME desktop).  Run as root from the extracted kit directory on a Jetson Nano that already has
# the GNOME desktop with the NVIDIA graphics stack (kernel 7.2.8 with nvgpu), HDMI connected.
#
#   sh ./jd-batch.sh [--user jetson] [--start-session] [--stop-session] [--seconds 15]
#                    [--uninstall-at-end] [--skip-install] [--relogin] [--upgrade] [--online] [--only vulkan|desktop] [--login-window S]
#
# Every step prints: STEP name=<n> result=PASS|FAIL|BLOCKED|NOT_RUN rc=<rc> reason=<r> evidence=<files>
# Order: install and file checks, read-only tools, the Jetson-IO sandbox, GUI steps (session, wallpaper,
# icons, launches, GPU demos, player, camera), the stock JetPack application set (one app_<id> / browser_<id>
# step per application from apps.tsv: launch through its desktop entry, window seen on AT-SPI or X11, no Mesa
# object; browsers load a local page and https; LibreOffice converts and opens a document; Totem and Rhythmbox
# play over MPRIS with the decoder labelled), then the power steps that change CPU hotplug/clocks
# (nvpmodel 5W/MAXN, indicator mode switch, boot service, jetson_clocks), then cleanup.  Dependents of a
# failed step are BLOCKED; a kernel Oops BLOCKs every later step.  GPU steps require NVIDIA EGL objects in
# the process and no Mesa/gallium/llvmpipe/swrast object: software rendering never counts as a pass.
# Real /boot is never written (Jetson-IO runs in a private mount namespace on a tmpfs copy of the files it
# reads); no reboot; no UART.  Reverse with: sh /var/lib/jetson-desktop/jd-uninstall.sh [--user-icons]
set -u
DUSER=jetson START=0 STOP=0 SECS=15 UNINSTALL=0 SKIPINST=0 RELOGIN=0 ONLY="" UPGRADE=0 ONLINE=0 FLSECS=240
while [ $# -gt 0 ]; do
	case "$1" in
	--user) DUSER=$2; shift 2 ;;
	--start-session) START=1; shift ;;
	--stop-session) STOP=1; shift ;;
	--seconds) SECS=$2; shift 2 ;;
	--uninstall-at-end) UNINSTALL=1; shift ;;
	--skip-install) SKIPINST=1; shift ;;
	--relogin) RELOGIN=1; shift ;;   # restart the GDM autologin session after a live install (closes the user's apps)
	--only) ONLY=$2; shift 2 ;;      # "vulkan" runs only preflight, install, session and the Vulkan steps
	--upgrade) UPGRADE=1; shift ;;   # install over an earlier kit version (jd-install.sh --upgrade)
	--online) ONLINE=1; shift ;;     # packages from the network pools instead of the kit's debs (opt-in)
	--login-window) FLSECS=$2; shift 2 ;;   # first_login_load measurement window in seconds (default 240)
	*) echo "usage: $0 [--user U] [--start-session] [--stop-session] [--seconds S] [--uninstall-at-end] [--skip-install] [--relogin] [--upgrade] [--online] [--only vulkan|desktop] [--login-window S]" >&2; exit 2 ;;
	esac
done
KIT=$(pwd)
RUN=$KIT/run
STATE=/var/lib/jetson-desktop
TSTATE=$RUN/state
mkdir -p "$RUN" "$TSTATE"
UIDN=$(id -u "$DUSER" 2>/dev/null || echo "")
FORBID='mesa|gallium|swrast|llvmpipe|libLLVM|_dri\.so|dri_gbm'
GPU=/sys/devices/platform/57000000.gpu
DEVF=/sys/class/devfreq/57000000.gpu
DEMOS=/opt/nvidia/graphics_demos
PASSN=0 FAILN=0 BLOCKN=0 NRN=0 OOPS_IN="" RESULTS=""
ICONS="chromium-browser gnome-terminal nv_camera nv_devzone nv_forums nv_graphics_demos nv_jetson_io nv_jetson_projects nv_jetson_zoo nv_l4t_readme nv_tegrastats nv_video_player"

# ---- step machinery ----
result_of() { printf '%s\n' "$RESULTS" | sed -n "s/^$1=//p" | tail -n 1; }
emit() {
	echo "STEP name=$1 result=$2 rc=$3 reason=$4 evidence=$5"
	RESULTS="$RESULTS
$1=$2"
	case "$2" in PASS) PASSN=$((PASSN + 1)) ;; FAIL) FAILN=$((FAILN + 1)) ;;
	BLOCKED) BLOCKN=$((BLOCKN + 1)) ;; NOT_RUN) NRN=$((NRN + 1)) ;; esac
}
oops_re='Oops|BUG:|Internal error|Unable to handle kernel|kernel panic'
step() { # name deps fn ; deps "-" = none
	name=$1 deps=$2 fn=$3
	if [ "$deps" != "-" ]; then
		for d in $deps; do
			r=$(result_of "$d")
			if [ "$r" != PASS ]; then emit "$name" BLOCKED - "dependency_${d}_${r:-missing}" -; return; fi
		done
	fi
	if [ -n "$OOPS_IN" ]; then emit "$name" BLOCKED - "kernel_oops_in_$OOPS_IN" -; return; fi
	dmesg > "$RUN/$name.dmesg.before" 2>/dev/null || : > "$RUN/$name.dmesg.before"
	REASON=ok EVID=- SKIPRES=""
	"$fn" > "$RUN/$name.out" 2>&1
	rc=$?
	dmesg > "$RUN/$name.dmesg.after" 2>/dev/null || : > "$RUN/$name.dmesg.after"
	grep -vxFf "$RUN/$name.dmesg.before" "$RUN/$name.dmesg.after" > "$RUN/$name.dmesg.delta"
	if grep -Eq "$oops_re" "$RUN/$name.dmesg.delta"; then
		OOPS_IN=$name
		emit "$name" FAIL "$rc" kernel_oops_in_dmesg_delta "run/$name.out,run/$name.dmesg.delta"
	elif [ -n "$SKIPRES" ]; then emit "$name" "$SKIPRES" "$rc" "$REASON" "run/$name.out${EVID:+,$EVID}"
	elif [ "$rc" -eq 0 ]; then emit "$name" PASS 0 "$REASON" "run/$name.out${EVID:+,$EVID}"
	elif session_regrade "$name" >> "$RUN/$name.out" 2>&1; then emit "$name" BLOCKED "$rc" "$REASON" "run/$name.out${EVID:+,$EVID}"
	else emit "$name" FAIL "$rc" "$REASON" "run/$name.out${EVID:+,$EVID}"; fi
}

# ---- helpers ----
maps_check() { # pid label -> run/maps.<label>; "forbidden=N nvidia_egl=N eglcore=N r36=N r32=N decoder=N"
	awk '{print $6}' "/proc/$1/maps" 2>/dev/null | grep '\.so' | sort -u > "$RUN/maps.$2"
	printf 'forbidden=%s nvidia_egl=%s eglcore=%s r36=%s r32=%s decoder=%s\n' \
		"$(grep -Ec "$FORBID" "$RUN/maps.$2")" "$(grep -c 'libEGL_nvidia' "$RUN/maps.$2")" \
		"$(grep -c 'libnvidia-eglcore' "$RUN/maps.$2")" "$(grep -c '/opt/nvidia-gfx-r36/' "$RUN/maps.$2")" \
		"$(grep -c '/opt/nvidia-gfx-r32/' "$RUN/maps.$2")" \
		"$(grep -Ec 'libv4l2_nvvideocodec|libnvmmlite_video|libtegrav4l2' "$RUN/maps.$2")"
}
field() { printf '%s\n' "$1" | sed -n "s/.*$2=\([0-9]*\).*/\1/p"; }
wait_pgrep() { # seconds pgrep-args... -> newest pid
	s=$1; shift; i=0
	while [ $i -lt "$s" ]; do p=$(pgrep -n "$@") && { echo "$p"; return 0; }; sleep 1; i=$((i + 1)); done
	return 1
}
SHELLPID=""
uenv_refresh() { runuser -u "$DUSER" -- env XDG_RUNTIME_DIR="/run/user/$UIDN" systemctl --user show-environment > "$RUN/user-env.txt" 2>&1; }
senv() {
	v=$(sed -n "s/^$1=//p" "$RUN/user-env.txt" 2>/dev/null | head -n 1)
	[ -n "$v" ] || v=$(tr '\0' '\n' < "/proc/$SHELLPID/environ" 2>/dev/null | sed -n "s/^$1=//p" | head -n 1)
	printf '%s' "$v"
}
xauth_file() {
	xa=$(senv XAUTHORITY)
	[ -n "$xa" ] && [ -e "$xa" ] || xa=$(ls -t /run/user/"$UIDN"/.mutter-Xwaylandauth.* 2>/dev/null | head -n 1)
	printf '%s' "$xa"
}
in_session() { # [VAR=VAL ...] cmd args: inside the user's systemd manager with the session's display variables
	ex=""
	while [ $# -gt 0 ]; do case "$1" in *=*) ex="$ex $1"; shift ;; *) break ;; esac; done
	wd=$(senv WAYLAND_DISPLAY); xa=$(xauth_file); dp=$(senv DISPLAY)
	se=""
	for kv in WAYLAND_DISPLAY="${wd:-wayland-0}" DISPLAY="${dp:-:0}" ${xa:+XAUTHORITY=$xa} XDG_SESSION_TYPE=wayland \
		XDG_CURRENT_DESKTOP=ubuntu:GNOME __GLX_VENDOR_LIBRARY_NAME=nvidia $ex; do se="$se --setenv=$kv"; done
	# shellcheck disable=SC2086
	runuser -u "$DUSER" -- env XDG_RUNTIME_DIR="/run/user/$UIDN" DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/$UIDN/bus" \
		systemd-run --user --quiet --wait --pipe --collect -p RuntimeMaxSec="${RTMAX:-300}" $se "$@" < /dev/null
}
in_session_bg() { # unit cmd args: start a transient user service (no wait)
	u=$1; shift
	wd=$(senv WAYLAND_DISPLAY); xa=$(xauth_file); dp=$(senv DISPLAY)
	runuser -u "$DUSER" -- env XDG_RUNTIME_DIR="/run/user/$UIDN" DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/$UIDN/bus" \
		systemd-run --user --quiet --collect --unit="$u" --setenv=WAYLAND_DISPLAY="${wd:-wayland-0}" --setenv=DISPLAY="${dp:-:0}" \
		${xa:+--setenv=XAUTHORITY=$xa} --setenv=XDG_SESSION_TYPE=wayland --setenv=XDG_CURRENT_DESKTOP=ubuntu:GNOME \
		--setenv=__GLX_VENDOR_LIBRARY_NAME=nvidia "$@" < /dev/null
}
in_session_launch() { # unit cmd args: transient user service whose spawned children outlive the launcher
	u=$1; shift
	wd=$(senv WAYLAND_DISPLAY); xa=$(xauth_file); dp=$(senv DISPLAY)
	runuser -u "$DUSER" -- env XDG_RUNTIME_DIR="/run/user/$UIDN" DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/$UIDN/bus" \
		systemd-run --user --quiet --collect --unit="$u-$(date +%s%N | cut -c10-16)" -p KillMode=process \
		--setenv=WAYLAND_DISPLAY="${wd:-wayland-0}" --setenv=DISPLAY="${dp:-:0}" ${xa:+--setenv=XAUTHORITY=$xa} \
		--setenv=XDG_SESSION_TYPE=wayland --setenv=XDG_CURRENT_DESKTOP=ubuntu:GNOME --setenv=__GLX_VENDOR_LIBRARY_NAME=nvidia \
		"$@" < /dev/null
}
ustop() { runuser -u "$DUSER" -- env XDG_RUNTIME_DIR="/run/user/$UIDN" systemctl --user stop "$1" > /dev/null 2>&1; }
# The session's own state, recorded by s_session and after every raw FAIL of a desktop window step.  In a test under a
# temporary GDM autologin no new window was activated, while a greeter-login session passed.  Autologin does not unlock
# the login keyring (no password reaches pam_gnome_keyring), so the first Secret Service client raises GNOME Shell's
# system-modal keyring prompt (see also vk_screen below).  The keyring itself is never unlocked, created or changed here;
# the queries are read-only properties.
SECRET_CLIENT=0
session_state() { # -> "service=S locked_hint=X idle_hint=X shield=0|1|? keyring=unlocked|locked|absent|?"
	sid=$(loginctl list-sessions --no-legend 2>/dev/null | awk -v u="$DUSER" '$3 == u && $4 == "seat0" { print $1; exit }')
	svc="" lh="" ih=""
	[ -n "$sid" ] && { svc=$(loginctl show-session "$sid" -p Service --value 2>/dev/null)
		lh=$(loginctl show-session "$sid" -p LockedHint --value 2>/dev/null); ih=$(loginctl show-session "$sid" -p IdleHint --value 2>/dev/null); }
	sh=$(RTMAX=15 in_session gdbus call --session --dest org.gnome.ScreenSaver --object-path /org/gnome/ScreenSaver \
		--method org.gnome.ScreenSaver.GetActive 2>&1)
	case "$sh" in *true*) sh=1 ;; *false*) sh=0 ;; *) sh='?' ;; esac
	k=$(RTMAX=15 in_session gdbus call --session --dest org.freedesktop.secrets --object-path /org/freedesktop/secrets/aliases/default \
		--method org.freedesktop.DBus.Properties.Get org.freedesktop.Secret.Collection Locked 2>&1)
	case "$k" in *'(<true>,)'*) k=locked ;; *'(<false>,)'*) k=unlocked ;; *Error*) k=absent ;; *) k='?' ;; esac
	# pending Secret Service prompts (gnome-keyring exports each under /org/freedesktop/secrets/prompt/): GNOME Shell
	# shows such a prompt system-modal, which also keeps other new windows from being activated
	pr=$(RTMAX=15 in_session gdbus introspect --session --dest org.freedesktop.secrets --object-path /org/freedesktop/secrets/prompt 2>&1)
	case "$pr" in *Error*|'') pr='?' ;; *) pr=$(printf '%s\n' "$pr" | grep -Ec '^[[:space:]]+node [^ ]+ \{') ;; esac   # child nodes only
	echo "service=${svc:-?} locked_hint=${lh:-?} idle_hint=${ih:-?} shield=$sh keyring=$k keyring_prompts=$pr"
}
# A raw FAIL of a desktop window step is BLOCKED (never PASS) when the session itself could not give a window focus or
# a Secret Service client its keyring: the screen shield is up, or the login keyring is not unlocked and the step's own
# processes mapped libsecret (SECRET_CLIENT, set by s_app/s_browser from their maps), or a Secret Service prompt is
# pending (system-modal in GNOME Shell, whichever client raised it).  The raw reason is kept.
session_regrade() { # step -> 0 (REASON rewritten) when the raw FAIL is regraded BLOCKED
	case "$1" in player|browser_*|app_*) ;; *) return 1 ;; esac
	ss=$(session_state); echo "SESSION_STATE after_raw_fail step=$1 $ss secret_client=$SECRET_CLIENT"
	case "$ss" in *" locked_hint=yes"*|*" shield=1"*)
		REASON=session_screen_locked_raw_fail_$REASON; return 0 ;; esac
	case "$ss" in *" keyring_prompts=0"*|*" keyring_prompts=?"*) ;; *" keyring_prompts="*)
		REASON=system_modal_keyring_prompt_pending_raw_fail_$REASON; return 0 ;; esac
	case "$ss" in *" keyring=unlocked"*) return 1 ;; esac
	[ "$SECRET_CLIENT" = 1 ] || return 1
	k=$(printf '%s' "$ss" | sed -n 's/.* keyring=\([^ ]*\).*/\1/p'); sv=$(printf '%s' "$ss" | sed -n 's/^service=\([^ ]*\).*/\1/p')
	REASON=login_keyring_${k}_in_${sv}_session_secret_service_client_raw_fail_$REASON; return 0
}
secret_mapped() { # pids -> 1 when any of them maps libsecret
	for p in $1; do awk '{print $6}' "/proc/$p/maps" 2>/dev/null | grep -q '/libsecret-1\.so' && { echo 1; return; }; done; echo 0
}
gpu_sample() {
	r=$(cat $GPU/is_railgated 2>/dev/null); l=$(cat $GPU/load 2>/dev/null)
	echo "GPU t=$(date +%s.%N | cut -c1-14) railgated=${r:-?} load=${l:-?} cur_freq=$(cat $DEVF/cur_freq 2>/dev/null) max_freq=$(cat $DEVF/max_freq 2>/dev/null)"
}
gpu_sampler() { n=$(($2 * 2)); i=0; while [ $i -lt $n ]; do gpu_sample; sleep 0.5; i=$((i + 1)); done > "$1"; }
gpu_summary() {
	awk '/^GPU / { n++; r=""; l=0; f=0
		for (i = 2; i <= NF; i++) { split($i, a, "="); if (a[1] == "railgated") r = a[2]; if (a[1] == "load") l = a[2] + 0; if (a[1] == "cur_freq") f = a[2] + 0 }
		if ((r == "no" || r == "0") && l > 0) act++; if (l > ml) ml = l; if (f > mf) mf = f }
		END { printf "samples=%d active=%d max_load=%d max_cur_freq=%d\n", n, act, ml, mf }' "$1"
}
desk_dir() { runuser -u "$DUSER" -- env HOME="$UHOME" xdg-user-dir DESKTOP 2>/dev/null || echo "$UHOME/Desktop"; }
UHOME=$(getent passwd "$DUSER" | cut -d: -f6)

# ---- steps ----
s_preflight() {
	grep -q ' /sys/kernel/debug ' /proc/mounts || mount -t debugfs debugfs /sys/kernel/debug
	echo "id=$(id -u) kernel=$(uname -r) user=$DUSER uid=$UIDN home=$UHOME"
	for s in /sys/class/drm/card*-*/status; do echo "$s $(cat "$s")"; done
	echo "devfreq=$(ls -d $DEVF 2>/dev/null) nvgpu_foreign_dmabuf=$(cat /sys/module/nvgpu/parameters/foreign_dmabuf 2>/dev/null || echo absent)"
	dpkg-query -W gdm3 gnome-shell gnome-shell-extension-desktop-icons-ng gnome-shell-extension-appindicator 2>&1
	ls -d /opt/nvidia-gfx-r36/current /usr/share/glvnd/egl_vendor.d/10_nvidia.json 2>&1
	echo "cpufreq_table=$(cat /sys/devices/system/cpu/cpufreq/policy0/scaling_available_frequencies 2>/dev/null)"
	echo "gpu_table=$(cat $DEVF/available_frequencies 2>/dev/null)"
	echo "root_free_mb=$(df -Pm / | awk 'NR==2 {print $4}') (the application set needs about 2.9 GB free before install)"
	echo "emc_rates=$(cat /sys/kernel/debug/emc/available_rates 2>/dev/null) emc_min=$(cat /sys/kernel/debug/emc/min_rate 2>/dev/null) emc_max=$(cat /sys/kernel/debug/emc/max_rate 2>/dev/null)"
	[ "$(id -u)" = 0 ] || { REASON=not_root; return 1; }
	sha256sum -c SHA256SUMS > "$RUN/sha256.check" 2>&1 || { REASON=kit_sha256_mismatch; return 1; }
	[ -n "$UIDN" ] || { REASON=no_user_$DUSER; return 1; }
	case "$(uname -r)" in 7.2.8*) ;; *) REASON=kernel_not_7.2.8; return 1 ;; esac
	dpkg-query -W -f='${Status}\n' gnome-shell 2>/dev/null | grep -q 'install ok installed' || { REASON=gnome_desktop_not_installed; return 1; }
	[ -f /usr/share/glvnd/egl_vendor.d/10_nvidia.json ] || { REASON=no_nvidia_glvnd_vendor; return 1; }
	REASON=ok
}
s_install() {
	EVID=run/install.log
	if [ "$SKIPINST" = 1 ] && [ ! -e "$STATE/installed" ]; then REASON=skip_install_but_not_installed; return 1; fi
	set --
	[ "$UPGRADE" = 1 ] && set -- "$@" --upgrade
	[ "$ONLINE" = 1 ] && set -- "$@" --online
	sh ./jd-install.sh "$@" > "$RUN/install.log" 2>&1; rc=$?   # verifies instead when already installed
	tail -n 5 "$RUN/install.log"
	cp "$STATE/installed-delta.txt" "$RUN/" 2>/dev/null
	[ $rc -eq 0 ] || { REASON=jd_install_rc_$rc; return 1; }
	REASON=installed_$(wc -l < "$STATE/created-files.txt")_files_$(cat "$STATE/installed-delta.txt" 2>/dev/null | wc -l)_packages
}
gs_default() { # desktop schema key -> default value (memory backend: system defaults only)
	env -i HOME=/nonexistent PATH=/usr/bin:/bin GSETTINGS_BACKEND=memory XDG_CURRENT_DESKTOP="$1" gsettings get "$2" "$3" 2>&1
}
s_files_verify() {
	bad=0
	sh ./jd-install.sh > "$RUN/files_verify.reinstall" 2>&1 || bad=$((bad + 1))
	tail -n 2 "$RUN/files_verify.reinstall"
	W="'file:///usr/share/backgrounds/nano-reborn/nano-reborn-wallpaper.svg'"
	for d in ubuntu:GNOME GNOME; do
		for k in picture-uri picture-uri-dark; do
			v=$(gs_default "$d" org.gnome.desktop.background $k); echo "default[$d] background.$k=$v"
			[ "$v" = "$W" ] || bad=$((bad + 1))
		done
		v=$(gs_default "$d" org.gnome.desktop.screensaver picture-uri); echo "default[$d] screensaver.picture-uri=$v"
		[ "$v" = "$W" ] || bad=$((bad + 1))
	done
	v=$(gs_default GNOME-Greeter:GNOME org.gnome.login-screen logo); echo "default[greeter] login-screen.logo=$v"
	[ "$v" = "'/usr/share/backgrounds/nano-reborn/nano-reborn-logo.svg'" ] || bad=$((bad + 1))
	v=$(gs_default ubuntu:GNOME org.gnome.shell favorite-apps); echo "default[ubuntu] favorite-apps=$v"
	# the stock JetPack 4.6 dock (ubuntu-settings 18.04.7 favourites mapped to Noble ids)
	[ "$v" = "['firefox.desktop', 'thunderbird.desktop', 'org.gnome.Nautilus.desktop', 'org.gnome.Rhythmbox3.desktop', 'libreoffice-writer.desktop', 'org.gnome.Software.desktop', 'yelp.desktop']" ] || bad=$((bad + 1))
	for f in /usr/share/backgrounds/nano-reborn/nano-reborn-wallpaper.svg /usr/share/backgrounds/nano-reborn/nano-reborn-logo.svg /opt/nvidia/jetson-desktop/nvgst/bin/nvgstplayer-1.0 \
		/opt/nvidia/jetson-desktop/nvgst/bin/nvgstcapture-1.0 /opt/nvidia/jetson-io/jetson-io.py /boot/tegra210-p3450-0000-jnr-hdr40.dtbo \
		/boot/tegra210-p3450-0000-jnr-m2ke.dtbo /boot/tegra210-p3450-0000-jnr-adafruit-sph0645lm4h.dtbo \
		/boot/tegra210-p3450-0000-jnr-adafruit-uda1334a.dtbo /boot/tegra210-p3450-0000-jnr-fe-pi-audio.dtbo \
		/boot/tegra210-p3450-0000-jnr-mcp251x.dtbo /boot/tegra210-p3450-0000-jnr-respeaker-4-mic-array.dtbo \
		/boot/tegra210-p3450-0000-jnr-respeaker-4-mic-lin-array.dtbo; do
		[ -s "$f" ] && echo "present $f" || { echo "MISSING $f"; bad=$((bad + 1)); }
	done
	for ws in wayland x11; do for d in gears gearscube bubble ctree eglstreamcube; do [ -x "$DEMOS/$ws/$d" ] || { echo "MISSING $DEMOS/$ws/$d"; bad=$((bad + 1)); }; done; done
	n=$(ls /etc/skel/Desktop/*.desktop 2>/dev/null | wc -l); echo "skel_desktop_files=$n"; [ "$n" = 12 ] || bad=$((bad + 1))
	echo "nvpmodel.conf -> $(readlink /etc/nvpmodel.conf)"
	pkaction --action-id org.nanoreborn.nvpmodel-set --verbose 2>&1 | head -n 8
	pkaction --action-id org.nanoreborn.nvpmodel-set > /dev/null 2>&1 || bad=$((bad + 1))
	echo "nvpmodel.service enabled=$(systemctl is-enabled nvpmodel.service 2>&1)"
	# the application set must not bring Mesa back: diverts intact, NVIDIA the only EGL vendor, no lavapipe
	nd=$(dpkg-divert --list 2>/dev/null | grep -c 'jnr-mesa-off'); echo "mesa_diverts=$nd"
	echo "egl_vendors=$(ls /usr/share/glvnd/egl_vendor.d/ 2>/dev/null | tr '\n' ' ') vulkan_icds=$(ls /usr/share/vulkan/icd.d/ 2>/dev/null | tr '\n' ' ')"
	dpkg-query -W -f='${Status}' mesa-vulkan-drivers 2>/dev/null | grep -q 'install ok installed' && { echo "mesa-vulkan-drivers INSTALLED"; bad=$((bad + 1)); }
	[ "$(ls /usr/share/glvnd/egl_vendor.d/ 2>/dev/null)" = 10_nvidia.json ] || bad=$((bad + 1))
	for icd in /usr/share/vulkan/icd.d/*lvp*; do [ -e "$icd" ] && { echo "lavapipe ICD present: $icd"; bad=$((bad + 1)); }; done
	echo "nvcodec_diverted=$(dpkg-divert --list /usr/lib/aarch64-linux-gnu/gstreamer-1.0/libgstnvcodec.so | grep -c jetson-desktop-off)"
	[ -e /usr/lib/aarch64-linux-gnu/gstreamer-1.0/libgstnvcodec.so ] && { echo "libgstnvcodec.so still in the plugin dir"; bad=$((bad + 1)); }
	echo "totem_diverted=$(dpkg-divert --list /usr/bin/totem | grep -c jetson-desktop-off) wrapper=$(head -c 2 /usr/bin/totem) real=$(test -x /usr/lib/jetson-desktop-off/totem && echo yes)"
	[ -x /usr/lib/jetson-desktop-off/totem ] && [ "$(head -c 2 /usr/bin/totem)" = '#!' ] || { echo "totem wrapper/diversion missing"; bad=$((bad + 1)); }
	echo "third_party: $(dpkg-query -W -f='${Package}=${Version} ' firefox thunderbird chromium 2>&1)"
	apt-cache policy firefox thunderbird chromium 2>/dev/null | grep -E '^[a-z]|Candidate|Installed' | tr '\n' ' '; echo
	for x in firefox thunderbird chromium; do
		dpkg-query -W -f='${Version}' "$x" 2>/dev/null | grep -q snap && { echo "$x is the snap wrapper"; bad=$((bad + 1)); }
	done
	[ $bad = 0 ] || { REASON=checks_failed_$bad; return 1; }
	REASON=files_schema_defaults_skel_polkit_mesa_diverts_debs_ok
}
s_tegrastats() {
	systemctl start jnr-clock-rates.socket || { REASON=clock_rates_socket; return 1; }
	# as an ordinary user: that is who must see the memory load
	# the first lines may come before the service has started
	runuser -u nobody -- tegrastats --interval 500 --count 10 > "$RUN/tegrastats-all.txt" 2>&1; rc=$?
	tail -n 4 "$RUN/tegrastats-all.txt" > "$RUN/tegrastats.txt"
	cat "$RUN/tegrastats.txt"; EVID=run/tegrastats.txt
	[ $rc = 0 ] || { REASON=rc_$rc; return 1; }
	n=$(grep -c 'RAM .*CPU \[.*GR3D_FREQ .*@' "$RUN/tegrastats.txt")
	[ "$n" = 4 ] || { REASON=lines_with_ram_cpu_gr3d_$n; return 1; }
	n=$(grep -cE ' IRAM [0-9]+/252kB\(lfb [0-9]+kB\) .* EMC_FREQ [0-9]+%@[0-9]+ .* VIC_FREQ [0-9]+%@[0-9]+ APE [0-9]+ ' "$RUN/tegrastats.txt")
	[ "$n" = 4 ] || { REASON=lines_with_iram_emc_load_vic_ape_$n; return 1; }
	runuser -u nobody -- tegrastats > /dev/null 2>&1 & p=$!
	sleep 2; runuser -u nobody -- tegrastats --stop; r=$?
	sleep 1; ! kill -0 "$p" 2> /dev/null && [ $r = 0 ] || { kill "$p" 2> /dev/null; REASON=stop_failed_rc_$r; return 1; }
	REASON=4_lines_as_ordinary_user_and_stop
}
s_header_sfio() { # jnr-header-sfio.service: 40-pin special-function pads from tegra-gpio GPIO mode to SFIO
	EVID="run/header_sfio.out"
	echo "gpiochips: $(for c in /sys/class/gpio/gpiochip*; do printf '%s=%s(base %s) ' "${c##*/}" "$(cat "$c/label")" "$(cat "$c/base")"; done)"
	echo "enabled=$(systemctl is-enabled jnr-header-sfio.service 2>&1) active_before=$(systemctl is-active jnr-header-sfio.service 2>&1)"
	ls -d /sys/class/gpio/gpio[0-9]* 2> /dev/null | tr '\n' ' ' > "$RUN/sfio-exported.before"
	journalctl -b -u jnr-header-sfio.service --no-pager -o cat 2> /dev/null | sed 's/^/boot: /' | tail -n 30
	systemctl restart jnr-header-sfio.service; r=$?
	journalctl -u jnr-header-sfio.service --no-pager -o cat -n 40 2> /dev/null | sed 's/^/now: /'
	sum=$(journalctl -u jnr-header-sfio.service --no-pager -o cat -n 40 2> /dev/null | grep 'summary' | tail -n 1)
	ls -d /sys/class/gpio/gpio[0-9]* 2> /dev/null | tr '\n' ' ' > "$RUN/sfio-exported.after"
	cmp -s "$RUN/sfio-exported.before" "$RUN/sfio-exported.after" || { REASON=exported_gpio_set_changed; return 1; }
	# every special-function header pad that is not claimed must now be SFIO (tegra_gpio CNF bit clear)
	bad=""
	while IFS="$(printf '\t')" read -r pin pad off; do
		case "$pin" in ''|\#*) continue ;; esac
		l=$(grep "^pin $off (" /sys/kernel/debug/pinctrl/700008d4.pinmux/pinmux-pins | head -n 1)
		f=$(printf '%s\n' "$l" | sed -n 's/.* function \([^ ]*\) group .*/\1/p')
		case "$f" in ''|gpio|rsvd*) continue ;; esac
		case "$l" in *'(GPIO UNCLAIMED)'*) ;; *) continue ;; esac
		v=$(awk -v k="$((off / 32)):$(((off / 8) % 4))" '$1 == k {print $2; exit}' /sys/kernel/debug/tegra_gpio)
		[ -n "$v" ] && [ $(((0x$v >> (off % 8)) & 1)) = 1 ] && bad="$bad$pin,"
		echo "pin $pin $pad function=$f cnf_byte=${v:-?}"
	done < /usr/share/jetson-desktop/header-pads.tsv
	[ $r = 0 ] && [ -n "$sum" ] || { REASON=service_rc_${r}_no_summary; return 1; }
	[ -z "$bad" ] || { REASON=still_gpio_mode_pins_${bad%,}; return 1; }
	REASON=$(printf '%s' "$sum" | sed 's/.*summary //; s/ /_/g')
}
s_jetson_io() {
	T=$(mktemp -d /run/jd-jio.XXXXXX); mkdir -p "$T/boot/extlinux" "$T/cwd"
	sha256sum /boot/extlinux/extlinux.conf > "$RUN/jio.extlinux.before"
	cp /boot/extlinux/extlinux.conf "$T/boot/extlinux/"
	def=$(sed -n 's/^DEFAULT[ \t]*//p' /boot/extlinux/extlinux.conf | head -n 1)
	fdt=$(awk -v d="$def" '$1=="LABEL"{l=$2} l==d && $1=="FDT"{print $2; exit}' /boot/extlinux/extlinux.conf)
	echo "default=$def fdt=$fdt"
	for n in spi@7000d400 spi@7000d600 pwm@7000a000 serial@70006040 i2c@7000c000 i2c@7000c400 i2s@702d1300; do
		f=$(find /sys/firmware/devicetree/base -maxdepth 3 -type d -name "$n" 2>/dev/null | head -n 1)
		echo "live_dt $n status=$(tr -d '\0' < "$f/status" 2>/dev/null || echo absent) path=${f:-none}"
	done
	ls /dev/spidev* /sys/class/pwm/pwmchip* 2>&1 | tr '\n' ' '; echo
	[ -n "$fdt" ] || { REASON=no_fdt_in_default_entry; rm -rf "$T"; return 1; }
	mkdir -p "$T$(dirname "$fdt")"; cp "$fdt" "$T$fdt"; cp /boot/*.dtbo "$T/boot/"
	cat > "$T/run.sh" <<-EOF
	set -e
	mount --bind "$T/boot" /boot
	cd "$T/cwd"
	python3 /opt/nvidia/jetson-io/config-by-function.py -l all
	python3 /opt/nvidia/jetson-io/config-by-hardware.py -l
	python3 /opt/nvidia/jetson-io/config-by-function.py -o dtb 1="pwm0 spi1"
	EOF
	unshare -m --propagation private sh "$T/run.sh"; rc=$?
	cp "$T/boot/extlinux/extlinux.conf" "$RUN/jio.extlinux.after" 2>/dev/null
	out=$(ls "$T"/boot/*user-custom.dtb 2>/dev/null | head -n 1)
	[ -n "$out" ] && cp "$out" "$RUN/jio.user-custom.dtb" && dtc -q -I dtb -O dts "$out" > "$RUN/jio.user-custom.dts" 2>/dev/null
	sha256sum /boot/extlinux/extlinux.conf > "$RUN/jio.extlinux.after-real"
	rm -rf "$T"
	EVID=run/jio.extlinux.after,run/jio.user-custom.dts
	cmp -s "$RUN/jio.extlinux.before" "$RUN/jio.extlinux.after-real" || { REASON=real_extlinux_changed; return 1; }
	[ $rc = 0 ] || { REASON=jetson_io_rc_$rc; return 1; }
	grep -q '^DEFAULT JetsonIO' "$RUN/jio.extlinux.after" || { REASON=no_jetsonio_default_in_sandbox; return 1; }
	sed -n '/exp-header-pinmux {/,/^\t\t};/p' "$RUN/jio.user-custom.dts" | grep -o 'nvidia,function = "[a-z0-9]*"' | sort -u | tee "$RUN/jio.functions"
	grep -q '"pwm0"' "$RUN/jio.functions" && grep -q '"spi1"' "$RUN/jio.functions" || { REASON=functions_not_in_dtb; return 1; }
	REASON=sandbox_dtb_and_entry_generated_real_boot_untouched
}
gdm_cycle() { # stop, wait until inactive, start.  Not "restart": the edition drop-in 50-jnr-getty-fallback.conf
	# starts getty@tty1 in ExecStopPost, which conflicts with gdm and cancels a restart job (GDM then stays down;
	# also seen with stand-in units on another computer).  The getty started by the stop is stopped again by gdm's Conflicts=.
	systemctl stop gdm
	i=0
	while systemctl is-active --quiet gdm && [ $i -lt 30 ]; do sleep 1; i=$((i + 1)); done
	sleep 1
	systemctl start gdm || { echo "gdm start failed"; systemctl --no-pager status gdm 2>&1 | tail -n 15; return 1; }
	echo "gdm cycled (stop, ${i}s, start): $(systemctl is-active gdm) getty@tty1=$(systemctl is-active getty@tty1)"
}
autologin_session() { # (re)start GDM with autologin for DUSER -> new SHELLPID
	[ -e "$TSTATE/custom.conf" ] || cp /etc/gdm3/custom.conf "$TSTATE/custom.conf"
	printf '[daemon]\nWaylandEnable=true\nDefaultSession=ubuntu.desktop\nAutomaticLoginEnable=true\nAutomaticLogin=%s\n[security]\n[xdmcp]\n[chooser]\n[debug]\n' "$DUSER" > /etc/gdm3/custom.conf
	touch /run/jnr-gnome-allow "$TSTATE/started-session"
	gdm_cycle || return 1
	SHELLPID=$(wait_pgrep 150 -u "$DUSER" -x gnome-shell) || return 1
	sleep 40
	uenv_refresh
}
s_session() {
	EVID=run/user-env.txt
	SHELLPID=$(pgrep -n -u "$DUSER" -x gnome-shell)
	if [ -z "$SHELLPID" ] && [ "$START" = 1 ]; then
		autologin_session || { REASON=no_user_gnome_shell_after_start; return 1; }
	elif [ -n "$SHELLPID" ] && [ "$RELOGIN" = 1 ] && [ "$(stat -c %Y /proc/"$SHELLPID")" -lt "$(stat -c %Y "$STATE/installed" 2>/dev/null || echo 0)" ]; then
		# A session that started before the install has not loaded what the bundle adds at login: the desktop-icons
		# extension (installed after the shell started), the icon seeding and the indicator autostarts.  The real
		# first login of an image has them; in a live install a new login is needed (otherwise the desktop icons extension is inactive).
		echo "session older than the install: re-login (GDM autologin restart)"
		autologin_session || { REASON=no_user_gnome_shell_after_relogin; return 1; }
		echo "relogin=done"
	fi
	[ -n "$SHELLPID" ] || { REASON=no_gnome_session_for_$DUSER; return 1; }
	uenv_refresh
	# /etc/environment.d is read when the user manager starts; mirror the bundle's own settings files into a live
	# session; session_restore unsets exactly the variables set here.  The bundle ships none (GStreamer ranks
	# are one merged value owned by the image, /etc/environment.d/99-jnr-gst-rank.conf, never mirrored or replaced here).
	# Record the image-owned autoplug ranks the media steps rely on (without them Totem may autoplug nvv4l2decoder).
	echo "image rank file: $(ls /etc/environment.d/99-jnr-gst-rank.conf 2>&1)"
	echo "session GST_PLUGIN_FEATURE_RANK=$(sed -n 's/^GST_PLUGIN_FEATURE_RANK=//p' "$RUN/user-env.txt")"
	for f in /etc/environment.d/90-jetson-desktop-*.conf; do
		[ -f "$f" ] || continue
		grep -E '^[A-Z_][A-Z0-9_]*=' "$f" | while IFS= read -r kv; do
			k=${kv%%=*}
			grep -q "^$k=" "$RUN/user-env.txt" && continue
			runuser -u "$DUSER" -- env XDG_RUNTIME_DIR="/run/user/$UIDN" systemctl --user set-environment "$kv" \
				&& echo "$k" >> "$TSTATE/env-set.txt" && echo "live session: $kv set in the user manager"
		done
	done
	uenv_refresh
	probe=$(in_session sh -c 'echo IN_SESSION_OK wayland=$WAYLAND_DISPLAY display=$DISPLAY' 2>&1 | tr '\n' ' ')
	echo "shell_pid=$SHELLPID probe: $probe"
	m=$(maps_check "$SHELLPID" shell); echo "shell $m"
	case "$probe" in *IN_SESSION_OK*) ;; *) REASON=cannot_run_in_session; return 1 ;; esac
	[ "$(field "$m" forbidden)" = 0 ] && [ "$(field "$m" nvidia_egl)" -gt 0 ] || { REASON=shell_not_nvidia_only; return 1; }
	echo "SESSION_STATE at_session_step $(session_state)"
	REASON=gnome_session_attached
}
s_wallpaper() {
	u=$(in_session gsettings get org.gnome.desktop.background picture-uri 2>&1)
	d=$(in_session gsettings get org.gnome.desktop.background picture-uri-dark 2>&1)
	o=$(in_session gsettings get org.gnome.desktop.background picture-options 2>&1)
	echo "effective picture-uri=$u picture-uri-dark=$d options=$o"
	in_session gsettings get org.gnome.desktop.interface color-scheme 2>&1 | sed 's/^/color-scheme=/'
	W="'file:///usr/share/backgrounds/nano-reborn/nano-reborn-wallpaper.svg'"
	[ "$u" = "$W" ] && [ "$d" = "$W" ] || { REASON=user_wallpaper_not_the_default_or_user_override; return 1; }
	REASON=project_wallpaper_light_and_dark
}
s_desktop_icons() {
	DD=$(desk_dir); echo "desktop_dir=$DD"
	i=0; while [ $i -lt 60 ] && [ ! -s "$UHOME/.local/share/jetson-desktop/seeded" ]; do sleep 1; i=$((i + 1)); done
	[ -s "$UHOME/.local/share/jetson-desktop/seeded" ] || { echo "seed autostart did not run (session older than install?): running it in the session"; in_session /usr/libexec/jetson-desktop/desktop-seed; }
	sleep 5
	echo "ding=$(pgrep -u "$DUSER" -f 'ding@rastersoft.com/app/ding.js' | head -n 1)"
	ok=0 bad=""
	for n in $ICONS; do
		f="$DD/$n.desktop"
		a=$(in_session gio info -a metadata::trusted,metadata::nautilus-icon-position "$f" 2>&1 | tr '\n' ' ')
		t=$(printf '%s' "$a" | sed -n 's/.*metadata::trusted: \([a-z]*\).*/\1/p')
		pos=$(printf '%s' "$a" | sed -n 's/.*metadata::nautilus-icon-position: \([0-9,]*\).*/\1/p')
		md=$(stat -c %a "$f" 2>/dev/null)
		same=no; cmp -s "$f" "/usr/share/jetson-desktop/Desktop/$n.desktop" && same=yes
		echo "ICON $n mode=$md trusted=${t:-none} position=${pos:-none} same_as_system=$same"
		if [ "$t" = true ] && [ "$md" = 755 ] && [ -n "$pos" ]; then ok=$((ok + 1)); else bad="$bad$n,"; fi
	done
	if [ -z "$(pgrep -u "$DUSER" -f 'ding@rastersoft.com/app/ding.js')" ]; then
		in_session gnome-extensions info ding@rastersoft.com 2>&1 | head -n 8
		if [ "$RELOGIN" = 0 ]; then SKIPRES=BLOCKED; REASON=desktop_icons_need_relogin_after_live_install; return 0; fi
		REASON=desktop_icons_extension_not_running; return 1
	fi
	[ "$ok" = 12 ] || { REASON=icons_not_trusted_or_not_placed_${bad%,}; return 1; }
	REASON=12_icons_trusted_executable_placed_by_ding
}
launch_one() { # desktop-file pgrep-args... (including the user selector: -u = effective, -U = real uid)
	f=$1; shift
	r=$(in_session_launch jd-l gio launch "$f" 2>&1); lrc=$?
	p=$(wait_pgrep 25 "$@") && res=launched || res=not_seen
	echo "LAUNCH $(basename "$f") gio_rc=$lrc $res pid=${p:-none} ${r:+msg=$r}"
	[ "$res" = launched ]
}
s_app_launch() {
	DD=$(desk_dir); bad=""
	U="-u $DUSER"
	# shellcheck disable=SC2086
	launch_one "$DD/nv_l4t_readme.desktop" $U -x nautilus || bad="${bad}l4t_readme,"
	pkill -u "$DUSER" -x nautilus; sleep 2
	# the links open the default browser (Chromium, as on the stock image; /etc/xdg/mimeapps.list)
	for n in chromium-browser nv_jetson_zoo nv_jetson_projects nv_devzone nv_forums; do
		launch_one "$DD/$n.desktop" $U -f '(^|/)chromium( |$)' || bad="$bad$n,"
		sleep 3
	done
	pkill -u "$DUSER" -f '(^|/)chromium( |$)'; sleep 2
	launch_one "$DD/gnome-terminal.desktop" $U -f gnome-terminal-server || bad="${bad}terminal,"
	launch_one "$DD/nv_tegrastats.desktop" $U -f /usr/bin/tegrastats || bad="${bad}tegrastats,"
	launch_one "$DD/nv_jetson_io.desktop" -U "$DUSER" -f 'jetson-io/jetson-io.py'  || bad="${bad}jetson_io,"
	pkill -u "$DUSER" -f /usr/bin/tegrastats; pkill -f 'sudo /opt/nvidia/jetson-io/jetson-io.py'
	launch_one "$DD/nv_graphics_demos.desktop" $U -x zenity || bad="${bad}graphics_demos_chooser,"; pkill -u "$DUSER" -x zenity; sleep 1
	launch_one "$DD/nv_video_player.desktop" $U -x zenity || bad="${bad}video_player_chooser,"; pkill -u "$DUSER" -x zenity; sleep 1
	# the launcher's own detection (--probe): csi=<sensor@i2c-dev>|none uvc=<n>|none argus=active|inactive|absent
	cprobe=$(/usr/libexec/jetson-desktop/nvgstcapture-gui --probe 2>&1)
	echo "video_nodes: $(for v in /sys/class/video4linux/video*; do [ -e "$v" ] && printf '%s=%s ' "${v##*/}" "$(cat "$v/name")"; done)"
	echo "camera_probe: $cprobe"
	case "$cprobe" in *"uvc=none"*) uvc=0 ;; *) uvc=1 ;; esac
	case "$cprobe" in *"csi=none"*) csi=0 ;; *) csi=1 ;; esac
	case "$cprobe" in *"argus=active"*) argus=1 ;; *) argus=0 ;; esac
	if [ "$uvc" = 1 ] || { [ "$csi" = 1 ] && [ "$argus" = 1 ]; }; then   # a usable camera: nvgstcapture in a terminal
		launch_one "$DD/nv_camera.desktop" $U -f 'nvgstcapture-1.0' || bad="${bad}camera_app,"; pkill -u "$DUSER" -f 'nvgstcapture-1.0'
	else   # no camera (VI nodes without a sensor do not count), or a CSI sensor without Argus: the launcher's notice
		launch_one "$DD/nv_camera.desktop" $U -x zenity || bad="${bad}camera_notice,"; pkill -u "$DUSER" -x zenity
	fi
	echo "usb_camera=$uvc csi_sensor=$csi argus_daemon=$argus"
	pkill -u "$DUSER" -f gnome-terminal-server
	[ -z "$bad" ] || { REASON=not_launched_${bad%,}; return 1; }
	REASON=12_of_12_desktop_items_launched
}
demo_run() { # ws name -> one DEMO line; returns 0 when NVIDIA-only with GPU activity (and fps >= 20 when printed)
	ws=$1 d=$2 lab="$1-$2${DEMO_TAG:+-$DEMO_TAG}"
	# -k: a demo that ignores SIGINT (stalled) is killed and still reports, instead of running into RuntimeMaxSec
	case "$d" in gears) cmd="timeout -k 5 -s INT $((SECS + 10)) $DEMOS/$ws/gears $SECS" ;;
	bubble|ctree) cmd="timeout -k 5 -s INT $SECS $DEMOS/$ws/$d -fps" ;;
	*) cmd="timeout -k 5 -s INT $SECS $DEMOS/$ws/$d" ;; esac
	gpu_sampler "$RUN/gpu.demo-$lab" $((SECS - 2)) &
	sp=$!
	# shellcheck disable=SC2086
	( RTMAX=$((SECS + 40)) in_session ${NVGLDEMO_SWAP_INTERVAL:+NVGLDEMO_SWAP_INTERVAL=$NVGLDEMO_SWAP_INTERVAL} $DEMO_ENV sh -c "$cmd" \
		> "$RUN/demo-$lab.log" 2>&1; echo "rc=$?" >> "$RUN/demo-$lab.log" ) &
	bp=$!
	p=$(wait_pgrep 10 -u "$DUSER" -x "$d") || p=""
	sleep 4
	m=$( [ -n "$p" ] && maps_check "$p" "demo-$lab" || echo "forbidden=? nvidia_egl=0 eglcore=0")
	wait $bp; wait $sp
	g=$(gpu_summary "$RUN/gpu.demo-$lab")
	fps=$(grep -Eio '(total )?fps[: =]*[0-9.]+' "$RUN/demo-$lab.log" | tail -n 1 | grep -Eo '[0-9.]+$')
	drc=$(sed -n 's/^rc=//p' "$RUN/demo-$lab.log" | tail -n 1)
	res=PASS
	[ -n "$p" ] || res=FAIL
	[ "$(field "$m" forbidden)" = 0 ] && [ "$(field "$m" nvidia_egl)" -gt 0 ] && [ "$(field "$m" eglcore)" -gt 0 ] || res=FAIL
	[ "$(field "$g" active)" -gt 0 ] || res=FAIL
	case "$drc" in 0|124|130) ;; *) res=FAIL ;; esac
	if [ -n "$fps" ]; then awk -v f="$fps" 'BEGIN{exit !(f >= 20)}' || res=FAIL; fi
	xs=""
	if [ "$DEMO_EGLX" = 1 ]; then   # the jnr-egl-x11 platform must be mapped and its own stats must show presents
		xm=$(grep -c '/libjnr-egl-xlib\.so' "$RUN/maps.demo-$lab" 2>/dev/null)
		xs="eglx_mapped=${xm:-0} $(eglx_stats "$RUN/demo-$lab.log")"; xr=$?
		[ "${xm:-0}" -gt 0 ] && [ $xr = 0 ] || res=FAIL
	fi
	echo "DEMO ws=$ws name=$d result=$res pid=${p:-none} rc=$drc fps=${fps:-none} $m $g${xs:+ $xs}"
	[ $res = PASS ]
}
DEMO_ENV="" DEMO_EGLX=0
eglx_stats() { # log -> one line; 0 when jnr-egl-x11's last stats line shows imports and completed presents, no X error
	# (the same rule as the SDK kit's test e02_eglx_present)
	nerr=$(grep -c 'X error (error' "$1"); nfail=$(grep -c 'DRI3 pixmap import failed' "$1")
	st=$(grep '^jnr-egl-x11: stats ' "$1" | tail -n 1)
	ok=$(field "$st" imports_ok) bad=$(field "$st" imports_failed) pre=$(field "$st" presented) cpl=$(field "$st" completed)
	echo "eglx_x_errors=$nerr eglx_failed_imports=$nfail eglx_imports_ok=${ok:-none} eglx_imports_failed=${bad:-none} eglx_presented=${pre:-none} eglx_completed=${cpl:-none}"
	[ "$nerr" = 0 ] && [ "$nfail" = 0 ] && [ "${bad:-0}" = 0 ] || return 1
	[ -n "$st" ] && [ "${ok:-0}" -gt 0 ] && [ "${pre:-0}" -gt 0 ] || return 1
	[ "${cpl:-0}" -ge 1 ] && [ $((pre - cpl)) -le 2 ]
}
demos() {
	bad=""
	for d in gears gearscube bubble ctree eglstreamcube; do demo_run "$1" "$d" || bad="$bad$d,"; sleep 2; done
	EVID="run/demo-$1-*${DEMO_TAG:+-$DEMO_TAG}.log,run/maps.demo-$1-*${DEMO_TAG:+-$DEMO_TAG}"
	[ -z "$bad" ] || { REASON=failed_${bad%,}; return 1; }
	REASON=5_of_5_nvidia_only_gpu_active
}
s_demos_wayland() { demos wayland; }
s_demos_x11() { # the R36 driver alone (no external X11 platform): the known gap that demos_x11_eglx closes
	DEMO_ENV="" DEMO_EGLX=0 DEMO_TAG="" demos x11 && return 0
	# R36.4.4 L4T has no EGL X11 platform for Xwayland (no egl-x11 library), so X11 EGL clients fail with
	# "failed to initialize EGL display".  This is a known gap, not a demo defect.
	n=0; for d in gears gearscube bubble ctree eglstreamcube; do grep -q 'EGL failed to obtain display' "$RUN/demo-x11-$d.log" 2>/dev/null && n=$((n + 1)); done
	if [ "$n" = 5 ]; then
		SKIPRES=BLOCKED; REASON=no_nvidia_egl_x11_platform_under_xwayland_r36; return 0
	fi
	return 1
}
# The X11 demos per process through the SDK kit's jnr-egl-x11 Xlib platform (our DRI3/Present code on the R36
# driver; jnr-argus-run uses the same mechanism for argus_camera).  The environment is the
# graphics-demos launcher's own (--env), so the step runs what the desktop entry gives an X11 client.
EGLX_DIR=/opt/nano-reborn/sdk-kit/egl-x11
s_demos_x11_eglx() {
	[ -r "$EGLX_DIR/json/15_jnr_xlib.json" ] && [ -r "$EGLX_DIR/lib/libjnr-egl-xlib.so.1" ] || {
		SKIPRES=BLOCKED; REASON=jnr_egl_x11_platform_not_installed_needs_sdk_kit; return 0; }
	le=$(env -u WAYLAND_DISPLAY /usr/libexec/jetson-desktop/graphics-demos --env 2>&1); echo "launcher_env: $le"
	pf=$(printf '%s' "$le" | sed -n 's/.*platform_files=\([^ ]*\).*/\1/p')
	[ "$pf" = "$EGLX_DIR/json/15_jnr_xlib.json" ] && case "$le" in *egl_platform=x11*) true ;; *) false ;; esac || {
		REASON=launcher_does_not_offer_the_xlib_platform; return 1; }
	DEMO_ENV="__EGL_EXTERNAL_PLATFORM_CONFIG_FILENAMES=$pf EGL_PLATFORM=x11 JNR_EGL_X11_STATS=1" DEMO_EGLX=1 DEMO_TAG=eglx demos x11; r=$?
	DEMO_ENV="" DEMO_EGLX=0
	[ $r = 0 ] || return 1
	REASON=5_of_5_x11_demos_through_jnr_egl_x11_nvidia_only_gpu_active_presents_completed
}
s_diag_gears_swap1() { # diagnostic (not a gate): the stall seen with eglSwapInterval 1 on Wayland
	NVGLDEMO_SWAP_INTERVAL=1 DEMO_TAG=swap1 demo_run wayland gears; r=$?
	p=$(pgrep -n -u "$DUSER" -x gears) && echo "wchan=$(cat "/proc/$p/wchan" 2>/dev/null)"
	REASON=$([ $r = 0 ] && echo swap_interval_1_runs || echo swap_interval_1_stalls_or_fails)
	SKIPRES=$([ $r = 0 ] && echo PASS || echo FAIL)
	return 0
}
CLIP_MP4=$KIT/testdata/jd-x264-320x240-8s.mp4
s_test_clip() { # the kit's H.264 Main 320x240 8 s MP4 (made with libx264, MP4 with per-sample timestamps;
	# the I_PCM elementary stream has no timing, so mp4mux reports "Buffer has no PTS" and writes a 48-byte MP4)
	EVID=run/test-clip.log
	[ -s "$CLIP_MP4" ] || { REASON=kit_clip_missing; return 1; }
	echo "clip=$(basename "$CLIP_MP4") bytes=$(stat -c %s "$CLIP_MP4") sha=$(sha256sum < "$CLIP_MP4" | cut -c1-16)"
	GST_PLUGIN_PATH_1_0='' GST_REGISTRY_1_0=/run/jd-gst-registry-sw.bin gst-discoverer-1.0 "$CLIP_MP4" > "$RUN/test-clip.log" 2>&1; r=$?
	cat "$RUN/test-clip.log"
	grep -q 'Duration: 0:00:08' "$RUN/test-clip.log" && grep -qi 'H.264' "$RUN/test-clip.log" || { REASON=discoverer_rc_${r}_no_8s_h264; return 1; }
	REASON=kit_x264_h264_main_320x240_8s_mp4_discovered
}
egl_sets() { # pid -> "egl_loaders=N egl_vendors=N" distinct real paths of libEGL.so.1 / libEGL_nvidia
	m=$(awk '{print $6}' "/proc/$1/maps" 2>/dev/null | grep -E '/libEGL\.so\.1|/libEGL_nvidia\.so' | sort -u)
	for f in $m; do readlink -f "$f"; done | sort -u > "$RUN/egl-paths.$1"
	l=$(grep -c '/libEGL\.so\.1' "$RUN/egl-paths.$1"); v=$(grep -c '/libEGL_nvidia\.so' "$RUN/egl-paths.$1")
	echo "egl_loaders=$l egl_vendors=$v"
}
wl_client() { # pid -> 1/0 when the process holds a connection to the session's Wayland socket; "unknown" when
	# the kernel cannot report unix peers (CONFIG_UNIX_DIAG unset): recorded only, never a gate
	ss -xpn 2>/dev/null | grep -q 'users:' || { echo unknown; return 0; }
	ss -xpn 2>/dev/null | awk -v pid="pid=$1," -v sock="/run/user/$UIDN/wayland-0" '
		index($0, pid) { peer[$8] = 1 }
		$5 == sock { srv[$6] = 1 }
		END { n = 0; for (k in peer) if (k in srv) n = 1; print n }'
}
play_one() { # clip label [gate] -> PLAY line; 0 when completed with R36 NVDEC, NVIDIA EGL, no Mesa, no R32
	# gate: also exit 0, one EGL loader and one NVIDIA vendor, and glimagesink's own Wayland window: the client's
	# WAYLAND_DEBUG protocol trace has wl_display and xdg_toplevel traffic, and GstGL's debug log shows the XDG
	# toplevel created and configured with a non-zero size (ss cannot resolve unix peers without UNIX_DIAG)
	c=$1 lab=$2 gate=${3:-}
	cp "$c" "/tmp/jd-$lab.${c##*.}"; chmod 644 "/tmp/jd-$lab.${c##*.}"
	( RTMAX=90 in_session env GST_DEBUG='glwindow:5,gldisplay:4' GST_DEBUG_FILE="/tmp/jd-$lab.gstdebug" GST_DEBUG_NO_COLOR=1 \
		${gate:+WAYLAND_DEBUG=client} /usr/bin/nvgstplayer-1.0 -i "file:///tmp/jd-$lab.${c##*.}" --no-audio --bg > "$RUN/$lab.log" 2>&1; echo "rc=$?" >> "$RUN/$lab.log" ) &
	bp=$!
	p=$(wait_pgrep 15 -u "$DUSER" -x nvgstplayer-1.0) || p=""
	sleep 3
	m=$( [ -n "$p" ] && maps_check "$p" "$lab" || echo "forbidden=? nvidia_egl=0 decoder=0")
	e=$( [ -n "$p" ] && egl_sets "$p" || echo "egl_loaders=? egl_vendors=?")
	wl=$( [ -n "$p" ] && wl_client "$p" || echo 0)
	wait $bp
	mv "/tmp/jd-$lab.gstdebug" "$RUN/$lab.gstdebug" 2>/dev/null
	done_=$(grep -c 'Playback completed' "$RUN/$lab.log")
	rc=$(sed -n 's/^rc=//p' "$RUN/$lab.log" | tail -n 1)
	res=PASS
	[ "$done_" -ge 1 ] || res=FAIL
	[ "$(field "$m" forbidden)" = 0 ] && [ "$(field "$m" decoder)" -gt 0 ] && [ "$(field "$m" r32)" = 0 ] && [ "$(field "$m" nvidia_egl)" -gt 0 ] || res=FAIL
	wdisp=$(grep -c 'wl_display@1' "$RUN/$lab.log"); wtop=$(grep -c 'xdg_toplevel@' "$RUN/$lab.log")
	gtop=$(grep -c 'create_xdg_surface_and_toplevel' "$RUN/$lab.gstdebug" 2>/dev/null)
	gcfg=$(grep -Ec 'handle_xdg_toplevel_configure: .* [1-9][0-9]*x[1-9][0-9]*$' "$RUN/$lab.gstdebug" 2>/dev/null)
	# diagnostics only: a buffer release does not prove the window was shown, so it never substitutes for the sized
	# configure
	tcfg=$(grep -Ec 'xdg_toplevel@[0-9]+\.configure\(' "$RUN/$lab.log"); natt=$(grep -Ec -- '-> wl_surface@[0-9]+\.attach\(' "$RUN/$lab.log")
	nrel=$(grep -Ec 'wl_buffer@[0-9]+\.release\(' "$RUN/$lab.log")
	if [ -n "$gate" ]; then
		[ "$rc" = 0 ] && [ "$(field "$e" egl_loaders)" = 1 ] && [ "$(field "$e" egl_vendors)" = 1 ] || res=FAIL
		[ "${wdisp:-0}" -gt 0 ] && [ "${wtop:-0}" -gt 0 ] && [ "${gtop:-0}" -gt 0 ] && [ "${gcfg:-0}" -gt 0 ] || res=FAIL
	fi
	echo "PLAY clip=$(basename "$c") sha=$(sha256sum < "$c" | cut -c1-16) result=$res completed=$done_ rc=$rc wl_display_msgs=$wdisp xdg_toplevel_msgs=$wtop gl_toplevel=$gtop gl_configured=$gcfg xdg_toplevel_configures=$tcfg attaches=$natt releases=$nrel wayland_socket_peer=$wl $e decode=$([ "$(field "$m" decoder)" -gt 0 ] && echo nvidia_nvdec_r36 || echo none) $m"
	[ -n "$p" ] && sed 's/^/  egl: /' "$RUN/egl-paths.$p" 2>/dev/null
	grep -Eim 6 'wayland|xdg|toplevel|surface' "$RUN/$lab.gstdebug" 2>/dev/null | cut -c1-200 | sed 's/^/  gl: /'
	rm -f "/tmp/jd-$lab.${c##*.}"
	[ $res = PASS ]
}
s_player() {
	EVID="run/player-*.log,run/maps.player-*"
	# gate: the kit's MP4 (does not depend on jnr-hwenc)
	play_one "$CLIP_MP4" player-x264mp4 gate; g=$?
	# diagnostics (not gates): the kit's I_PCM elementary stream and, when jnr-hwenc works, an R32 NVENC clip
	play_one "$KIT/testdata/ipcm-192x128.h264" player-ipcm || echo "diagnostic: I_PCM stream not completed"
	if command -v jnr-hwenc > /dev/null; then
		GST_PLUGIN_PATH_1_0='' gst-launch-1.0 -q videotestsrc num-buffers=150 pattern=ball ! video/x-raw,format=I420,width=640,height=480,framerate=30/1 \
			! filesink location="$RUN/clip-640x480.i420" 2> "$RUN/clip-gen.err"
		mkdir -p /run/jd-no-egl-platforms
		__EGL_EXTERNAL_PLATFORM_CONFIG_DIRS=/run/jd-no-egl-platforms jnr-hwenc --codec h264 --width 640 --height 480 --fps 30 \
			< "$RUN/clip-640x480.i420" > "$RUN/clip-hwenc-640x480.h264" 2>> "$RUN/clip-gen.err"
		echo "diagnostic hwenc_rc=$? bytes=$(stat -c %s "$RUN/clip-hwenc-640x480.h264" 2>/dev/null)"; tail -n 2 "$RUN/clip-gen.err"
		rm -f "$RUN/clip-640x480.i420"
		[ -s "$RUN/clip-hwenc-640x480.h264" ] && { play_one "$RUN/clip-hwenc-640x480.h264" player-hwenc || echo "diagnostic: hwenc clip not completed"; }
	fi
	[ $g = 0 ] || { REASON=kit_mp4_not_played_nvdec_glimagesink_wayland; return 1; }
	REASON=kit_mp4_completed_nvdec_r36_glimagesink_wayland_one_egl_vendor
}
s_capture_binary() {
	/usr/bin/nvgstcapture-1.0 --help > "$RUN/capture-help.txt" 2>&1; rc=$?
	head -n 5 "$RUN/capture-help.txt"
	# record 3 s of the test picture (no camera needed) with the hardware encoder, without a display
	(cd "$RUN" && /usr/bin/nvgstcapture-1.0 --camsrc=2 --mode=2 --svs=fakesink --automate --capture-auto --start-time=1 \
		--capture-time=3 --quit-after=3 --file-name=capture-record) > "$RUN/capture-record.txt" 2>&1 < /dev/null; r2=$?
	tail -n 20 "$RUN/capture-record.txt"
	set -- "$RUN"/capture-record_*.mp4
	[ $rc = 0 ] && grep -q 'camsrc' "$RUN/capture-help.txt" || { REASON=help_rc_$rc; return 1; }
	[ $r2 = 0 ] && [ -s "$1" ] || { REASON=recording_rc_$r2; return 1; }
	gst-discoverer-1.0 "$1" 2>/dev/null | grep -q 'H.264' || { REASON=recording_is_not_h264; return 1; }
	# the wrapper must also run without HOME (systemd units, env -i)
	runuser -u "$DUSER" -- env -u HOME -u XDG_CACHE_HOME /usr/bin/nvgstcapture-1.0 --help > "$RUN/capture-help-nohome.txt" 2>&1; r3=$?
	echo "help_without_home rc=$r3 $(grep -c 'parameter not set\|unbound variable' "$RUN/capture-help-nohome.txt") unset_variable_lines"
	[ $r3 = 0 ] && grep -q 'camsrc' "$RUN/capture-help-nohome.txt" || { REASON=help_without_home_rc_$r3; return 1; }
	REASON=binary_loads_records_h264_runs_without_home
}
# The desktop "NVIDIA Camera" entry through its real chain,
# gio launch -> nvgstcapture-gui -> gnome-terminal -> /usr/bin/nvgstcapture-1.0
# -> jnr-argus-run -> the island's nvgstcapture-1.0 (R32 nvtee/nvegltransform in the island, the
# jnr-egl-x11 Xlib platform offered to nvgstcapture-1.0).  Gate: the island process started from the entry, still
# alive 12 s later with only R32 NVIDIA objects, nvtee + nvegltransform mapped, and with the platform installed, the
# platform offered and mapped.  Presentation and the still JPEG are tested by the SDK kit (stdout is in the
# terminal here); the screenshot is for people.
ISLAND=/opt/nano-reborn/sdk-kit/argus-r32
s_camera_launcher() {
	EVID="run/h04-island.env,run/maps.h04-island,run/shot-h04-camera.png"
	cprobe=$(/usr/libexec/jetson-desktop/nvgstcapture-gui --probe 2>&1); echo "camera_probe: $cprobe"
	case "$cprobe" in *"csi=none"*) SKIPRES=BLOCKED; REASON=no_bound_csi_sensor_needs_imx219_class_on_argus_entry; return 0 ;; esac
	as=$(printf '%s' "$cprobe" | sed -n 's/.*argus=\([a-z]*\).*/\1/p')
	[ "$as" = active ] || { SKIPRES=BLOCKED; REASON=argus_${as:-unknown}_needs_sdk_kit_island_and_nvargus_daemon; return 0; }
	for f in libgstnvtee.so libgstnvegltransform.so; do
		[ -r "$ISLAND/gst/$f" ] || { SKIPRES=BLOCKED; REASON=sdk_kit_older_than_2_9_10_island_lacks_$f; return 0; }
	done
	eglx=0; [ -r "$EGLX_DIR/json/15_jnr_xlib.json" ] && [ -r "$EGLX_DIR/lib/libjnr-egl-xlib.so.1" ] && eglx=1
	pat="$ISLAND/bin/nvgstcapture-1.0"
	pkill -u "$DUSER" -f "$pat"; sleep 3
	launch_one /usr/share/applications/jetson-nv_camera.desktop -u "$DUSER" -f "$pat" || { REASON=island_nvgstcapture_not_started_from_the_desktop_entry; return 1; }
	p=$(pgrep -n -u "$DUSER" -f "$pat")
	tr '\0' '\n' < "/proc/$p/environ" 2>/dev/null | grep -E '^(EGL_PLATFORM|__EGL_EXTERNAL_PLATFORM_CONFIG_FILENAMES|JNR_ARGUS_ISLAND|JNR_GFX_GENERATION|HOME|DISPLAY)=' > "$RUN/h04-island.env"
	cat "$RUN/h04-island.env"
	sleep 12
	alive=0; kill -0 "$p" 2>/dev/null && alive=1
	m="forbidden=? nvidia_egl=0 eglcore=0 r36=? r32=0"; [ $alive = 1 ] && m=$(maps_check "$p" h04-island)
	tt=$(grep -c '/libgstnvtee\.so' "$RUN/maps.h04-island" 2>/dev/null) tm=$(grep -c '/libgstnvegltransform\.so' "$RUN/maps.h04-island" 2>/dev/null)
	xm=$(grep -c '/libjnr-egl-xlib\.so' "$RUN/maps.h04-island" 2>/dev/null)
	xo=$(grep -c "^__EGL_EXTERNAL_PLATFORM_CONFIG_FILENAMES=$EGLX_DIR/json/15_jnr_xlib.json\$" "$RUN/h04-island.env")
	shot h04-camera
	pkill -u "$DUSER" -f "$pat"; sleep 2
	echo "island_pid=$p alive_after_12s=$alive $m nvtee_mapped=${tt:-0} nvegltransform_mapped=${tm:-0} eglx_installed=$eglx eglx_offered=$xo eglx_mapped=${xm:-0}"
	[ $alive = 1 ] || { REASON=island_nvgstcapture_exited_within_12s; return 1; }
	[ "$(field "$m" forbidden)" = 0 ] && [ "$(field "$m" r36)" = 0 ] && [ "$(field "$m" r32)" -gt 0 ] || { REASON=maps_not_r32_only; return 1; }
	[ "${tt:-0}" -gt 0 ] && [ "${tm:-0}" -gt 0 ] || { REASON=nvtee_or_nvegltransform_not_mapped; return 1; }
	if [ $eglx = 1 ]; then
		[ "$xo" = 1 ] && [ "${xm:-0}" -gt 0 ] || { REASON=eglx_platform_installed_but_not_offered_or_mapped; return 1; }
	fi
	REASON=desktop_entry_reaches_island_nvgstcapture_alive_r32_only_nvtee_nvegltransform_eglx_$eglx
}
s_capture_camera() {
	ls /dev/video* > "$RUN/video-nodes.txt" 2>&1
	if ! ls /dev/video* > /dev/null 2>&1; then SKIPRES=BLOCKED; REASON=no_camera_connected_csi_needs_imx219_class_sensor; return 0; fi
	SKIPRES=NOT_RUN; REASON=video_nodes_present_csi_argus_is_sdk_kit_e02_run_launcher_manually
}
q_mode() { nvpmodel -q 2>&1 | sed -n 's/^NV Power Mode: //p'; }
cpu_top() { tr ' ' '\n' < /sys/devices/system/cpu/cpufreq/policy0/scaling_available_frequencies | sort -n | tail -n 1; }
gpu_top() { tr ' ' '\n' < $DEVF/available_frequencies | sort -n | tail -n 1; }
s_nvpmodel_parse() {
	nvpmodel --list; r1=$?
	nvpmodel -q --verbose; echo "query_rc=$?"
	[ $r1 = 0 ] || { REASON=list_rc_$r1; return 1; }
	REASON=conf_parsed
}
s_nvpmodel_5w() {
	cat /sys/devices/system/cpu/online
	nvpmodel -m 1 --verbose; r=$?
	cm=$(cat /sys/devices/system/cpu/cpufreq/policy0/scaling_max_freq) gm=$(cat $DEVF/max_freq)
	echo "online=$(cat /sys/devices/system/cpu/online) cpu_max=$cm gpu_max=$gm emc_max=$(cat /sys/kernel/debug/emc/max_rate 2>/dev/null)"
	tegrastats --interval 500 --count 1
	[ $r = 0 ] || { REASON=set_rc_$r; return 1; }
	[ "$cm" = 918000 ] && [ "$gm" -gt 0 ] && [ "$gm" -le 640000000 ] || { REASON=readback_mismatch; return 1; }
	[ "$(q_mode)" = 5W ] || { REASON=query_not_5W; return 1; }
	[ "$(cat /sys/devices/system/cpu/online)" = 0-1 ] || { REASON=cpus_online_not_0-1; return 1; }
	REASON=5W_applied_readback_ok
}
s_nvpmodel_5w_gpu_cap() {
	cap=$(cat $DEVF/max_freq); echo "gpu_cap=$cap"
	demo_run wayland gears; drc=$?
	g=$(gpu_summary "$RUN/gpu.demo-wayland-gears"); echo "$g"
	mf=$(field "$g" max_cur_freq)
	[ "$mf" -le "$cap" ] || { REASON=gpu_freq_above_cap_$mf; return 1; }
	[ "$mf" -gt 76800000 ] || { REASON=gpu_never_left_lowest_rate_cap_not_exercised; return 1; }
	[ $drc = 0 ] || { REASON=demo_failed_under_5W; return 1; }
	REASON=gpu_max_${mf}_le_cap_${cap}
}
s_nvpmodel_maxn() {
	nvpmodel -m 0 --verbose; r=$?
	cm=$(cat /sys/devices/system/cpu/cpufreq/policy0/scaling_max_freq) gm=$(cat $DEVF/max_freq)
	echo "online=$(cat /sys/devices/system/cpu/online) cpu_max=$cm gpu_max=$gm"
	[ $r = 0 ] || { REASON=set_rc_$r; return 1; }
	[ "$cm" = "$(cpu_top)" ] && [ "$gm" = "$(gpu_top)" ] || { REASON=readback_mismatch; return 1; }
	[ "$(q_mode)" = MAXN ] && [ "$(cat /sys/devices/system/cpu/online)" = 0-3 ] || { REASON=not_maxn_or_cpus_offline; return 1; }
	REASON=MAXN_restored_readback_ok
}
sni_label() { # -> XAyatanaLabel of the power-mode item
	in_session gdbus call --session --dest "$1" --object-path /org/ayatana/NotificationItem/nano_reborn_power_mode \
		--method org.freedesktop.DBus.Properties.Get org.kde.StatusNotifierItem XAyatanaLabel 2>&1 | sed -n "s/.*<'\([^']*\)'>.*/\1/p"
}
sni_bus() { # RegisteredStatusNotifierItems reply -> unique bus name of the power-mode item
	printf '%s' "$1" | grep -o "':[0-9.]*@\{0,1\}/org/ayatana/NotificationItem/nano_reborn_power_mode'" | head -n 1 | tr -d "'" | sed 's#@\{0,1\}/.*##'
}
s_indicator() {
	in_session /usr/sbin/nvpmodel --list      # what the indicator reads, as the desktop user
	ip=$(pgrep -n -u "$DUSER" -f nvpmodel_indicator.py)
	# autostart: /etc/xdg/autostart/nvpmodel_indicator.desktop (Exec, OnlyShowIn=GNOME;Unity;, X-GNOME-Autostart-enabled)
	af=/etc/xdg/autostart/nvpmodel_indicator.desktop
	command -v desktop-file-validate > /dev/null && { desktop-file-validate "$af"; echo "autostart_validate_rc=$?"; }
	sp=$(pgrep -o -u "$DUSER" -x gnome-shell); sst=$( [ -n "$sp" ] && date -d "$(ps -o lstart= -p "$sp")" +%s || echo 0)
	ist=$(date -d "$(cat "$STATE/installed" 2>/dev/null)" +%s 2>/dev/null || echo 0)
	echo "autostarted=$([ -n "$ip" ] && echo yes || echo no) session_started_after_install=$([ "$sst" -gt "$ist" ] && echo yes || echo no) xdg_current_desktop=$(senv XDG_CURRENT_DESKTOP)"
	if [ -z "$ip" ] && [ "$sst" -gt "$ist" ] && [ "$ist" -gt 0 ]; then REASON=not_autostarted_in_session_started_after_install; return 1; fi
	if [ -z "$ip" ]; then echo "indicator not autostarted (session older than install): starting it"; in_session_bg jd-indicator-test /usr/share/jetson-desktop/nvpmodel_indicator.py; sleep 6; fi
	ip=$(pgrep -n -u "$DUSER" -f nvpmodel_indicator.py) || { REASON=indicator_not_running; return 1; }
	in_session gnome-extensions list --enabled 2>&1 | tr '\n' ' ' | sed 's/^/extensions_enabled: /'; echo
	items=$(in_session gdbus call --session --dest org.kde.StatusNotifierWatcher --object-path /StatusNotifierWatcher \
		--method org.freedesktop.DBus.Properties.Get org.kde.StatusNotifierWatcher RegisteredStatusNotifierItems 2>&1)
	echo "sni_items=$items"
	# items are "<bus>@<path>" (GNOME AppIndicator extension; for example ':1.1868@/org/ayatana/...') or "<bus>/<path>"
	busname=$(sni_bus "$items")
	if [ -z "$busname" ]; then
		case "$items" in *ServiceUnknown*StatusNotifierWatcher*)
			# the AppIndicator extension provides the watcher; installed into a running session it loads at the next login
			ustop jd-indicator-test; SKIPRES=BLOCKED; REASON=appindicator_extension_needs_relogin_after_live_install; return 0 ;; esac
		REASON=indicator_not_registered_with_top_bar_watcher; return 1
	fi
	l0=$(sni_label "$busname"); echo "label_before=$l0"
	in_session pkexec /usr/libexec/jetson-desktop/nvpmodel-set 1; r1=$?
	sleep 3; l1=$(sni_label "$busname"); echo "helper_rc=$r1 label_after_5W=$l1 mode=$(q_mode) online=$(cat /sys/devices/system/cpu/online)"
	in_session pkexec /usr/libexec/jetson-desktop/nvpmodel-set 0; r2=$?
	sleep 3; l2=$(sni_label "$busname"); echo "helper_rc=$r2 label_after_MAXN=$l2 mode=$(q_mode) online=$(cat /sys/devices/system/cpu/online)"
	ustop jd-indicator-test
	[ "$l0" = MAXN ] || { REASON=label_not_MAXN_$l0; return 1; }
	[ $r1 = 0 ] && [ "$l1" = 5W ] || { REASON=switch_to_5W_failed_rc_${r1}_label_$l1; return 1; }
	[ $r2 = 0 ] && [ "$l2" = MAXN ] && [ "$(q_mode)" = MAXN ] || { REASON=switch_back_failed; return 1; }
	REASON=top_bar_item_registered_label_follows_mode_polkit_helper_ok
}
s_nvpmodel_service() {
	systemctl restart nvpmodel.service; r=$?
	systemctl status nvpmodel.service --no-pager 2>&1 | head -n 8
	journalctl -b -u nvpmodel.service --no-pager -o cat | tail -n 8
	[ $r = 0 ] && [ "$(q_mode)" = MAXN ] || { REASON=service_rc_$r; return 1; }
	REASON=service_reapplies_recorded_mode
}
s_jetson_clocks() {
	F=$RUN/jetson-clocks.stored; rm -f "$F"
	jetson_clocks --store "$F" || { REASON=store_failed; return 1; }
	jetson_clocks --show > "$RUN/jc-show.before" 2>&1
	jetson_clocks; r=$?
	jetson_clocks --show > "$RUN/jc-show.pinned" 2>&1; cat "$RUN/jc-show.pinned"
	P=/sys/devices/system/cpu/cpufreq/policy0
	pin_ok=1
	[ "$(cat $P/scaling_min_freq)" = "$(cat $P/scaling_max_freq)" ] || pin_ok=0
	[ "$(cat $DEVF/min_freq)" = "$(cat $DEVF/max_freq)" ] || pin_ok=0
	[ "$(cat $GPU/power/control 2>/dev/null)" = on ] || pin_ok=0
	[ "$(cat /sys/kernel/debug/emc/min_rate)" = "$(cat /sys/kernel/debug/emc/max_rate)" ] || pin_ok=0
	sleep 2; echo "pinned cpu_cur=$(cat $P/scaling_cur_freq) gpu_cur=$(cat $DEVF/cur_freq) emc_clk=$(cat /sys/kernel/debug/clk/emc/clk_rate 2>/dev/null)"
	jetson_clocks --restore "$F"; rr=$?
	bad=0
	# lines "/sys/<file> <value>"; the thermal driver may move a fan again at once, so fans are not compared
	while read -r p v; do
		case "$p" in /*/pwm*) continue ;; /*) ;; *) continue ;; esac
		[ "$(cat "$p" 2>/dev/null)" = "$v" ] || { echo "not restored $p want=$v have=$(cat "$p")"; bad=$((bad + 1)); }
	done < "$F"
	EVID=run/jetson-clocks.stored,run/jc-show.pinned
	[ $r = 0 ] && [ $pin_ok = 1 ] || { REASON=pin_failed_rc_${r}_ok_$pin_ok; return 1; }
	[ $rr = 0 ] && [ $bad = 0 ] || { REASON=restore_failed_$bad; return 1; }
	REASON=cpu_gpu_emc_pinned_and_restored
}
# ---- the stock JetPack (18.04) application set ----
A11Y_ORIG=""
s_a11y_on() { # GTK3/Mozilla expose their windows on AT-SPI only with toolkit accessibility on; restored at the end
	A11Y_ORIG=$(in_session gsettings get org.gnome.desktop.interface toolkit-accessibility 2>&1)
	echo "$A11Y_ORIG" > "$TSTATE/a11y.orig"
	in_session gsettings set org.gnome.desktop.interface toolkit-accessibility true
	sleep 2
	echo "toolkit-accessibility was=$A11Y_ORIG now=$(in_session gsettings get org.gnome.desktop.interface toolkit-accessibility)"
	REASON=a11y_on
}
app_pids() { pgrep -u "$DUSER" -f "$1" | tr '\n' ' '; }
app_windows() { # pattern seconds -> waits for windows of the matching processes; prints the helper JSON
	t=0 w=""   # never reuse the previous app's result (an application must not pass on the window of another one)
	while [ $t -lt "$2" ]; do
		pids=$(app_pids "$1")
		if [ -n "$pids" ]; then
			# shellcheck disable=SC2086
			w=$(RTMAX=40 in_session python3 "$KIT/jd_windows.py" $pids 2>&1 | tail -n 1)
			case "$w" in *'"ok": true'*) echo "$w"; return 0 ;; esac
		fi
		sleep 4; t=$((t + 4))
	done
	echo "${w:-no process for pattern $1}"
	return 1
}
shot() { # label: best-effort screenshot of the session (for people, not a gate)
	RTMAX=20 in_session gnome-screenshot -f "/tmp/jd-shot.png" > "$RUN/shot-$1.err" 2>&1 && cp /tmp/jd-shot.png "$RUN/shot-$1.png" && rm -f /tmp/jd-shot.png
	[ -s "$RUN/shot-$1.png" ] && echo "screenshot run/shot-$1.png" || echo "screenshot unavailable: $(tr '\n' ' ' < "$RUN/shot-$1.err" | cut -c1-200)"   # the tool's own error
}
forbidden_in() { # pids -> total Mesa/llvmpipe objects mapped
	n=0
	for p in $1; do k=$(awk '{print $6}' "/proc/$p/maps" 2>/dev/null | grep '\.so' | sort -u | grep -Ec "$FORBID"); n=$((n + k)); done
	echo "$n"
}
APP_ID="" APP_DID="" APP_PAT="" APP_TMO=60 APP_ARGS=""
app_state_clean() { # app -> move the app's saved session aside (kept in run/) and drop jd test files from recent files
	h=$(getent passwd "$DUSER" | cut -d: -f6)
	case "$1" in
	totem) for d in "$h/.local/share/totem" "$h/.config/totem" "$h/.cache/totem"; do
		[ -e "$d" ] && mkdir -p "$RUN/user-state" && mv "$d" "$RUN/user-state/totem-$(basename "$(dirname "$d")")-$(date +%s)" && echo "moved aside: $d"
	done ;;
	lo-*|office) # each lo-* step stops LibreOffice, which then offers "Document Recovery" at the next start
		r="$h/.config/libreoffice/4/user/registrymodifications.xcu"
		[ -f "$r" ] && grep -q 'Office.Recovery/RecoveryList' "$r" && runuser -u "$DUSER" -- sed -i '/org.openoffice.Office.Recovery\/RecoveryList/d' "$r" && echo "cleared LibreOffice RecoveryList"
		b="$h/.config/libreoffice/4/user/backup"
		[ -d "$b" ] && [ -n "$(ls -A "$b")" ] && mkdir -p "$RUN/user-state" && mv "$b" "$RUN/user-state/lo-backup-$(date +%s)" && echo "moved aside: $b" ;;
	esac
	x="$h/.local/share/recently-used.xbel"
	[ -f "$x" ] && runuser -u "$DUSER" -- python3 -c 'import re,sys
p=sys.argv[1]; s=open(p).read()
t=re.sub(r"\s*<bookmark href=\"file:///tmp/jd-[^\"]*\".*?</bookmark>", "", s, flags=re.S)
t!=s and open(p, "w").write(t)' "$x"
	return 0
}
s_app() {
	EVID="run/shot-$APP_ID.png" SECRET_CLIENT=0
	pkill -u "$DUSER" -f "$APP_PAT"; sleep 1
	app_state_clean "$APP_ID"
	case "$APP_DID" in
	cmd:*) # shellcheck disable=SC2086
		in_session_launch "jd-app-$APP_ID" ${APP_DID#cmd:} ;;
	*) f=/usr/share/applications/$APP_DID
	   [ -f "$f" ] || { REASON=desktop_file_missing_$APP_DID; return 1; }
	   # shellcheck disable=SC2086
	   in_session_launch "jd-app-$APP_ID" gio launch "$f" $APP_ARGS ;;
	esac
	w=$(app_windows "$APP_PAT" "$APP_TMO"); wrc=$?
	echo "windows: $w"
	pids=$(app_pids "$APP_PAT"); fb=$(forbidden_in "$pids"); SECRET_CLIENT=$(secret_mapped "$pids")
	echo "pids=$pids forbidden_objects=$fb libsecret_mapped=$SECRET_CLIENT"
	shot "$APP_ID"
	pkill -u "$DUSER" -f "$APP_PAT"; sleep 2
	[ -n "$pids" ] || { REASON=no_process; return 1; }
	[ "$fb" = 0 ] || { REASON=mesa_object_mapped_$fb; return 1; }
	[ $wrc = 0 ] || { REASON=no_window_seen_in_${APP_TMO}s; return 1; }
	# an error dialog is not the application (for example Totem shows only "Error" for a deleted file of an earlier run)
	# (and LibreOffice's "Document Recovery" dialog is not its window).  Unnamed windows
	# still count (several GTK4 apps expose no AT-SPI frame name).
	names=$(printf '%s' "$w" | grep -o '"name": "[^"]*"' | sed 's/"name": "//; s/"$//')
	errpat='^(error|an error occurred|could not|cannot|unable to|failed)|document recovery'
	nall=$(printf '%s\n' "$names" | grep -c '')
	nerr=$(printf '%s\n' "$names" | grep -Eic "$errpat")
	[ "$nerr" -lt "$nall" ] || { REASON=only_error_windows_$(printf '%s' "$names" | head -n 1 | tr -c 'A-Za-z0-9._-' '_' | cut -c1-40); return 1; }
	good=$(printf '%s\n' "$names" | grep -Eiv "$errpat" | head -n 1)
	REASON=window_$(printf '%s' "$good" | tr -c 'A-Za-z0-9._-' '_' | cut -c1-60)
}
s_browser() { # APP_ID / APP_DID / APP_PAT: local page through the desktop entry (JS, WebGL renderer, https)
	EVID="run/httpd-$APP_ID.log,run/shot-$APP_ID.png" SECRET_CLIENT=0
	pkill -u "$DUSER" -f "$APP_PAT"; sleep 1
	L=$RUN/httpd-$APP_ID.log; : > "$L"; chmod 666 "$L"
	port=$((18000 + $(printf '%s' "$APP_ID" | cksum | cut -c1-3) % 1000))
	runuser -u "$DUSER" -- python3 "$KIT/jd_httpd.py" "$KIT/testdata/jd-page" "$port" "$L" 150 > /dev/null 2>&1 &
	hp=$!
	sleep 2
	in_session_launch "jd-app-$APP_ID" gio launch "/usr/share/applications/$APP_DID" "http://127.0.0.1:$port/index.html"
	t=0; while [ $t -lt "$APP_TMO" ] && ! grep -q '/ok-js' "$L"; do sleep 3; t=$((t + 3)); done
	t=0; while [ $t -lt 30 ] && ! grep -Eq '/ok-https|/fail-https' "$L"; do sleep 3; t=$((t + 3)); done
	w=$(app_windows "$APP_PAT" 20); echo "windows: $w"
	pids=$(app_pids "$APP_PAT"); fb=$(forbidden_in "$pids"); SECRET_CLIENT=$(secret_mapped "$pids"); echo "libsecret_mapped=$SECRET_CLIENT"
	shot "$APP_ID"
	pkill -u "$DUSER" -f "$APP_PAT"; kill "$hp" 2>/dev/null
	cat "$L"
	gl=$(sed -n 's#.*/webgl?renderer=\(.*\)#\1#p' "$L" | head -n 1)
	net=$(curl -fsS -o /dev/null -m 10 https://www.example.com/ 2>/dev/null && echo up || echo down)
	echo "webgl_renderer=$gl network=$net forbidden_objects=$fb"
	grep -q '/ok-js' "$L" || { REASON=local_page_not_loaded; return 1; }
	[ "$fb" = 0 ] || { REASON=mesa_object_mapped_$fb; return 1; }
	if grep -q '/ok-https' "$L"; then h=https_ok; elif [ "$net" = down ]; then h=https_NOT_RUN_no_network; else REASON=https_failed_with_network_up; return 1; fi
	case "$gl" in *NVIDIA*|*Tegra*) g=webgl_gpu_nvidia ;; none|'') g=webgl_none ;; *) g=webgl_software_or_other ;; esac
	REASON=local_page_js_ok_${h}_$g
}
# --- WebKitGTK -------------------------------------------------------------------------------------------------
# webkit2gtk-4.1 apps (yelp, the jd_webkit.py probe) start WebKitWebProcess directly, without bwrap
# (sandbox_enabled False), and the R36 EGL works there.  Only the webkitgtk-6.0 API always sandboxes; its installed
# users are GNOME Shell's portal helper, gnome-initial-setup and the evolution-data-server UI (gnome-calendar);
# GNOME Web is not installed.  The 6.0 sandbox matrix is a diagnostic (diag_webkit6_sandbox), not a gate.
SHIM_DIR=/usr/lib/aarch64-linux-gnu/jnr-webkit-diag
NV_JSON=/usr/share/glvnd/egl_vendor.d/10_nvidia.json
mesa_json() { dpkg-divert --list '*50_mesa.json' 2>/dev/null | sed -n 's/.* to \([^ ]*\)\( by .*\)\{0,1\}$/\1/p' | head -n 1; }
wk_watch() { # label script -> while the probe runs, record the first web process's view, parent chain and maps
	l=$1 sc=$2 i=0 wp=""
	while [ $i -lt 60 ]; do
		up=$(pgrep -n -u "$DUSER" -f "$sc")
		[ -n "$up" ] && wp=$(pgrep -n -u "$DUSER" -f 'WebKitWebProcess') && break
		sleep 0.25; i=$((i + 1))
	done
	[ -n "$wp" ] || { echo "no web process seen" > "$RUN/webkit-$l.sandbox"; return 0; }
	sleep 2
	{
		echo "web_process=$wp alive=$([ -d "/proc/$wp" ] && echo yes || echo no)"
		q=$wp chain=""; n=0
		while [ "$q" -gt 1 ] 2>/dev/null && [ $n -lt 6 ]; do chain="$chain $(cat "/proc/$q/comm" 2>/dev/null)($q)"; q=$(awk '{print $4}' "/proc/$q/stat" 2>/dev/null); n=$((n + 1)); done
		echo "parent_chain:$chain"
		echo "bwrap_in_chain=$(printf '%s' "$chain" | grep -c bwrap) own_mount_ns=$([ "$(readlink "/proc/$wp/ns/mnt")" != "$(readlink /proc/1/ns/mnt)" ] && echo yes || echo no)"
		echo "--- /dev as the web process sees it"; ls "/proc/$wp/root/dev" 2>/dev/null | tr '\n' ' '; echo
		for q2 in /opt/nvidia-gfx-r36 /opt/jnr-gnome-nv /dev/nvmap /dev/nvhost-ctrl-gpu /dev/dri "$SHIM_DIR"; do
			echo "visible $q2: $([ -e "/proc/$wp/root$q2" ] && echo yes || echo no)"
		done
		echo "--- EGL/GL objects mapped in the web process"
		awk '{print $6}' "/proc/$wp/maps" 2>/dev/null | grep -Ei 'egl|gl|mesa|gallium|llvm|swrast|nvidia' | sort -u
	} > "$RUN/webkit-$l.sandbox" 2>&1
	[ -n "$up" ] && awk '{print $6}' "/proc/$up/maps" 2>/dev/null | grep -Ei 'egl|mesa|gallium|llvm|swrast|nvidia' | sort -u > "$RUN/webkit-$l.ui-maps"
}
wk_probe() { # label script env... -> one WEBKIT line; 0 when the page renders
	l=$1 sc=$2; shift 2
	wk_watch "$l" "$sc" &
	wpid=$!
	RTMAX=90 in_session "$@" timeout -k 5 60 python3 "$KIT/$sc" 45 --webgl > "$RUN/webkit-$l.log" 2>&1
	wait $wpid
	j=$(grep '^{' "$RUN/webkit-$l.log" | tail -n 1)
	ui_mesa=$(grep -Eic "$FORBID" "$RUN/webkit-$l.ui-maps" 2>/dev/null); web_mesa=$(sed -n '/^--- EGL\/GL objects/,$p' "$RUN/webkit-$l.sandbox" 2>/dev/null | grep -Eic "$FORBID")
	msg=$(grep -Eo 'Could not create [^.]*' "$RUN/webkit-$l.log" | head -n 1 | tr ' ' '_')
	echo "WEBKIT variant=$l $(printf '%s' "$j" | python3 -c 'import json,sys
try: d=json.load(sys.stdin)
except Exception: d={}
print("renders=%s crashed=%s load_finished=%s js_ok=%s green=%s webgl=%s webkit=%s" % (d.get("renders"), d.get("crashed"), d.get("load_finished"), d.get("js")==d.get("mark"), d.get("green_fraction"), d.get("webgl"), d.get("webkit")))') $(grep -h '^bwrap_in_chain' "$RUN/webkit-$l.sandbox" 2>/dev/null) ui_mesa_objects=${ui_mesa:-0} web_mesa_objects=${web_mesa:-0} egl_msg=${msg:-none}"
	printf '%s' "$j" | grep -q '"renders": true'
}
s_webkit_render() { # webkit2gtk-4.1 (yelp's engine) renders with the shipped environment: page, JS, snapshot
	EVID="run/webkit-wk41*.log,run/webkit-wk41*.sandbox"
	echo "webkit: $(dpkg-query -W -f='${Package}=${Version} ' libwebkit2gtk-4.1-0 libwebkitgtk-6.0-4 bubblewrap 2>/dev/null)"
	echo "session: $(grep -E '^(WEBKIT_|__EGL|LIBGL|GDK_GL)' "$RUN/user-env.txt" | tr '\n' ' ')"
	echo "installed users: 4.1: $(apt-cache rdepends --installed libwebkit2gtk-4.1-0 2>/dev/null | sed 1,2d | tr -d ' ' | sort -u | tr '\n' ' ')"
	echo "installed users: 6.0: $(apt-cache rdepends --installed libwebkitgtk-6.0-4 gir1.2-webkit-6.0 2>/dev/null | grep -v ':$\|Reverse' | tr -d ' ' | sort -u | tr '\n' ' ')"
	wk_probe wk41 jd_webkit.py; r=$?
	wk_probe wk41_dmabuf_off jd_webkit.py WEBKIT_DISABLE_DMABUF_RENDERER=1 || echo "diagnostic: 4.1 with the DMA-BUF renderer off does not render"
	[ $r = 0 ] || { REASON=webkit2gtk41_not_rendering; return 1; }
	REASON=webkit2gtk41_renders_page_js_snapshot_nvidia_egl
}
s_diag_webkit6_sandbox() { # diagnostic: webkitgtk-6.0 in its bubblewrap sandbox, with the candidate EGL routes
	EVID="run/webkit-wk6*.log,run/webkit-wk6*.sandbox,run/webkit-wk6*.ui-maps"
	mj=$(mesa_json); echo "mesa vendor json (diverted): ${mj:-none}"
	wk_probe wk6 jd_webkit6.py; r=$?
	ok=""
	wk_probe wk6_nocomp_cpu jd_webkit6.py WEBKIT_DISABLE_COMPOSITING_MODE=1 WEBKIT_SKIA_ENABLE_CPU_RENDERING=1 WEBKIT_DISABLE_DMABUF_RENDERER=1 && ok="${ok}nocomp_cpu,"
	if [ -n "$mj" ]; then wk_probe wk6_mesa_vendor jd_webkit6.py "__EGL_VENDOR_LIBRARY_FILENAMES=$NV_JSON:$mj" && ok="${ok}mesa_vendor,"
	else echo "WEBKIT variant=wk6_mesa_vendor NOT_RUN no_diverted_mesa_json"; fi
	mkdir -p "$SHIM_DIR" && cp "$KIT/diag/libEGL_jnr_webkit_sandbox.so.0" "$KIT/diag/90_jnr_webkit_sandbox.json" "$SHIM_DIR/" \
		&& echo "diagnostic: shim placed in $SHIM_DIR (removed by webkit_restore)"
	wk_probe wk6_shim jd_webkit6.py "__EGL_VENDOR_LIBRARY_FILENAMES=$NV_JSON:$SHIM_DIR/90_jnr_webkit_sandbox.json" && ok="${ok}shim,"
	wk_probe wk6_nosandbox_diagnostic_only jd_webkit6.py WEBKIT_DISABLE_SANDBOX_THIS_IS_DANGEROUS=1 && ok="${ok}nosandbox,"
	echo "variants_rendering=${ok%,}"
	[ $r = 0 ] || { REASON=webkitgtk6_sandboxed_not_rendering${ok:+_renders_with_${ok%,}}; return 1; }
	REASON=webkitgtk6_renders_in_sandbox
}
s_webkit_restore() { [ -d "$SHIM_DIR" ] && rm -rf "$SHIM_DIR" && echo "removed $SHIM_DIR"; REASON=diagnostic_shim_removed; return 0; }
# help:ubuntu-help does not exist on Noble (yelp shows its error page).  On a Nano (webkit2gtk-4.1 2.52, no bwrap) the
# Ubuntu Desktop Guide renders fully in the default environment (27.6 % non-background pixels) and in the three
# environment variants (26.5-28.3 %), so no yelp environment is shipped.
# Gate (default environment only): help:gnome-help, its title text inside WebKit's "document web" subtree, and a
# window screenshot 20 s after launch with a painted content area.  The custom page and the environment variants
# (YELP_DIAG=1) are reported, never graded.
YELP_CTL_URI=help:gnome-help YELP_CTL_MARK='Desktop Guide'
YELP_VARIANTS="nodmabuf:WEBKIT_DISABLE_DMABUF_RENDERER=1 nocomp:WEBKIT_DISABLE_COMPOSITING_MODE=1 x11:GDK_BACKEND=x11"
YTEXT=0 YPIX=none
yelp_check() { # label uri marker env... -> YELP line; YTEXT=1|0 (marker in WebKit's document), YPIX=ok|blank|none
	l=$1 uri=$2 mk=$3; shift 3
	YTEXT=0 YPIX=none
	pkill -u "$DUSER" -x yelp; sleep 1
	t0=$(date +%s)
	in_session_launch "jd-yelp-$l" env "$@" sh -c "exec yelp '$uri' > /tmp/jd-yelp-$l.log 2>&1"
	t=0 f="" p=""
	while [ $t -lt 40 ]; do
		p=$(pgrep -n -u "$DUSER" -x yelp)
		# shellcheck disable=SC2086
		[ -n "$p" ] && f=$(RTMAX=30 in_session python3 "$KIT/jd_atspi_find.py" --content "$mk" $p 2>&1 | tail -n 1)
		case "$f" in *'"found": true'*) break ;; esac
		sleep 4; t=$((t + 4))
	done
	printf '%s\n' "$f" > "$RUN/atspi-yelp-$l.json"
	case "$f" in *'"found": true'*) YTEXT=1 ;; esac
	# the screenshot 20 s after launch: what the compositor shows, not what WebKit laid out
	el=$(( $(date +%s) - t0 )); [ "$el" -lt 20 ] && sleep $((20 - el))
	rm -f /tmp/jd-yelp-shot.png; kind=none
	if [ -n "$p" ] && RTMAX=20 in_session gnome-screenshot -w -f /tmp/jd-yelp-shot.png > /dev/null 2>&1 && [ -s /tmp/jd-yelp-shot.png ]; then
		cp /tmp/jd-yelp-shot.png "$RUN/shot-yelp-$l.png"; kind=window
	elif [ -n "$p" ]; then
		shot "yelp-$l-screen" > /dev/null; [ -s "$RUN/shot-yelp-$l-screen.png" ] && kind=screen_only
	fi
	rm -f /tmp/jd-yelp-shot.png
	w=$( [ -n "$p" ] && RTMAX=30 in_session python3 "$KIT/jd_windows.py" "$p" 2>&1 | tail -n 1)
	kids=$( [ -n "$p" ] && pgrep -P "$p" -a | cut -c1-80 | tr '\n' ';')
	pkill -u "$DUSER" -x yelp; sleep 1
	mv "/tmp/jd-yelp-$l.log" "$RUN/yelp-$l.log" 2>/dev/null
	pc="none"
	if [ "$kind" = window ]; then
		pc=$(python3 "$KIT/jd_ppmcheck.py" content "$RUN/shot-yelp-$l.png" 2>&1 | tail -n 1)
		case "$pc" in *result=ok*) YPIX=ok ;; *result=blank*) YPIX=blank ;; esac
	fi
	sm=$(printf '%s' "$f" | python3 -c 'import json,sys
try:
    d = json.loads(sys.stdin.read())
except ValueError:
    print("atspi_unparsed"); sys.exit()
print("found_in_content=%s found_anywhere=%s role=%s nodes=%s content_roles=%s dump_nodes=%d" % (d.get("found_in_content"),
      d.get("found_anywhere"), (d.get("role") or "none").replace(" ", "_"), d.get("nodes"),
      ",".join("%s:%s" % (k.replace(" ", "_"), v) for k, v in sorted(d.get("content_roles", {}).items())) or "none",
      len(d.get("dump", []))))' 2>&1)
	echo "YELP variant=$l uri=$uri env=${*:-default} pid=${p:-none} children=$kids text=$YTEXT $sm shot=$kind pixels=$YPIX"
	echo "YELP_PIXELS variant=$l $pc"
	echo "YELP_WINDOWS variant=$l $w"
	echo "YELP_EGL variant=$l egl_msg=$(grep -Eo 'Could not create [^.]*' "$RUN/yelp-$l.log" 2>/dev/null | head -n 1 | tr ' ' '_')"
	[ "$YTEXT" = 1 ] && [ "$YPIX" = ok ]
}
# State of an optional yelp environment fix.  yelp renders without one, so the kit ships none; it would be a
# /usr/bin/yelp wrapper + /etc/jetson-desktop/yelp.env (as for Totem), which the default run here would use.
yelp_fix_state() {
	if [ -r /etc/jetson-desktop/yelp.env ]; then
		echo "yelp_fix=shipped divert=$(dpkg-divert --list /usr/bin/yelp 2>/dev/null | grep -c jetson-desktop-off) env=$(grep -v '^#' /etc/jetson-desktop/yelp.env | tr '\n' ' ')"
	else echo "yelp_fix=none"; fi
}
s_yelp_content() { # the GNOME help renders in the default environment (title text in WebKit's document + pixels)
	EVID="run/yelp-*.log,run/shot-yelp-*.png,run/atspi-yelp-*.json"
	yelp_fix_state
	yelp_check gnome_help "$YELP_CTL_URI" "$YELP_CTL_MARK"; gtext=$YTEXT gpix=$YPIX
	# reported, not graded: the kit's own Mallard page (marker in its body text)
	pg="$KIT/testdata/jd-help/index.page"
	yelp_check page "file://$pg" JNR-YELP-CONTENT-4711; ptext=$YTEXT ppix=$YPIX
	echo "YELP_GATE uri=$YELP_CTL_URI title_text=$gtext pixels=$gpix (custom page, not graded: text=$ptext pixels=$ppix)"
	if [ "${YELP_DIAG:-0}" = 1 ]; then   # diagnostic only (the on-device comparison), never graded
		for v in $YELP_VARIANTS; do
			vl=${v%%:*} ve=${v#*:}
			yelp_check "gnome_help-$vl" "$YELP_CTL_URI" "$YELP_CTL_MARK" "$ve"
			echo "YELP_DIAG name=$vl env=$ve title_text=$YTEXT pixels=$YPIX"
		done
	fi
	if [ "$gtext" = 1 ] && [ "$gpix" = ok ]; then REASON=gnome_help_title_in_webkit_document_and_content_painted; return 0; fi
	if [ "$gpix" = none ]; then SKIPRES=BLOCKED; REASON=no_window_screenshot_title_text_$gtext; return 0; fi
	[ "$gpix" = ok ] || { REASON=gnome_help_content_area_blank_on_screen_title_text_$gtext; return 1; }
	REASON=gnome_help_painted_but_title_text_not_in_webkit_document; return 1
}
s_office_document() {
	EVID="run/office.pdf,run/shot-office.png"
	pkill -u "$DUSER" -f soffice.bin; sleep 1; app_state_clean office
	D=/tmp/jd-office; rm -rf "$D"; mkdir -p "$D"; cp "$KIT/testdata/jd-test.fodt" "$D/"; chown -R "$DUSER" "$D"
	RTMAX=240 in_session soffice --headless --convert-to pdf --outdir "$D" "$D/jd-test.fodt"; c=$?
	cp "$D/jd-test.pdf" "$RUN/office.pdf" 2>/dev/null
	echo "headless_convert_rc=$c pdf_bytes=$(stat -c %s "$D/jd-test.pdf" 2>/dev/null) pdf_magic=$(head -c 5 "$D/jd-test.pdf" 2>/dev/null)"
	# --norestore: no "Document Recovery" from LibreOffice instances the app_lo-* steps stopped
	in_session_launch jd-office soffice --writer --norestore "$D/jd-test.fodt"
	t=0 found=""
	while [ $t -lt 120 ]; do
		pids=$(app_pids soffice.bin)
		# shellcheck disable=SC2086
		[ -n "$pids" ] && w=$(RTMAX=40 in_session python3 "$KIT/jd_windows.py" $pids 2>&1 | tail -n 1)
		case "${w:-}" in *jd-test*) found=1; break ;; esac
		sleep 5; t=$((t + 5))
	done
	echo "windows: ${w:-none}"
	shot office
	pkill -u "$DUSER" -f soffice.bin
	[ "$c" = 0 ] && [ "$(head -c 5 "$D/jd-test.pdf" 2>/dev/null)" = "%PDF-" ] || { REASON=headless_conversion_failed; return 1; }
	[ -n "$found" ] || { REASON=writer_window_with_document_not_seen; return 1; }
	REASON=document_converted_to_pdf_and_opened_in_writer
}
mpris() { # player property
	RTMAX=20 in_session gdbus call --session --dest "org.mpris.MediaPlayer2.$1" --object-path /org/mpris/MediaPlayer2 \
		--method org.freedesktop.DBus.Properties.Get org.mpris.MediaPlayer2.Player "$2" 2>&1
}
media_play() { # app pattern file
	pkill -u "$DUSER" -f "$2"; sleep 1
	mf="/tmp/jd-media-$1.${3##*.}"     # keep the extension: players pick the type from the file name
	cp "$3" "$mf"; chmod 644 "$mf"
	# shellcheck disable=SC2086
	in_session_launch "jd-$1" env ${MEDIA_ENV:-} "${MEDIA_BIN:-$1}" "$mf"
	t=0 st=""
	while [ $t -lt 60 ]; do
		st=$(mpris "$1" PlaybackStatus)
		case "$st" in *Playing*) break ;; *Paused*|*Stopped*) [ $t -ge 6 ] && RTMAX=20 in_session gdbus call --session --dest "org.mpris.MediaPlayer2.$1" \
			--object-path /org/mpris/MediaPlayer2 --method org.mpris.MediaPlayer2.Player.Play > /dev/null 2>&1 ;; esac
		sleep 2; t=$((t + 2))
	done
	p1=$(mpris "$1" Position | grep -Eo '[0-9]+' | tail -n 1); sleep 2; p2=$(mpris "$1" Position | grep -Eo '[0-9]+' | tail -n 1)
	pids=$(app_pids "$2")
	dec=none
	for p in $pids; do
		awk '{print $6}' "/proc/$p/maps" 2>/dev/null | grep -Eq 'libv4l2_nvvideocodec|libnvmmlite_video|libtegrav4l2' && dec=nvidia_nvdec
		[ "$dec" = none ] && awk '{print $6}' "/proc/$p/maps" 2>/dev/null | grep -q 'libavcodec' && dec=software_libav
	done
	fb=$(forbidden_in "$pids")
	echo "status=$st position_us=$p1->$p2 decoder=$dec forbidden_objects=$fb pids=$pids"
	shot "$1-play"
	pkill -u "$DUSER" -f "$2"; rm -f "$mf"
	case "$st" in *Playing*) ;; *) REASON=not_playing; return 1 ;; esac
	[ -n "$p1" ] && [ -n "$p2" ] && [ "$p2" -gt "$p1" ] || { REASON=position_not_advancing; return 1; }
	[ "$fb" = 0 ] || { REASON=mesa_object_mapped_$fb; return 1; }
	MEDIA_DEC=$dec
}
TOTEM_REAL=/usr/lib/jetson-desktop-off/totem
gtkgl_try() { # label env... -> GTKGL line: playbin with Totem's sink (glsinkbin + gtkglsink, its own GTK window)
	l=$1; shift
	cp "$CLIP_MP4" /tmp/jd-gtkgl.mp4; chmod 644 /tmp/jd-gtkgl.mp4
	RTMAX=45 in_session "$@" GST_DEBUG='2,gtkgstglwidget:4,glcontext:4' timeout -k 3 25 gst-launch-1.0 playbin uri=file:///tmp/jd-gtkgl.mp4 \
		video-sink='glsinkbin sink=gtkglsink' > "$RUN/gtkgl-$l.log" 2>&1; r=$?
	rm -f /tmp/jd-gtkgl.mp4
	echo "GTKGL variant=$l rc=$r eos=$(grep -c 'Got EOS' "$RUN/gtkgl-$l.log") $(grep -m 1 -Eo 'Could not create OpenGL context[^"]*|Failed to initialize OpenGL with Gtk|EGL_BAD_[A-Z_]*' "$RUN/gtkgl-$l.log" | tr ' ' '_')"
	grep -q 'Got EOS' "$RUN/gtkgl-$l.log"
}
s_totem_play() {
	EVID="run/shot-totem-play.png,run/totem-gst*.log,run/gtkgl-*.log,run/totem-control-session.log"
	# the kit's MP4 (test_clip); Totem's saved session is cleared before and after (it would reopen a deleted file)
	[ -s "$CLIP_MP4" ] || { REASON=no_test_clip; return 1; }
	app_state_clean totem
	echo "totem.env: $(grep -v '^#' /etc/jetson-desktop/totem.env 2>/dev/null | tr '\n' ' ')"
	# When glsinkbin+gtkglsink cannot start ("Could not create OpenGL context ... EGL_BAD_CONTEXT", "Failed to initialize
	# OpenGL with Gtk"), Totem's playbin never activates its group and MPRIS stays "Playing" at position 0.  Controls: the
	# plain playbin decodes (avdec_h264), and Totem's sink in gst-launch under each GL environment.
	cp "$CLIP_MP4" /tmp/jd-ctl.mp4; chmod 644 /tmp/jd-ctl.mp4
	RTMAX=45 in_session timeout -k 3 25 gst-launch-1.0 -v playbin uri=file:///tmp/jd-ctl.mp4 video-sink=glimagesink > "$RUN/totem-control-session.log" 2>&1
	echo "control playbin+glimagesink rc=$? decoder=$(grep -Eo 'avdec_h264|nvv4l2decoder' "$RUN/totem-control-session.log" | head -n 1) eos=$(grep -c 'Got EOS' "$RUN/totem-control-session.log")"
	rm -f /tmp/jd-ctl.mp4
	gtkgl_try plain JD_GTKGL=plain
	gtkgl_try gdk_gles GDK_GL=gles
	gtkgl_try gdk_x11 GDK_BACKEND=x11
	gtkgl_try gst_opengl3 GST_GL_API=opengl3
	gtkgl_try gdk_legacy GDK_GL=legacy
	# Totem itself through /usr/bin/totem (the wrapper and /etc/jetson-desktop/totem.env), with its own GStreamer log
	dbg="GST_DEBUG=3,totem*:6,playbin*:5,decodebin*:5,GST_STATES:4,gtkgstglwidget:5,glcontext:5 GST_DEBUG_NO_COLOR=1"
	MEDIA_ENV="$dbg GST_DEBUG_FILE=/tmp/jd-totem-gst.log" media_play totem '(^|/)totem( |$)' "$CLIP_MP4"; r=$?
	MEDIA_ENV="" MEDIA_BIN=""   # assignments before a function call may persist in sh
	mv /tmp/jd-totem-gst.log "$RUN/totem-gst.log" 2>/dev/null
	echo "totem(shipped) decoder_elements=$(grep -Eo 'avdec_h264|nvv4l2decoder' "$RUN/totem-gst.log" 2>/dev/null | sort | uniq -c | tr '\n' ' ') gl_error=$(grep -m 1 -Eo 'Could not create OpenGL context[^"]*|Failed to initialize OpenGL with Gtk' "$RUN/totem-gst.log" 2>/dev/null | tr ' ' '_')"
	dec=$MEDIA_DEC
	app_state_clean totem
	if [ $r != 0 ]; then
		# alternatives with the real binary (diagnostic): which GL environment lets Totem play
		ok=""
		for v in "gdk_x11 GDK_BACKEND=x11" "gst_opengl3 GST_GL_API=opengl3" "gdk_legacy GDK_GL=legacy" "plain GDK_GL="; do
			set -- $v; l=$1; shift
			MEDIA_ENV="$dbg GST_DEBUG_FILE=/tmp/jd-totem-gst.log $*" MEDIA_BIN=$TOTEM_REAL media_play totem '(^|/)totem( |$)' "$CLIP_MP4" && ok="$ok$l,"
			MEDIA_ENV="" MEDIA_BIN=""
			mv /tmp/jd-totem-gst.log "$RUN/totem-gst-$l.log" 2>/dev/null
			app_state_clean totem
		done
		REASON=totem_not_playing_with_totem_env${ok:+_plays_with_${ok%,}}
		return 1
	fi
	REASON=playing_h264_decoder_${dec}_gl_env_$(sed -n 's/^: "\${\([A-Z_]*\):=\([^}]*\)}"$/\1_\2/p' /etc/jetson-desktop/totem.env | head -n 1)
}
s_rhythmbox_play() {
	EVID=run/shot-rhythmbox-play.png
	media_play rhythmbox '(^|/)rhythmbox( |$)' "$KIT/testdata/tone-440hz-6s.wav" || return 1
	REASON=playing_wav
}
s_cheese_camera() { ls /dev/video* > /dev/null 2>&1 && { SKIPRES=NOT_RUN; REASON=video_nodes_present_run_manually; return 0; }
	SKIPRES=BLOCKED; REASON=no_camera_connected; }
s_session_restore() {
	ustop jd-indicator-test
	if [ -s "$TSTATE/env-set.txt" ]; then
		# shellcheck disable=SC2046
		runuser -u "$DUSER" -- env XDG_RUNTIME_DIR="/run/user/$UIDN" systemctl --user unset-environment $(sort -u "$TSTATE/env-set.txt") \
			&& echo "unset in the user manager: $(sort -u "$TSTATE/env-set.txt" | tr '\n' ' ')"
	fi
	if [ -s "$TSTATE/a11y.orig" ] && [ -n "$UIDN" ]; then
		in_session gsettings set org.gnome.desktop.interface toolkit-accessibility "$(cat "$TSTATE/a11y.orig")" && echo "toolkit-accessibility restored"
	fi
	if [ -e "$TSTATE/custom.conf" ]; then cp "$TSTATE/custom.conf" /etc/gdm3/custom.conf && echo "custom.conf restored"; fi
	if [ "$STOP" = 1 ]; then systemctl stop gdm; rm -f /run/jnr-gnome-allow; echo "gdm stopped"; fi
	q_mode | sed 's/^/final_mode=/'
	REASON=restored
}
s_dmesg_clean() {
	cat "$RUN"/*.dmesg.delta 2>/dev/null > "$RUN/dmesg.batch"
	o=$(grep -Ec "$oops_re" "$RUN/dmesg.batch"); t=$(grep -c 'timed out' "$RUN/dmesg.batch"); f=$(grep -c 'mmu fault' "$RUN/dmesg.batch")
	w=$(grep -c 'WARNING:' "$RUN/dmesg.batch")
	echo "oops=$o channel_timeouts=$t mmu_faults=$f warnings=$w"; EVID=run/dmesg.batch
	[ "$o" = 0 ] && [ "$t" = 0 ] && [ "$f" = 0 ] || { REASON=kernel_errors_oops_${o}_timeouts_${t}_faults_$f; return 1; }
	REASON=no_oops_timeouts_faults
}
s_uninstall() {
	sh "$STATE/jd-uninstall.sh" --user-icons; r=$?
	[ $r = 0 ] || { REASON=uninstall_rc_$r; return 1; }
	REASON=uninstalled_dpkg_set_restored
}

# ---- the first-login load ----
# Seen on a Nano: packagekitd and update-manager at 100 % CPU for minutes after login (EMC held at 1600 MHz).
ureload() { runuser -u "$DUSER" -- env XDG_RUNTIME_DIR="/run/user/$UIDN" systemctl --user daemon-reload; }
shell_age() { ps -o etimes= -p "$SHELLPID" 2>/dev/null | tr -d ' '; }
fresh_shell() { # reason -> a GNOME Shell started after the user manager re-read its units (drop-ins); 1 when not allowed
	ureload
	if [ "$RELOGIN" = 1 ] || [ "$START" = 1 ]; then echo "relogin: $1"; autologin_session; return $?; fi
	return 1
}
s_first_login_load() {
	EVID=run/login-load.txt,run/login-load.samples,run/journal.packagekit
	a=$(shell_age)
	if [ -z "$a" ] || [ "$a" -gt 120 ]; then
		fresh_shell "measure the first ${FLSECS}s of a login (shell age ${a:-?}s)" \
			|| { SKIPRES=BLOCKED; REASON=needs_fresh_login_run_with_--relogin; return 0; }
		a=$(shell_age)
	fi
	t0=$(date +%s); login=$((t0 - a))
	echo "shell_pid=$SHELLPID age_at_start=${a}s window=${FLSECS}s"
	du=$(in_session gsettings get org.gnome.software download-updates 2>&1 | tail -n 1)
	echo "session org.gnome.software download-updates=$du"
	echo "session com.ubuntu.update-manager launch-time=$(in_session gsettings get com.ubuntu.update-manager launch-time 2>&1 | tail -n 1)"
	echo "apt lists=$(find /var/lib/apt/lists -maxdepth 1 -name '*_Packages*' 2>/dev/null | wc -l) update-success-stamp=$(stat -c %y /var/lib/apt/periodic/update-success-stamp 2>&1)"
	echo "unattended-upgrades=$(command -v unattended-upgrades || echo absent)"
	systemctl list-timers --all --no-pager apt-daily.timer apt-daily-upgrade.timer 2>&1 | head -n 4
	hz=$(getconf CLK_TCK)
	: > "$RUN/login-load.samples"
	end=$((t0 + FLSECS))
	while [ "$(date +%s)" -lt "$end" ]; do
		now=$(date +%s)
		for st in /proc/[0-9]*/stat; do
			# comm is field 2 in parentheses (may contain spaces); utime/stime are fields 14/15 = f[11]/f[12] after the state
			sed -n 's/^\([0-9]*\) (\(.*\)) [A-Za-z] \(.*\)$/\1 \2|\3/p' "$st" 2>/dev/null
		done | awk -v t="$now" -F'|' '{split($2, f, " "); n=split($1, a, " "); pid=a[1]; c=substr($1, length(pid) + 2);
			gsub(/ /, "_", c); if (c ~ /^(packagekitd|gnome-software|update-manager|update-notifier|apt-check|apt-get|apt|http|https|gpgv|store|unattended-upgr|aptd)$/) print t, pid, c, f[11] + f[12]}' >> "$RUN/login-load.samples"
		echo "$now emc $(cat /sys/kernel/debug/clk/emc/clk_rate 2>/dev/null || echo na)" >> "$RUN/login-load.samples"
		sleep 5
	done
	# CPU per process name over the window, as % of one CPU (processes that started inside the window count from 0)
	awk -v hz="$hz" -v win="$FLSECS" -v t0="$t0" '$3 != "" && $2 != "emc" {k=$2; if (!(k in first)) {first[k]=($1 - t0 < 6) ? $4 : 0; name[k]=$3} last[k]=$4}
		$2 == "emc" {e[$3]++}
		END {for (k in last) cpu[name[k]] += (last[k] - first[k]); for (c in cpu) printf "cpu %s %.1f\n", c, cpu[c] * 100 / hz / win;
		     for (r in e) printf "emc %s %d\n", r, e[r]}' "$RUN/login-load.samples" | sort > "$RUN/login-load.txt"
	cat "$RUN/login-load.txt"
	journalctl -b -u packagekit.service --since "@$login" --no-pager -o short-monotonic > "$RUN/journal.packagekit" 2>&1
	rc_=$(grep -c 'refresh-cache transaction' "$RUN/journal.packagekit"); upd=$(grep -c 'update-packages transaction\|download' "$RUN/journal.packagekit")
	grep -E 'transaction .* finished' "$RUN/journal.packagekit" | sed 's/^/packagekit: /' | tail -n 10
	pk=$(sed -n 's/^cpu packagekitd //p' "$RUN/login-load.txt"); um=$(sed -n 's/^cpu update-manager //p' "$RUN/login-load.txt")
	gs=$(sed -n 's/^cpu gnome-software //p' "$RUN/login-load.txt")
	echo "packagekit refresh-cache=$rc_ update/download=$upd cpu_packagekitd=${pk:-0}% cpu_gnome-software=${gs:-0}% cpu_update-manager=${um:-0}%"
	[ "$du" = false ] || { REASON=gnome_software_download_updates_$du; return 1; }
	[ "$rc_" = 0 ] && [ "$upd" = 0 ] || { REASON=packagekit_refresh_${rc_}_update_${upd}_after_login; return 1; }
	awk -v p="${pk:-0}" 'BEGIN {exit !(p < 10)}' || { REASON=packagekitd_cpu_${pk}pct; return 1; }
	# update-manager launched by update-notifier is the stock Ubuntu behaviour (pending updates in fresh apt lists,
	# launch-time older than 7 days, or 12 h for security updates without unattended-upgrades); reported, not gated
	REASON=no_packagekit_refresh_packagekitd_${pk:-0}pct_update_manager_${um:-0}pct_stock
}

# ---- Vulkan presentation through VK_LAYER_JNR_wsi ----
# The R36 ICD does not present on this board (VK_ERROR_INITIALIZATION_FAILED); the layer presents through zwp_linux_dmabuf_v1 (pitch-linear
# dma-buf copy), wl_shm or xcb_put_image.  A pass needs: the process exits 0 after its frame count, the NVIDIA ICD and
# the layer are mapped (no Mesa/lavapipe), the layer counted every present with zero errors, the compositor reported
# >= 90 % of the commits as presented (wp_presentation feedback: mutter's own statement that the frame reached the
# screen), and the frame the window system received (the layer's dump: dma-buf mmap or shm memory) is the exact test
# image (jnr-vkclear) or a non-blank, moving scene (vkcube, two frames).  "Process alive" never counts.
VKLAYER=/usr/lib/aarch64-linux-gnu/jnr-vkwsi/libVkLayer_jnr_wsi.so
VKFORBID='mesa|gallium|swrast|llvmpipe|libLLVM|_dri\.so|dri_gbm|vulkan_lvp|vulkan_radeon|vulkan_intel'
VKD=""
vk_dir() { # user-writable directory for the layer's statistics and dumps
	[ -n "$VKD" ] && return 0
	VKD=/tmp/jd-vk-$$
	install -d -m 0700 -o "$DUSER" "$VKD"
}
ms() { date +%s%3N; }
vk_stat() { sed -n "s/^$2=//p" "$VKD/$1.stats" 2>/dev/null | tail -n 1; }   # label key -> the layer's live statistics
# Screenshots.  The first attempt waits for VK_SHOT seconds of wall time *and* a compositor-confirmed presentation (the
# layer's feedback_presented > 0).  Wall time, not a loop count: each poll costs 0.1 s of sleep plus the sampling, and a
# client of 240 frames at 120 Hz ends after about 2.9 s.  Failed captures are retried within VK_SHOT_TMO seconds while the
# client presents; up to VK_SHOT_N (2) good captures >= 1 s apart are kept, so a transient surface over the window (a
# notification) does not decide the step; every attempt is logged (run/shot-vk-<label>.attempts).  The screenshot clients
# outlive VK_SHOT plus the attempts even at 144 Hz.
# The checker decodes a 1920x1080 PNG in pure Python, which is slow on the Nano, so the verdict (vk_shot_verdict) runs
# after the client; the session state is recorded at each capture.
SHOT_RESULT="" SHOT_WHY="" SHOT_GOOD="" SHOTTMP=${SHOTTMP:-/tmp/jd-shot.png}
vk_shot() { # label client-pid t0-ms -> SHOT_GOOD="attempt numbers": run/shot-vk-<label>.<n>.png (+ .<n>.session)
	sl=$1 sp=$2 st0=$3 n=0 SHOT_GOOD="" SHOT_WHY=no_attempt
	al=$RUN/shot-vk-$sl.attempts
	end=$(( $(ms) + ${VK_SHOT_TMO:-10} * 1000 )) last=0
	while [ "$(ms)" -lt $end ]; do
		kill -0 "$sp" 2>/dev/null || { SHOT_WHY=client_exited_after_${n}_attempts; break; }
		n=$((n + 1)) a0=$(ms) p0=$(vk_stat "$sl" presents) why=""
		rm -f "$SHOTTMP"
		RTMAX=${VK_SHOT_RTMAX:-60} in_session gnome-screenshot -f "$SHOTTMP" > "$RUN/shot-vk-$sl.$n.err" 2>&1; rc=$?   # 60 s: a capture of a 4K HDMI and a 1080p DP monitor takes more than 20 s
		a1=$(ms) p1=$(vk_stat "$sl" presents) alive=0
		kill -0 "$sp" 2>/dev/null && alive=1
		sz=$(stat -c %s "$SHOTTMP" 2>/dev/null || echo 0)
		if [ "$rc" != 0 ] || [ "$sz" = 0 ]; then why=screenshot_rc_${rc}_size_$sz
		elif [ $alive = 0 ]; then why=client_exited_during_screenshot   # the window may be gone from the image
		else
			cp "$SHOTTMP" "$RUN/shot-vk-$sl.$n.png"; SHOT_GOOD="$SHOT_GOOD $n" last=$a1
			session_state > "$RUN/shot-vk-$sl.$n.session"   # read-only: who could cover the window right now
		fi
		rm -f "$SHOTTMP"
		echo "SHOT label=$sl attempt=$n t_ms=$((a0 - st0)) dur_ms=$((a1 - a0)) rc=$rc size=$sz client_alive=$alive presents_before=${p0:-0} presents_after=${p1:-0} capture=${why:-ok}$( [ -f "$RUN/shot-vk-$sl.$n.session" ] && echo " session: $(cat "$RUN/shot-vk-$sl.$n.session")") err=$(tr '\n' ' ' < "$RUN/shot-vk-$sl.$n.err" | cut -c1-200)" | tee -a "$al"
		[ -n "$why" ] && SHOT_WHY=$why
		set -- $SHOT_GOOD; [ $# -ge "${VK_SHOT_N:-2}" ] && break
		if [ -z "$why" ]; then while [ $(($(ms) - last)) -lt 1000 ] && [ "$(ms)" -lt $end ]; do sleep 0.1; done
		else sleep 0.5; fi
	done
	echo "SHOT label=$sl attempts=$n captured=${SHOT_GOOD:- none}" | tee -a "$al"
}
vk_shot_verdict() { # label -> SHOT_RESULT=ok|fail|dimmed|obscured|taken|unavailable, SHOT_WHY; the deciding capture in
	# run/shot-vk-<label>.png (+ run/screen-vk-<label>.txt when VK_SHOT_WH="W H" names the jnr-vkclear window).  Any
	# capture that fails decides FAIL; otherwise any exact one decides ok; a covered window is never a verdict.
	vl=$1 al=$RUN/shot-vk-$1.attempts
	[ -n "$SHOT_GOOD" ] || { SHOT_RESULT=unavailable; return 0; }
	SHOT_RESULT="" keep="" kwhy=""
	for k in $SHOT_GOOD; do
		res=taken why=""
		if [ -n "${VK_SHOT_WH:-}" ]; then
			# shellcheck disable=SC2086
			python3 "$KIT/jd_ppmcheck.py" screen "$RUN/shot-vk-$vl.$k.png" $VK_SHOT_WH > "$RUN/screen-vk-$vl.$k.txt"
			case $? in 0) res=ok ;; 3) res=dimmed why=modal_dims_session ;; 4) res=obscured why=another_surface_covers_the_window ;; *) res=fail ;; esac
			if [ $res = fail ] && grep -q 'reason=no_window_quadrant_visible' "$RUN/screen-vk-$vl.$k.txt"; then
				# nothing of the window is visible: obscured only when a system-modal prompt or a locked screen
				# covered the session at the capture, otherwise it stays a FAIL (mutter did not show the buffer)
				ss=$(cat "$RUN/shot-vk-$vl.$k.session" 2>/dev/null)
				case "$ss" in *" locked_hint=yes"*|*" shield=1"*) res=obscured why=screen_locked_window_not_visible ;; esac
				case "$ss" in *" keyring_prompts=0"*|*" keyring_prompts=?"*|"") ;; *" keyring_prompts="*)
					res=obscured why=system_modal_keyring_prompt_window_not_visible ;; esac
			fi
			tee -a "$al" < "$RUN/screen-vk-$vl.$k.txt"
		fi
		echo "SHOT_VERDICT label=$vl attempt=$k result=$res${why:+ reason=$why}" | tee -a "$al"
		# precedence: fail > ok/taken > obscured > dimmed
		case $SHOT_RESULT:$res in
		fail:*) ;;
		*:fail|:*|dimmed:*|obscured:ok|obscured:taken|obscured:obscured) SHOT_RESULT=$res keep=$k kwhy=${why:-attempt_$k} ;;
		esac
	done
	cp "$RUN/shot-vk-$vl.$keep.png" "$RUN/shot-vk-$vl.png"
	if [ -f "$RUN/screen-vk-$vl.$keep.txt" ]; then cp "$RUN/screen-vk-$vl.$keep.txt" "$RUN/screen-vk-$vl.txt"; fi
	SHOT_WHY=$kwhy
	echo "SHOT_VERDICT label=$vl result=$SHOT_RESULT kept=$keep reason=$SHOT_WHY" | tee -a "$al"
}
vk_run() { # label procname frames-to-dump [VAR=VAL ...] cmd args -> VK line; files run/vk-<label>.*
	lab=$1 pn=$2 df=$3; shift 3
	vk_dir
	rm -f "${VKD:?}/${lab:?}".* "${RUN:?}/shot-vk-${lab:?}".* "${RUN:?}/screen-vk-${lab:?}".*
	SHOT_RESULT="" SHOT_WHY="" shot_done=0 t0=$(ms)
	( RTMAX=${VK_RTMAX:-120} in_session JNR_VKWSI_LOG=1 JNR_VKWSI_STATS="$VKD/$lab.stats" JNR_VKWSI_DUMP="$VKD/$lab.%d.ppm" \
		JNR_VKWSI_DUMP_FRAME="$df" JNR_VKCLEAR_MAPS="$VKD/$lab.maps" "$@" > "$RUN/vk-$lab.log" 2>&1; echo "rc=$?" >> "$RUN/vk-$lab.log" ) &
	bp=$!
	# Poll every 0.1 s while the client lives and keep the union of all samples: an unthrottled X11 client can finish before
	# a single sample 2 s in, and vkDestroyInstance dlcloses the layer during teardown while the ICD stays mapped, so the
	# last sample alone can miss the layer.  jnr-vkclear also writes its own maps before teardown, and the layer's own
	# log/stats prove it ran (see below).
	p="" i=0
	: > "$RUN/maps.vk-$lab"
	while kill -0 $bp 2>/dev/null && [ $i -lt 1200 ]; do
		[ -n "$p" ] || p=$(pgrep -n -u "$DUSER" -x "$pn") || p=""
		if [ -n "$p" ]; then
			{ cat "$RUN/maps.vk-$lab"; awk '{print $6}' "/proc/$p/maps" 2>/dev/null | grep '\.so'; } | sort -u > "$RUN/maps.vk-$lab.tmp"
			mv "$RUN/maps.vk-$lab.tmp" "$RUN/maps.vk-$lab"
		fi
		# VK_SHOT=<seconds>: session screenshots while the client presents (what the compositor composited), from
		# VK_SHOT s of wall time on, once the compositor confirmed a presented frame
		if [ -n "${VK_SHOT:-}" ] && [ $shot_done = 0 ] && [ $(($(ms) - t0)) -ge $((VK_SHOT * 1000)) ] && \
			[ "$(vk_stat "$lab" feedback_presented)" -gt 0 ] 2>/dev/null; then
			vk_shot "$lab" $bp "$t0"; shot_done=1
		fi
		sleep 0.1; i=$((i + 1))
	done
	rm -f "$RUN/maps.vk-$lab.tmp"
	if [ -n "${VK_SHOT:-}" ] && [ $shot_done = 0 ]; then
		SHOT_RESULT=unavailable SHOT_WHY=client_exited_at_$(($(ms) - t0))ms_before_vk_shot_${VK_SHOT}s_with_confirmed_presentation
		echo "SHOT label=$lab result=unavailable attempts=0 reason=$SHOT_WHY presents=$(vk_stat "$lab" presents) feedback_presented=$(vk_stat "$lab" feedback_presented)" | tee -a "$RUN/shot-vk-$lab.attempts"
	fi
	wait $bp
	if [ -n "${VK_SHOT:-}" ] && [ $shot_done = 1 ]; then
		w0=$SHOT_WHY; vk_shot_verdict "$lab"; [ "$SHOT_RESULT" = unavailable ] && SHOT_WHY=$w0
	fi
	if [ -s "$VKD/$lab.maps" ]; then   # the client's own maps, written while everything was loaded
		{ cat "$RUN/maps.vk-$lab"; awk '{print $6}' "$VKD/$lab.maps" | grep '\.so'; } | sort -u > "$RUN/maps.vk-$lab.tmp"
		mv "$RUN/maps.vk-$lab.tmp" "$RUN/maps.vk-$lab"
		MAPSRC=client_self+sampled_union
	else MAPSRC=sampled_union; fi
	for f in "$VKD/$lab".*; do [ -e "$f" ] && cp "$f" "$RUN/vk-$lab.${f##*/$lab.}"; done
	VKRC=$(sed -n 's/^rc=//p' "$RUN/vk-$lab.log" | tail -n 1)
	VKST=$RUN/vk-$lab.stats
	vkf() { sed -n "s/^$1=//p" "$VKST" 2>/dev/null | tail -n 1; }
	VKMODE=$(vkf mode) VKPRES=$(vkf presents) VKCOMMITS=$(vkf commits) VKFB=$(vkf feedback_presented) VKERR=$(vkf errors)
	VKPUT=$(vkf put_images) VKCPU=$(vkf cpu_copy_us_avg) VKCPUMAX=$(vkf cpu_copy_us_max) VKFENCE=$(vkf fence_wait_us_avg)
	VKPRESUS=$(vkf present_us_avg)
	VKICD=$(grep -c 'libGLX_nvidia' "$RUN/maps.vk-$lab") VKLAY=$(grep -c 'libVkLayer_jnr_wsi' "$RUN/maps.vk-$lab")
	# the layer's own proof: its instance log line in the client's stderr and its statistics file (written only by
	# the layer, from inside this client); either the maps or this proof shows the layer ran in the process
	VKLAYLOG=$(grep -c '^jnr-vkwsi: instance: .*layer WSI active' "$RUN/vk-$lab.log")
	[ -n "$VKMODE" ] && [ "$VKLAYLOG" -gt 0 ] && VKLAYPROOF=log_and_stats || VKLAYPROOF=none
	VKBAD=$(grep -Ec "$VKFORBID" "$RUN/maps.vk-$lab")
	echo "VK label=$lab pid=${p:-none} maps=$MAPSRC rc=$VKRC mode=${VKMODE:-none} presents=${VKPRES:-0} commits=${VKCOMMITS:-0} put_images=${VKPUT:-0} feedback_presented=${VKFB:-0} errors=${VKERR:-none} icd_mapped=$VKICD layer_mapped=$VKLAY layer_proof=$VKLAYPROOF forbidden=$VKBAD fallback=$(vkf fallback_reason) dump_method=$(vkf dump_method) dmabuf=v$(vkf dmabuf_version) fence_wait_us=${VKFENCE:-0} cpu_copy_us=${VKCPU:-0} cpu_copy_us_max=${VKCPUMAX:-0} present_us=${VKPRESUS:-0}"
	echo "VKFEEDBACK label=$lab $(vkf dmabuf_feedback)"
	grep '^jnr-vkwsi:' "$RUN/vk-$lab.log" | head -n 12
}
vk_screen() { # label -> SCREEN=ok|fail|unavailable|obscured|dimmed_geometry_ok|dimmed_geometry_fail: the verdict of
	# the attempt vk_run (VK_SHOT, VK_SHOT_WH) kept
	[ -s "$RUN/screen-vk-$1.txt" ] && cat "$RUN/screen-vk-$1.txt"
	echo "SCREENSHOT label=$1 result=${SHOT_RESULT:-unavailable} reason=${SHOT_WHY:-none}"
	case ${SHOT_RESULT:-unavailable} in
	ok) SCREEN=ok ;;
	fail) SCREEN=fail ;;
	obscured) SCREEN=obscured ;;   # another surface (dialog, prompt) covers the window; never a verdict on it
	dimmed) # GNOME's "login keyring did not get unlocked" prompt (autologin cannot unlock the login
	   # keyring) dims the session.  Not a verdict on the window; the keyring itself is never touched here.
	   grep -q 'geometry=ok' "$RUN/screen-vk-$1.txt" && SCREEN=dimmed_geometry_ok || SCREEN=dimmed_geometry_fail
	   echo "modal dims the session; possible secret-service clients of $DUSER:" \
		"$(ps -u "$DUSER" -o comm= 2>/dev/null | grep -E 'evolution|goa-|chrom|firefox|thunderbird|seahorse|nm-applet|remmina|deja-dup|gnome-keyring' | sort -u | tr '\n' ' ')" ;;
	*) SCREEN=unavailable ;;
	esac
}
vk_common_ok() { # minimum presents -> 0 when the run satisfies the shared conditions (wayland: commits + feedback)
	[ "$VKRC" = 0 ] || { REASON=${lab}_rc_$VKRC; return 1; }
	[ "$VKICD" -gt 0 ] || { REASON=${lab}_icd_${VKICD}_not_mapped; return 1; }
	[ "$VKLAY" -gt 0 ] || [ "$VKLAYPROOF" = log_and_stats ] || { REASON=${lab}_layer_not_mapped_and_no_layer_log; return 1; }
	[ "$VKBAD" = 0 ] || { REASON=${lab}_mesa_or_other_vulkan_driver_mapped; return 1; }
	[ "${VKERR:-x}" = 0 ] || { REASON=${lab}_layer_errors_${VKERR:-no_stats}; return 1; }
	[ "${VKPRES:-0}" -ge "$1" ] || { REASON=${lab}_presents_${VKPRES:-0}_below_$1; return 1; }
	if [ "$VKMODE" != xcb ]; then
		[ "$VKCOMMITS" = "$VKPRES" ] || { REASON=${lab}_commits_${VKCOMMITS}_ne_presents_$VKPRES; return 1; }
		[ $((VKFB * 10)) -ge $((VKCOMMITS * 9)) ] || { REASON=${lab}_compositor_presented_${VKFB}_of_$VKCOMMITS; return 1; }
	else
		[ "$VKPUT" = "$VKPRES" ] || { REASON=${lab}_put_images_${VKPUT}_ne_presents_$VKPRES; return 1; }
	fi
	return 0
}
s_vulkan_icd() {
	EVID=run/vulkan-icd.txt
	{
		echo "== ICD manifests"; grep -l . /etc/vulkan/icd.d/*.json /usr/share/vulkan/icd.d/*.json 2>/dev/null
		grep -h library_path /etc/vulkan/icd.d/*.json /usr/share/vulkan/icd.d/*.json 2>/dev/null
		echo "== implicit layers"; ls -l /usr/share/vulkan/implicit_layer.d /etc/vulkan/implicit_layer.d 2>/dev/null
		echo "== layer"; sha256sum "$VKLAYER" /usr/share/vulkan/implicit_layer.d/VkLayer_jnr_wsi.json /etc/jnr-vkwsi.conf 2>&1
		dpkg-query -W vulkan-tools libvulkan1 mesa-vulkan-drivers 2>&1
	} > "$RUN/vulkan-icd.txt"
	runuser -u "$DUSER" -- env -u DISPLAY -u WAYLAND_DISPLAY vulkaninfo --summary > "$RUN/vulkaninfo-summary.txt" 2>&1
	cat "$RUN/vulkan-icd.txt"; grep -E 'VK_LAYER_JNR_wsi|deviceName|driverVersion|apiVersion' "$RUN/vulkaninfo-summary.txt"
	grep -hq 'libGLX_nvidia' /etc/vulkan/icd.d/*.json /usr/share/vulkan/icd.d/*.json 2>/dev/null || {
		SKIPRES=BLOCKED; REASON=no_nvidia_vulkan_icd_json_install_sdk_kit; return 0; }
	grep -q 'VK_LAYER_JNR_wsi' "$RUN/vulkaninfo-summary.txt" || { REASON=vulkaninfo_does_not_list_VK_LAYER_JNR_wsi; return 1; }
	grep -q 'Tegra' "$RUN/vulkaninfo-summary.txt" || { REASON=vulkaninfo_no_tegra_device; return 1; }
	REASON=nvidia_icd_and_jnr_wsi_layer_listed
}
s_vulkan_present_pattern() { # exact test image through the default (auto) path
	# The client must outlive VK_SHOT plus the screenshot attempts, and a screenshot of two large monitors takes long:
	# 10800 frames last 75 s at 144 Hz (180 s at 60 Hz), beyond VK_SHOT plus the 60 s cap.  Every frame must be presented.
	VK_SHOT=2 VK_SHOT_WH="256 192" VK_RTMAX=240; vk_run pattern jnr-vkclear 100 jnr-vkclear --wsi wayland --frames 10800
	VK_SHOT="" VK_SHOT_WH="" VK_RTMAX=""   # 240 s: 10800 frames take 180 s at 60 Hz, beyond the 120 s default
	EVID=run/vk-pattern.log,run/vk-pattern.stats,run/vk-pattern.100.ppm,run/maps.vk-pattern,run/shot-vk-pattern.png,run/screen-vk-pattern.txt,run/shot-vk-pattern.attempts
	vk_common_ok 10800 || return 1
	grep -q 'VKCLEAR .*result=ok' "$RUN/vk-pattern.log" || { REASON=vkclear_not_ok; return 1; }
	python3 "$KIT/jd_ppmcheck.py" pattern "$RUN/vk-pattern.100.ppm" || { REASON=pattern_dump_mismatch_mode_$VKMODE; return 1; }
	# the dump is the layer's copy; in direct mode only the screenshot shows whether mutter read the modifier right
	vk_screen pattern
	if [ "$VKMODE" = direct ] && [ "$SCREEN" = fail ]; then REASON=direct_screen_pattern_mismatch_set_mode_shm; return 1; fi
	case $VKMODE:$SCREEN in   # zero-copy presented, but the screen is not proven (a pass needs the exact pattern on screen)
	direct:dimmed_*) SKIPRES=BLOCKED; REASON=screen_obscured_direct_modal_dims_session_${SCREEN}; return 0 ;;
	direct:obscured) SKIPRES=BLOCKED; REASON=screen_obscured_direct_$SHOT_WHY; return 0 ;;
	direct:unavailable) SKIPRES=BLOCKED; REASON=direct_screen_unverified_screenshot_unavailable_$SHOT_WHY; return 0 ;;
	esac
	REASON=exact_test_image_${VKMODE}_compositor_presented_${VKFB}_of_${VKCOMMITS}_screen_$SCREEN
}
s_vulkan_present() { # vkcube on Wayland (GNOME/mutter), 600 frames, two dumped frames
	vk_run vkcube vkcube-wayland 60,480 vkcube-wayland --c 600
	EVID=run/vk-vkcube.log,run/vk-vkcube.stats,run/vk-vkcube.60.ppm,run/vk-vkcube.480.ppm,run/maps.vk-vkcube
	vk_common_ok 600 || return 1
	python3 "$KIT/jd_ppmcheck.py" nonblank "$RUN/vk-vkcube.60.ppm" "$RUN/vk-vkcube.480.ppm" || { REASON=vkcube_frames_blank_or_static; return 1; }
	REASON=vkcube_wayland_600_frames_${VKMODE}_compositor_presented_${VKFB}_nonblank_moving
}
s_vulkan_present_shm() { # the wl_shm fallback path on the real compositor
	vk_run shm jnr-vkclear 100 JNR_VKWSI_MODE=shm jnr-vkclear --wsi wayland --frames 240
	EVID=run/vk-shm.log,run/vk-shm.stats,run/vk-shm.100.ppm
	vk_common_ok 240 || return 1
	[ "$VKMODE" = shm ] || { REASON=mode_${VKMODE}_not_shm; return 1; }
	python3 "$KIT/jd_ppmcheck.py" pattern "$RUN/vk-shm.100.ppm" || { REASON=pattern_dump_mismatch_shm; return 1; }
	REASON=exact_test_image_shm_compositor_presented_${VKFB}_of_$VKCOMMITS
}
s_vulkan_present_xwayland() { # X11 clients under Xwayland: X server readback of the window + vkcube (xcb)
	vk_run xpattern jnr-vkclear 100 jnr-vkclear --wsi xcb --frames 240
	EVID=run/vk-xpattern.log,run/vk-xvkcube.log,run/vk-xvkcube.60.ppm,run/vk-xvkcube.250.ppm
	vk_common_ok 240 || return 1
	grep -q 'VKCLEAR .*readback_mismatch=0 .*result=ok' "$RUN/vk-xpattern.log" || { REASON=x_server_readback_not_exact; return 1; }
	# vkcube spins 4 degrees per frame: frames 60 and 240 are exactly two turns apart and identical (a
	# false "static" FAIL); 190 frames apart is 40 degrees off any 90-degree symmetry
	vk_run xvkcube vkcube 60,250 vkcube --c 300
	vk_common_ok 300 || return 1
	python3 "$KIT/jd_ppmcheck.py" nonblank "$RUN/vk-xvkcube.60.ppm" "$RUN/vk-xvkcube.250.ppm" || { REASON=xvkcube_frames_blank_or_static; return 1; }
	REASON=xwayland_readback_exact_and_vkcube_300_frames
}
s_diag_vulkan_direct() { # diagnostic: mutter's linux-dmabuf v4 feedback tables, the ICD's modifiers and the forced
	# zero-copy mode; the screenshot check is what tells whether mutter imported the modifier correctly
	VK_SHOT=3 VK_SHOT_WH="256 192"; vk_run direct jnr-vkclear 100 JNR_VKWSI_MODE=direct jnr-vkclear --wsi wayland --frames 1800
	VK_SHOT="" VK_SHOT_WH=""
	EVID=run/vk-direct.log,run/vk-direct.stats,run/shot-vk-direct.png,run/shot-vk-direct.attempts
	echo "== compositor feedback (linux-dmabuf v4: main device, tranches, 32-bit RGB format:modifier pairs)"
	grep -E 'dmabuf feedback|wayland: shm' "$RUN/vk-direct.log" | head -n 20
	echo "== ICD modifiers (compositor=1: advertised by mutter for this format)"
	grep 'ICD modifier' "$RUN/vk-direct.log" | head -n 20
	vk_screen direct
	if [ "$VKRC" = 0 ] && [ "$VKMODE" = direct ] && python3 "$KIT/jd_ppmcheck.py" pattern "$RUN/vk-direct.100.ppm"; then
		REASON=direct_presented_${VKFB}_of_${VKCOMMITS}_gpu_copy_exact_modifier_$(sed -n 's/^modifier=//p' "$VKST")_screen_$SCREEN
	else
		REASON=direct_unavailable_rc_${VKRC}_$(sed -n 's/^fallback_reason=//p' "$VKST" | tr -c 'A-Za-z0-9_\n' _)
	fi
	SKIPRES=PASS   # observation only: the result is in the reason
	return 0
}
s_diag_vulkan_shm_1080p() { # observation: CPU cost per frame of the wl_shm path at 1920x1080 (fence wait = GPU copy)
	# 300 frames end 2.5 s in at 120 Hz; the screenshot starts at 1 s (no checker: full-screen window)
	VK_SHOT=1; vk_run shm1080 jnr-vkclear 100 JNR_VKWSI_MODE=shm jnr-vkclear --wsi wayland --frames 300 --size 1920x1080
	VK_SHOT=
	EVID=run/vk-shm1080.log,run/vk-shm1080.stats,run/shot-vk-shm1080.png,run/shot-vk-shm1080.attempts
	grep -E '^(cpu_copy|fence_wait|present_us)' "$VKST"
	if [ "$VKRC" = 0 ] && [ "$VKMODE" = shm ] && python3 "$KIT/jd_ppmcheck.py" pattern "$RUN/vk-shm1080.100.ppm"; then
		REASON=shm_1920x1080_cpu_copy_us_avg_${VKCPU}_max_${VKCPUMAX}_fence_wait_us_${VKFENCE}_present_us_${VKPRESUS}_presented_${VKFB}_of_$VKCOMMITS
	else
		REASON=shm_1080p_unavailable_rc_${VKRC}_mode_${VKMODE:-none}
	fi
	SKIPRES=PASS   # observation only: the cost is in the reason
	return 0
}
s_diag_vulkan_native_wsi() { # control: the ICD's own WSI with the layer disabled (expected: GetSurfaceFormats -3)
	lab=native
	( RTMAX=60 in_session JNR_VKWSI_DISABLE=1 jnr-vkclear --wsi wayland --frames 30 > "$RUN/vk-native.log" 2>&1; echo "rc=$?" >> "$RUN/vk-native.log" ) &
	wait $!
	EVID=run/vk-native.log
	cat "$RUN/vk-native.log"
	if grep -q 'vkGetPhysicalDeviceSurfaceFormatsKHR.*vkresult=-3' "$RUN/vk-native.log"; then
		REASON=native_r36_wsi_still_fails_surface_formats_-3
	elif grep -q 'VKCLEAR .*result=ok' "$RUN/vk-native.log"; then
		REASON=native_r36_wsi_works_unexpectedly
	else
		REASON=native_r36_wsi_other_failure
	fi
	SKIPRES=PASS
	return 0
}
s_vulkan_cleanup() { [ -n "$VKD" ] && rm -rf "$VKD"; REASON=removed_user_tmp_dir; return 0; }

vulkan_steps() {
	step vulkan_icd "install" s_vulkan_icd
	step vulkan_present_pattern "session vulkan_icd" s_vulkan_present_pattern
	step vulkan_present "session vulkan_icd" s_vulkan_present
	step vulkan_present_shm "session vulkan_icd" s_vulkan_present_shm
	step vulkan_present_xwayland "session vulkan_icd" s_vulkan_present_xwayland
	step diag_vulkan_direct "session vulkan_icd" s_diag_vulkan_direct
	step diag_vulkan_shm_1080p "session vulkan_icd" s_diag_vulkan_shm_1080p
	step diag_vulkan_native_wsi "session vulkan_icd" s_diag_vulkan_native_wsi
	step vulkan_cleanup - s_vulkan_cleanup
}

# ---- run ----
echo "JD-BATCH kit=$(sha256sum MANIFEST.json | cut -c1-16) user=$DUSER start=$(date -u +%FT%TZ) only=${ONLY:-all}"
step preflight - s_preflight
step install "preflight" s_install
if [ "$ONLY" = vulkan ] || [ "$ONLY" = desktop ]; then   # only the Vulkan group; "desktop" = cursor + login load
	step session "install" s_session
	if [ "$ONLY" = vulkan ]; then vulkan_steps; else
		step first_login_load "session" s_first_login_load
	fi
	OOPS_SAVE=$OOPS_IN; OOPS_IN=""
	step session_restore - s_session_restore
	step dmesg_clean - s_dmesg_clean
	OOPS_IN=$OOPS_SAVE
	( cd "$RUN" && find . -type f ! -name OUTPUTS.sha256 -exec sha256sum {} + | sort -k2 ) > "$RUN/OUTPUTS.sha256"
	echo "JD-BATCH done pass=$PASSN fail=$FAILN blocked=$BLOCKN not_run=$NRN end=$(date -u +%FT%TZ)"
	exit 0
fi
step files_verify "install" s_files_verify
step tegrastats "install" s_tegrastats
step jetson_io_sandbox "install" s_jetson_io
step header_sfio "install" s_header_sfio
step session "install" s_session
step first_login_load "session" s_first_login_load     # right after that login (window --login-window)
step wallpaper "session" s_wallpaper
step desktop_icons "session" s_desktop_icons
step app_launch "session" s_app_launch   # launches the files directly; does not need the desktop-icons extension
step demos_wayland "session" s_demos_wayland
step demos_x11 "session" s_demos_x11
step demos_x11_eglx "session" s_demos_x11_eglx
step diag_gears_swap1 "demos_wayland" s_diag_gears_swap1
vulkan_steps
step test_clip "install" s_test_clip
step player "session test_clip" s_player
step capture_binary "install" s_capture_binary
step capture_camera "install" s_capture_camera
step camera_launcher "session capture_binary" s_camera_launcher   # through the real launcher chain
# every application of the stock JetPack desktop (apps.tsv), browsers, office document, media playback
step a11y_on "session" s_a11y_on
while IFS="$(printf '\t')" read -r APP_ID APP_DID APP_PAT APP_TEST APP_TMO <&3; do
	[ -n "$APP_ID" ] || continue
	APP_ARGS=""
	case "$APP_TEST" in
	browser) step "browser_$APP_ID" "session" s_browser ;;
	*) step "app_$APP_ID" "session a11y_on" s_app ;;
	esac
done 3< "$KIT/apps.tsv"
step office_document "session app_lo-writer" s_office_document
step webkit_render "session" s_webkit_render
step yelp_content "session a11y_on" s_yelp_content
step diag_webkit6_sandbox "session" s_diag_webkit6_sandbox
step webkit_restore "-" s_webkit_restore
step totem_play "session app_totem test_clip" s_totem_play
step rhythmbox_play "session app_rhythmbox" s_rhythmbox_play
step cheese_camera "app_cheese" s_cheese_camera
step nvpmodel_parse "install" s_nvpmodel_parse
step nvpmodel_5w "nvpmodel_parse" s_nvpmodel_5w
step nvpmodel_5w_gpu_cap "nvpmodel_5w session" s_nvpmodel_5w_gpu_cap
step nvpmodel_maxn "nvpmodel_5w" s_nvpmodel_maxn
step indicator "session nvpmodel_maxn" s_indicator
step nvpmodel_service "nvpmodel_maxn" s_nvpmodel_service
step jetson_clocks "install" s_jetson_clocks
OOPS_SAVE=$OOPS_IN; OOPS_IN=""
step session_restore - s_session_restore
step dmesg_clean - s_dmesg_clean
OOPS_IN=$OOPS_SAVE
if [ "$UNINSTALL" = 1 ]; then step uninstall "install" s_uninstall; else emit uninstall NOT_RUN - not_requested -; fi
( cd "$RUN" && find . -type f ! -name OUTPUTS.sha256 -exec sha256sum {} + | sort -k2 ) > "$RUN/OUTPUTS.sha256"
echo "JD-BATCH done pass=$PASSN fail=$FAILN blocked=$BLOCKN not_run=$NRN end=$(date -u +%FT%TZ)"
