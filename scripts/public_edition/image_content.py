# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Nano Reborn contributors
"""Texts and small files that scripts/build-image.py writes into the image: settings, units, udev rules and scripts.

manifests/image-parts.json names the constants, scripts/image/steps.py and finish.py use the rest. This module needs only
the Python standard library and reads no file.
"""
APT_TIME_DROPIN = (b'# Nano Reborn: the battery-less RTC starts every cold boot at the systemd clock floor, which\n'
                   b'# made apt reject the archive Release files ("not valid yet"). Run the daily apt jobs only after systemd-timesyncd has\n'
                   b'# synchronised (it creates /run/systemd/timesync/synchronized); until then the job is skipped, not failed.\n'
                   b'[Unit]\nAfter=time-sync.target\nConditionPathExists=/run/systemd/timesync/synchronized\n')

# systemd: hardware watchdog
WATCHDOG_CONF = (b'# Nano Reborn: PID 1 arms the T210 watchdog /dev/watchdog0 ("Tegra Watchdog") with 64 s at runtime.\n'
                 b'# RebootWatchdogSec=128s guards the systemd-shutdown kill/umount loop; the system-shutdown hook\n'
                 b'# jnr-watchdog-rearm.shutdown re-arms it for the final sync, reboot(2) and device_shutdown() (systemd 255 disarms it).\n'
                 b'# The MAX77620 PMIC watchdog (watchdog1, max77620_wdt) is fed by the kernel and resets only a dead kernel.\n'
                 b'# CrashReboot=yes: if PID 1 itself crashes, reboot 10 s later instead of freezing.\n'
                 b'[Manager]\nRuntimeWatchdogSec=64s\nRebootWatchdogSec=128s\nCrashReboot=yes\n')

# boot settings written by systemd-tmpfiles
VENC_TRACE_PARAMS = ('/sys/module/pmc/parameters/pg_trace', '/sys/module/clk_tegra210/parameters/mbist_trace')
VENC_TRACE_QUIET = ('# Nano Reborn: turn off the power-gate and VENC MBIST trace lines (kernel patches 0161 and 0162) at boot (default Y in the\n'
                    '# kernel; ~18 lines/s in the journal while an INA3221 power reader runs). Write Y to the parameter to turn one on.\n'
                    + ''.join('w %s - - - - 0\n' % p for p in VENC_TRACE_PARAMS)).encode()
X11_SOCKET_DIRS = ('/tmp/.X11-unix', '/tmp/.ICE-unix', '/tmp/.XIM-unix', '/tmp/.font-unix', '/tmp/.X[0-9]*-lock')
X11_SOCKET_DIRS_KEEP = ('# Nano Reborn: keep the X11/ICE/XIM/font socket directories (x11.conf, D! = boot only) out of the\n'
                        '# daily /tmp age cleaning (tmp.conf: D /tmp 30d). Boot still empties and recreates them 1777 root root.\n'
                        + ''.join('x %s\n' % p for p in X11_SOCKET_DIRS)).encode()

# OpenSSH server
SSHD_OEM = (b'# Nano Reborn release images: every account may log in with its password, as on stock L4T (the first account\n'
            b'# is created by the first-boot setup). sshd keeps the first value it reads, so this file sorts before\n'
            b'# 10-lab.conf (PasswordAuthentication no). Key-only login: delete this file and restart ssh.\n'
            b'PasswordAuthentication yes\n')
SSH_HOSTKEY_ORDER = (b'# Nano Reborn: sshd starts only after the first-boot host keys exist (the image ships no host keys).\n'
                     b'[Unit]\nWants=nano-reborn-ssh-host-keys.service\nAfter=nano-reborn-ssh-host-keys.service\n')

# new accounts join the device groups
ADDUSER_EXTRA = (b'\n# Nano Reborn: new accounts join the device groups (stock L4T: audio gdm gpio i2c lightdm video\n'
                 b'# weston-launch); groups that do not exist are skipped by adduser.\n'
                 b'ADD_EXTRA_GROUPS=1\nEXTRA_GROUPS="audio dialout video render plugdev i2c gpio"\n')

# kernel modules
MODULES_LOAD = b'# Nano Reborn: MAX77620 PMIC watchdog1 first (kernel-fed; systemd arms the T210 /dev/watchdog0), thermal/fan, then the GPU stack\nmax77620_wdt\ntegra-soctherm\npwm-tegra\nhost1x\nnvhost-compat\nnvgpu\n'
NOUVEAU_BLACKLIST = b'# Nano Reborn: nvgpu owns gpu@57000000 (nvidia,tegra210-gm20b); nouveau must not bind\nblacklist nouveau\n'

# compressed swap
ZRAM_GENERATOR_CONF = (b'# Nano Reborn: zram swap, the equivalent of stock JetPack nvzramconfig (lz4, half of RAM in total).\n'
                       b'# One compressed swap device of half the RAM (about 1.9 GiB on the 4 GB Nano). No disk swap.\n'
                       b'[zram0]\n'
                       b'zram-size = ram / 2\n'
                       b'compression-algorithm = lz4\n'
                       b'swap-priority = 100\n'
                       b'fs-type = swap\n')

# device nodes of the GPU driver
UDEV_IGPU = (b'# Nano Reborn: libnvrm_gpu (R36) opens /dev/nvgpu/igpu0/ctrl; T210 nvgpu exposes /dev/nvhost-ctrl-gpu\n'
             b'KERNEL=="nvhost-ctrl-gpu", SYMLINK+="nvgpu/igpu0/ctrl"\n'
             b'# R36 CUPTI/nsys open igpu0/dbg and igpu0/prof; the nodes stay root:debug 0660, as on stock L4T\n'
             b'KERNEL=="nvhost-dbg-gpu", SYMLINK+="nvgpu/igpu0/dbg"\n'
             b'KERNEL=="nvhost-prof-gpu", SYMLINK+="nvgpu/igpu0/prof"\n')
UDEV_FENCE = (b'# Nano Reborn: NVIDIA host1x-fence uAPI (nvhost-compat) for the R36 libnvrm DRM path;\n'
              b'# L4T video-group model as the other nvhost nodes (99-nano-reborn-tegra-permissions.rules).\n'
              b'KERNEL=="host1x-fence", OWNER="root", GROUP="video", MODE="0660"\n')

# package manager
DPKG_CONF = b'# Nano Reborn: unattended apt upgrades keep local conffiles\nDpkg::Options { "--force-confdef"; "--force-confold"; };\n'

# environment of the edition: /etc/environment, systemd and /etc/profile.d get the same values
ENV_KEYS = ['CUDA_HOME', 'CUDA_PATH', 'NVCC_PREPEND_FLAGS', 'CUDAARCHS', 'TORCH_CUDA_ARCH_LIST', 'GST_PLUGIN_PATH_1_0', 'GST_PLUGIN_FEATURE_RANK']


def env_values(edition):
    return {'CUDA_HOME': '/usr/local/cuda', 'CUDA_PATH': '/usr/local/cuda', 'NVCC_PREPEND_FLAGS': '-arch=sm_53', 'CUDAARCHS': '53', 'TORCH_CUDA_ARCH_LIST': '5.3',
            'GST_PLUGIN_PATH_1_0': '/opt/nvidia-gfx-r36/current/gst:/opt/nano-reborn/sdk-kit/r36/gst',
            'GST_PLUGIN_FEATURE_RANK': gst_rank_value()}


# GStreamer elements that no pipeline may choose by itself: NVJPG, the decoder whose output only NVIDIA sinks take, and
# the encoders. nvv4l2h264enc and nvv4l2h265enc of this project work when a pipeline names them; the R36 plugins have
# elements with the same names, and those do not run on Tegra210
GST_RANK_NONE = ['nvjpegdec', 'nvjpegenc', 'nvv4l2decoder', 'nvv4l2h264enc', 'nvv4l2h265enc', 'nvv4l2vp8enc', 'nvv4l2vp9enc', 'nvv4l2av1enc']
GST_RANK_ENVD = '/etc/environment.d/99-jnr-gst-rank.conf'


def gst_rank_value():
    return ','.join('%s:NONE' % e for e in GST_RANK_NONE)


def gst_rank_envd():
    return ('# Nano Reborn: the image\'s single GST_PLUGIN_FEATURE_RANK value (same bytes as /etc/environment, systemd\n'
            '# DefaultEnvironment and /etc/profile.d). Sorts after 90-jetson-desktop-gst.conf, so it is the session value.\n'
            'GST_PLUGIN_FEATURE_RANK=%s\n' % gst_rank_value()).encode()


def etc_environment(base_text, edition):
    """Base /etc/environment with /usr/local/cuda/bin appended to PATH and the edition defaults (pam_env: login, SSH)."""
    lines = []
    for l in base_text.splitlines():
        if l.startswith('PATH='):
            v = l.split('=', 1)[1].strip('"')
            if '/usr/local/cuda/bin' not in v.split(':'):
                v += ':/usr/local/cuda/bin'
            l = 'PATH="%s"' % v
        lines.append(l)
    ev = env_values(edition)
    lines.append('# Nano Reborn %s edition defaults (no activation, no profile command)' % edition)
    lines += ['%s="%s"' % (k, ev[k]) for k in ENV_KEYS]
    return ('\n'.join(lines) + '\n').encode()


