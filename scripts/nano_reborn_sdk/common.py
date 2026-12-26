"""Shared paths and helpers for the builds of the Nano Reborn SDK components.

Everything in this package runs on the build host: downloads, signature and hash checks, cross-builds, static checks, and
arm64 programs under QEMU (qemu-aarch64 user mode).
"""
import datetime
import gzip
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import git_source
import ubuntu_debs

ROOT = Path(__file__).resolve().parents[2]
EX = ROOT / 'examples/nano_reborn_sdk'
ART = ROOT / 'artifacts/nano-reborn-sdk'          # not in the repository: downloads (also of NVIDIA files) and build results
SRC = ART / 'src'                               # verified downloads (cache; re-verified on every use)
IDX = ART / 'index'                             # signed repository indexes


PR = ROOT
REF = ROOT / 'artifacts'                         # build inputs made by the other scripts (docs/BUILD.md)
TC = PR / '.local/toolchain'                     # Noble cross gcc 13 + qemu-aarch64-static + sysroot
QEMU = TC / 'usr/bin/qemu-aarch64-static'
GCC11 = REF / 'nvidia-full-toolchain/gcc11/usr/bin'
SVE_SHIM = ROOT / 'examples/nvidia_full_build/cuda-glibc-shim'

GIT_CHECKS = 'commit id, tree id, clean status, SHA-256 over all files'   # git_source.checkout


def utc():
    return datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%dT%H%M%SZ')


def sha(p):
    h = hashlib.sha256()
    with open(p, 'rb') as f:
        for b in iter(lambda: f.read(1 << 20), b''):
            h.update(b)
    return h.hexdigest()


def sha_bytes(b):
    return hashlib.sha256(b).hexdigest()


def run(cmd, cwd=None, env=None, timeout=600, check=False):
    p = subprocess.run([str(c) for c in cmd], cwd=cwd, env=env, capture_output=True, text=True, timeout=timeout)
    r = {'command': [str(c) for c in cmd], 'exit_code': p.returncode, 'stdout': p.stdout, 'stderr': p.stderr}
    if check and p.returncode:
        raise SystemExit('command failed (%d): %s\n%s\n%s' % (p.returncode, ' '.join(r['command']), p.stdout[-3000:],
                                                              p.stderr[-3000:]))
    return r


def open_url(url, tries=6):
    """urlopen that waits and tries again when the server is busy (429, 5xx) or the connection fails."""
    for n in range(tries):
        try:
            return urllib.request.urlopen(url, timeout=300)
        except urllib.error.HTTPError as e:
            if n + 1 == tries or e.code not in (429, 500, 502, 503, 504):
                raise
            after = e.headers.get('Retry-After') or ''
            wait = min(int(after), 600) if after.isdigit() else 15 * 2 ** n
        except urllib.error.URLError:
            if n + 1 == tries:
                raise
            wait = 15 * 2 ** n
        print(f'{url}: server busy, next try in {wait} s', file=sys.stderr, flush=True)
        time.sleep(wait)


def jobs(n):
    """Parallel compile jobs: $NR_JOBS, else n. A CUDA compile job can take 2 GB of memory."""
    return str(int(os.environ.get('NR_JOBS') or n))


def fetch(url, dest, sha256=None, size=None):
    """Download once into dest (verified by sha256/size when given; a cached file is re-verified)."""
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists() and (sha256 is None or sha(dest) == sha256):
        return dest
    if sha256 and url.startswith('http://ports.ubuntu.com/') and url.endswith('.deb'):
        # the archive drops superseded versions; Launchpad keeps every published Ubuntu deb (same sha256 pin)
        ubuntu_debs.fetch(url, dest, sha256, timeout=300)
        if size is not None and dest.stat().st_size != int(size):
            raise SystemExit(f'{url}: size {dest.stat().st_size} != {size}')
        return dest
    tmp = dest.with_name('%s.%d.part' % (dest.name, os.getpid()))          # another build step may fetch the same file now
    h, n = hashlib.sha256(), 0
    with open_url(url) as r, open(tmp, 'wb') as f:
        for b in iter(lambda: r.read(1 << 20), b''):
            h.update(b)
            n += len(b)
            f.write(b)
    if sha256 and h.hexdigest() != sha256:
        tmp.unlink()
        raise SystemExit(f'{url}: sha256 {h.hexdigest()} != {sha256}')
    if size is None and (r.headers.get('Content-Length') or '').isdigit():
        size = r.headers['Content-Length']          # read() gives no error when the connection breaks off
    if size is not None and n != int(size):
        tmp.unlink()
        raise SystemExit(f'{url}: size {n} != {size}')
    tmp.rename(dest)
    return dest


def deb_fields(stanza):
    return dict(re.findall(r'^([A-Za-z0-9-]+): (.*)$', stanza, re.M))


def packages_entries(packages_text):
    for st in packages_text.split('\n\n'):
        f = deb_fields(st)
        if 'Package' in f:
            yield f


def deb_members(deb):
    """name -> {'type','size','sha256'|'target','mode'} of a .deb's data archive (no extraction to disk)."""
    import tarfile
    with tempfile.TemporaryDirectory() as td:
        tar = Path(td) / 'data.tar'
        with open(tar, 'wb') as f:
            subprocess.run(['dpkg-deb', '--fsys-tarfile', str(deb)], stdout=f, check=True)
        out = {}
        with tarfile.open(tar) as t:
            for m in t.getmembers():
                n = m.name[2:] if m.name.startswith('./') else m.name
                if m.isdir():
                    continue
                if m.issym():
                    out[n] = {'type': 'symlink', 'target': m.linkname, 'mode': oct(m.mode)}
                elif m.isfile():
                    out[n] = {'type': 'file', 'size': m.size, 'mode': oct(m.mode),
                              'sha256': sha_bytes(t.extractfile(m).read())}
        return out


def deb_extract(deb, dest, keep=None):
    """Extract a .deb data archive into dest; keep(relpath)->bool filters regular files and links."""
    dest = Path(dest)
    with tempfile.TemporaryDirectory() as td:
        run(['dpkg-deb', '-x', deb, td], check=True)
        n = 0
        for p in sorted(Path(td).rglob('*')):
            rel = p.relative_to(td).as_posix()
            if p.is_dir() and not p.is_symlink():
                continue
            if keep and not keep(rel):
                continue
            out = dest / rel
            out.parent.mkdir(parents=True, exist_ok=True)
            if out.exists() or out.is_symlink():
                out.unlink()
            if p.is_symlink():
                out.symlink_to(os.readlink(p))
            else:
                shutil.copyfile(p, out)
                out.chmod(p.stat().st_mode & 0o777)
            n += 1
    return n


def write_json(path, obj):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(json.dumps(obj, indent=1, sort_keys=True) + '\n')


def load_json(path):
    return json.loads(Path(path).read_text())


def gz_text(path):
    return gzip.decompress(Path(path).read_bytes()).decode()


def gfx_bundle(name):
    """The unpacked graphics bundle that nvidia-gfx-r36-bundle.py (bundle-h9) or nvidia-full-gfx-r32-bundle.py (bundle-g5) built."""
    found = [p for p in sorted((REF / 'public-edition' / name).glob('gfx-r3*')) if p.is_dir()]
    if len(found) != 1:
        raise SystemExit(f'{name}: build the graphics bundles first (docs/BUILD.md)')
    return found[0]
