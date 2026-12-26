#!/bin/bash
# build-debs.sh [OUTDIR]: build the two packages of the Argus camera watchdog from examples/argwd/src and the
# runner examples/nano_reborn_sdk/tools/jnr-argus-run. The arm64 shims are cross-built with the
# project toolchain (tools/with-env aarch64-linux-gnu-gcc --sysroot=.local/toolchain).
# OUTDIR defaults to artifacts/argwd. JNR_PRIMARY names that tree (default: the tree this script is in).
set -eu; H=$(cd "$(dirname "$0")" && pwd); S=$H/src; O=${1:-$H/../../artifacts/argwd}; mkdir -p "$O"; O=$(cd "$O" && pwd)
P=${JNR_PRIMARY:-$(cd "$H/../.." && pwd)}; V=1.0.18
export SOURCE_DATE_EPOCH=1795000000
# 1. jnr-argus-watchdog (all)
R=$O/root-wd; rm -rf "$R"; mkdir -p "$R/DEBIAN" "$R/usr/libexec/jnr-argus-watchdog" "$R/usr/lib/systemd/system/nvargus-daemon.service.d"
install -m 755 "$S/jnr-argus-watchdog" "$R/usr/libexec/jnr-argus-watchdog/jnr-argus-watchdog"
install -m 644 "$S/jnr-argus-watchdog.service" "$R/usr/lib/systemd/system/jnr-argus-watchdog.service"
install -m 644 "$S/50-jnr-argus-linebuf.conf" "$R/usr/lib/systemd/system/nvargus-daemon.service.d/50-jnr-argus-linebuf.conf"
install -m 644 "$S/55-jnr-argus-crash.conf" "$R/usr/lib/systemd/system/nvargus-daemon.service.d/55-jnr-argus-crash.conf"
install -m 644 "$S/56-jnr-argus-exit.conf" "$R/usr/lib/systemd/system/nvargus-daemon.service.d/56-jnr-argus-exit.conf"
install -m 755 "$S/jnr-argus-exit" "$R/usr/libexec/jnr-argus-watchdog/jnr-argus-exit"
install -D -m 755 "$S/jnr-camera-report" "$R/usr/bin/jnr-camera-report"
install -m 644 "$S/jnr-camera-report.path" "$S/jnr-camera-report.service" "$R/usr/lib/systemd/system/"
install -D -m 644 "$S/jnr-argus-start.conf" "$R/usr/lib/tmpfiles.d/jnr-argus-start.conf"
install -D -m 644 "$S/README.camera" "$R/usr/share/doc/jnr-argus-watchdog/README"
install -d -m 700 "$R/var/lib/jnr-argus-watchdog" "$R/var/lib/jnr-argus-watchdog/crash" "$R/var/lib/jnr-argus-watchdog/pending" \
	"$R/var/lib/jnr-argus-watchdog/reports"
cat > "$R/DEBIAN/control" <<C
Package: jnr-argus-watchdog
Version: $V
Architecture: all
Maintainer: Nano Reborn
Depends: python3, systemd, jnr-nvgstcapture-clean-close (>= $V)
Section: misc
Priority: optional
Description: Argus camera daemon wedge watchdog (Nano Reborn)
 Restarts nvargus-daemon (rate-limited) when a capture session logged a critical error, a waitForIdle timeout
 or a socket error burst after a timeout and a sensor's VI syncpoint stops advancing, or when clients cannot
 open a working camera session for 30 s (liveness). It follows the kernel log and the daemon's log. A restart
 waits until the capture hardware is idle and the unit's cgroup is empty, and is checked for 60 s afterwards.
 Repeated failures put further restarts on hold for a limited time.
 A restart over the rate limit is deferred. A stall that one sensor causes does not restart the daemon.
 A sensor that keeps refusing to stream is quarantined while another sensor works.
 A daemon that force-destroyed a provider (it accepts no new client) is restarted at once.
 A crash of the daemon is logged with its exit facts and the length of the outage. The package sets RestartSec=1s
 and the environment of the crash handler for nvargus-daemon.
 jnr-camera-report writes a text report after a crash of the camera service.
C
cat > "$R/DEBIAN/postinst" <<'C'
#!/bin/sh
set -e
if [ "$1" = configure ] && [ -d /run/systemd/system ]; then
	systemctl daemon-reload || true
	systemctl enable jnr-argus-watchdog.service || true
	systemctl start jnr-argus-watchdog.service || true
	systemctl enable --now jnr-camera-report.path || true
	systemd-tmpfiles --create jnr-argus-start.conf || true
elif [ "$1" = configure ]; then
	systemctl enable jnr-argus-watchdog.service 2>/dev/null || ln -sf /usr/lib/systemd/system/jnr-argus-watchdog.service /etc/systemd/system/multi-user.target.wants/jnr-argus-watchdog.service
	systemctl enable jnr-camera-report.path 2>/dev/null || ln -sf /usr/lib/systemd/system/jnr-camera-report.path /etc/systemd/system/multi-user.target.wants/jnr-camera-report.path
