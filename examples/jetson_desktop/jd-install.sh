#!/bin/sh
# SPDX-License-Identifier: MIT
# Nano Reborn: install the Jetson desktop bundle (the JetPack-style desktop apps on the
# Ubuntu 24.04 GNOME editions).  Run from the extracted kit directory, as root.
#
#   sh ./jd-install.sh                 running Jetson Nano: locked apt additions + files + services
#   sh ./jd-install.sh --root DIR      image build: files into DIR (no apt, no service start; the image
#                                      pipeline installs lock.txt itself); records under DIR/var/lib/jetson-desktop
#   --no-apt                           files only (packages already present)
#   (default)                          packages offline from the kit's debs/ (exactly the lock, sha256 checked)
#   --online                           explicit opt-in: packages from the archive/third-party pools via the kit's
#                                      signed index files (fails when a pool has dropped a locked version)
#   --upgrade                          live system with an earlier kit version installed: remove that kit's files with
#                                      its own recorded uninstaller (--keep-packages), then install this kit; the
#                                      earlier package record is kept (state/previous) so one uninstall reverses both
#
# Records (reversed by /var/lib/jetson-desktop/jd-uninstall.sh):
#   created-files.txt   every file/link this installer created (path<TAB>sha256 or ->target)
#   created-dirs.txt    directories it created
#   restore-files.txt   files it replaced (originals in backup/)
#   installed-delta.txt packages apt added (live mode)
#   enabled-units.txt   units it enabled
#
# An earlier run that stopped before changing the system (no package installed, no file written) leaves a stale
# record; it is moved aside to <state>.stale-<time> and the install starts clean (per-run apt sources/lists are
# never appended to an old copy).  A run that stopped after changing the system is refused: run the recorded
# jd-uninstall.sh first (it is copied into the state directory before any change).
set -u
ROOT='' NOAPT=0 MINFREE_MB=2900 MINFREE_SET=0 STATE_OVERRIDE='' STOP_AFTER_PACKAGES=0 UPGRADE=0 ONLINE=0
while [ $# -gt 0 ]; do
	case "$1" in
	--root) ROOT=${2%/}; NOAPT=1; shift 2 ;;
	--no-apt) NOAPT=1; shift ;;
	--upgrade) UPGRADE=1; shift ;;
	--online) ONLINE=1; shift ;;
	--min-free-mb) MINFREE_MB=$2; MINFREE_SET=1; shift 2 ;;
	--state-dir) STATE_OVERRIDE=$2; shift 2 ;;            # for the tests
	--stop-after-packages) STOP_AFTER_PACKAGES=1; shift ;; # for the tests
	*) echo "usage: $0 [--root DIR] [--no-apt] [--min-free-mb N] [--upgrade] [--online]" >&2; exit 2 ;;
	esac
done
KIT=$(pwd)
STATE=${STATE_OVERRIDE:-$ROOT/var/lib/jetson-desktop}
log() { echo "JD $*"; }
die() { echo "JD FAIL $*" >&2; exit 1; }

