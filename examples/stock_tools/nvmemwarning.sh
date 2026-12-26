#!/bin/sh
# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Nano Reborn contributors
#
# nvmemwarning.sh: a desktop notification when little memory is left. The user service nvmemwarning.service starts it
# with the graphical session. /etc/default/nvmemwarning sets the limits.
#
# It warns once when the available memory falls below THRESHOLD_MB, and is ready to warn again after the available
# memory was above THRESHOLD_MB + REARM_MB.
set -u
MEMINFO=${JNR_MEMINFO:-/proc/meminfo}
CONFIG=${JNR_MEMWARNING_CONFIG:-/etc/default/nvmemwarning}
THRESHOLD_MB=200 REARM_MB=100 INTERVAL_S=5
# shellcheck disable=SC1090
[ ! -r "$CONFIG" ] || . "$CONFIG"
for v in "$THRESHOLD_MB" "$REARM_MB" "$INTERVAL_S"; do
	case $v in '' | *[!0-9]*) echo "nvmemwarning: $CONFIG: '$v' is not a whole number" >&2; exit 78 ;; esac
done
[ "$THRESHOLD_MB" -gt 0 ] || { echo "nvmemwarning: switched off in $CONFIG"; exit 0; }
[ "$INTERVAL_S" -gt 0 ] || INTERVAL_S=1

warned='' round=0
while :; do
	left=''
	while read -r key value _; do
		[ "$key" != MemAvailable: ] || { left=$((value / 1024)); break; }
	done < "$MEMINFO"
	[ -n "$left" ] || { echo "nvmemwarning: no MemAvailable in $MEMINFO" >&2; exit 1; }
	if [ -z "$warned" ] && [ "$left" -lt "$THRESHOLD_MB" ]; then
		warned=1
		notify-send --urgency=critical --icon=dialog-warning 'Low memory' \
			"Only $left MB of memory are available. Close programs you do not need: starting another one can slow the system down or make the kernel stop a program." ||
			echo "nvmemwarning: $left MB available; the notification could not be shown" >&2
	elif [ -n "$warned" ] && [ "$left" -gt $((THRESHOLD_MB + REARM_MB)) ]; then
		warned=''
	fi
	round=$((round + 1))
	[ "$round" != "${JNR_MEMWARNING_ROUNDS:-}" ] || exit 0         # for tests
	sleep "$INTERVAL_S"
done
