#!/bin/sh
# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Nano Reborn contributors
#
# nvidia-bug-report-tegra.sh: collect logs and system information for a problem report in one text file.
#
#   export DISPLAY=:0
#   xhost +si:localuser:root                  (for the display section; optional)
#   sudo nvidia-bug-report-tegra.sh [-o FILE]
#
# The file is nvidia-bug-report-tegra.log in the current folder unless -o names another one. MAC addresses, serial
# numbers and Wi-Fi names are masked, also the MAC address in the name of a USB network adapter or in an IPv6 address.
# Read the file before you publish it: logs can still hold names and addresses of your network. The program sends
# nothing.
set -u
PATH=/usr/sbin:/usr/bin:/sbin:/bin:/usr/local/bin
OUT=nvidia-bug-report-tegra.log
LIMIT=${JNR_REPORT_TIMEOUT:-20}         # seconds for one command

usage() { sed -n '5,14s/^# \{0,1\}//p' "$0"; }

while [ $# -gt 0 ]; do
	case $1 in
	-o | --output) [ $# -gt 1 ] || { usage >&2; exit 64; }; OUT=$2; shift 2 ;;
	-h | --help) usage; exit 0 ;;
	*) usage >&2; exit 64 ;;
	esac
done
if [ "$(id -u)" -ne 0 ] && [ -z "${JNR_REPORT_ANY_USER:-}" ]; then
	echo "nvidia-bug-report-tegra.sh: run it with sudo" >&2
	exit 77
fi

mask() {
	sed -E -e 's/([0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}/XX:XX:XX:XX:XX:XX/g' \
		-e 's/([0-9A-Fa-f]{2}_){5}[0-9A-Fa-f]{2}/XX_XX_XX_XX_XX_XX/g' -e 's/\b(enx|wlx)[0-9a-f]{12}/\1XXXXXXXXXXXX/g' \
		-e 's/[0-9a-f]{1,4}:[0-9a-f]{0,2}ff:fe[0-9a-f]{2}:[0-9a-f]{1,4}/XXXX:XXff:feXX:XXXX/gI' \
		-e 's/(i?serial[ _]?(number|no)?[[:space:]]*[:=][[:space:]]*)[^[:space:],;]+/\1XXXX/gI' \
		-e "s/((SSID|ssid)[=: ]+)(\"[^\"]*\"|'[^']*'|[^ ,]+)/\1XXXX/g"
}
title() { printf '\n==== %s ====\n' "$1"; }
# run COMMAND...: its output, when the program exists
run() {
	title "$*"
	command -v "$1" > /dev/null 2>&1 || { echo "(not installed)"; return 0; }
	timeout -k 5 "$LIMIT" "$@" 2>&1 < /dev/null || echo "(exit status $?)"
}
# show FILE...: the content of the files that can be read
show() {
	for f; do
		[ -r "$f" ] && [ -f "$f" ] || continue
		title "$f"
		timeout -k 5 "$LIMIT" cat "$f" 2>&1 | tr '\0' '\n'
		echo
	done
}

report() {
	echo "Nano Reborn problem report, $(date -u '+%Y-%m-%d %H:%M:%S UTC')"
	show /proc/device-tree/model /proc/device-tree/compatible /etc/os-release
	run uname -a
	run l4t_version.sh
	run nano-reborn-sdk status
	show /proc/cmdline /proc/cpuinfo /proc/meminfo /proc/swaps /proc/interrupts /proc/iomem /proc/modules /proc/mounts
	run uptime
	run free -m
	run df -h
	run lsblk -o NAME,SIZE,TYPE,FSTYPE,MOUNTPOINTS,MODEL
	run nvpmodel -q
	run jetson_clocks --show
	run timeout -s INT 3 tegrastats
	for z in /sys/class/thermal/thermal_zone*; do
		[ -r "$z/temp" ] && title "$z" && echo "$(cat "$z/type"): $(cat "$z/temp" 2>&1)"
	done
	for d in /sys/class/devfreq/*; do
		[ -r "$d/cur_freq" ] && title "$d" && cat "$d/governor" "$d/min_freq" "$d/cur_freq" "$d/max_freq" 2>&1
	done
	show /sys/kernel/debug/clk/clk_summary /sys/kernel/debug/regulator/regulator_summary /sys/kernel/debug/gpio
	run lsusb
	run lsusb -t
	run lspci -nnk
	run nv_get_dram_info
	run v4l2-ctl --list-devices
	run aplay -l
	run arecord -l
	run ip -brief address
	run rfkill list
	run nmcli general status
	title 'nodes in /dev'
	ls -l /dev/nv* /dev/dri /dev/video* /dev/media* 2>&1
	run systemctl --failed --no-pager
	run systemctl status --no-pager --lines=30 nvargus-daemon nvpmodel nvphsd docker
	if [ -n "${DISPLAY:-}" ]; then
		run xrandr --verbose
		run xdpyinfo
		run glxinfo -B
		run eglinfo -B
	fi
	run gst-inspect-1.0 --version
	run nvidia-ctk cdi list
	run dpkg-query --show --showformat '${Package} ${Version} ${db:Status-Status}\n'
	run coredumpctl list --no-pager
	for x in /var/log/Xorg.*.log /sys/fs/pstore/*; do show "$x"; done
	run dmesg
	run journalctl --no-pager --boot --lines 5000
	run journalctl --no-pager --boot=-1 --priority warning --lines 1000
}

umask 077
report | mask > "$OUT" || exit 1
# the file belongs to the user who called sudo
[ -z "${SUDO_UID:-}" ] || chown "$SUDO_UID:${SUDO_GID:-$SUDO_UID}" "$OUT" 2> /dev/null
echo "Written: $OUT. Read it before you publish it."