def systemd_env(edition):
    ev = env_values(edition)
    return ('# Nano Reborn %s edition defaults for services and systemd-run (PATH keeps the systemd default;\n'
            '# nvcc is reachable there through /usr/local/bin/nvcc)\n[Manager]\nDefaultEnvironment=%s\n'
            % (edition, ' '.join('"%s=%s"' % (k, ev[k]) for k in ENV_KEYS))).encode()


def profile_d(edition):
    ev = env_values(edition)
    body = ['# Nano Reborn %s edition: CUDA toolkit on PATH and the edition defaults for shells that did not' % edition,
            '# read /etc/environment (e.g. su without -l). Existing values are kept.',
            'case ":$PATH:" in *:/usr/local/cuda/bin:*) ;; *) PATH="$PATH:/usr/local/cuda/bin"; export PATH ;; esac']
    for k in ENV_KEYS:
        body.append(': "${%s:=%s}"; export %s' % (k, ev[k], k))
    return ('\n'.join(body) + '\n').encode()


# first boot and boot report
FIRSTBOOT_UNIT = b'''[Unit]
Description=Nano Reborn first boot: grow the root partition and filesystem, report the new SSH host keys
After=local-fs.target nano-reborn-ssh-host-keys.service systemd-machine-id-commit.service
Wants=nano-reborn-ssh-host-keys.service
ConditionPathExists=!/var/lib/nano-reborn/firstboot.done
[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/usr/bin/python3 /usr/lib/nano-reborn/firstboot.py
# console copy of JNR_FIRSTBOOT goes through /dev/kmsg (one atomic printk record), not through journald's tty writes
StandardOutput=journal
StandardError=journal+console
[Install]
WantedBy=multi-user.target
'''
FIRSTBOOT_PY = r'''#!/usr/bin/python3
"""Nano Reborn first boot (runs once; marker /var/lib/nano-reborn/firstboot.done).

1. Grow the partition that holds / to the end of its disk (sfdisk; backup GPT relocated to the disk end; partition
   UUID, name and start unchanged), tell the kernel (partx -u) and grow the mounted ext4 online (resize2fs).
2. SSH host keys are generated by nano-reborn-ssh-host-keys.service (ssh-keygen -A; the image ships none) and the
   machine-id by systemd (the image ships an empty /etc/machine-id); this unit reports both on the console as one
   JNR_FIRSTBOOT= line (public key lines and fingerprints only).
"""
import glob, json, os, subprocess

def run(a):
    p = subprocess.run(a, capture_output=True, text=True)
    return [p.returncode, (p.stdout + p.stderr).strip()[-600:]]

r = {'scope': 'nano-reborn-firstboot'}
st = os.stat('/')
part = os.path.basename(os.path.realpath('/sys/dev/block/%d:%d' % (os.major(st.st_dev), os.minor(st.st_dev))))
sysp = '/sys/class/block/' + part
disk = os.path.basename(os.path.dirname(os.path.realpath(sysp)))
num = int(open(sysp + '/partition').read())
size = lambda p: int(open(p + '/size').read()) * 512
r.update(root_partition=part, disk=disk, partition_number=num, disk_bytes=size('/sys/class/block/' + disk), part_bytes_before=size(sysp))
start = int(open(sysp + '/start').read()) * 512
free_tail = r['disk_bytes'] - (start + r['part_bytes_before'])
if free_tail > 64 * 1024 * 1024:
    r['relocate'] = run(['sfdisk', '--force', '--no-reread', '--no-tell-kernel', '--relocate', 'gpt-bak-std', '/dev/' + disk])
    r['sfdisk'] = subprocess.run(['sfdisk', '--force', '--no-reread', '--no-tell-kernel', '-N', str(num), '/dev/' + disk],
                                 input=', +\n', capture_output=True, text=True).returncode
    r['partx'] = run(['partx', '-u', '-n', str(num), '/dev/' + disk])
else:
    r['grow'] = 'not needed (free tail %d bytes)' % free_tail
# always: after a power cut between the two steps the partition is grown and the file system is not
r['resize2fs'] = run(['resize2fs', '/dev/' + part])
r['part_bytes_after'] = size(sysp)
s = os.statvfs('/')
r['fs_bytes_after'] = s.f_blocks * s.f_frsize
keys = []
for pub in sorted(glob.glob('/etc/ssh/ssh_host_*_key.pub')):
    line = open(pub).read().split()
    fp = run(['ssh-keygen', '-lf', pub])[1].split()
    keys.append({'type': line[0], 'key': line[1], 'fingerprint': fp[1] if len(fp) > 1 else None})
r['ssh_host_keys'] = keys
mid = open('/etc/machine-id').read().strip()
r['machine_id_set'] = len(mid) == 32
grown = r['disk_bytes'] - (start + r['part_bytes_after']) <= 64 * 1024 * 1024 and r['resize2fs'][0] == 0
ok = grown and bool(keys) and r['machine_id_set']
r['ok'] = ok
print('JNR_FIRSTBOOT=' + json.dumps(r, sort_keys=True), flush=True)   # full record: journal only (unit StandardOutput=journal)
# Console copy: one /dev/kmsg write = one printk record, which the console prints whole (a tty write from journald could be
# split by another record; on a Nano the JNR_EDITION_BOOT kmsg record landed inside this line). A record
# is at most 1024 bytes (PRINTKRB_RECORD_MAX), so the console JSON is a compact subset: the full ed25519 key and every key's
# fingerprint; the full record stays in the journal and /var/lib/nano-reborn/firstboot.done.
con = {k: r.get(k) for k in ('scope', 'ok', 'machine_id_set', 'disk', 'root_partition', 'partition_number', 'disk_bytes', 'part_bytes_before',
                            'part_bytes_after', 'fs_bytes_after')}
con['grown'] = 'sfdisk' in r and grown
con['ssh_host_keys'] = [{'type': k['type'], 'fingerprint': k['fingerprint'], **({'key': k['key']} if k['type'] == 'ssh-ed25519' else {})} for k in keys]
con['full_record'] = '/var/lib/nano-reborn/firstboot.done'
rec = 'JNR_FIRSTBOOT=' + json.dumps(con, sort_keys=True)
if len(rec) > 1000:
    rec = 'JNR_FIRSTBOOT=' + json.dumps({'scope': r.get('scope'), 'ok': ok, 'ssh_host_keys': [k for k in con['ssh_host_keys'] if k['type'] == 'ssh-ed25519'],
                                         'full_record': con['full_record'], 'truncated': True}, sort_keys=True)
try:
    console = int(open('/proc/sys/kernel/printk').read().split()[0])
except (OSError, ValueError, IndexError):
    console = 4
try:
    with open('/dev/kmsg', 'w') as k:
        k.write('<%d>%s\n' % (max(2, min(5, console - 1)), rec))
except OSError as x:
    print('JNR_FIRSTBOOT_KMSG_ERROR=%s' % x, flush=True)
if ok:
    os.makedirs('/var/lib/nano-reborn', exist_ok=True)
    with open('/var/lib/nano-reborn/firstboot.done', 'w') as f:
        f.write(json.dumps(r, sort_keys=True) + '\n'); f.flush(); os.fsync(f.fileno())
'''
BOOT_REPORT_UNIT = b'''[Unit]
Description=Nano Reborn edition boot report (one JNR_EDITION_BOOT line on the console and in the kernel log)
# Ordered before the serial getty: agetty opens, hangs up and flushes ttyS0 when it starts, which on a Nano
# dropped a line written about 20 ms earlier. The same line also goes to /dev/kmsg (below).
After=nano-reborn-firstboot.service
Before=serial-getty@ttyS0.service getty-pre.target
[Service]
Type=oneshot
# one run per boot: without it the post-setup isolate of graphical.target (first boot with oem-config) started the
# finished oneshot again on reaching multi-user.target, a second JNR_EDITION_BOOT line
RemainAfterExit=yes
ExecStart=/usr/bin/python3 /usr/lib/nano-reborn/boot-report.py
# console copy only through /dev/kmsg (one atomic printk record); stdout goes to the journal
StandardOutput=journal
[Install]
WantedBy=multi-user.target
'''
BOOT_REPORT_PY = r'''#!/usr/bin/python3
# Nano Reborn: one JNR_EDITION_BOOT line per boot: stdout to the journal, and the console copy as one /dev/kmsg write
# (one printk record, printed whole), so neither a getty's tty open/hangup nor another console writer can cut it. The kmsg level is chosen below the running
# console_loglevel (Ubuntu's 10-console-messages.conf sets 4, so the record is written at KERN_ERR (3); at the kernel
# default 7 it is KERN_NOTICE (5)); the level stays between KERN_CRIT (2, no EMERG/ALERT wall broadcast) and KERN_NOTICE.
import json, platform
e = json.load(open('/etc/nano-reborn/edition.json'))
line = 'JNR_EDITION_BOOT=' + json.dumps({'edition': e['edition'], 'build_id': e['build_id'], 'kernel': platform.release()})
print(line, flush=True)
try:
    console = int(open('/proc/sys/kernel/printk').read().split()[0])
except (OSError, ValueError, IndexError):
    console = 4
level = max(2, min(5, console - 1))
try:
    with open('/dev/kmsg', 'w') as k:
        k.write('<%d>%s\n' % (level, line))
except OSError as x:
    print('JNR_EDITION_BOOT_KMSG_ERROR=%s' % x, flush=True)
'''

