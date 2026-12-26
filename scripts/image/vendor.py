# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Nano Reborn contributors
"""NVIDIA files: unmodified members of NVIDIA packages, at the paths the allowlist names, or not at all.

Files are compared by SHA-256 only; no program file is looked into. The index holds the hash of every member of the
NVIDIA packages that earlier build steps downloaded.
"""
import hashlib
import json
import os
import re
import subprocess
import tarfile
from fnmatch import fnmatchcase
from pathlib import Path

from .common import BuildError, TREE

ALLOWLIST = TREE / 'manifests/public-edition/vendor-allowlist.json'
CACHE = TREE / 'cache/image-vendor'
DRIVER = 'downloads/jetson-210_linux_r32.7.6_aarch64.tbz2'
DRIVER_PACKAGES = 'Linux_for_Tegra/nv_tegra/l4t_deb_packages/'
DRIVER_TEXTS = 'Linux_for_Tegra/nv_tegra/'
# packages and archives of NVIDIA that earlier steps leave here
SOURCES = ['artifacts/nvidia-full-graphics-video/debs-r36.4.4/*.deb', 'cache/nvidia-gfx-bundles/**/*.deb', 'cache/rm36/*.deb',
           'cache/nvidia-build-inputs/lib[cn][uv]*.deb', 'cache/nvidia-build-inputs/nvidia-l4t-*.deb',
           'cache/nvidia-build-inputs/*-aarch64-*.tar.xz', 'cache/nvidia-build-inputs/*-sbsa-*.tar.xz',
           'artifacts/nano-reborn-sdk/src/dl/*.deb', 'artifacts/nano-reborn-sdk/src/cuda-redist/**/*.deb',
           'artifacts/nano-reborn-sdk/src/cuda-redist/**/*.tar.xz']
NOT_NVIDIA_ONLY = re.compile(r'^(libnvidia-container|nvidia-container-toolkit|libopenblas|libgfortran|libpython)')
MIN_SIZE = 65        # smaller files (empty ones, one-line texts) are alike in unrelated packages


def driver_package(name):
    """A package of the Jetson Linux R32.7.6 driver package, unpacked from the download once."""
    CACHE.mkdir(parents=True, exist_ok=True)
    hits, done = sorted(CACHE.glob('%s_32.7.6-*_arm64.deb' % name)), CACHE / 'driver-packages.done'
    if not hits or not done.is_file():
        with tarfile.open(TREE / DRIVER, 'r|bz2') as tf:
            for m in tf:
                if m.isfile() and m.name.startswith(DRIVER_PACKAGES) and m.name.endswith('.deb'):
                    out = CACHE / m.name.rsplit('/', 1)[1]
                    part = out.with_suffix('.part')
                    part.write_bytes(tf.extractfile(m).read())
                    part.rename(out)
        done.touch()          # last: index() needs every package, not only the one asked for
        hits = sorted(CACHE.glob('%s_32.7.6-*_arm64.deb' % name))
    if len(hits) != 1:
        raise BuildError('%s has no package %s' % (DRIVER, name))
    return hits[0]


def driver_texts(names):
    """{name: bytes} of licence texts that are in the driver package itself and in none of its .deb files."""
    keep = CACHE / 'driver-texts'
    keep.mkdir(parents=True, exist_ok=True)
    left = {n for n in names if not (keep / n).is_file()}
    if left:
        with tarfile.open(TREE / DRIVER, 'r|bz2') as tf:
            for m in tf:
                n = m.name.removeprefix(DRIVER_TEXTS)
                if m.isfile() and m.name.startswith(DRIVER_TEXTS) and n in left:
                    part = keep / (n + '.part')
                    part.write_bytes(tf.extractfile(m).read())
                    part.rename(keep / n)
                    left.discard(n)
                    if not left:
                        break
    if left:
        raise BuildError('%s has no %s' % (DRIVER, ', '.join(sorted(left))))
    return {n: (keep / n).read_bytes() for n in names}


def _stream(path):
    """An open tar of a .deb's data or of an archive."""
    if path.suffix == '.deb':
        p = subprocess.Popen(['dpkg-deb', '--fsys-tarfile', str(path)], stdout=subprocess.PIPE)
        return tarfile.open(fileobj=p.stdout, mode='r|'), p
    return tarfile.open(path, 'r|*'), None


def members(path, want=None):
    """{member path: (bytes, mode) or link target} of the wanted members of a package."""
    out = {}
    tf, proc = _stream(Path(path))
    with tf:
        for m in tf:
            name = '/' + m.name.lstrip('./')
            if want is not None and not want(name):
                continue
            if m.isfile():
                out[name] = (tf.extractfile(m).read(), m.mode & 0o777)
            elif m.issym():
                out[name] = m.linkname
    if proc and proc.wait():
        raise BuildError('dpkg-deb failed on %s' % path)
    return out


def package_index(path):
    """{sha256: member} of the files of one package, kept in the cache folder under a key of the package's name, size and time."""
    CACHE.mkdir(parents=True, exist_ok=True)
    st = path.stat()
    key = hashlib.sha256(('%s %d %d' % (path.name, st.st_size, st.st_mtime_ns)).encode()).hexdigest()[:20]
    keep = CACHE / ('index-%s.json' % key)
    if keep.is_file():
        return json.loads(keep.read_text())
    out = {}
    tf, proc = _stream(path)
    with tf:
        for m in tf:
            if m.isfile() and m.size >= MIN_SIZE:
                h = hashlib.file_digest(tf.extractfile(m), 'sha256').hexdigest()
                out.setdefault(h, '/' + m.name.lstrip('./'))
    if proc and proc.wait():
        raise BuildError('dpkg-deb failed on %s' % path)
    part = keep.with_suffix('.%d.part' % os.getpid())
    part.write_text(json.dumps(out))
    part.rename(keep)
    return out


def index():
    """{sha256: (package, member)} over every NVIDIA package on this machine's build folders."""
    driver_package('nvidia-l4t-core')
    files = {}
    for pattern in SOURCES + ['cache/image-vendor/*.deb']:
        for f in sorted(TREE.glob(pattern)):
            if not NOT_NVIDIA_ONLY.match(f.name):
                files.setdefault(f.name, f)
    out = {}
    for name, f in sorted(files.items()):
        for h, member in package_index(f).items():
            out.setdefault(h, (name, member))
    return out, sorted(files)


def allowlist():
    return json.loads(ALLOWLIST.read_text())


def violations(entries, idx, allow):
    """[(path, package, member)] of the ENTRIES (path, sha256, size) that are NVIDIA files outside the allowlist."""
    prefixes = tuple(a['prefix'] for a in allow['allow'])
    members_ok = [re.compile(a['member_regex']) for a in allow.get('allow_members', [])]
    return sorted((path,) + tuple(idx[h]) for path, h, size in entries
                  if size >= MIN_SIZE and h in idx and not path.startswith(prefixes)
                  and not any(r.search(idx[h][1]) for r in members_ok))


def modified(entries, idx, vendor_globs, others=()):
    """Paths that a part declares as NVIDIA files but that equal no member of an NVIDIA package. OTHERS: globs of the
    files between them that are not NVIDIA's."""
    return sorted(p for p, h, size in entries if any(fnmatchcase(p, g) for g in vendor_globs) and h not in idx
                  and not any(fnmatchcase(p, g) for g in others))


def unmatched(entries, globs):
    """The GLOBS that match no path of ENTRIES."""
    return [g for g in globs if not any(fnmatchcase(e[0], g) for e in entries)]
