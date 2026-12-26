# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Nano Reborn contributors
"""The two kernels: images, device trees, modules, header trees, first-stage archive and start menu."""
import gzip
import os
import shutil
import struct
import subprocess
from pathlib import Path

from . import texts
from .common import BuildError, TREE

ENV = str(TREE / 'tools/with-env')
JPEG_NODE = '/host1x@50000000/nvjpg@54380000'
DTB = 'tegra210-p3450-0000-nvgpu%s.dtb'
# version -> folder below /boot/nano-reborn, start menu label, device tree of that entry, JPEG engine on or off.
# The engine stays off where the kernel lacks the patch that keeps it away from other programs.
# Both entries use the -argus tree: it describes the CSI cameras to NVIDIA's camera daemon, whose unit starts only with it.
# The tree without it is installed beside it for a start without the daemon.
# trees: the device trees to install. -argus-oc1 also has over-current alarm 1, which only later modules have
# (kernel patch 0206, not in v97); examples/oc1_select chooses it on the board.
KERNELS = [
    {'version': 'v116.9', 'name': 'v1169-jnr116', 'label': 'jnr-v1169', 'dtb': DTB % '-argus', 'jpeg': True,
     'trees': ['-argus', '-argus-oc1', '']},
    {'version': 'v97', 'name': 'v97-jnr97', 'label': 'jnr-v97', 'dtb': DTB % '-argus', 'jpeg': False,
     'trees': ['-argus', '']},
]


def release(folder):
    """The release name of a kernel build (scripts/build-release-kernel.sh)."""
    names = sorted(p.name for p in (Path(folder) / 'install/lib/modules').iterdir())
    if len(names) != 1:
        raise BuildError('%s/install/lib/modules has %d kernels' % (folder, len(names)))
    return names[0]


def _fdt(tool, *args):
    return subprocess.run([ENV, tool] + [str(a) for a in args], check=True, capture_output=True, text=True).stdout.strip()


def install(root, kernels, work, edition, title, build_id, partuuid, xusb):
    """Copy both kernels into ROOT and write the start menu. XUSB: bytes of the USB controller firmware."""
    menu = []
    for k in KERNELS:
        src = Path(kernels) / k['version']
        rel = release(src)
        boot = '/boot/nano-reborn/' + k['name']
        root.source = 'kernel %s' % k['version']
        root.copy(boot + '/Image', src / 'install/boot/Image', 0o644)
        for suffix in k['trees']:
            name = DTB % suffix
            dtb = work / (k['version'] + '-' + name)
            shutil.copyfile(src / 'install/boot/dtb/nvidia' / name, dtb)
            want = 'okay' if k['jpeg'] else 'disabled'
            if _fdt('fdtget', dtb, JPEG_NODE, 'status') != want:
                if k['jpeg']:
                    raise BuildError('%s: the JPEG engine is off in %s' % (k['version'], name))
                _fdt('fdtput', '-t', 's', dtb, JPEG_NODE, 'status', want)
            root.copy('%s/%s' % (boot, name), dtb, 0o644)
        mods = '/usr/lib/modules/' + rel
        root.copy_tree(mods, src / 'install/lib/modules' / rel, lambda r: r in ('build', 'source'))
        root.copy(mods + '/updates/nvgpu.ko', src / 'nvgpu.ko', 0o644)
        menu.append(dict(k, release=rel))
    root.source = 'xusb.bin of nvidia-l4t-xusb-firmware 32.7.6 in a cpio archive'
    root.put('/boot/nano-reborn/initrd-xusb-fw.img', initrd({'lib/firmware/nvidia/tegra210/xusb.bin': xusb}))
    root.source = 'scripts/image/texts.py:extlinux'
    root.put('/boot/extlinux/extlinux.conf', texts.extlinux(edition, title, build_id, partuuid, menu))
    return [k['release'] for k in menu]