# I2C devices
I2C_UDEV_RULES = (b'# Nano Reborn: I2C character devices for the image-owned i2c group (manifests/device-groups.json), as stock L4T\n'
                  b'SUBSYSTEM=="i2c-dev", GROUP="i2c", MODE="0660"\n')

# Ethernet controller RTL8168: power settings and a receive watchdog
RTL8168_RULES = b'''# Nano Reborn: RTL8168h (10ec:8168) power settings as in stock L4T R32 (vendor r8168 driver:
# eee_enable=0, pci_disable_link_state(L0S|L1|CLKPM)). Mainline r8169 with EEE and ASPM enabled RX-stalls on the
# Nano under a TCP receive plus concurrent SD O_DIRECT writes. Only this vendor/device is touched. The RX-stall watch
# (jnr-rtl8168-rxwatch@) recovers an RX stall that was seen with both off.
ACTION=="add", SUBSYSTEM=="pci", ATTR{vendor}=="0x10ec", ATTR{device}=="0x8168", RUN+="/usr/lib/nano-reborn/rtl8168-stock-power pci %S%p"
ACTION=="add", SUBSYSTEM=="net", DRIVERS=="r8169", ATTRS{vendor}=="0x10ec", ATTRS{device}=="0x8168", RUN+="/usr/lib/nano-reborn/rtl8168-stock-power net $name", ENV{SYSTEMD_WANTS}+="jnr-rtl8168-eee@$name.service", ENV{SYSTEMD_WANTS}+="jnr-rtl8168-rxwatch@$name.service"
'''
RTL8168_SCRIPT = b'''#!/bin/sh
# Nano Reborn: stock-R32 power settings for the RTL8168h (called from 60-jnr-rtl8168-stock-power.rules).
#   pci SYSPATH  disable ASPM L0s, ASPM L1 (the kernel then also disables the L1 substates) and clock PM through the
#                device's ASPM sysfs (SYSPATH/link/{l0s_aspm,l1_aspm,clkpm}). Linux shows each file only when the
#                link supports that state, so a missing file is reported and skipped, never an error.
#   net IFNAME   ethtool --set-eee IFNAME eee off (before networkd opens the link; phylib keeps the setting)
#   verify IFNAME after the link is configured: if EEE is reported enabled again, switch it off again
# Every result is logged to the kernel log (journal) as "jnr-rtl8168: ..." and to /run/nano-reborn/rtl8168-power.log.
PATH=/usr/sbin:/usr/bin:/sbin:/bin
log() {
    mkdir -p /run/nano-reborn 2>/dev/null
    printf '%s\\n' "$*" >> /run/nano-reborn/rtl8168-power.log 2>/dev/null
    printf '<5>jnr-rtl8168: %s\\n' "$*" > /dev/kmsg 2>/dev/null
    return 0
}
eee_state() { ethtool --show-eee "$1" 2>&1 | sed -n 's/^[[:space:]]*EEE status:[[:space:]]*//p' | head -n 1; }
case "${1:-}" in
pci)
    d="${2:-}/link"
    set_=""; absent=""
    for a in l0s_aspm l1_aspm clkpm; do
        if [ -e "$d/$a" ]; then
            if echo 0 > "$d/$a" 2>/dev/null; then set_="$set_ $a=$(cat "$d/$a" 2>/dev/null)"; else set_="$set_ $a=write-failed"; fi
        else
            absent="$absent $a"
        fi
    done
    log "pci ${2:-?} set:${set_:- none} absent:${absent:- none}"
    ;;
net)
    ethtool --set-eee "$2" eee off >/dev/null 2>&1
    log "net $2 set-eee off rc=$? eee=$(eee_state "$2")"
    ;;
verify)
    s=$(eee_state "$2")
    if [ "$s" = enabled ] || [ "${s#enabled}" != "$s" ]; then
        ethtool --set-eee "$2" eee off >/dev/null 2>&1
        log "verify $2 eee was '$s', set-eee off rc=$? now=$(eee_state "$2")"
    else
        log "verify $2 eee=$s"
    fi
    ;;
*)
    echo "usage: rtl8168-stock-power pci SYSPATH | net IFNAME | verify IFNAME" >&2
    exit 64
    ;;
esac
exit 0
'''
RTL8168_EEE_UNIT = b'''[Unit]
Description=Nano Reborn: keep EEE off on RTL8168h %I once the link is configured (stock R32 eee_enable=0)
BindsTo=sys-subsystem-net-devices-%i.device
After=sys-subsystem-net-devices-%i.device systemd-networkd.service
[Service]
Type=oneshot
ExecStartPre=-/usr/lib/systemd/systemd-networkd-wait-online --interface=%I --timeout=30
ExecStart=/usr/lib/nano-reborn/rtl8168-stock-power verify %I
'''
RTL8168_RXWATCH_PY = r'''#!/usr/bin/python3
"""Nano Reborn: RTL8168h RX-stall watch (jnr-rtl8168-rxwatch@IFNAME.service, started by
60-jnr-rtl8168-stock-power.rules for the on-board 10ec:8168 on r8169 only).

Seen on a Nano: eth0 stopped receiving during an apt download with the
carrier up; rx_packets and tx_packets froze, the hardware rx_missed tally kept rising, the driver logged nothing, and
only a link reset (ip link down/up) brought RX back. After that link reset NetworkManager did not restore the IPv4 routes
by itself, so this watch follows the reset with a re-activation by the interface's L3 owner (intended remedy; not yet
observed on the Nano). Kernel v116.9 has patch 0195 (upstream 9d71a9bfd9cb, RxOverflow);
whether that is the cause on the 8168h is not proven, so this watch stays as the recovery path.

Detection (every INTERVAL s, from /sys/class/net/IF): the carrier is up and the link administratively up, and
rx_packets has not changed for STALL s. Then the default IPv4 gateway of IF (if any) is pinged through IF; if any frame
arrives meanwhile, the link is healthy (a quiet link). The stall is confirmed only when rx_packets still has not moved
and either the hardware rx_missed tally (rx_missed_errors, a 16-bit counter: compared with !=) changed during the
frozen window (frames reach the NIC but none is delivered), or frames were transmitted in the window and the gateway
probe got no answer (nothing comes back at all). A quiet link with no gateway and no missed frames is never acted on.

Recovery (at most MAX_PER_HOUR per hour; never a reboot): the state is captured first (counters, ethtool -S/-d,
interrupts, routes, qdisc) to /var/lib/nano-reborn/rtl8168-rxwatch/, then ip link set IF down/up, then the L3 owner
re-activates IF (NetworkManager: nmcli device connect IF; systemd-networkd: networkctl reconfigure IF). A recovery is
reported ok only when RX moves again, the L3 re-activation exited 0 and IF has an IPv4 route. Every
decision is logged to the journal (and the stall/recovery lines to the kernel log) as "jnr-rtl8168-rxwatch: ...", once
per frozen episode when no action follows: an idle link is probed at growing intervals (30 s doubling to 10 min) and a
stall that is not acted on (monitor only, or the hourly limit reached) is captured once and re-examined every 5 min.
Monitor only (log, no action): create /etc/nano-reborn/rtl8168-rxwatch.monitor-only. Tunables (environment of the
unit): JNR_RXWATCH_INTERVAL, JNR_RXWATCH_STALL, JNR_RXWATCH_MAX_PER_HOUR.
"""
import os
import subprocess
import sys
import time

INTERVAL = 5
STALL = 30
QUIET_MAX = 600
RETRY = 300
MAX_PER_HOUR = 3
VERIFY = 30
MONITOR_ONLY = '/etc/nano-reborn/rtl8168-rxwatch.monitor-only'
STATE = '/var/lib/nano-reborn/rtl8168-rxwatch'
KEEP_CAPTURES = 5
TAG = 'jnr-rtl8168-rxwatch'


class Detector:
    """Pure stall detector: feed sample(t, s) with s = {carrier, up, rx, tx, missed}; returns 'down', 'ok' or 'suspect'.
    One frozen-rx episode lasts until rx moves or the carrier drops. Within it the next 'suspect' comes only after `hold`
    seconds of freeze: STALL at first, then after each quiet verdict a gap doubled from STALL up to QUIET_MAX (an idle link is probed rarely), and
    pushed by `defer` after a reported stall that was not acted on (monitor only, limit reached) so that it is captured and
    logged once per episode."""

    def __init__(self, stall=STALL):
        self.stall = stall
        self.reset()

    def reset(self):
        self.rx = None
        self.since = None
        self.base = None
        self.hold = self.gap = self.stall
        self.quiet_logged = False
        self.reported = False

    def rearm(self, t, s):
        self.reset()
        self.rx, self.since, self.base = s['rx'], t, (s['tx'], s.get('missed'))

    def sample(self, t, s):
        if not (s.get('carrier') and s.get('up')) or s.get('rx') is None:
            self.reset()
            return 'down'
        if self.rx is None or s['rx'] != self.rx:
            self.rearm(t, s)
            return 'ok'
        return 'suspect' if t - self.since >= self.hold else 'ok'

    def quiet(self, t):
        self.gap = min(self.gap * 2, QUIET_MAX)
        self.hold = t - self.since + self.gap

    def defer(self, t, s):
        self.hold = t - self.since + s

    def evidence(self, s):
        """What moved since rx froze: {'missed_changed': bool, 'tx_moved': bool}."""
        tx0, m0 = self.base
        return {'missed_changed': m0 is not None and s.get('missed') is not None and s['missed'] != m0,
                'tx_moved': s['tx'] != tx0}


def decide(ev, probe, rx_moved_after_probe):
    """'quiet' (healthy or not provable) or 'stall'. probe: True = answered, False = no answer, None = no gateway."""
    if rx_moved_after_probe or probe is True:
        return 'quiet'
    if ev['missed_changed']:
        return 'stall'
    if ev['tx_moved'] and probe is False:
        return 'stall'
    return 'quiet'


class Limiter:
    def __init__(self, per_hour=MAX_PER_HOUR):
        self.per_hour, self.times = per_hour, []

    def allow(self, t):
        self.times = [x for x in self.times if t - x < 3600]
        return len(self.times) < self.per_hour

    def note(self, t):
        self.times.append(t)


class System:
    """The real system (tests substitute their own)."""

    def __init__(self, sysfs='/sys/class/net'):
        self.sysfs = sysfs

    def read(self, ifname, name):
        try:
            with open(os.path.join(self.sysfs, ifname, name)) as f:
                return f.read().strip()
        except OSError:
            return None

    def sample(self, ifname, missed=False):
        num = lambda v: int(v) if v is not None and v.lstrip('-').isdigit() else None   # noqa: E731
        fl = self.read(ifname, 'flags')
        s = {'carrier': self.read(ifname, 'carrier') == '1', 'up': fl is not None and int(fl, 16) & 1 == 1,
             'rx': num(self.read(ifname, 'statistics/rx_packets')), 'tx': num(self.read(ifname, 'statistics/tx_packets'))}
        if missed:
            s['missed'] = num(self.read(ifname, 'statistics/rx_missed_errors'))
        return s

    def run(self, argv, timeout=30):
        try:
            r = subprocess.run(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=timeout)
            return r.returncode, r.stdout.decode(errors='replace')
        except (OSError, subprocess.TimeoutExpired) as e:
            return 127, str(e)

    def now(self):
        return time.monotonic()

    def sleep(self, s):
        time.sleep(s)

    def log(self, msg, kmsg=False):
        print('%s: %s' % (TAG, msg), flush=True)
        if kmsg:
            try:
                with open('/dev/kmsg', 'w') as f:
                    f.write('<5>%s: %s\n' % (TAG, msg))
            except OSError:
                pass

    def exists(self, p):
        return os.path.exists(p)

    def write_capture(self, name, text):
        os.makedirs(STATE, exist_ok=True)
        with open(os.path.join(STATE, name), 'w') as f:
            f.write(text)
        old = sorted(x for x in os.listdir(STATE) if x.startswith('capture-'))
        for x in old[:-KEEP_CAPTURES]:
            os.unlink(os.path.join(STATE, x))


def gateway(sysm, ifname):
    rc, out = sysm.run(['ip', '-4', 'route', 'show', 'default', 'dev', ifname], 10)
    for line in out.splitlines() if rc == 0 else []:
        w = line.split()
        if 'via' in w:
            return w[w.index('via') + 1]
    return None


def probe(sysm, ifname, gw):
    if gw is None:
        return None
    rc, _ = sysm.run(['ping', '-n', '-q', '-c', '3', '-W', '2', '-I', ifname, gw], 15)
    return rc == 0


def l3_owner(sysm, ifname):
    rc, out = sysm.run(['systemctl', 'is-active', 'NetworkManager.service'], 10)
    if rc == 0 and out.strip() == 'active':
        rc, out = sysm.run(['nmcli', '-g', 'GENERAL.STATE', 'device', 'show', ifname], 10)
        if rc == 0 and 'unmanaged' not in out:
            return 'nm'
    rc, out = sysm.run(['systemctl', 'is-active', 'systemd-networkd.service'], 10)
    if rc == 0 and out.strip() == 'active':
        return 'networkd'
    return None


def capture(sysm, ifname, why):
    parts = ['why: %s' % why]
    for argv in (['ethtool', '-S', ifname], ['ethtool', '-d', ifname], ['ip', '-s', '-d', 'link', 'show', ifname],
                 ['ip', '-4', 'addr', 'show', ifname], ['ip', '-4', 'route'], ['ip', 'neigh', 'show', 'dev', ifname],
                 ['tc', '-s', 'qdisc', 'show', 'dev', ifname], ['cat', '/proc/interrupts'], ['cat', '/proc/net/softnet_stat'],
                 ['cat', '/proc/loadavg'], ['grep', '-E', '^(Dirty|Writeback):', '/proc/meminfo']):
        rc, out = sysm.run(argv, 20)
        parts.append('## %s (rc %d)\n%s' % (' '.join(argv), rc, out))
    name = 'capture-%s-%s.txt' % (time.strftime('%Y%m%dT%H%M%SZ', time.gmtime()), ifname)
    try:
        sysm.write_capture(name, '\n'.join(parts) + '\n')
    except OSError as e:
        name = 'not written (%s)' % e
    return name


def recover(sysm, ifname):
    """Link reset, then the L3 owner re-activates the interface. Returns a short result string."""
    steps = []
    for argv in (['ip', 'link', 'set', ifname, 'down'], ['ip', 'link', 'set', ifname, 'up']):
        rc, out = sysm.run(argv, 20)
        steps.append('%s rc=%d' % (argv[-1], rc))
        if argv[-1] == 'down':
            sysm.sleep(1)
    for _ in range(15):
        if sysm.sample(ifname)['carrier']:
            break
        sysm.sleep(1)
    owner = l3_owner(sysm, ifname)
    l3_ok = True
    if owner == 'nm':
        rc, out = sysm.run(['nmcli', 'device', 'connect', ifname], 90)
        steps.append('nmcli device connect rc=%d' % rc)
        l3_ok = rc == 0
    elif owner == 'networkd':
        rc, out = sysm.run(['networkctl', 'reconfigure', ifname], 30)
        steps.append('networkctl reconfigure rc=%d' % rc)
        l3_ok = rc == 0
    else:
        steps.append('no L3 owner active')
    return ' '.join(steps), l3_ok


def watch(ifname, sysm, interval=INTERVAL, stall=STALL, per_hour=MAX_PER_HOUR, verify=VERIFY, rounds=None):
    det, lim = Detector(stall), Limiter(per_hour)
    sysm.log('watching %s (interval %ss, stall %ss, at most %d recoveries per hour%s)'
             % (ifname, interval, stall, per_hour, ', monitor only' if sysm.exists(MONITOR_ONLY) else ''))
    n = 0
    while rounds is None or n < rounds:
        n += 1
        t = sysm.now()
        s = sysm.sample(ifname, missed=True)
        st = det.sample(t, s)
        if st == 'suspect':
            ev = det.evidence(s)
            gw = gateway(sysm, ifname)
            pr = probe(sysm, ifname, gw)
            s2 = sysm.sample(ifname, missed=True)
            moved = s2['rx'] is not None and s2['rx'] != det.rx
            ev = det.evidence(s2) if not moved else ev
            verdict = decide(ev, pr, moved)
            detail = ('rx_packets %s frozen %.0fs, tx_packets %s->%s, rx_missed %s->%s, gateway %s probe %s'
                      % (det.rx, t - det.since, det.base[0], s2['tx'], det.base[1], s2.get('missed'), gw or 'none',
                         {True: 'answered', False: 'no answer', None: 'not sent'}[pr]))
            if verdict == 'quiet':
                if moved:
                    det.rearm(sysm.now(), s2)
                else:
                    if not det.quiet_logged:
                        sysm.log('quiet link, no action (logged once per episode): ' + detail)
                        det.quiet_logged = True
                    det.quiet(sysm.now())
            elif sysm.exists(MONITOR_ONLY) or not lim.allow(sysm.now()):
                if not det.reported:
                    sysm.log('RX STALL on %s: %s' % (ifname, detail), kmsg=True)
                    cap = capture(sysm, ifname, detail)
                    if sysm.exists(MONITOR_ONLY):
                        sysm.log('monitor only (%s): no recovery; capture %s' % (MONITOR_ONLY, cap), kmsg=True)
                    else:
                        sysm.log('NOT_RECOVERED: %d recoveries in the last hour, limit reached; capture %s' % (per_hour, cap), kmsg=True)
                    det.reported = True
                det.defer(sysm.now(), RETRY)
            else:
                sysm.log('RX STALL on %s: %s' % (ifname, detail), kmsg=True)
                cap = capture(sysm, ifname, detail)
                lim.note(sysm.now())
                res, l3_ok = recover(sysm, ifname)
                rx0 = sysm.sample(ifname)['rx']
                ok = False
                end = sysm.now() + verify
                while sysm.now() < end:
                    probe(sysm, ifname, gateway(sysm, ifname))
                    r = sysm.sample(ifname)['rx']
                    if r is not None and rx0 is not None and r != rx0:
                        ok = True
                        break
                    sysm.sleep(2)
                rc, routes = sysm.run(['ip', '-4', 'route', 'show', 'dev', ifname], 10)
                moving = ok
                ok = moving and l3_ok and bool(routes.strip())
                sysm.log('RECOVERY %s on %s: %s; rx %s; ipv4 routes: %s; capture %s'
                         % ('ok' if ok else 'FAILED', ifname, res, 'moving' if moving else 'still frozen',
                            ' | '.join(routes.split('\n')).strip(' |') or 'none', cap), kmsg=True)
                det.reset()
        sysm.sleep(interval)


def self_test():
    """Synthetic scenarios of the detector, the decision and the limiter (no network access); prints one line each."""
    res = {}
    d = Detector(30)
    up = lambda rx, tx, m=None: {'carrier': True, 'up': True, 'rx': rx, 'tx': tx, 'missed': m}   # noqa: E731
    res['flowing_ok'] = [d.sample(t, up(100 + t, 50)) for t in range(0, 60, 5)] == ['ok'] * 12
    d = Detector(30)
    seq = [d.sample(t, up(100, 50, 7)) for t in range(0, 40, 5)]
    res['frozen_suspect_after_stall'] = seq == ['ok'] * 6 + ['suspect'] * 2
    d2 = Detector(30)
    d2.sample(0, up(100, 50, 7))
    res['carrier_down_resets'] = d2.sample(5, dict(up(100, 50), carrier=False)) == 'down' and d2.rx is None
    ev = d.evidence(up(100, 50, 9))
    res['missed_changed_is_stall'] = decide(ev, None, False) == 'stall' and decide(ev, False, False) == 'stall'
    res['missed_wrap_counts_as_change'] = d.evidence(up(100, 50, 65535))['missed_changed'] is True
    ev = d.evidence(up(100, 60, 7))
    res['tx_and_no_answer_is_stall'] = decide(ev, False, False) == 'stall'
    res['tx_without_gateway_is_quiet'] = decide(ev, None, False) == 'quiet'
    res['answered_probe_is_quiet'] = decide(d.evidence(up(100, 60, 9)), True, False) == 'quiet'
    res['rx_moved_after_probe_is_quiet'] = decide(d.evidence(up(100, 60, 9)), False, True) == 'quiet'
    res['idle_nothing_moved_is_quiet'] = decide(d.evidence(up(100, 50, 7)), False, False) == 'quiet'
    lim = Limiter(3)
    ok = []
    for t in (0, 10, 20, 30):
        ok.append(lim.allow(t))
        if ok[-1]:
            lim.note(t)
    res['limiter_three_per_hour'] = ok == [True, True, True, False] and lim.allow(3599) is False and lim.allow(3601) is True
    d = Detector(30)
    d.sample(0, up(100, 50, 7))
    d.quiet(30)
    res['quiet_backs_off'] = d.sample(85, up(100, 50, 7)) == 'ok' and d.sample(90, up(100, 50, 7)) == 'suspect' \
        and d.sample(95, up(101, 50, 7)) == 'ok' and d.hold == 30
    d.defer(125, 300)
    res['defer_holds_until_retry'] = d.sample(420, up(101, 50, 7)) == 'ok' and d.sample(425, up(101, 50, 7)) == 'suspect'
    for k, v in res.items():
        print('SELFTEST %s %s' % (k, 'PASS' if v else 'FAIL'))
    return 0 if all(res.values()) else 1


def main(argv):
    if argv[1:] == ['--self-test']:
        return self_test()
    if len(argv) != 2 or argv[1].startswith('-'):
        print('usage: rtl8168-rxwatch IFNAME | --self-test', file=sys.stderr)
        return 64
    env = lambda k, d: int(os.environ.get(k, d))   # noqa: E731
    watch(argv[1], System(), env('JNR_RXWATCH_INTERVAL', INTERVAL), env('JNR_RXWATCH_STALL', STALL),
          env('JNR_RXWATCH_MAX_PER_HOUR', MAX_PER_HOUR))
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
'''
RTL8168_RXWATCH_UNIT = b'''[Unit]
Description=Nano Reborn: RTL8168h RX-stall watch on %I (link reset and L3 reconnect, at most 3 per hour)
BindsTo=sys-subsystem-net-devices-%i.device
After=sys-subsystem-net-devices-%i.device
[Service]
Type=simple
ExecStart=/usr/lib/nano-reborn/rtl8168-rxwatch %I
Restart=on-failure
RestartSec=30
'''

