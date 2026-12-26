#!/bin/sh
# SPDX-License-Identifier: MIT
# Nano Reborn: test on the build computer (not part of the kit) for the restart of GDM, with stand-in systemd --user
# units.  "gdm" conflicts with "getty" (as gdm.service does with getty@tty1); the edition drop-in
# 50-jnr-getty-fallback.conf starts getty in ExecStopPost.
# "old" is a drop-in that always starts getty, "new" is the one of this tree (gdm-getty-fallback.conf), which does not
# start getty while a start job for gdm is queued.
#   case old_restart:      the old drop-in + "systemctl restart"      -> gdm ends inactive (this is the failure)
#   case old_cycle:        the old drop-in + stop, wait, start (jd-batch gdm_cycle) -> gdm active
#   case new_restart:      the new drop-in + "systemctl restart"      -> gdm active
#   case new_stop:         the new drop-in + plain stop               -> getty started (the fallback still works)
# Prints one SIM line per case; exit 0 when all four match.  Units live in $XDG_RUNTIME_DIR/systemd/user only.
set -u
U=$XDG_RUNTIME_DIR/systemd/user
G=jnrsim-gdm-$$ T=jnrsim-getty-$$
mkdir -p "$U"
sc() { systemctl --user "$@"; }
cleanup() { sc stop "$G" "$T" > /dev/null 2>&1; rm -rf "$U/$G.service" "$U/$G.service.d" "$U/$T.service"; sc daemon-reload; }
trap cleanup EXIT
printf '[Unit]\nConflicts=%s.service\n[Service]\nExecStart=/bin/sleep 600\n' "$T" > "$U/$G.service"
printf '[Unit]\nConflicts=%s.service\n[Service]\nExecStart=/bin/sleep 600\n' "$G" > "$U/$T.service"
mkdir -p "$U/$G.service.d"
old() { printf '[Service]\nExecStopPost=-/usr/bin/systemctl --user --no-block start %s.service\n' "$T" > "$U/$G.service.d/50.conf"; }
# the text of gdm-getty-fallback.conf, with the unit names (and --user) of the stand-ins
new() { printf '[Service]\nExecStopPost=-/bin/sh -c '"'"'systemctl --user list-jobs --no-legend %s.service | grep -Eq "[[:space:]](restart|try-restart|reload-or-restart|start)[[:space:]]" || exec systemctl --user --no-block start %s.service'"'"'\n' "$G" "$T" > "$U/$G.service.d/50.conf"; }
cycle() { sc stop "$G"; i=0; while sc is-active --quiet "$G" && [ $i -lt 30 ]; do sleep 1; i=$((i + 1)); done; sleep 1; sc start "$G"; }
fail=0
run() { # name dropin action expected-gdm expected-getty
	$2; sc daemon-reload; sc stop "$T" > /dev/null 2>&1; sc start "$G"; sleep 1
	case $3 in restart) sc restart "$G" 2> /dev/null ;; stop) sc stop "$G" ;; cycle) cycle ;; esac
	sleep 2
	g=$(sc is-active "$G") t=$(sc is-active "$T")
	ok=no; [ "$g" = "$4" ] && [ "$t" = "$5" ] && ok=yes
	[ $ok = yes ] || fail=1
	echo "SIM case=$1 gdm=$g getty=$t expected=$4/$5 match=$ok"
}
run old_restart old restart inactive active
run old_cycle old cycle active inactive
run new_restart new restart active inactive
run new_stop new stop inactive active
exit $fail
