#!/bin/sh
# SPDX-License-Identifier: MIT
# Nano Reborn: remove the Jetson desktop bundle exactly as recorded by jd-install.sh.
#   sh /var/lib/jetson-desktop/jd-uninstall.sh [--root DIR] [--keep-packages] [--user-icons]
#     --user-icons   also remove the seeded desktop icons from /home/*/Desktop (only files whose bytes equal
#                    the bundle copies) and the per-user seed state
set -u
ROOT='' KEEPPKG=0 UICONS=0
while [ $# -gt 0 ]; do
	case "$1" in
	--root) ROOT=${2%/}; KEEPPKG=1; shift 2 ;;
	--keep-packages) KEEPPKG=1; shift ;;
	--user-icons) UICONS=1; shift ;;
	*) echo "usage: $0 [--root DIR] [--keep-packages] [--user-icons]" >&2; exit 2 ;;
	esac
done
STATE=$ROOT/var/lib/jetson-desktop
log() { echo "JDU $*"; }
[ "$(id -u)" = 0 ] || { echo "JDU FAIL not_root" >&2; exit 1; }
[ -e "$STATE/installed" ] || [ -e "$STATE/install-started" ] || { echo "JDU FAIL not_installed" >&2; exit 1; }
rc=0
if [ -z "$ROOT" ] && [ -e "$STATE/policy-rc.d-placed" ]; then
	# the install was cut off while apt ran: its policy-rc.d would keep every later package from starting its services
	rm -f /usr/sbin/policy-rc.d
	[ ! -e "$STATE/backup/policy-rc.d" ] || cp -a "$STATE/backup/policy-rc.d" /usr/sbin/policy-rc.d
	rm -f "$STATE/policy-rc.d-placed"
	log "removed the policy-rc.d of the interrupted install"
fi
if [ "$UICONS" = 1 ] && [ -z "$ROOT" ]; then
	for h in /home/*; do
		[ -d "$h" ] || continue
		for f in /usr/share/jetson-desktop/Desktop/*.desktop; do
			for d in "$h/Desktop" "$h"/*/; do
				[ -f "$d/$(basename "$f")" ] && cmp -s "$f" "$d/$(basename "$f")" && rm -f "$d/$(basename "$f")" && log "removed $d/$(basename "$f")"
			done
		done
		rm -rf "$h/.local/share/jetson-desktop"
	done
fi
while read -r u; do
	[ -n "$u" ] || continue
	if [ -z "$ROOT" ]; then systemctl disable "$u" 2>&1; else systemctl --root="$ROOT" disable "$u" 2>&1; fi
done < "$STATE/enabled-units.txt"
# files: remove what we created (reverse order), then put back what we replaced
tac "$STATE/created-files.txt" 2>/dev/null | while IFS="$(printf '\t')" read -r p h; do
	[ -n "$p" ] || continue
	case "$h" in
	conffile:*) # an upgrade (--keep-packages) keeps a user-modified setting for the next kit; a full uninstall removes it
		if [ -f "$ROOT$p" ] && [ "$(sha256sum < "$ROOT$p" | cut -d' ' -f1)" != "${h#conffile:}" ] && [ "$KEEPPKG" = 1 ]; then
			log "conffile $p modified by the user: kept"
		else rm -f "$ROOT$p"; fi ;;
	-\>*) [ -L "$ROOT$p" ] && rm -f "$ROOT$p" ;;
	*) if [ -f "$ROOT$p" ]; then
		[ "$(sha256sum < "$ROOT$p" | cut -d' ' -f1)" = "$h" ] || log "note: $p was modified after install (removed anyway)"
		rm -f "$ROOT$p"
	   fi ;;
	esac
done
# diversions after the files: a wrapper installed at a diverted path (/usr/bin/totem) is gone before the real
# file is renamed back
while IFS= read -r d; do
	[ -n "$d" ] || continue
	dpkg-divert --root "${ROOT:-/}" --admindir "$ROOT/var/lib/dpkg" --rename --remove "$d" > /dev/null && log "diversion removed $d"
done < "$STATE/diversions.txt" 2>/dev/null
rmdir "$ROOT/usr/lib/jetson-desktop-off" 2>/dev/null
while IFS= read -r p; do
	[ -n "$p" ] || continue
	mkdir -p "$ROOT$(dirname "$p")"
	rm -f "$ROOT$p"; cp -a "$STATE/backup$p" "$ROOT$p" && log "restored $p"
done < "$STATE/restore-files.txt"
# saved power mode and clock settings; the directory also holds state of other programs, so only these two files go
[ "$KEEPPKG" = 1 ] && [ -z "$ROOT" ] || rm -f "$ROOT/var/lib/nano-reborn/nvpmodel.json" "$ROOT/var/lib/nano-reborn/l4t_dfs.conf"
tac "$STATE/created-dirs.txt" 2>/dev/null | while IFS= read -r d; do
	[ -d "$ROOT$d" ] || continue
	rmdir "$ROOT$d" 2>/dev/null || log "kept non-empty $d"