def initrd(files):
    """A gzip-packed cpio archive (newc) of FILES {path: bytes}: the USB firmware has to be there before the root."""
    names = {}
    for path, data in files.items():
        parts = path.split('/')
        for i in range(1, len(parts)):
            names['/'.join(parts[:i])] = (0o040755, b'')
        names[path] = (0o100644, data)
    out, ino = b'', 0
    for name, (mode, data) in sorted(names.items()) + [('TRAILER!!!', (0, b''))]:
        ino += 1
        n = name.encode() + b'\0'
        nlink = 2 if mode & 0o040000 and not mode & 0o100000 else 1
        ino = ino if data or mode else 0
        head = b'070701' + b''.join(b'%08X' % v for v in (ino, mode, 0, 0, nlink, 0, len(data), 0, 0, 0, 0, len(n), 0))
        for piece in (head + n, data):
            out += piece + b'\0' * (-len(piece) % 4)
    out += b'\0' * (-len(out) % 512)
    return gzip.compress(out, 9, mtime=0)


def policy(root, spec):
    """The module options of kernel/module-updates/policy-4."""
    root.source = 'kernel/module-updates/policy-4/spec.json'
    for f in spec['files']:
        root.put(f['path'], f['content'], 0o644)


def headers(root, kernels, work):
    """The header trees for building modules on the board, made by the kernel's own scripts/package/install-extmod-build.
    Its small helper programs are compiled for arm64 against the C library of ROOT. The kernel build folder is not
    changed: the step writes into an overlay in a namespace of its own."""
    for k in KERNELS:
        src = (Path(kernels) / k['version']).resolve()
        rel = release(src)
        scratch = work / ('headers-' + k['version'])
        dest = scratch / 'tree'
        for d in ('upper', 'work', 'tree'):
            (scratch / d).mkdir(parents=True)
        lib = root.path / 'usr/lib/aarch64-linux-gnu'
        cc = 'aarch64-linux-gnu-gcc --sysroot=%s -B%s -L%s' % (root.path, lib, lib)
        script = ('set -e; mount -t overlay overlay -o "userxattr,lowerdir=$1,upperdir=$2/upper,workdir=$2/work" "$1"; '
                  'cd "$1"; shift 2; exec "$@"')
        make = [ENV, 'make', '-C', str(src / 'linux-7.2.8'), 'O=' + str(src / 'build'), 'ARCH=arm64', 'RUSTC=false',
                'CROSS_COMPILE=aarch64-linux-gnu-', 'srctree.nvidia=%s/kernel/nvidia' % src, 'CC=' + cc, 'run-command',
                'KBUILD_RUN_COMMAND=$(srctree)/scripts/package/install-extmod-build %s' % dest]
        log = work / ('headers-%s.log' % k['version'])
        env = dict(os.environ, KBUILD_BUILD_USER='root', KBUILD_BUILD_HOST='nrhost')
        with open(log, 'wb') as f:
            r = subprocess.run(['unshare', '--user', '--map-root-user', '--mount', 'sh', '-c', script, 'headers', str(src),
                                str(scratch)] + make, stdout=f, stderr=subprocess.STDOUT, env=env)
        if r.returncode:
            raise BuildError('kernel headers of %s failed, see %s' % (k['version'], log))
        shutil.copyfile(src / 'build/.config', dest / '.config')
        for p in dest.rglob('*.s'):              # the compiler writes its command line into these files
            text = p.read_text()
            for folder, name in ((root.path, ''), (src, '/usr/src/nano-reborn-kernel'), (TREE, '/usr/src/nano-reborn')):
                text = text.replace(str(folder), name)
            p.write_text(text)
        if (dest / 'include/config/kernel.release').read_text().strip() != rel:
            raise BuildError('kernel headers of %s name another release' % k['version'])
        foreign = [p for p in dest.rglob('*') if p.is_file() and not p.is_symlink() and machine(p) not in (None, 183)]
        if foreign:
            raise BuildError('kernel headers hold programs for another machine: %s' % foreign[:5])
        root.source = 'kernel %s, scripts/package/install-extmod-build' % k['version']
        root.copy_tree('/usr/src/linux-headers-' + rel, dest)
        root.link('/usr/lib/modules/%s/build' % rel, '/usr/src/linux-headers-' + rel)
        subprocess.run(['unshare', '--user', '--map-root-user', 'rm', '-rf', str(scratch)], check=True)


def machine(path):
    """The machine number of a program this build compiled, None for other files."""
    with open(path, 'rb') as f:
        head = f.read(20)
    return struct.unpack_from('<H', head, 18)[0] if head[:4] == b'\x7fELF' and len(head) == 20 else None