# network and login services of the desktop
DESKTOP_NM_UNMANAGED = b'''# Nano Reborn (gnome): NetworkManager manages wired Ethernet (DHCP; "Wired connection 1" as stock JetPack had it),
# Wi-Fi and WWAN. Only USB device-mode (gadget) interfaces are left to systemd-networkd. This file sorts after
# 10-globally-managed-devices.conf (Ubuntu's unmanaged-all-but-Wi-Fi default and the netplan /run override), so its value wins.
[keyfile]
unmanaged-devices=interface-name:usb*;interface-name:rndis*;interface-name:l4tbr*
'''
DESKTOP_SSSD_CONDITIONS = ('ConditionPathExists=|/etc/sssd/sssd.conf', 'ConditionDirectoryNotEmpty=|/etc/sssd/conf.d/')
DESKTOP_SSSD_SOCKET_DROPIN = ('# Nano Reborn (gnome): start this SSSD responder socket only once SSSD is configured, with the same\n'
                              '# trigger conditions as sssd.service (BindsTo=sssd.service failed the job with result \'dependency\' otherwise)\n'
                              '[Unit]\n' + ''.join(c + '\n' for c in DESKTOP_SSSD_CONDITIONS)).encode()

# versions that pip and the release upgrader keep
PIP_CONSTRAINTS_PATH = '/etc/nano-reborn/pip-constraints.txt'
PIP_SITE_CONF_PATH = '/usr/pip.conf'
PIP_SITE_CONF = ('# Nano Reborn: the system Python keeps the edition\'s shipped wheels (torch, tensorrt, numpy, ...) at their\n'
                 '# exact versions. Virtual environments are not affected. One-off opt-out: PIP_CONSTRAINT=/dev/null pip install ...\n'
                 '[install]\nconstraint = %s\n' % PIP_CONSTRAINTS_PATH).encode()
