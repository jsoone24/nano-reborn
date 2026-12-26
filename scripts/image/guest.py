# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Nano Reborn contributors
"""Run arm64 programs inside an image root without root rights.

The commands run in a user namespace of their own (unshare), where the kernel lets a normal user mount, chroot and
register QEMU for arm64 programs. That needs Linux 6.7 or newer and permission to make user namespaces; Ubuntu 24.04
restricts them with AppArmor (sysctl kernel.apparmor_restrict_unprivileged_userns). owner_shim.c records file owners.
"""
import os
import shlex
import subprocess
from pathlib import Path

TREE = Path(__file__).resolve().parents[2]
SHIM_SOURCE = Path(__file__).with_name('owner_shim.c')
SHIM_IN_ROOT = '/usr/lib/jnr-build/owner.so'
PRELOAD = '/etc/ld.so.preload'
QEMU = TREE / '.local/toolchain/usr/bin/qemu-aarch64-static'

# arm64 ELF header, as in Debian's qemu-user-static
MAGIC = r'\x7fELF\x02\x01\x01\x00\x00\x00\x00\x00\x00\x00\x00\x00\x02\x00\xb7\x00'
MASK = r'\xff\xff\xff\xff\xff\xff\xff\x00\xff\xff\xff\xff\xff\xff\xff\xff\xfe\xff\xff\xff'

SETUP = r'''set -e
R=$1; Q=$2; shift 2
mount --bind "$R" "$R"
mount -t proc proc "$R/proc"
mount -t binfmt_misc none "$R/proc/sys/fs/binfmt_misc"
printf '%s' ':jnr-arm64:M::@MAGIC@:@MASK@:'"$Q"':F' > "$R/proc/sys/fs/binfmt_misc/register"
mount -t tmpfs -o mode=0755 tmpfs "$R/dev"
for n in null zero full random urandom tty; do : > "$R/dev/$n"; mount --bind "/dev/$n" "$R/dev/$n"; done
mkdir "$R/dev/shm" "$R/dev/pts"; chmod 1777 "$R/dev/shm"
ln -s /proc/self/fd "$R/dev/fd"; ln -s /proc/self/fd/0 "$R/dev/stdin"
ln -s /proc/self/fd/1 "$R/dev/stdout"; ln -s /proc/self/fd/2 "$R/dev/stderr"
mount -t tmpfs -o mode=0755 tmpfs "$R/run"
mount -t tmpfs -o mode=1777 tmpfs "$R/tmp"
mkdir "$R/run/lock"
while [ "$1" != -- ]; do
    if [ -d "$1" ]; then mkdir -p "$R$2"; elif [ ! -e "$R$2" ]; then : > "$R$2"; fi
    mount --bind "$1" "$R$2"
    shift 2
done
shift
exec chroot "$R" "$@"
'''.replace('@MAGIC@', MAGIC).replace('@MASK@', MASK)


class GuestError(RuntimeError):
    pass


def build_shim(out, for_mke2fs=False):
    """Compile owner_shim.c: for the arm64 root, or for the host's mke2fs."""
    if for_mke2fs:
        cmd = ['gcc', '-DFOR_MKE2FS']
    else:
        # no C library to link against is needed: every program of the root brings its own
        cmd = [str(TREE / 'tools/with-env'), 'aarch64-linux-gnu-gcc', '-nostdlib', '-mno-outline-atomics']
    cmd += ['-O2', '-Wall', '-Wextra', '-Wno-nonnull-compare', '-shared', '-fPIC', '-o', str(out), str(SHIM_SOURCE)]
    subprocess.run(cmd, check=True)
    return out


def check_host():
    """Fail early, with the reason, when this machine cannot run the guest."""
    if not QEMU.is_file():
        raise GuestError('%s is missing: run python3 scripts/bootstrap-user-tools.py (docs/BUILD.md section 1)' % QEMU)
    r = subprocess.run(['unshare', '--user', '--map-root-user', '--mount', '--pid', '--fork', 'sh', '-c',
                        'mount -t binfmt_misc none /proc/sys/fs/binfmt_misc && test -w /proc/sys/fs/binfmt_misc/register'],
                       capture_output=True, text=True)
    if r.returncode:
        raise GuestError('cannot register QEMU in a user namespace (%s). This needs Linux 6.7 or newer; on Ubuntu 24.04 '
                         'also: sudo sysctl kernel.apparmor_restrict_unprivileged_userns=0' % r.stderr.strip())


class Guest:
    """Programs of the image root ROOT, run as its root user."""

    def __init__(self, root, epoch, log=None):
        self.root, self.epoch, self.log = Path(root), epoch, log

    def __enter__(self):
        lib = self.root / SHIM_IN_ROOT.lstrip('/')
        lib.parent.mkdir(parents=True, exist_ok=True)
        build_shim(lib)
        (self.root / PRELOAD.lstrip('/')).write_text(SHIM_IN_ROOT + '\n')
        return self

    def __exit__(self, *exc):
        (self.root / PRELOAD.lstrip('/')).unlink(missing_ok=True)
        lib = self.root / SHIM_IN_ROOT.lstrip('/')
        lib.unlink(missing_ok=True)
        lib.parent.rmdir()

    def run(self, args, binds=(), check=True, env=None, capture=False):
        """Run ARGS in the root. BINDS: (host path, path in the root) pairs that are visible during the run."""
        cmd = ['unshare', '--user', '--map-root-user', '--mount', '--pid', '--fork', '--kill-child', '--ipc', '--uts', '--net',
               'sh', '-c', SETUP, 'guest', str(self.root), str(QEMU)]
        for host, inside in binds:
            cmd += [str(host), inside]
        cmd += ['--', '/usr/bin/env', '-i', 'PATH=/usr/sbin:/usr/bin:/sbin:/bin', 'HOME=/root', 'LANG=C.UTF-8',
                'LC_ALL=C.UTF-8', 'TZ=UTC', 'DEBIAN_FRONTEND=noninteractive', 'SOURCE_DATE_EPOCH=%d' % self.epoch,
                'PYTHONHASHSEED=0']
        cmd += ['%s=%s' % kv for kv in sorted((env or {}).items())] + [str(a) for a in args]
        print('+ [image]', shlex.join(str(a) for a in args)[:300], flush=True)
        if capture:
            r = subprocess.run(cmd, capture_output=True, text=True, stdin=subprocess.DEVNULL)
            out = r.stdout + r.stderr
        else:
            with open(self.log or os.devnull, 'ab') as f:
                r = subprocess.run(cmd, stdout=f, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
            out = ''
        if check and r.returncode:
            raise GuestError('%s failed with exit code %d%s' % (args[0], r.returncode,
                             ':\n' + out[-3000:] if capture else ', see %s' % self.log))
        return r
