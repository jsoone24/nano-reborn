#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Nano Reborn contributors
"""Make the input folder of scripts/build-release-kernel.sh from this repository and the public downloads.

  kernel_sources.py OUT

OUT must not exist. Run scripts/fetch-sources.py and scripts/prepare-sources.py first. OUT gets the parts of the source
archive beside a published image that the kernel build reads:

  linux/linux-7.2.8.tar.xz                    the kernel.org archive (hard link or copy, SHA-256 checked)
  linux/series-KERNEL, linux/patches/         the patches of each kernel in order
  linux/fragments-KERNEL, linux/config/       its configuration fragments in order, applied to defconfig
  linux/chain-KERNEL.json                     patches and fragments step by step
  nvidia-kernel-r32/nvmap-staged.tar.xz       NVIDIA's nvmap of R32.7.6 with our patches, built into the kernel
  nvidia-kernel-r32/series-*, patches/        the patches of nvmap and nvgpu

manifests/kernel-jnr116-build-chain.json names every patch and fragment with its SHA-256. The published archive also holds
the complete configuration of each kernel; build-release-kernel.sh makes it from the fragments when it is not there.
scripts/public_edition/source_archive.py uses the functions of this file.
"""
import argparse
import hashlib
import io
import json
import lzma
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE_DATE_EPOCH = 1796083200          # 2026-12-01T00:00:00Z: mtime of every file and tar member this script writes
XZ_PRESET = 6
KERNEL_CHAIN = 'manifests/kernel-jnr116-build-chain.json'
KERNELS = {
    'v116.9': {'release': '7.2.8-jnr116', 'boot_label': 'jnr-v1169', 'headers_deb': 'linux-headers-7.2.8-jnr1169'},
    'v97': {'release': '7.2.8-jnr97', 'boot_label': 'jnr-v97', 'headers_deb': 'linux-headers-7.2.8-jnr97'},
}
LINUX_TARBALL = 'linux-7.2.8.tar.xz'
KERNEL_SRC = 'third_party/sources/nvidia-r32.7.6/Linux_for_Tegra/source/public/kernel_src.tbz2'
NVMAP_DIR = 'kernel/nvidia/drivers/video/tegra/nvmap/'
# the objects of nvmap that are built into the kernels
NVMAP_UNITS = ['nvmap.o', 'nvmap_alloc.o', 'nvmap_cache.o', 'nvmap_dev.o', 'nvmap_dmabuf.o', 'nvmap_fault.o',
               'nvmap_handle.o', 'nvmap_heap.o', 'nvmap_ioctl.o', 'nvmap_vpr.o', 'nvmap_init.o', 'nvmap_tag.o',
               'nvmap_mm.o', 'nvmap_stats.o', 'nvmap_carveout.o']


def sha256_file(p):
    h = hashlib.sha256()
    with open(p, 'rb') as f:
        for b in iter(lambda: f.read(1 << 20), b''):
            h.update(b)
    return h.hexdigest()


def sha256_bytes(b):
    return hashlib.sha256(b).hexdigest()


class Repo:
    """Read-only view of the checkout."""

    def __init__(self, root):
        self.root = Path(root)

    def path(self, rel):
        return self.root / rel

    def pinned(self, rel, want_sha):
        """Bytes of a recorded input; its sha256 must equal want_sha."""
        p = self.path(rel)
        if not p.is_file():
            raise SystemExit(f'{rel}: missing')
        data = p.read_bytes()
        if sha256_bytes(data) != want_sha:
            raise SystemExit(f'{rel}: sha256 differs from the recorded one')
        return data


def lock_sha(entries, filename):
    for e in entries:
        if e.get('filename') == filename:
            return e
    raise SystemExit(f'manifests/sources.lock.json: no entry {filename}')


def kernel_src_pin(repo):
    """The SHA-256 of kernel_src.tbz2 that scripts/prepare-sources.py checks."""
    text = repo.path('scripts/prepare-sources.py').read_text()
    m = re.search(r"kernel_src\.tbz2'[^\n]*'([0-9a-f]{64})'", text)
    if not m:
        raise SystemExit('scripts/prepare-sources.py: no SHA-256 of kernel_src.tbz2 found')
    return m.group(1)


# ---------------------------------------------------------------------------------------------------------------
# Deterministic tar writing

def _tarinfo(name, size=0, mode=0o644, kind=tarfile.REGTYPE, linkname=''):
    ti = tarfile.TarInfo(name)
    ti.size = size
    ti.mode = mode
    ti.type = kind
    ti.linkname = linkname
    ti.mtime = SOURCE_DATE_EPOCH
    ti.uid = ti.gid = 0
    ti.uname = ti.gname = ''
    return ti


