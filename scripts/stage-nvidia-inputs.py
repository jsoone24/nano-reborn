#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Download the CUDA build inputs from NVIDIA and Ubuntu and lay them out for the component builds.

  stage-nvidia-inputs.py fetch EDITION --i-accept-nvidia-licences
  stage-nvidia-inputs.py stage EDITION OUT

EDITION is full or modern. manifests/nvidia-build-inputs.lock.json names every archive (URL, size, SHA-256) and, for
each file of the build tree, the archive member it is copied from. Files are copied as they are, never changed.
The archives are NVIDIA's and fall under NVIDIA's licences (CUDA EULA, cuDNN, TensorRT and Jetson Linux licences):
read them before you pass --i-accept-nvidia-licences. The build tree is for your own use; do not redistribute it.
"""
import argparse
import concurrent.futures
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tarfile
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ubuntu_debs

ROOT = Path(__file__).resolve().parents[1]
LOCK = ROOT / 'manifests/nvidia-build-inputs.lock.json'
CACHE = ROOT / 'cache/nvidia-build-inputs'


def digest(path):
    with open(path, 'rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def get(row):
    dest = CACHE / row['url'].rsplit('/', 1)[1]
    if dest.is_file() and digest(dest) == row['sha256']:
        return dest.name + ': cached'
    if 'ubuntu.com' in row['url']:
        ubuntu_debs.fetch(row['url'], dest, row['sha256'], timeout=300)
        return dest.name
    part = dest.with_name(dest.name + '.partial')
    with urllib.request.urlopen(row['url'], timeout=300) as r, part.open('wb') as f:
        shutil.copyfileobj(r, f, 1 << 20)
    if digest(part) != row['sha256']:
        part.unlink()
        raise SystemExit(dest.name + ': SHA-256 differs from the lock')
    part.replace(dest)
    return dest.name


def members(path):
    """Yield (name, tar, member) for each entry of a deb's data archive or of a tar archive."""
    if path.name.endswith('.deb'):
        p = subprocess.Popen(['dpkg-deb', '--fsys-tarfile', str(path)], stdout=subprocess.PIPE)
        with tarfile.open(fileobj=p.stdout, mode='r|') as t:
            for m in t:
                yield m.name.removeprefix('./'), t, m
        p.stdout.close()
        if p.wait():
            raise SystemExit(path.name + ': dpkg-deb failed')
    else:
        with tarfile.open(path, 'r|*') as t:
            for m in t:
                yield m.name.removeprefix('./'), t, m


def fetch(lock, edition):
    CACHE.mkdir(parents=True, exist_ok=True)
    rows = [a for a in lock['archives'] if edition in a['editions']]
    print('%d archives, %.1f GB' % (len(rows), sum(a['size'] for a in rows) / 1e9), flush=True)
    with concurrent.futures.ThreadPoolExecutor(4) as pool:
        for name in pool.map(get, rows):
            print(name, flush=True)


def stage(lock, edition, out):
    out.mkdir(parents=True)
    tree = lock['trees'][edition]
    want = {}
    for path, (archive, member, sha, mode) in tree['files'].items():
        want.setdefault(archive, {}).setdefault(member, []).append((path, sha, mode))
    for archive, need in sorted(want.items()):
        for name, t, m in members(CACHE / archive):
            if name not in need:
                continue
            data = t.extractfile(m).read()
            for path, sha, mode in need.pop(name):
                if hashlib.sha256(data).hexdigest() != sha:
                    raise SystemExit(path + ': differs from the lock')
                (out / path).parent.mkdir(parents=True, exist_ok=True)
                (out / path).write_bytes(data)
                (out / path).chmod(int(mode, 8))
        if need:
            raise SystemExit('%s: no member %s' % (archive, sorted(need)[0]))
    for path, target in tree['links'].items():
        (out / path).parent.mkdir(parents=True, exist_ok=True)
        os.symlink(target, out / path)
    print('%d files, %d links in %s' % (len(tree['files']), len(tree['links']), out))


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('action', choices=['fetch', 'stage'])
    p.add_argument('edition', choices=['full', 'modern'])
    p.add_argument('out', type=Path, nargs='?')
    p.add_argument('--i-accept-nvidia-licences', action='store_true')
    a = p.parse_args()
    lock = json.loads(LOCK.read_text())
    if a.action == 'fetch':
        if not a.i_accept_nvidia_licences:
            p.error('read NVIDIA\'s licences, then pass --i-accept-nvidia-licences')
        fetch(lock, a.edition)
    elif a.out is None:
        p.error('stage needs OUT')
    else:
        stage(lock, a.edition, a.out)


if __name__ == '__main__':
    main()