[ "$(id -u)" = 0 ] || die not_root
[ -f "$KIT/SHA256SUMS" ] && [ -d "$KIT/payload" ] || die not_in_kit_directory
(cd "$KIT" && sha256sum -c --quiet SHA256SUMS) || die kit_sha256_mismatch
KITID=$(sha256sum < "$KIT/SHA256SUMS" | cut -d' ' -f1)
# ---- root space, before any change: a refusal after the --upgrade uninstall would leave the
# earlier kit's files removed.  Need = Installed-Size + deb size of the lock entries not already installed
# (kit debs/Packages; an upgrade needs almost nothing when the packages are the same) + the payload + 300 MB margin.  An explicit
# --min-free-mb replaces the computed figure; --online without the kit's debs falls back to 2900 MB when packages
# are missing.  A verify-only re-run of the same kit changes nothing and is not checked.
space_check() {
	t=$(mktemp -d) || die mktemp_failed
	dpkg-query -W -f='${Package}=${Version}\n' 2>/dev/null | sort > "$t/have"
	sort "$KIT/lock.txt" | comm -23 - "$t/have" > "$t/missing"
	nmiss=$(wc -l < "$t/missing")
	if [ "$nmiss" = 0 ]; then pkg_mb=0
	elif [ -s "$KIT/debs/Packages" ]; then
		pkg_mb=$(awk -v M="$t/missing" 'BEGIN { while ((getline l < M) > 0) m[l] = 1 }
			function flush() { if ((p "=" v) in m) { k += i; b += s } p = v = ""; i = s = 0 }
			/^Package: / { p = $2 } /^Version: / { v = $2 } /^Installed-Size: / { i = $2 } /^Size: / { s = $2 }
			/^$/ { flush() } END { flush(); printf "%d\n", (k * 1024 + b) / 1048576 + 1 }' "$KIT/debs/Packages")
	else pkg_mb=$MINFREE_MB; fi
	rm -rf "$t"
	pl_mb=$(du -sm "$KIT/payload" | cut -f1)
	need=$((pkg_mb + pl_mb + 300))
	[ "$MINFREE_SET" = 1 ] && need=$MINFREE_MB
	free_mb=$(df -Pm "${ROOT:-/}" | awk 'NR==2 {print $4}')
	log "space: need ${need} MB (${nmiss} lock packages missing: ${pkg_mb} MB; payload ${pl_mb} MB; margin 300 MB$([ "$MINFREE_SET" = 1 ] && echo '; --min-free-mb given')), free ${free_mb} MB"
	[ "$free_mb" -ge "$need" ] || die "root_free_${free_mb}MB_below_${need}MB_nothing_changed"
}
if [ "$NOAPT" = 0 ] && ! { [ -e "$STATE/installed" ] && [ "$(cat "$STATE/kit-id" 2>/dev/null)" = "$KITID" ]; }; then
	space_check
fi
PREV=''
if [ "$UPGRADE" = 1 ] && [ -e "$STATE/installed" ] && [ "$(cat "$STATE/kit-id" 2>/dev/null)" != "$KITID" ]; then
	[ -z "$ROOT" ] || die upgrade_is_for_live_systems
	log "upgrade: removing the files of kit $(cat "$STATE/kit-id" 2>/dev/null) with its own uninstaller (packages kept)"
	sh "$STATE/jd-uninstall.sh" --keep-packages || die upgrade_earlier_kit_uninstall_failed
	PREV=$(ls -d "$STATE".removed-* 2>/dev/null | LC_ALL=C sort | tail -n 1)
	[ -n "$PREV" ] && [ -e "$PREV/installed" ] || die upgrade_earlier_record_not_found
	log "upgrade: earlier record $PREV"
fi
if [ -e "$STATE/installed" ]; then
	# A different kit version over an existing install would only re-verify the old files and install nothing new.
	old=$(cat "$STATE/kit-id" 2>/dev/null || echo unknown)
	[ "$old" = "$KITID" ] || die "installed_by_another_kit_version_${old}: run sh $STATE/jd-uninstall.sh --user-icons first"
	log "already installed ($(cat "$STATE/installed")); verifying"
	bad=0
	while IFS="$(printf '\t')" read -r p h; do
		case "$h" in
		conffile:*) # user-editable settings (documented to be changed): reported, never a verification failure
			if [ "$(sha256sum < "$ROOT$p" 2>/dev/null | cut -d' ' -f1)" = "${h#conffile:}" ]; then log "conffile $p: shipped default"
			else log "conffile $p: modified by the user (kept)"; fi ;;
		-\>*) [ "$(readlink "$ROOT$p")" = "${h#->}" ] || { log "changed link $p"; bad=$((bad + 1)); } ;;
		*) [ "$(sha256sum < "$ROOT$p" 2>/dev/null | cut -d' ' -f1)" = "$h" ] || { log "changed $p"; bad=$((bad + 1)); } ;;
		esac
	done < "$STATE/created-files.txt"
	[ "$bad" = 0 ] || die "installed_files_changed_$bad"
	log "verified $(wc -l < "$STATE/created-files.txt") files"
	exit 0
fi
if [ -e "$STATE" ]; then
	if [ -s "$STATE/created-files.txt" ] || [ -s "$STATE/restore-files.txt" ] || [ -s "$STATE/enabled-units.txt" ] ||
		[ -e "$STATE/apt-install.log" ] || [ -s "$STATE/installed-delta.txt" ] || [ -s "$STATE/diversions.txt" ] ||
		grep -qvx /var/lib/nano-reborn "$STATE/created-dirs.txt" 2>/dev/null; then
		die "unfinished_earlier_install_changed_the_system: run sh $STATE/jd-uninstall.sh first"
	fi
	stale=$STATE.stale-$(date -u +%Y%m%dT%H%M%SZ)
	mv "$STATE" "$stale" || die "cannot_move_stale_state"
	log "earlier unfinished install made no change; its record moved to $stale"