def write_tar_xz(path, entries):
    """entries: list of dicts {name, data(bytes)|None, mode, link}. Sorted by name; directories are implicit."""
    path = Path(path)
    seen = set()
    rows = sorted(entries, key=lambda e: e['name'])
    with open(path, 'wb') as raw:
        with lzma.LZMAFile(raw, 'wb', format=lzma.FORMAT_XZ, preset=XZ_PRESET) as xz:
            with tarfile.open(fileobj=xz, mode='w', format=tarfile.PAX_FORMAT) as tf:
                for e in rows:
                    if e['name'] in seen:
                        raise SystemExit(f'duplicate tar member {e["name"]} in {path.name}')
                    seen.add(e['name'])
                    if e.get('link') is not None:
                        tf.addfile(_tarinfo(e['name'], mode=0o777, kind=tarfile.SYMTYPE, linkname=e['link']))
                    else:
                        data = e['data']
                        tf.addfile(_tarinfo(e['name'], len(data), e.get('mode', 0o644)), io.BytesIO(data))
    os.utime(path, (SOURCE_DATE_EPOCH, SOURCE_DATE_EPOCH))
    return path


# ---------------------------------------------------------------------------------------------------------------
# Kernel build chain

def _patch(tree, pfile, dry):
    cmd = ['nice', '-n', '15', 'patch', '-p1', '--batch', '--forward', '--fuzz=0', '--no-backup-if-mismatch',
           '-d', str(tree), '-i', str(pfile)] + (['--dry-run'] if dry else [])
    r = subprocess.run(cmd, capture_output=True)
    return r.returncode, r.stdout + r.stderr


def chain_steps(manifest, label):
    """The steps of one kernel: [{step, patches, fragments}], the first `steps` steps of the shared list, then its own."""
    k = manifest['kernels'][label]
    shared = manifest['steps'][:k['steps']]
    steps = shared + k.get('own_steps', [])
    n = sum(len(s['patches']) for s in steps)
    if len(shared) != k['steps'] or n != k['patch_count']:
        raise SystemExit(f'{KERNEL_CHAIN}: {label} has {len(shared)} shared steps and {n} patches, '
                         f'recorded {k["steps"]} and {k["patch_count"]}')
    return steps


def chain_file(repo, row):
    """The bytes of a file the chain names; its sha256 must be the recorded one."""
    return repo.pinned(row['path'], row['sha256'])


def nvmap_tree(member, patches, units):
    """The nvmap tree as it is built into the kernels: NVIDIA's files (kernel_src.tbz2 member bytes) plus the patches,
    without the unused nv2 folder, and with an in-tree Makefile. Returns write_tar_xz entries below nvmap/."""
    with tempfile.TemporaryDirectory(prefix='nvmap-') as tmp:
        d = Path(tmp) / 'nvmap'
        with tarfile.open(fileobj=io.BytesIO(member), mode='r:*') as tf:
            for m in tf:
                if m.isfile() and m.name.startswith(NVMAP_DIR):
                    f = d / m.name[len(NVMAP_DIR):]
                    f.parent.mkdir(parents=True, exist_ok=True)
                    f.write_bytes(tf.extractfile(m).read())
        for i, data in enumerate(patches):
            f = Path(tmp) / f'{i}.patch'
            f.write_bytes(data)
            rc, out = _patch(d, f, False)
            if rc:
                raise SystemExit(f'nvmap patch {i + 1} does not apply: {out.decode(errors="replace")[-600:]}')
        (d / 'Makefile').write_text(
            '# In-tree build of the actual patched R32 nvmap (production configuration).\n'
            'ccflags-y += -I$(srctree.nvidia)/drivers/video/tegra/nvmap -I$(srctree.nvidia)/include -Werror\n'
            + ''.join(f'obj-y += {u}\n' for u in units) + 'obj-$(CONFIG_NVMAP_PAGE_POOLS) += nvmap_pp.o\n')
        rows = []
        for f in sorted(d.rglob('*')):
            rel = f.relative_to(d)
            if f.is_file() and rel.parts[0] != 'nv2':
                rows.append({'name': f'nvmap/{rel}', 'data': f.read_bytes()})
        return rows


def pool_name(path, kind):
    path = path.replace('\\', '/')
    if kind == 'patch':
        rest = path.split('kernel/patches/')[-1] if 'kernel/patches/' in path else Path(path).name
        return 'patches/' + os.path.normpath(rest).lstrip('./')
    return 'config/fragments/' + Path(path).name


class Pool:
    """Content pool for patches/fragments shared by several series (one file per (name, sha256))."""

    def __init__(self):
        self.by_name = {}      # pool name -> sha256
        self.files = {}        # pool rel -> bytes

    def add(self, name, sha, data):
        if name in self.by_name and self.by_name[name] != sha:
            stem, dot, ext = name.rpartition('.')
            name = f'{stem}.{sha[:8]}.{ext}' if dot else f'{name}.{sha[:8]}'
        if name in self.by_name and self.by_name[name] != sha:
            raise SystemExit(f'pool collision {name}')
        self.by_name[name] = sha
        self.files[name] = data
        return name