RELEASE_UPGRADES_PATH = '/etc/update-manager/release-upgrades'
RELEASE_UPGRADES_STOCK_PROMPT = 'Prompt=lts'
RELEASE_UPGRADES_NEVER = ('# Nano Reborn: the edition (kernel, NVIDIA stack, wheels) is built for Ubuntu 24.04; a release upgrade\n'
                          '# would replace it. Updates within 24.04 (security updates) stay on.\nPrompt=never')


def pip_constraints(dists):
    """dists: {name: version} of every dist-info in the system site (/usr/local/lib/python3.12/dist-packages)."""
    head = ('# Nano Reborn: exact versions of the wheels shipped in /usr/local/lib/python3.12/dist-packages.\n'
            '# Used by the system pip (%s); venvs are not affected. One-off opt-out: PIP_CONSTRAINT=/dev/null\n' % PIP_SITE_CONF_PATH)
    return (head + ''.join('%s==%s\n' % (n, v) for n, v in sorted(dists.items(), key=lambda x: x[0].lower()))).encode()


def release_upgrades_never(stock):
    """The stock ubuntu-release-upgrader-core conffile with its one Prompt=lts line set to never (dpkg keeps it: confold)."""
    lines = stock.split('\n')
    if [l for l in lines if l.startswith('Prompt=')] != [RELEASE_UPGRADES_STOCK_PROMPT]:
        raise ValueError('RELEASE_UPGRADES_NOT_STOCK')
    return '\n'.join(RELEASE_UPGRADES_NEVER if l == RELEASE_UPGRADES_STOCK_PROMPT else l for l in lines)


DESKTOP_RTL8168_NM_DROPIN = b'''# Nano Reborn (gnome): NetworkManager configures the Ethernet link, so wait for it to be up, not for systemd-networkd
[Unit]
After=NetworkManager.service
[Service]
ExecStartPre=
ExecStartPre=-/bin/sh -c 'n=0; while [ "$$(cat /sys/class/net/%I/operstate 2>/dev/null)" != up ] && [ $$n -lt 30 ]; do sleep 1; n=$$((n+1)); done'
'''
DESKTOP_NETWORKD_REMOVE = ['/etc/netplan/10-lab-ethernet.yaml', '/etc/systemd/system/network-online.target.wants/systemd-networkd-wait-online.service']
DESKTOP_CLOUD_INIT_DISABLED = b'Nano Reborn: cloud-init is disabled (first boot, SSH host keys and networking are handled by the image)\n'

