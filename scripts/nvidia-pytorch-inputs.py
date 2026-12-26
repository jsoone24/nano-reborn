#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Fetch the inputs of the two PyTorch builds and hand their results on (docs/BUILD.md, "PyTorch").

  nvidia-pytorch-inputs.py source VERSION            PyTorch with its submodules in third_party/sources/pytorch-VERSION
  nvidia-pytorch-inputs.py stage EDITION --i-accept-nvidia-licences
                                                     the CUDA tree that PyTorch is compiled against
  nvidia-pytorch-inputs.py wheelhouse EDITION WHEEL  the wheel set that torchvision and torchaudio are built with

VERSION is 2.7.1 (Full) or 2.14.1 (Modern); EDITION is full or modern. manifests/nvidia-pytorch-inputs.lock.json pins
the source commits, a SHA-256 over every source file, and the NVIDIA archives. NVIDIA's files are copied unchanged.
"""
import hashlib
import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LOCK = ROOT / 'manifests/nvidia-pytorch-inputs.lock.json'
SOURCES = ROOT / 'third_party/sources'
WHEELS = ROOT / 'artifacts/nano-reborn-sdk/src/edition-wheels'
WHEEL_SETS = {'full': 'full-f6k', 'modern': 'modern'}       # WHEEL_CACHE in scripts/nano_reborn_sdk/pyext.py


def sha(path):
    with open(path, 'rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def stage_tool():
    s = importlib.util.spec_from_file_location('stage_inputs', ROOT / 'scripts/stage-nvidia-inputs.py')
    m = importlib.util.module_from_spec(s)
    s.loader.exec_module(m)
    return m


def tree_sha256(src):
    """One SHA-256 over the names and contents of all tracked files, submodules included."""
    names = subprocess.run(['git', '-C', str(src), 'ls-files', '-z', '--recurse-submodules'], check=True,
                           capture_output=True).stdout.split(b'\0')
    h = hashlib.sha256()
    for name in sorted(n for n in names if n):
        p = os.path.join(os.fsencode(str(src)), name)
        if os.path.islink(p):
            data = b'link ' + hashlib.sha256(os.readlink(p)).hexdigest().encode()
        elif os.path.isfile(p):
            data = sha(p).encode()
        else:
            raise SystemExit(f'{os.fsdecode(name)}: missing in the source tree')
        h.update(name + b'\0' + data + b'\n')
    return h.hexdigest()


def source(version):
    row = json.loads(LOCK.read_text())['sources'][version]
    dest = SOURCES / f'pytorch-{version}'
    git = lambda *a, tries=1: run(['git', '-C', str(dest), '-c', 'advice.detachedHead=false', *a], tries)
    if not (dest / '.git').exists():
        dest.mkdir(parents=True, exist_ok=True)
        git('init', '-q')
        git('remote', 'add', 'origin', row['url'])
    git('fetch', '-q', '--depth', '1', 'origin', row['commit'], tries=3)
    git('checkout', '-q', row['commit'])
    git('submodule', 'sync', '-q', '--recursive')
    git('submodule', 'update', '-q', '--init', '--recursive', '--depth', '1', '--jobs', '4', tries=3)
    got = tree_sha256(dest)
    if got != row['tree_sha256']:
        raise SystemExit(f'{dest}: SHA-256 over the files is {got}, expected {row["tree_sha256"]}')
    print(dest, row['commit'], 'verified')


def run(cmd, tries):
    for left in range(tries - 1, -1, -1):
        p = subprocess.run(cmd)
        if p.returncode == 0:
            return
        if not left:
            raise SystemExit(f'failed ({p.returncode}): {" ".join(cmd)}')


def members(archive, need):
    """{name: bytes} of the listed members of a downloaded archive, checked against their SHA-256."""
    out = {}
    for name, t, m in STAGE.members(STAGE.CACHE / archive):
        if name in need:
            out[name] = t.extractfile(m).read()
            if hashlib.sha256(out[name]).hexdigest() != need[name]:
                raise SystemExit(f'{archive}: {name} differs from the lock')
    if set(out) != set(need):
        raise SystemExit(f'{archive}: no member {sorted(set(need) - set(out))[0]}')
    return out


def stage(edition):
    """A copy (hard links) of the CUDA tree of stage-nvidia-inputs.py with the cuBLAS headers of the CUDA release.

    PyTorch chooses cuBLAS features by the CUDA version. The Jetson cuBLAS packages, whose libraries have code for the
    Nano's GPU, are older than the CUDA release and their headers lack some names PyTorch uses. So PyTorch is compiled
    with the headers of the CUDA release and linked to, and run with, the Jetson libraries.
    """
    row = json.loads(LOCK.read_text())['cublas_headers'][edition]
    base, out = ROOT / row['base'], ROOT / row['out']
    if not base.is_dir():
        raise SystemExit(f'{base} is missing: run scripts/stage-nvidia-inputs.py first (docs/BUILD.md)')
    STAGE.CACHE.mkdir(parents=True, exist_ok=True)
    print(STAGE.get(row['archive']))
    data = members(row['archive']['url'].rsplit('/', 1)[1], row['members'])
    shutil.copytree(base, out, symlinks=True, copy_function=os.link)
    inc = out / row['include']
    for name, content in data.items():
        h = inc / name.rsplit('/', 1)[1]
        h.unlink(missing_ok=True)              # breaks the hard link: the tree it came from stays as it is
        h.write_bytes(content)
    if edition == 'full':
        python_tree(out / 'python')
    print(out, len(data), 'headers of', row['archive']['url'].rsplit('/', 1)[1])


def python_tree(out):
    """Python 3.12 and numpy headers and OpenBLAS: the Ubuntu packages in the Modern tree of stage-nvidia-inputs.py."""
    lock = json.loads(STAGE.LOCK.read_text())
    tree = {k: {p: v for p, v in rows.items() if p.startswith(('py/', 'blas/'))}
            for k, rows in lock['trees']['modern'].items() if k in ('files', 'links')}
    used = {v[0] for v in tree['files'].values()}
    for a in lock['archives']:
        if a['url'].rsplit('/', 1)[1] in used:
            print(STAGE.get(a))
    STAGE.stage({'trees': {'modern': tree}}, 'modern', out)


def wheelhouse(edition, wheel):
    """Put the built wheel beside the wheels of fetch-python-wheels.py and write the hash list pyext.py checks."""
    d = WHEELS / WHEEL_SETS[edition]
    wheel = Path(wheel).resolve()
    if not list(d.glob('numpy-*.whl')):
        raise SystemExit(f'{d}: run scripts/fetch-python-wheels.py first')
    want = f'torch-{VERSIONS[edition]}-cp312-cp312-linux_aarch64.whl'
    if wheel.name != want:
        raise SystemExit(f'{wheel.name}: the {edition} edition takes {want}')
    if wheel != d / want:
        shutil.copyfile(wheel, d / want)
    lines = []
    for w in sorted(d.glob('*.whl')):
        name, version = w.name.split('-')[:2]
        lines.append(f'{name.replace("_", "-")}=={version} --hash=sha256:{sha(w)}  # {w.name}\n')
    (d / 'requirements.lock').write_text(''.join(lines))
    print(d / 'requirements.lock', len(lines), 'wheels')


STAGE = stage_tool()
VERSIONS = {'full': '2.7.1', 'modern': '2.14.1'}

if __name__ == '__main__':
    a = sys.argv[1:]
    if len(a) == 2 and a[0] == 'source' and a[1] in VERSIONS.values():
        sys.exit(source(a[1]))
    if len(a) == 3 and a[0] == 'stage' and a[1] in VERSIONS and a[2] == '--i-accept-nvidia-licences':
        sys.exit(stage(a[1]))
    if len(a) == 3 and a[0] == 'wheelhouse' and a[1] in VERSIONS:
        sys.exit(wheelhouse(a[1], a[2]))
    print(__doc__, file=sys.stderr)
    sys.exit(64)