def linux_files(repo):
    """The files below linux/ that come from this repository: ({name: bytes}, {kernel: number of patches})."""
    manifest = json.loads(repo.path(KERNEL_CHAIN).read_text())
    pool, files, counts = Pool(), {}, {}
    for label, k in KERNELS.items():
        series, frags, chain = [], [], []
        for i, s in enumerate(chain_steps(manifest, label)):
            row = {'step': i, 'patches': [], 'fragments': []}
            for kind, key, names in (('patch', 'patches', series), ('fragment', 'fragments', frags)):
                for it in s[key]:
                    name = pool.add(pool_name(it['path'], kind), it['sha256'], chain_file(repo, it))
                    row[key].append({'file': name, 'sha256': it['sha256']})
                    names.append(name)
            chain.append(row)
        counts[label] = len(series)
        files[f'series-{label}'] = (
            f'# Linux 7.2.8, kernel {label} (release {k["release"]}): {len(series)} patches.\n'
            f'# Apply in this order inside linux-7.2.8/ with: patch -p1 --fuzz=0 < FILE\n'
            + ''.join(f'{p}\n' for p in series)).encode()
        files[f'fragments-{label}'] = (
            f'# kconfig fragments in merge order (merge_config.sh -m) for kernel {label};\n'
            f'# defconfig, these and olddefconfig give config/{label}.config.\n'
            + ''.join(f'{p}\n' for p in frags)).encode()
        files[f'chain-{label}.json'] = (json.dumps(
            {'kernel': label, 'release': k['release'], 'base': 'linux-7.2.8.tar.xz, defconfig',
             'note': 'Each step applies its patches to the tree left by the step before, then merges its '
                     'fragments; nvmap (component nvidia-kernel-r32) is built in.',
             'steps': chain}, indent=1) + '\n').encode()
    files.update(sorted(pool.files.items()))
    return files, counts


def nvidia_files(repo, member):
    """The files below nvidia-kernel-r32/: ({name: bytes}, write_tar_xz entries of nvmap-staged.tar.xz).
    MEMBER: the bytes of NVIDIA's kernel_src.tbz2."""
    manifest = json.loads(repo.path(KERNEL_CHAIN).read_text())
    pool, files, nvmap = Pool(), {}, []

    def series(name, what, kind, rows, keep=None):
        lines = []
        for it in rows:
            data = chain_file(repo, it)
            lines.append(pool.add(f'patches/{kind}/{Path(it["path"]).name}', it['sha256'], data))
            if keep is not None:
                keep.append(data)
        files[name] = (f'# {what}: apply in this order with patch -p1 --fuzz=0\n'
                       + ''.join(f'{p}\n' for p in lines)).encode()

    series('series-nvmap', 'nvmap (kernel/nvidia/drivers/video/tegra/nvmap), built into both kernels', 'nvmap',
           manifest['nvmap_patches'], nvmap)
    for label in KERNELS:
        series(f'series-nvgpu-{label}', f'nvgpu (kernel/nvgpu) for kernel {label}', 'nvgpu',
               manifest['kernels'][label]['nvgpu_patches'])
    files.update(sorted(pool.files.items()))
    return files, nvmap_tree(member, nvmap, NVMAP_UNITS)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('out', type=Path, metavar='OUT')
    out = ap.parse_args(argv).out
    repo = Repo(ROOT)
    if out.exists():
        raise SystemExit(f'{out} exists')
    tarball, member = repo.path('downloads') / LINUX_TARBALL, repo.path(KERNEL_SRC)
    for p in (tarball, member):
        if not p.is_file():
            raise SystemExit(f'{p} is missing: run scripts/fetch-sources.py and scripts/prepare-sources.py')
    want = lock_sha(json.loads(repo.path('manifests/sources.lock.json').read_text()), LINUX_TARBALL)['sha256']
    if sha256_file(tarball) != want:
        raise SystemExit(f'{tarball}: sha256 differs from manifests/sources.lock.json')
    linux, counts = linux_files(repo)
    nvidia, nvmap = nvidia_files(repo, repo.pinned(KERNEL_SRC, kernel_src_pin(repo)))
    part = out.with_name(out.name + '.partial')
    if part.exists():
        shutil.rmtree(part)
    for folder, files in (('linux', linux), ('nvidia-kernel-r32', nvidia)):
        for name, data in files.items():
            p = part / folder / name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(data)
    try:
        os.link(tarball, part / 'linux' / LINUX_TARBALL)
    except OSError:
        shutil.copyfile(tarball, part / 'linux' / LINUX_TARBALL)
    write_tar_xz(part / 'nvidia-kernel-r32/nvmap-staged.tar.xz', nvmap)
    part.rename(out)
    print(f'{out}: ' + ', '.join(f'kernel {k} with {n} patches' for k, n in counts.items()))


if __name__ == '__main__':
    main()