# the R32.7.6 power hinting daemon runs in a folder of its own, with only the R32 libraries
NVPHS_PREFIX = '/opt/nvidia-nvphs-r32'
NVPHSD_WRAPPER = ('''#!/bin/sh
# Nano Reborn: /usr/sbin/nvphsd, the stock name (nvphs.service ExecStart). Runs the stock R32.7.6 nvphsd of the
# private island %(p)s in an R32-only process: env -i, the private loader with --inhibit-cache, library path = the island
# lib directory, then the R32 driver bundle (libnvos). The island is in no ld.so.conf and no environment file.
I=%(p)s
G3=/opt/nvidia-gfx-r32/current
[ -d "$G3/lib" ] || { echo "nvphsd: the R32 driver bundle ($G3) is not installed" >&2; exit 69; }
exec env -i PATH=/usr/sbin:/usr/bin:/sbin:/bin LANG=C.UTF-8 \\
	/lib/ld-linux-aarch64.so.1 --inhibit-cache --library-path "$I/lib:$G3/lib" --argv0 nvphsd "$I/sbin/nvphsd" "$@"
''' % {'p': NVPHS_PREFIX}).encode()

# firmware updater
FWUPD_STOCK_CONF = b'[fwupd]\n# use `man 5 fwupd.conf` for documentation\n'


def fwupd_conf(plugins):
    """The image's fwupd.conf: the stock bytes, then the project comment and one DisabledPlugins line (';'-separated, sorted)."""
    if not plugins or sorted(plugins) != list(plugins) or any(not p or ';' in p or '-' in p for p in plugins):
        raise ValueError('FWUPD_DISABLED_PLUGINS')
    return FWUPD_STOCK_CONF + ('# Nano Reborn: plugins that watch drm_dp_aux_dev (Tegra DPAUX; fwupd stays enabled)\n'
                               'DisabledPlugins=%s\n' % ';'.join(plugins)).encode()


# USB device mode on the micro-USB port: network, serial console and a small read-only drive
USB_DM_SCRIPT_PATH = '/usr/lib/nano-reborn/usb-device-mode'
USB_DM_IMG_PATH = '/usr/lib/nano-reborn/usb-device-mode-readme.img'
USB_DM_UNIT = 'jnr-usb-device-mode.service'
USB_DM_UDC = '700d0000.usb'
USB_DM_SCRIPT = ('''#!/bin/sh
# Nano Reborn: USB device mode on the micro-USB port J28, the stock L4T nv-l4t-usb-device-mode gadget on the
# upstream tegra-xudc UDC (%(udc)s). usage: usb-device-mode start [--no-udc] | stop | status
#   start      configfs gadget l4t: RNDIS + ACM (ttyGS0) + read-only README drive + NCM, then bind it to the UDC
#   --no-udc   build the gadget without binding it (test mode; no UDC needed)
#   stop       unbind and remove the gadget
# Network (systemd-networkd): bridge l4tbr0 192.168.55.1/24, DHCP for the host at 192.168.55.100. Disable with
#   systemctl mask %(unit)s
set -eu
G=/sys/kernel/config/usb_gadget/l4t
IMG=%(img)s
UDC_NAMES="%(udc)s 700d0000.xudc"
log() { echo "jnr-usb-device-mode: $*"; }

serial() {
	for f in /proc/device-tree/serial-number /sys/devices/soc0/serial_number; do
		if [ -r "$f" ]; then
			s=$(tr -d '\\000' < "$f")
			if [ -n "$s" ]; then echo "$s"; return; fi
		fi
	done
	echo no-serial
}

# stock MAC scheme: md5 of the serial, locally administered unicast, low 2 bits = interface index
mac() {
	h=$(printf '%%s' "$SERIAL" | md5sum | cut -c1-12)
	b1=$(printf '%%02x' $(( (0x$(echo "$h" | cut -c1-2) & 0xfe) | 0x02 )))
	b6=$(printf '%%02x' $(( (0x$(echo "$h" | cut -c11-12) & 0xfc) | $1 )))
	echo "$b1:$(echo "$h" | cut -c3-4):$(echo "$h" | cut -c5-6):$(echo "$h" | cut -c7-8):$(echo "$h" | cut -c9-10):$b6"
}

find_udc() {
	i=0
	while [ $i -lt 60 ]; do
		for n in $UDC_NAMES; do
			if [ -e "/sys/class/udc/$n" ]; then echo "$n"; return 0; fi
		done
		i=$((i + 1))
		sleep 1
	done
	return 1
}

# The ACM port must be closed before acm.GS0 goes: u_serial's gserial_free_port waits for the last close of ttyGS0, so
# removing the function under the login getty blocks rmdir forever (D state). Stock nv-l4t-usb-device-mode-stop.sh
# stops serial-getty@ttyGS0 first; a ttyGS0 still held after 10 s keeps the gadget (logged, exit 1) instead of hanging.
release_tty() {
	[ -e /dev/ttyGS0 ] || return 0
	systemctl --no-block stop serial-getty@ttyGS0.service 2>/dev/null || true
	i=0
	while fuser -s /dev/ttyGS0 2>/dev/null; do
		if [ $i -ge 10 ]; then
			log "ttyGS0 still open after 10 s; gadget kept (close the port, then stop again)"
			return 1
		fi
		sleep 1; i=$((i + 1))
	done
}

stop() {
	[ -d "$G" ] || return 0
	release_tty || exit 1
	if [ -n "$(cat "$G/UDC" 2>/dev/null)" ]; then echo "" > "$G/UDC"; fi
	rm -f "$G/os_desc/c.1"
	for f in ncm.usb0 mass_storage.0 acm.GS0 rndis.usb0; do
		rm -f "$G/configs/c.1/$f"
	done
	[ -d "$G/configs/c.1/strings/0x409" ] && rmdir "$G/configs/c.1/strings/0x409"
	[ -d "$G/configs/c.1" ] && rmdir "$G/configs/c.1"
	for f in ncm.usb0 mass_storage.0 acm.GS0 rndis.usb0; do
		[ -d "$G/functions/$f" ] && rmdir "$G/functions/$f"
	done
	[ -d "$G/strings/0x409" ] && rmdir "$G/strings/0x409"
	rmdir "$G"
	log "gadget removed"
}

start() {
	bind=1
	[ "${1:-}" = "--no-udc" ] && bind=0
	modprobe libcomposite
	[ -d /sys/kernel/config/usb_gadget ] || { log "configfs usb_gadget missing"; exit 1; }
	[ -r "$IMG" ] || { log "README image $IMG missing"; exit 1; }
	udc=""
	if [ $bind -eq 1 ]; then
		udc=$(find_udc) || { log "no UDC ($UDC_NAMES) after 60 s"; exit 1; }
	fi
	stop
	SERIAL=$(serial)
	mkdir "$G"
	echo 0x0955 > "$G/idVendor"
	echo 0x7020 > "$G/idProduct"
	echo 0x0002 > "$G/bcdDevice"
	echo 0xEF > "$G/bDeviceClass"
	echo 0x02 > "$G/bDeviceSubClass"
	echo 0x01 > "$G/bDeviceProtocol"
	mkdir "$G/strings/0x409"
	echo "$SERIAL" > "$G/strings/0x409/serialnumber"
	echo "NVIDIA" > "$G/strings/0x409/manufacturer"
	echo "Linux for Tegra" > "$G/strings/0x409/product"
	c="$G/configs/c.1"
	mkdir "$c"
	f="$G/functions/rndis.usb0"
	mkdir "$f"
	mac 0 > "$f/host_addr"
	mac 1 > "$f/dev_addr"
	ln -s "$f" "$c"
	echo 1 > "$G/os_desc/use"
	echo 0xcd > "$G/os_desc/b_vendor_code"
	echo MSFT100 > "$G/os_desc/qw_sign"
	echo RNDIS > "$f/os_desc/interface.rndis/compatible_id"
	echo 5162001 > "$f/os_desc/interface.rndis/sub_compatible_id"
	ln -s "$c" "$G/os_desc"
	f="$G/functions/acm.GS0"
	mkdir "$f"
	ln -s "$f" "$c"
	f="$G/functions/mass_storage.0"
	mkdir "$f"
	echo 1 > "$f/lun.0/ro"
	echo "$IMG" > "$f/lun.0/file"
	ln -s "$f" "$c"
	f="$G/functions/ncm.usb0"
	mkdir "$f"
	mac 2 > "$f/host_addr"
	mac 3 > "$f/dev_addr"
	ln -s "$f" "$c"
	mkdir "$c/strings/0x409"
	echo "RNDIS+ACM+UMS+NCM" > "$c/strings/0x409/configuration"
	if [ $bind -eq 0 ]; then
		log "gadget built, not bound (--no-udc)"
		return 0
	fi
	echo "$udc" > "$G/UDC"
	log "bound to $udc: rndis $(cat "$G/functions/rndis.usb0/ifname") ncm $(cat "$G/functions/ncm.usb0/ifname") (bridge l4tbr0 192.168.55.1), ttyGS0, README drive"
}

case "${1:-}" in
	start) shift; start "$@" ;;
	stop) stop ;;
	status) if [ -d "$G" ]; then echo "gadget l4t: UDC=$(cat "$G/UDC") config=$(cat "$G/configs/c.1/strings/0x409/configuration")"; else echo "gadget l4t: absent"; exit 3; fi ;;
	*) echo "usage: $0 start [--no-udc] | stop | status" >&2; exit 64 ;;
esac
''' % {'udc': USB_DM_UDC, 'unit': USB_DM_UNIT, 'img': USB_DM_IMG_PATH}).encode()
# The unit belongs in /usr/lib/systemd/system: "systemctl mask" refuses a unit whose file is in /etc/systemd/system.
USB_DM_UNIT_TEXT = ('''[Unit]
Description=Nano Reborn: USB device mode on micro-USB J28 (network 192.168.55.1, serial ttyGS0, README drive)
Documentation=file:%(script)s
After=sys-kernel-config.mount systemd-modules-load.service
Wants=sys-kernel-config.mount
[Service]
Type=oneshot
RemainAfterExit=yes
TimeoutStartSec=120
ExecStart=%(script)s start
ExecStop=%(script)s stop
''' % {'script': USB_DM_SCRIPT_PATH}).encode()
USB_DM_UDEV = ('''# Nano Reborn: USB device mode (stock nv-l4t-usb-device-mode): start the gadget when the J28 UDC registers,
# and a login on the gadget's ACM port ttyGS0 (stock: getty.target.wants/serial-getty@ttyGS0.service)
SUBSYSTEM=="udc", KERNEL=="%(udc)s", ACTION=="add", TAG+="systemd", ENV{SYSTEMD_WANTS}+="%(unit)s"
SUBSYSTEM=="tty", KERNEL=="ttyGS0", ACTION=="add", TAG+="systemd", ENV{SYSTEMD_WANTS}+="serial-getty@ttyGS0.service"
''' % {'udc': USB_DM_UDC, 'unit': USB_DM_UNIT}).encode()
USB_DM_NETWORKD = {
    '/etc/systemd/network/40-jnr-l4tbr0.netdev': b'''# Nano Reborn: USB device-mode bridge (stock l4tbr0); its ports are the gadget's RNDIS and NCM links
[NetDev]
Name=l4tbr0
Kind=bridge
''',
    '/etc/systemd/network/40-jnr-l4tbr0.network': b'''# Nano Reborn: USB device mode network (stock: 192.168.55.1/24 + fe80::1, DHCP 192.168.55.100 only, 15 s lease).
# No router/DNS option and no default route over USB; never required for network-online.
[Match]
Name=l4tbr0
[Link]
RequiredForOnline=no
[Network]
Address=192.168.55.1/24
Address=fe80::1/64
ConfigureWithoutCarrier=yes
IPv6AcceptRA=no
DHCPServer=yes
[DHCPServer]
PoolOffset=100
PoolSize=1
DefaultLeaseTimeSec=15
MaxLeaseTimeSec=15
EmitDNS=no
EmitNTP=no
EmitSIP=no
EmitRouter=no
EmitTimezone=no
''',
    '/etc/systemd/network/40-jnr-usb-gadget.network': b'''# Nano Reborn: the USB gadget's network functions (u_ether, driver g_ether: RNDIS and NCM) join bridge l4tbr0
[Match]
Driver=g_ether
[Link]
RequiredForOnline=no
[Network]
Bridge=l4tbr0
LinkLocalAddressing=no
IPv6AcceptRA=no
''',
}
USB_DM_README = {
    'full': 'Nano Reborn - Full edition',
    'modern': 'Nano Reborn - Modern edition',
}
USB_DM_STACK = {
    'full': 'CUDA 11.8, cuDNN 8.6.0, TensorRT 8.5.2, PyTorch 2.7.1 (NVIDIA R36.4.4 driver)',
    'modern': 'CUDA 12.9, cuDNN 9.10.2, PyTorch 2.14.1, no TensorRT (NVIDIA R36.4.4 driver)',
}