fi
mkdir -p "$STATE/backup"
: > "$STATE/created-files.txt"; : > "$STATE/created-dirs.txt"; : > "$STATE/restore-files.txt"
: > "$STATE/enabled-units.txt"
cp "$KIT/jd-uninstall.sh" "$STATE/jd-uninstall.sh"; chmod 755 "$STATE/jd-uninstall.sh"
date -u +%FT%TZ > "$STATE/install-started"
[ -d "$ROOT/var/lib/nano-reborn" ] || echo /var/lib/nano-reborn >> "$STATE/created-dirs.txt"

# ---- packages (live mode only): exactly lock.txt, from the kit's signed index, no upgrade/removal ----
if [ "$NOAPT" = 0 ]; then
	# root space was checked before any change (space_check)
	APTD=$STATE/apt
	mkdir -p "$APTD/lists/partial" "$APTD/archives/partial" "$APTD/cache" "$APTD/empty"
	rm -rf "$APTD/sources" "$APTD/prefs" "$APTD/lists"     # per-run files: always rewritten, never appended to
	mkdir -p "$APTD/sources" "$APTD/prefs" "$APTD/lists/partial"
	if [ "$ONLINE" = 0 ]; then
		# default: offline from the kit's own debs (a flat file: repository holding exactly the lock).  Every
		# deb was already checked by SHA256SUMS; here each one is also matched to the lock's sha256 and the set of
		# debs must equal lock.txt.  No network, no remote index: pools that drop superseded versions do not matter.
		[ -s "$KIT/debs/INDEX.tsv" ] && [ -s "$KIT/debs/Packages" ] || die "kit_has_no_debs_use_--online"
		while IFS="$(printf '\t')" read -r p v f h; do
			[ "$(sha256sum < "$KIT/debs/$f" | cut -d' ' -f1)" = "$h" ] || die "deb_sha256_${p}_$v"
		done < "$KIT/debs/INDEX.tsv"
		[ "$(cut -f1,2 "$KIT/debs/INDEX.tsv" | tr '\t' = | sort)" = "$(sort "$KIT/lock.txt")" ] || die kit_debs_differ_from_lock
		echo "deb [trusted=yes] file:$KIT/debs ./" > "$APTD/sources/kit.list"
		log "packages from the kit: $(wc -l < "$KIT/debs/INDEX.tsv") debs, sha256 = lock"
	else
		# --online (explicit opt-in): the kit's signed index files and the archive/third-party pools
		for s in noble noble-updates noble-security; do
			gpgv --keyring /usr/share/keyrings/ubuntu-archive-keyring.gpg "$KIT/apt/$s/InRelease" > /dev/null 2>&1 || die "inrelease_signature_$s"
			cp "$KIT/apt/$s/InRelease" "$APTD/lists/ports.ubuntu.com_ubuntu-ports_dists_${s}_InRelease"
			for c in main universe; do
				h=$(sha256sum "$KIT/apt/$s/$c/Packages.gz" | cut -d' ' -f1)
				grep -q " $h .* $c/binary-arm64/Packages.gz\$" "$KIT/apt/$s/InRelease" || die "packages_hash_${s}_${c}"
				zcat "$KIT/apt/$s/$c/Packages.gz" > "$APTD/lists/ports.ubuntu.com_ubuntu-ports_dists_${s}_${c}_binary-arm64_Packages"
			done
		done
		# third-party deb routes (Mozilla APT, Mozilla Team PPA, xtradeb PPA): signed by the keys the payload installs
		cp "$KIT/apt/sources.list" "$APTD/sources/ubuntu.list"
		: > "$APTD/sources/thirdparty.list"
		while read -r name url suite fpr; do
			[ -n "$name" ] || continue
			# pinned signing key; a second signature by a key outside the keyring is tolerated as apt does
			sh "$KIT/jd-verify-inrelease.sh" "$KIT/payload/etc/apt/keyrings/jetson-desktop-$name.gpg" \
				"$KIT/apt/thirdparty/$name/InRelease" "$fpr" || die "inrelease_signature_$name"
			h=$(sha256sum "$KIT/apt/thirdparty/$name/Packages" | cut -d' ' -f1)
			grep -q " $h .* main/binary-arm64/Packages\$" "$KIT/apt/thirdparty/$name/InRelease" || die "packages_hash_$name"
			ln=$(printf '%s' "${url#*://}" | tr / _)_dists_${suite}
			cp "$KIT/apt/thirdparty/$name/InRelease" "$APTD/lists/${ln}_InRelease"
			cp "$KIT/apt/thirdparty/$name/Packages" "$APTD/lists/${ln}_main_binary-arm64_Packages"
			echo "deb [arch=arm64 signed-by=$KIT/payload/etc/apt/keyrings/jetson-desktop-$name.gpg] $url $suite main" >> "$APTD/sources/thirdparty.list"
		done < "$KIT/apt/thirdparty.txt"
		log "packages online (--online): signed kit index, archive and third-party pools"
	fi
	cp /etc/apt/preferences.d/* "$APTD/prefs/" 2>/dev/null
	cp "$KIT/payload/etc/apt/preferences.d/50-jetson-desktop-thirdparty.pref" "$APTD/prefs/"
	AOPTS="-o Dir::State::lists=$APTD/lists -o Dir::Etc::sourcelist=/dev/null -o Dir::Etc::sourceparts=$APTD/sources -o Dir::Etc::preferencesparts=$APTD/prefs -o Dir::Cache=$APTD/cache -o Dir::Cache::archives=$APTD/archives -o APT::Get::List-Cleanup=0"
	if [ "$ONLINE" = 0 ]; then
		# imports the kit's Packages file into the private lists directory (local, offline)
		# shellcheck disable=SC2086
		apt-get $AOPTS update > "$STATE/apt-update.txt" 2>&1 || die apt_update_kit_repository_failed
	fi
	dpkg-query -W -f='${Package}=${Version}\n' | sort > "$STATE/dpkg-before.txt"
	sort "$KIT/lock.txt" > "$STATE/lock.txt"
	# shellcheck disable=SC2046,SC2086
	apt-get $AOPTS -s install --no-install-recommends $(cat "$KIT/lock.txt") > "$STATE/apt-simulate.txt" 2>&1 || die apt_simulate_failed
	grep -Eq '^Inst [^ ]+ \[|^Remv' "$STATE/apt-simulate.txt" && die would_upgrade_or_remove_installed_packages
	sed -n 's/^Inst \([^ ]*\) (\([^ ]*\) .*/\1=\2/p' "$STATE/apt-simulate.txt" | sort > "$STATE/apt-simulate.inst"
	# already-present lock entries are not reinstalled; the simulation must be a subset of the lock
	[ -z "$(comm -13 "$STATE/lock.txt" "$STATE/apt-simulate.inst")" ] || die resolution_outside_lock
	if [ -s "$STATE/apt-simulate.inst" ]; then
		if [ -e /usr/sbin/policy-rc.d ]; then cp -a /usr/sbin/policy-rc.d "$STATE/backup/policy-rc.d" || die backup_of_policy-rc.d; fi
		: > "$STATE/policy-rc.d-placed"; sync   # if this run is cut off, jd-uninstall.sh puts the old state back
		printf '#!/bin/sh\nexit 101\n' > /usr/sbin/policy-rc.d; chmod 755 /usr/sbin/policy-rc.d
		# shellcheck disable=SC2046,SC2086
		DEBIAN_FRONTEND=noninteractive apt-get $AOPTS install -y --no-install-recommends \
			-o Dpkg::Options::=--force-confold $(cat "$STATE/apt-simulate.inst") > "$STATE/apt-install.log" 2>&1
		rc=$?
		rm -f /usr/sbin/policy-rc.d
		[ -e "$STATE/backup/policy-rc.d" ] && cp -a "$STATE/backup/policy-rc.d" /usr/sbin/policy-rc.d
		rm -f "$STATE/policy-rc.d-placed"
		if [ $rc -ne 0 ]; then   # record what a partial install added, so jd-uninstall.sh can purge it
			dpkg-query -W -f='${Package}=${Version}\n' | sort > "$STATE/dpkg-after.txt"
			comm -13 "$STATE/dpkg-before.txt" "$STATE/dpkg-after.txt" > "$STATE/installed-delta.txt"
			die "apt_install_rc_$rc"
		fi
	fi
	rm -f "$APTD"/archives/*.deb
	dpkg-query -W -f='${Package}=${Version}\n' | sort > "$STATE/dpkg-after.txt"
	comm -13 "$STATE/dpkg-before.txt" "$STATE/dpkg-after.txt" > "$STATE/installed-delta.txt"
	[ -z "$(comm -23 "$STATE/dpkg-before.txt" "$STATE/dpkg-after.txt")" ] || die preinstalled_package_changed
	[ -z "$(comm -23 "$STATE/lock.txt" "$STATE/dpkg-after.txt")" ] || die lock_not_fully_installed
	log "packages added=$(wc -l < "$STATE/installed-delta.txt") lock=$(wc -l < "$STATE/lock.txt")"
fi
if [ -n "$PREV" ]; then
	# The earlier kit's packages stay installed: keep its record so the uninstaller purges both deltas and checks the
	# earlier kit's own removals (its dpkg-before/after pair) too.
	mkdir -p "$STATE/previous"
	for f in installed-delta.txt dpkg-before.txt dpkg-after.txt kit-id installed; do
		[ -e "$PREV/$f" ] && cp "$PREV/$f" "$STATE/previous/$f"
	done
	[ -e "$PREV/previous" ] && cp -a "$PREV/previous" "$STATE/previous/previous"
	[ -e "$STATE/installed-delta.txt" ] || : > "$STATE/installed-delta.txt"
	cat "$STATE/installed-delta.txt" "$PREV/installed-delta.txt" | sed '/^$/d' | LC_ALL=C sort -u > "$STATE/installed-delta.merged"
	mv "$STATE/installed-delta.merged" "$STATE/installed-delta.txt"
	echo "$PREV" > "$STATE/upgraded-from"
	log "upgrade: package record merged ($(wc -l < "$STATE/installed-delta.txt") kit packages in total)"
fi
if [ "$STOP_AFTER_PACKAGES" = 1 ]; then log "stopped after packages (test hook)"; exit 0; fi

# ---- diversions ----
# Diversions come before the files, so a wrapper can take the diverted path (jd-uninstall.sh removes the files
# first, then the diversions).
# Noble's GStreamer "nvcodec" plugin (gstreamer1.0-plugins-bad) drives desktop NVIDIA GPUs through CUDA/NVENC
# libraries that do not exist on Tegra; it is useless here, and loading it puts an NVIDIA library into every
# GStreamer process (jnr-hwenc refuses to run in such a process).  Diverted out of the plugin
# directory; the package stays installed and upgradable.  Reversed by jd-uninstall.sh.
JD_DIVERT_DIR=/usr/lib/jetson-desktop-off
: > "$STATE/diversions.txt"
# /usr/bin/totem: Totem 43 hard-codes gtkglsink, which could not create its GL context on the NVIDIA EGL stack
# in our test on the Nano; the payload's /usr/bin/totem wrapper sets the GL environment from /etc/jetson-desktop/totem.env
# and runs the diverted binary.  Package upgrades keep writing the real binary to the diverted path.
JD_DIVERTS="/usr/lib/aarch64-linux-gnu/gstreamer-1.0/libgstnvcodec.so /usr/bin/totem"
# /usr/bin/yelp is diverted only when this kit ships the yelp wrapper (builder YELP_FIX_ENV)
[ -f "$KIT/payload/usr/bin/yelp" ] && JD_DIVERTS="$JD_DIVERTS /usr/bin/yelp"
for d in $JD_DIVERTS; do
	mkdir -p "$ROOT$JD_DIVERT_DIR"
	if dpkg-divert --root "${ROOT:-/}" --admindir "$ROOT/var/lib/dpkg" --list "$d" | grep -q "$JD_DIVERT_DIR"; then continue; fi
	dpkg-divert --root "${ROOT:-/}" --admindir "$ROOT/var/lib/dpkg" --local --rename \
		--divert "$JD_DIVERT_DIR/$(basename "$d")" --add "$d" > /dev/null || die "divert_$d"
	echo "$d" >> "$STATE/diversions.txt"
done

# ---- files ----
add_dir() { # create missing parents, recording each
	d=$1; todo=""
	while [ ! -d "$ROOT$d" ]; do todo="$d $todo"; d=$(dirname "$d"); done
	for x in $todo; do mkdir "$ROOT$x" && echo "$x" >> "$STATE/created-dirs.txt"; done
}
backup() { # path: keep the original once
	if [ -e "$ROOT$1" ] || [ -L "$ROOT$1" ]; then
		mkdir -p "$STATE/backup$(dirname "$1")"
		cp -a "$ROOT$1" "$STATE/backup$1" || die "backup_of_$1"
		echo "$1" >> "$STATE/restore-files.txt"
	fi
}
put_file() { # payload path: a file that cannot be written (full card) must not be recorded as installed
	cp "$KIT/payload$1" "$ROOT$1.jd-new" && mv -f "$ROOT$1.jd-new" "$ROOT$1" && return
	rm -f "$ROOT$1.jd-new"
	die "write_$1"
}
# user-editable settings: an existing copy is kept as it is, ours is verified only as the shipped default
JD_CONFFILES="/etc/jnr-vkwsi.conf"
is_conffile() { case " $JD_CONFFILES " in *" $1 "*) return 0 ;; esac; return 1; }
(cd "$KIT/payload" && find . -type f -o -type l | sed 's#^\.##' | LC_ALL=C sort) > "$STATE/payload-list.txt"
while IFS= read -r p; do
	add_dir "$(dirname "$p")"
	if [ -L "$KIT/payload$p" ]; then
		t=$(readlink "$KIT/payload$p")
		[ "$(readlink "$ROOT$p" 2>/dev/null)" = "$t" ] && continue
		backup "$p"; rm -f "$ROOT$p"; ln -s "$t" "$ROOT$p" || die "write_$p"
		printf '%s\t->%s\n' "$p" "$t" >> "$STATE/created-files.txt"
	elif is_conffile "$p"; then
		h=$(sha256sum < "$KIT/payload$p" | cut -d' ' -f1)
		if [ -e "$ROOT$p" ]; then echo "$p" >> "$STATE/kept-conffiles.txt"; log "conffile $p exists: kept"; continue; fi
		put_file "$p"
		chmod "$(stat -c %a "$KIT/payload$p")" "$ROOT$p"; chown root:root "$ROOT$p"
		printf '%s\tconffile:%s\n' "$p" "$h" >> "$STATE/created-files.txt"
	else
		h=$(sha256sum < "$KIT/payload$p" | cut -d' ' -f1)
		if [ -e "$ROOT$p" ] && [ "$(sha256sum < "$ROOT$p" | cut -d' ' -f1)" = "$h" ]; then continue; fi
		backup "$p"
		put_file "$p"
		chmod "$(stat -c %a "$KIT/payload$p")" "$ROOT$p"; chown root:root "$ROOT$p"
		printf '%s\t%s\n' "$p" "$h" >> "$STATE/created-files.txt"
	fi
done < "$STATE/payload-list.txt"
# /etc/nvpmodel.conf -> the 7.2.8 configuration, unless the system already selects one
if [ ! -e "$ROOT/etc/nvpmodel.conf" ] && [ ! -L "$ROOT/etc/nvpmodel.conf" ]; then
	ln -s nvpmodel/nvpmodel_t210_jetson-nano-jnr.conf "$ROOT/etc/nvpmodel.conf"
	printf '%s\t->%s\n' /etc/nvpmodel.conf nvpmodel/nvpmodel_t210_jetson-nano-jnr.conf >> "$STATE/created-files.txt"
fi
cp "$KIT/MANIFEST.json" "$STATE/MANIFEST.json"

# ---- registration ----
# nvpmodel.service: power mode at boot; jnr-header-sfio.service: 40-pin special-function pads to SFIO (enabled for
# the next boot; not started by the installer, the batch step header_sfio starts it); jnr-clock-rates.socket: the clock
# rates that only root can read, for tegrastats (also from the next boot; the batch step tegrastats starts it)
JD_UNITS="nvpmodel.service jnr-header-sfio.service jnr-clock-rates.socket"
glib-compile-schemas "$ROOT/usr/share/glib-2.0/schemas" || die glib_compile_schemas
if [ -z "$ROOT" ]; then
	systemctl daemon-reload
	for u in $JD_UNITS; do
		systemctl is-enabled --quiet "$u" 2>/dev/null || { systemctl enable "$u" 2>&1 && echo "$u" >> "$STATE/enabled-units.txt"; }
	done
	command -v update-desktop-database > /dev/null && update-desktop-database -q /usr/share/applications
else
	for u in $JD_UNITS; do systemctl --root="$ROOT" enable "$u" 2>&1 && echo "$u" >> "$STATE/enabled-units.txt"; done
fi
echo "$KITID" > "$STATE/kit-id"
date -u +%FT%TZ > "$STATE/installed"
log "installed files=$(wc -l < "$STATE/created-files.txt") replaced=$(wc -l < "$STATE/restore-files.txt") dirs=$(wc -l < "$STATE/created-dirs.txt") units=$(tr '\n' ' ' < "$STATE/enabled-units.txt")"
