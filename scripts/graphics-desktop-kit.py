#!/usr/bin/env python3
"""Shared functions for the desktop package kits: private apt simulation over signed Noble index files.

Used by scripts/jetson-desktop-kit.py and scripts/nano_reborn_sdk/lock.py, which set INDEX, FULL_ART and FULL_SBOM_SHA
(the directory and the sha256 of an image's sbom.json) or replace full_status. Not a command.
"""
import gzip
import hashlib
import io
import json
import shutil
import subprocess
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASE_ROOTFS = 'output/rootfs/noble-arm64'


def sha(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


PR = ROOT
TC = PR / '.local/toolchain'
WITH_ENV = str(PR / 'tools/with-env')
QEMU = str(TC / 'usr/bin/qemu-aarch64-static')
INDEX = ROOT / 'artifacts/graphics-desktop/noble-index-20261012'
FULL_ART = None         # set by the caller
FULL_SBOM_SHA = None    # set by the caller
BASE_STATUS = PR / BASE_ROOTFS / 'root/var/lib/dpkg/status'
APT_PINS = PR / 'deploy/apt/99-nano-reborn.pref'


def run(cmd, cwd=None, env=None, timeout=300):
    p = subprocess.run([str(c) for c in cmd], cwd=cwd, env=env, capture_output=True, text=True, timeout=timeout)
    return {'command': [str(c) for c in cmd], 'exit_code': p.returncode, 'stdout': p.stdout, 'stderr': p.stderr}


def det_tar_named(kit, outp, top):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode='w', format=tarfile.PAX_FORMAT) as t:
        for p in sorted(kit.rglob('*')):
            ti = t.gettarinfo(str(p), arcname=top + '/' + str(p.relative_to(kit)))
            ti.uid = ti.gid = 0
            ti.uname = ti.gname = 'root'
            ti.mtime = 0
            if ti.isfile():
                with open(p, 'rb') as f:
                    t.addfile(ti, f)
            else:
                t.addfile(ti)
    outp.write_bytes(buf.getvalue())
    return sha(outp)


def full_status(path):
    """dpkg status of the image in FULL_ART = base rootfs status + the SBOM's added packages
    (stanzas from the signed index at the exact SBOM versions)."""
    if sha(FULL_ART / 'sbom.json') != FULL_SBOM_SHA:
        raise SystemExit(f'{FULL_ART}/sbom.json: sha256 is not FULL_SBOM_SHA')
    added = {p['package']: p['version'] for p in json.loads((FULL_ART / 'sbom.json').read_text())
             ['debian_packages']['added']}
    out = [BASE_STATUS.read_text().rstrip('\n') + '\n']
    found = {}
    for suite in ('noble', 'noble-updates', 'noble-security'):
        for comp in ('main', 'universe'):
            for blk in gzip.open(INDEX / suite / comp / 'Packages.gz', 'rt').read().split('\n\n'):
                lines = blk.strip().split('\n')
                if not lines or not lines[0].startswith('Package: '):
                    continue
                name = lines[0][9:]
                ver = next((l[9:] for l in lines if l.startswith('Version: ')), None)
                if added.get(name) == ver and name not in found:
                    keep = [l for l in lines if l.split(':', 1)[0] not in
                            ('Filename', 'Size', 'SHA256', 'SHA512', 'MD5sum', 'Description-md5', 'SHA1')]
                    keep.insert(1, 'Status: install ok installed')
                    found[name] = '\n'.join(keep) + '\n'
    if set(added) - set(found):
        raise SystemExit(f'added packages missing from index: {set(added) - set(found)}')
    Path(path).write_text('\n'.join(out + list(found.values())))
    return sorted(f'{k}={v}' for k, v in added.items())


def apt_sim_root(root, apt_dir):
    """Private apt configuration over the kit's own signed index files."""
    root = Path(root)
    for d in ('state/lists/partial', 'cache/archives/partial', 'etc/preferences.d', 'etc/apt.conf.d',
              'etc/sources.list.d'):
        (root / d).mkdir(parents=True, exist_ok=True)
    for suite in ('noble', 'noble-updates', 'noble-security'):
        shutil.copyfile(apt_dir / suite / 'InRelease',
                        root / f'state/lists/ports.ubuntu.com_ubuntu-ports_dists_{suite}_InRelease')
        for comp in ('main', 'universe'):
            with gzip.open(apt_dir / suite / comp / 'Packages.gz', 'rb') as f:
                (root / f'state/lists/ports.ubuntu.com_ubuntu-ports_dists_{suite}_{comp}_binary-arm64_Packages'
                 ).write_bytes(f.read())
    shutil.copyfile(apt_dir / 'sources.list', root / 'etc/sources.list')
    shutil.copyfile(APT_PINS, root / 'etc/preferences.d/99-nano-reborn.pref')
    status = root / 'state/status'
    full_status(status)
    return ['-o', f'Dir::State={root}/state', '-o', f'Dir::State::status={status}', '-o', f'Dir::Cache={root}/cache',
            '-o', f'Dir::Etc::sourcelist={root}/etc/sources.list', '-o', f'Dir::Etc::sourceparts={root}/etc/sources.list.d',
            '-o', f'Dir::Etc::preferencesparts={root}/etc/preferences.d', '-o', f'Dir::Etc::parts={root}/etc/apt.conf.d',
            '-o', 'APT::Architecture=arm64', '-o', 'APT::Architectures=arm64', '-o', 'Debug::NoLocking=1']


def packages_index(apt_dir):
    idx = {}
    for suite in ('noble', 'noble-updates', 'noble-security'):
        for comp in ('main', 'universe'):
            for blk in gzip.open(apt_dir / suite / comp / 'Packages.gz', 'rt').read().split('\n\n'):
                d = dict(l.split(': ', 1) for l in blk.split('\n') if ': ' in l and not l.startswith(' '))
                if 'Package' in d:
                    idx.setdefault((d['Package'], d['Version']), {
                        'package': d['Package'], 'version': d['Version'], 'suite': suite, 'component': comp,
                        'filename': d.get('Filename'), 'size': int(d.get('Size', 0)),
                        'installed_size_kib': int(d.get('Installed-Size', 0)), 'sha256': d.get('SHA256')})
    return idx