def usb_dm_readme(edition, build_id):
    """README.TXT of the USB device-mode drive (CRLF, ASCII)."""
    t = '''%(title)s
%(rule)s

This read-only drive is provided by your Jetson Nano over its micro-USB port (J28),
as on stock JetPack. The same USB connection also provides:

1. Network
   The Nano is 192.168.55.1. Your computer gets 192.168.55.100 automatically (DHCP).
   Windows shows a "Remote NDIS Compatible Device" (or "UsbNcm Host Device") network
   adapter, Linux a usb0/enx... interface, macOS a "Linux for Tegra" adapter (NCM).
   Log in with:   ssh <your user name>@192.168.55.1
   The USB network carries no default route and no DNS: your computer keeps using its
   own network for the Internet, and the Nano keeps its Ethernet/Wi-Fi settings.

2. Serial console
   Windows shows a "USB Serial Device (COMn)", Linux /dev/ttyACM0, macOS
   /dev/cu.usbmodem*. Open it with any terminal program (PuTTY, screen, minicom);
   the speed setting does not matter. You get a login prompt. On the first boot without
   a display it shows the system setup instead: press Enter to start it.

The account is the one you created at first boot.

3. More texts on this drive
   USB-DEV.TXT   this connection in detail: Linux, Windows, macOS
   WIFI.TXT      connect the Nano to Wi-Fi
   REMOTE.TXT    use the desktop of the Nano from another computer
   DOCS.TXT      where to find more documents and web pages

Edition:   %(edition)s (build %(bid)s)
Software:  Ubuntu 24.04 LTS, maintained Linux kernel, %(stack)s

To turn USB device mode off on the Nano:
   sudo systemctl mask --now jnr-usb-device-mode.service
''' % {'title': USB_DM_README[edition], 'rule': '=' * len(USB_DM_README[edition]), 'edition': edition, 'bid': build_id, 'stack': USB_DM_STACK[edition]}
    return t.replace('\n', '\r\n').encode('ascii')