done
[ -d "$ROOT/usr/share/glib-2.0/schemas" ] && glib-compile-schemas "$ROOT/usr/share/glib-2.0/schemas"
[ -z "$ROOT" ] && { systemctl daemon-reload; command -v update-desktop-database > /dev/null && update-desktop-database -q /usr/share/applications; }
# Delta-based package check (a comparison of the whole package set would fail when the user installed other packages
# after the kit): no package the kit added remains, and every pre-install package the kit
# removed (the installer refuses any, so normally none) is back.  Anything else that changed since the install is
# reported as information and left alone.
pkg_verify() { # state-dir final-dpkg-list -> 0 when the kit's own package changes are fully reversed
	st=$1 fin=$2 bad=0
	sed 's/=.*//' "$st/installed-delta.txt" | sort -u > "$st/kit-pkgs.txt"
	sed 's/=.*//' "$fin" | sort -u > "$st/final-names.txt"
	left=$(comm -12 "$st/kit-pkgs.txt" "$st/final-names.txt" | tr '\n' ' ')
	[ -z "$left" ] || { log "FAIL packages added by the kit are still installed: $left"; bad=1; }
	if [ -s "$st/dpkg-after.txt" ]; then comm -23 "$st/dpkg-before.txt" "$st/dpkg-after.txt" > "$st/kit-removed.txt"; else : > "$st/kit-removed.txt"; fi
	# an upgraded install (jd-install.sh --upgrade) also carries the earlier kit's own before/after pair
	if [ -s "$st/previous/dpkg-after.txt" ]; then
		comm -23 "$st/previous/dpkg-before.txt" "$st/previous/dpkg-after.txt" | cat - "$st/kit-removed.txt" | sort -u > "$st/kit-removed.merged"
		mv "$st/kit-removed.merged" "$st/kit-removed.txt"
	fi
	miss=$(comm -23 "$st/kit-removed.txt" "$fin" | tr '\n' ' ')
	[ -z "$miss" ] || { log "FAIL pre-install packages removed by the kit are not back: $miss"; bad=1; }
	extra=$(comm -13 "$st/dpkg-before.txt" "$fin" | tr '\n' ' ')
	[ -z "$extra" ] || log "info: installed or upgraded after the kit, not by it (left alone): $extra"
	gone=$(comm -23 "$st/dpkg-before.txt" "$fin" | comm -23 - "$st/kit-removed.txt" | tr '\n' ' ')
	[ -z "$gone" ] || log "info: pre-install packages changed or removed outside the kit: $gone"
	[ $bad = 0 ] && log "kit package delta reversed ($(wc -l < "$st/kit-pkgs.txt") purged)"
	return $bad
}
kit_pkgs_installed() { # state-dir -> names from installed-delta.txt that dpkg still lists as installed
	dpkg-query -W -f='${Package} ${Status}\n' 2>/dev/null | awk '$4 == "installed" {print $1}' | sort -u > "$1/installed-names.txt"
	sed 's/=.*//' "$1/installed-delta.txt" | sort -u | comm -12 - "$1/installed-names.txt" | tr '\n' ' '
}
# packages: purge exactly the recorded delta (simulated first)
if [ "$KEEPPKG" = 0 ] && [ -s "$STATE/installed-delta.txt" ]; then
	# only the kit packages still installed: a rerun after an earlier partly failed uninstall purges the rest
	pk=$(kit_pkgs_installed "$STATE")
	[ -n "$pk" ] || log "no kit package is installed any more (earlier run purged them)"
	# shellcheck disable=SC2086
	apt-get -s purge $pk > "$STATE/purge-simulate.txt" 2>&1
	sed -n 's/^Purg \([^ ]*\).*/\1/p' "$STATE/purge-simulate.txt" | sort > "$STATE/purge-set.txt"
	if [ "$(printf '%s\n' $pk | sed '/^$/d' | sort)" = "$(cat "$STATE/purge-set.txt")" ]; then
		# shellcheck disable=SC2086
		[ -z "$pk" ] || DEBIAN_FRONTEND=noninteractive apt-get purge -y $pk > "$STATE/purge.log" 2>&1 || { log "FAIL purge"; rc=1; }
		dpkg-query -W -f='${Package}=${Version}\n' | sort > "$STATE/dpkg-final.txt"
		pkg_verify "$STATE" "$STATE/dpkg-final.txt" || rc=1
	else
		# e.g. a package installed after the kit depends on a kit package: never remove the user's packages
		log "FAIL purge set differs from the recorded delta (nothing purged): $(tr '\n' ' ' < "$STATE/purge-set.txt")"; rc=1
	fi
fi
if [ $rc = 0 ]; then
	mv "$STATE" "$STATE.removed-$(date -u +%Y%m%dT%H%M%SZ)"
	log "uninstalled"
fi
exit $rc