fi
exit 0
C
cat > "$R/DEBIAN/prerm" <<'C'
#!/bin/sh
set -e
if [ -d /run/systemd/system ]; then systemctl stop jnr-argus-watchdog.service jnr-camera-report.path || true; fi
systemctl disable jnr-argus-watchdog.service 2>/dev/null || rm -f /etc/systemd/system/multi-user.target.wants/jnr-argus-watchdog.service
systemctl disable jnr-camera-report.path 2>/dev/null || rm -f /etc/systemd/system/multi-user.target.wants/jnr-camera-report.path
exit 0
C
cat > "$R/DEBIAN/postrm" <<'C'
#!/bin/sh
set -e
if [ -d /run/systemd/system ]; then systemctl daemon-reload || true; fi
if [ "$1" = purge ]; then rm -rf /var/lib/jnr-argus-watchdog/pending /var/lib/jnr-argus-watchdog/reports /var/lib/jnr-argus-watchdog/crash; fi
exit 0
C
chmod 755 "$R/DEBIAN/postinst" "$R/DEBIAN/prerm" "$R/DEBIAN/postrm"
find "$R" -exec touch -h -d @$SOURCE_DATE_EPOCH {} +
dpkg-deb --root-owner-group -Zxz --build "$R" "$O/jnr-argus-watchdog_${V}_all.deb" > /dev/null
# 2. jnr-nvgstcapture-clean-close (arm64): island shim + jnr-argus-run with the nvgstcapture-1.0 preload (diverted)
R=$O/root-cc; rm -rf "$R"; L=$R/opt/nano-reborn/sdk-kit/argus-r32; mkdir -p "$R/DEBIAN" "$L/lib" "$L/libexec"
( cd $P && tools/with-env aarch64-linux-gnu-gcc --sysroot=.local/toolchain -std=gnu11 -O2 -Wall -Wextra -Werror -fPIC -shared \
    -Wl,--no-undefined -Wl,-soname,jnr-argus-sigint.so -Wl,--build-id=none -o "$O/jnr-argus-sigint.so" "$S/jnr-argus-sigint.c" )
( cd $P && tools/with-env aarch64-linux-gnu-gcc --sysroot=.local/toolchain -std=gnu11 -O2 -Wall -Wextra -Werror -fPIC -shared \
    -Wl,--no-undefined -Wl,-soname,jnr-argus-linebuf.so -Wl,--build-id=none -o "$O/jnr-argus-linebuf.so" "$S/jnr-argus-linebuf.c" )
( cd $P && tools/with-env aarch64-linux-gnu-gcc --sysroot=.local/toolchain -std=gnu11 -O2 -Wall -Wextra -Werror -fPIC -shared \
    -fvisibility=hidden -Wl,--no-undefined -Wl,--as-needed -Wl,-soname,jnr-argus-crash.so -Wl,--build-id=none \
    -o "$O/jnr-argus-crash.so" "$S/jnr-argus-crash.c" )
# the EGL headers of the Ubuntu packages libegl-dev and libgl-dev (scripts/fetch-runtime-layer.py gst-dev)
E=.local/runtime-layers/gst-dev
( cd $P && tools/with-env aarch64-linux-gnu-gcc --sysroot=.local/toolchain -std=gnu11 -O2 -Wall -Wextra -Werror -fPIC -shared \
    -I$E/libegl-dev/usr/include -I$E/libgl-dev/usr/include -fvisibility=hidden -Wl,--no-undefined -Wl,--as-needed \
    -Wl,-soname,jnr-argus-eglser.so -Wl,--build-id=none -o "$O/jnr-argus-eglser.so" "$S/jnr-argus-eglser.c" )
install -m 644 "$O/jnr-argus-sigint.so" "$L/lib/jnr-argus-sigint.so"
install -m 644 "$O/jnr-argus-linebuf.so" "$L/lib/jnr-argus-linebuf.so"
install -m 644 "$O/jnr-argus-crash.so" "$L/lib/jnr-argus-crash.so"
install -m 644 "$O/jnr-argus-eglser.so" "$L/lib/jnr-argus-eglser.so"
install -m 755 "$H/../nano_reborn_sdk/tools/jnr-argus-run" "$L/libexec/jnr-argus-run"
cat > "$R/DEBIAN/control" <<C
Package: jnr-nvgstcapture-clean-close
Version: $V
Architecture: arm64
Maintainer: Nano Reborn
Section: misc
Priority: optional
Description: clean camera release when nvgstcapture-1.0 is closed (Nano Reborn)
 Island preload that turns SIGHUP (terminal closed) and SIGTERM into nvgstcapture-1.0's own SIGINT quit, the
 line-buffer preload for nvargus-daemon, the crash handler preload for nvargus-daemon, the
 EGL lock preload for nvargus-daemon (display, context and stream set-up calls run one at a time), and the
 jnr-argus-run that preloads them (the original is diverted to jnr-argus-run.distrib).
C
cat > "$R/DEBIAN/preinst" <<'C'
#!/bin/sh
set -e
if [ "$1" = install ] || [ "$1" = upgrade ]; then
	dpkg-divert --package jnr-nvgstcapture-clean-close --add --rename \
		--divert /opt/nano-reborn/sdk-kit/argus-r32/libexec/jnr-argus-run.distrib /opt/nano-reborn/sdk-kit/argus-r32/libexec/jnr-argus-run
fi
exit 0
C
cat > "$R/DEBIAN/postrm" <<'C'
#!/bin/sh
set -e
if [ "$1" = remove ] || [ "$1" = purge ] || [ "$1" = abort-install ]; then
	dpkg-divert --package jnr-nvgstcapture-clean-close --remove --rename \
		--divert /opt/nano-reborn/sdk-kit/argus-r32/libexec/jnr-argus-run.distrib /opt/nano-reborn/sdk-kit/argus-r32/libexec/jnr-argus-run
fi
exit 0
C
chmod 755 "$R/DEBIAN/preinst" "$R/DEBIAN/postrm"
find "$R" -exec touch -h -d @$SOURCE_DATE_EPOCH {} +
dpkg-deb --root-owner-group -Zxz --build "$R" "$O/jnr-nvgstcapture-clean-close_${V}_arm64.deb" > /dev/null
rm -rf "$O/root-wd" "$O/root-cc"
( cd "$O" && sha256sum *.deb jnr-argus-sigint.so jnr-argus-linebuf.so jnr-argus-crash.so jnr-argus-eglser.so ) | tee "$O/SHA256SUMS"