def _dos_datetime(epoch):
    import time as _t
    tm = _t.gmtime(epoch)
    return ((tm.tm_hour << 11) | (tm.tm_min << 5) | (tm.tm_sec // 2), ((tm.tm_year - 1980) << 9) | (tm.tm_mon << 5) | tm.tm_mday)


def fat16_image(files, label, volume_id, epoch):
    """Deterministic 16 MiB FAT16 volume with the stock L4T-README geometry (512 B sectors, 4 per cluster, 1 reserved, 2 FATs
    of 32 sectors, 512 root entries, 32768 sectors, media 0xF8). files: [(8.3 NAME.EXT, bytes)] in the root directory, read-only
    attribute, contiguous clusters, every timestamp = epoch (UTC)."""
    import struct as _s
    BPS, SPC, RES, NFATS, ROOTENT, TOTAL, SPF = 512, 4, 1, 2, 512, 32768, 32
    root_sec = ROOTENT * 32 // BPS
    data_sec = RES + NFATS * SPF + root_sec
    nclusters = (TOTAL - data_sec) // SPC
    assert 4085 <= nclusters < 65525 and (nclusters + 2) * 2 <= SPF * BPS
    lab = label.upper().encode('ascii')
    if len(lab) > 11 or len(files) > ROOTENT - 1:
        raise ValueError('FAT16_LABEL_OR_ENTRIES')
    lab = lab.ljust(11)
    img = bytearray(TOTAL * BPS)
    bs = bytearray(BPS)
    bs[0:3] = b'\xeb\x3c\x90'
    bs[3:11] = b'JNR     '
    _s.pack_into('<HBHBHHBHHHII', bs, 11, BPS, SPC, RES, NFATS, ROOTENT, TOTAL, 0xF8, SPF, 32, 64, 0, 0)
    _s.pack_into('<BBBI', bs, 36, 0x80, 0, 0x29, volume_id)
    bs[43:54] = lab
    bs[54:62] = b'FAT16   '
    bs[510:512] = b'\x55\xaa'
    img[0:BPS] = bs
    fat = bytearray(SPF * BPS)
    _s.pack_into('<HH', fat, 0, 0xFFF8, 0xFFFF)
    t, d = _dos_datetime(epoch)
    root = bytearray(root_sec * BPS)
    root[0:32] = lab + bytes([0x08]) + bytes(10) + _s.pack('<HHHI', t, d, 0, 0)
    cl = 2
    cbytes = SPC * BPS
    for i, (name, body) in enumerate(files, 1):
        base, _, ext = name.upper().partition('.')
        if not (1 <= len(base) <= 8 and len(ext) <= 3 and all(c.isalnum() or c in '_-' for c in base + ext)):
            raise ValueError('FAT16_NAME:' + name)
        n = (len(body) + cbytes - 1) // cbytes
        if cl + n > nclusters + 2:
            raise ValueError('FAT16_FULL')
        first = cl if n else 0
        for k in range(n):
            _s.pack_into('<H', fat, (cl + k) * 2, (cl + k + 1) if k < n - 1 else 0xFFFF)
        off = (data_sec + (cl - 2) * SPC) * BPS
        img[off:off + len(body)] = body
        cl += n
        ent = base.encode().ljust(8) + ext.encode().ljust(3) + bytes([0x21, 0, 0]) + _s.pack('<HHHHHHHI', t, d, d, 0, t, d, first, len(body))
        root[i * 32:i * 32 + 32] = ent
    for k in range(NFATS):
        o = (RES + k * SPF) * BPS
        img[o:o + len(fat)] = fat
    o = (RES + NFATS * SPF) * BPS
    img[o:o + len(root)] = root
    return bytes(img)


# the texts of the L4T-README folder that are also on the drive: 8.3 name, file
USB_DM_TEXTS = [('USB-DEV.TXT', 'README-usb-dev-mode.txt'), ('WIFI.TXT', 'README-wifi.txt'),
                ('REMOTE.TXT', 'README-remote-desktop.txt'), ('DOCS.TXT', 'README-documents.txt')]
USB_DM_TEXT_DIR = 'examples/jetson_desktop/payload/usr/share/doc/nano-reborn/L4T-README'


def usb_dm_image(edition, build_id, epoch, text_dir):
    """The README drive: README.TXT (edition wording) and the README files of text_dir with CRLF line ends, label
    L4T-README as stock, volume id from the build id."""
    import hashlib
    from pathlib import Path
    vid = int(hashlib.sha256(('jnr-usb-readme:%s:%s' % (edition, build_id)).encode()).hexdigest()[:8], 16)
    texts = [(name, Path(text_dir, f).read_text(encoding='ascii').replace('\n', '\r\n').encode()) for name, f in USB_DM_TEXTS]
    return fat16_image([('README.TXT', usb_dm_readme(edition, build_id))] + texts, 'L4T-README', vid, epoch)


# files that no package owns, with their SHA-256: verify-protected compares them on the board
PROTECTED_LIST_PATH = '/etc/nano-reborn/protected-files.tsv'
PACKAGES_AT_BUILD_PATH = '/etc/nano-reborn/packages-at-build.txt'
PROTECTED_PREFIXES = ('/opt/', '/boot/', '/usr/lib/modules/', '/usr/lib/firmware/', '/usr/local/cuda', '/usr/local/lib/python3.12/dist-packages/',
                      '/usr/lib/nano-reborn/', '/etc/nano-reborn/', '/etc/systemd/system/', '/usr/lib/systemd/system/jnr-usb-device-mode.service', '/etc/systemd/system.conf.d/',
                      '/etc/systemd/user.conf.d/', '/etc/udev/rules.d/', '/etc/modprobe.d/', '/etc/modules-load.d/', '/etc/ld.so.conf.d/',
                      '/etc/apt/preferences.d/', '/etc/dpkg/dpkg.cfg.d/', '/usr/pip.conf', '/usr/lib/systemd/system-shutdown/')
PROTECTED_LINKS_EXCLUDED_UNDER = ('/etc/systemd/system/',)


def dpkg_owned(lists):
    """Paths named by dpkg .list files (merged /usr: /lib, /bin, /sbin entries are the /usr paths the image rows carry)."""
    own = set()
    for text in lists:
        for q in text.splitlines():
            if q.startswith(('/lib/', '/bin/', '/sbin/', '/lib64/')):
                q = '/usr' + q
            own.add(q)
    return own


def protected_entries(rows, owned):
    """[(kind, path, sha256 | link target)] of the protected set from the image rows (files.json form)."""
    out = []
    for p, r in sorted(rows.items()):
        if p in (PROTECTED_LIST_PATH, PACKAGES_AT_BUILD_PATH) or p in owned or not (p == '/usr/pip.conf' or p.startswith(PROTECTED_PREFIXES)):
            continue
        if r.get('type') == 'file':
            if r['sha256'] == 'SECRET_OMITTED':
                raise ValueError('PROTECTED_SECRET:' + p)
            out.append(('file', p, r['sha256']))
        elif r.get('type') == 'link' and not p.startswith(PROTECTED_LINKS_EXCLUDED_UNDER):
            out.append(('link', p, r['target']))
    return out


def protected_tsv(entries):
    if any('\t' in p or '\n' in p or '\t' in v or '\n' in v for k, p, v in entries):
        raise ValueError('PROTECTED_PATH_CHARS')
    return ''.join('%s\t%s\t%s\n' % e for e in entries).encode()


VERIFY_PROTECTED_PY = r'''#!/usr/bin/python3
"""Nano Reborn: verify the edition's protected files and record Ubuntu package drift.

  verify-protected [--root DIR]

Protected (FAIL on any mismatch): every file and link in /etc/nano-reborn/protected-files.tsv -- files of the image that no
Ubuntu package owns: /opt NVIDIA bundles, /boot kernel/DTB/extlinux, kernel modules and image firmware, the CUDA toolkit, the
capped Python wheels, the edition's units and configuration. Ubuntu packages may be updated by normal (unattended) security
updates: their version changes against /etc/nano-reborn/packages-at-build.txt are printed as DRIFT lines, never a failure.
Exit 0 when every protected entry matches, 1 otherwise, 2 when the lists are unreadable."""
import hashlib, os, subprocess, sys

root = '/'
if '--root' in sys.argv:
    root = sys.argv[sys.argv.index('--root') + 1]
R = lambda p: os.path.join(root, p.lstrip('/'))
try:
    rows = [l.rstrip('\n').split('\t') for l in open(R('/etc/nano-reborn/protected-files.tsv'), encoding='utf-8')]
    built = dict(l.strip().split('=', 1) for l in open(R('/etc/nano-reborn/packages-at-build.txt')) if '=' in l)
except OSError as e:
    print('verify-protected: %s' % e, file=sys.stderr)
    sys.exit(2)
bad = 0
for kind, path, want in rows:
    try:
        if kind == 'file':
            if os.path.islink(R(path)):
                raise OSError('is a link')
            h = hashlib.sha256()
            with open(R(path), 'rb') as f:
                for b in iter(lambda: f.read(1 << 20), b''):
                    h.update(b)
            ok = h.hexdigest() == want
        else:
            ok = os.readlink(R(path)) == want
    except OSError as e:
        ok = False
    if not ok:
        bad += 1
        print('MISMATCH %s %s' % (kind, path))
q = subprocess.run(['dpkg-query', '--admindir=' + R('/var/lib/dpkg'), '-W', '-f', '${Package}=${Version} ${db:Status-Abbrev}\n'],
                   capture_output=True, text=True)
now = {l.split('=', 1)[0]: l.split('=', 1)[1].split(' ')[0] for l in q.stdout.splitlines() if l.endswith(' ii ') and '=' in l}
changed = sorted(p for p in built if p in now and now[p] != built[p])
for p in changed:
    print('DRIFT package %s %s -> %s' % (p, built[p], now[p]))
added = sorted(set(now) - set(built))
removed = sorted(set(built) - set(now))
print('protected: entries=%d mismatches=%d' % (len(rows), bad))
print('drift (recorded, not a failure): changed=%d added=%d removed=%d' % (len(changed), len(added), len(removed)))
sys.exit(1 if bad else 0)
'''


def packages_at_build(status_text, paragraphs):
    return ''.join('%s=%s\n' % (x['Package'], x['Version']) for x in sorted(paragraphs(status_text), key=lambda x: x['Package'])
                   if x.get('Status') == 'install ok installed').encode()


# sound: HDMI/DisplayPort is the default output
WP_APE_PRIORITY = 100
WP_APE_NODE_GLOB = 'alsa_output.platform-sound.*'
WP_APE_CARD_NAME = 'NVIDIA Jetson Nano APE'
WP_APE_RULE = ('''-- Nano Reborn: the HDMI/DP sink, not the Jetson APE card, is the default sound output.
--
-- The APE playback node (alsa_output.platform-sound.stereo-fallback, APE PCM device 0 = ADMAIF1) has no
-- route to a clocked I2S/DAI by default, so sound sent to it is never heard. WirePlumber 0.4 ranks
-- it 1000 (ALSA device 0) above the HDA HDMI/DP sink (device 3: 696). This rule lowers only the APE
-- playback nodes to %d, so the HDMI/DP sink is the default whenever a monitor with audio is
-- connected; without one the APE sink stays the default. The APE sink is still listed and can be
-- chosen in Settings > Sound or with `wpctl set-default <id>`. Direct ALSA access to the APE card is unchanged.
-- Delete this file to restore the stock WirePlumber priorities.
table.insert(alsa_monitor.rules, {
  matches = {
    {
      { "node.name", "matches", "%s" },
    },
    {
      { "alsa.card_name", "equals", "%s" },
      { "media.class", "equals", "Audio/Sink" },
    },
  },
  apply_properties = {
    ["priority.driver"] = %d,
    ["priority.session"] = %d,
  },
})
''' % (WP_APE_PRIORITY, WP_APE_NODE_GLOB, WP_APE_CARD_NAME, WP_APE_PRIORITY, WP_APE_PRIORITY)).encode()


EDITIONS = ('full', 'modern')


def edition_row(row, edition):
    """A row of manifests/image-setup.json as `edition` installs it: edition_override replaces the keys it names."""
    if edition not in EDITIONS:
        raise ValueError('no edition %r' % edition)
    over = row.get('edition_override') or {}
    if set(over) - set(EDITIONS):
        raise ValueError('edition_override names %s' % sorted(over))
    return dict({k: v for k, v in row.items() if k != 'edition_override'}, **over.get(edition, {}))
