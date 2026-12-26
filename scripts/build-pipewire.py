#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Nano Reborn contributors
"""Build the PipeWire packages of the images: Ubuntu's source package plus one patch.

  build-pipewire.py [OUT_DIR] [--work DIR] [--cache DIR] [--jobs N]

OUT_DIR (default artifacts/pipewire-jnr1) gets the arm64 packages that scripts/build-image.py installs, SHA256SUMS and
build.json. The source package comes from Launchpad: its .dsc has a pinned SHA-256 and names the other files with
theirs. The patch and the changelog entry are in rootfs/patches/pipewire/.

The build runs in a fresh Ubuntu Base root under QEMU, as Ubuntu's own builders would do it (dpkg-buildpackage), so it
needs what the image step needs (docs/BUILD.md section 4). The build dependencies are resolved from the signed package
indexes of scripts/fetch-ubuntu-index.py, and every package is checked against them. DIR of --work holds the root and the
build tree, about 3 GB; it is removed after a good build.
"""
import argparse
import gzip
import json
import os
import re
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from email.utils import parsedate_to_datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import ubuntu_debs  # noqa: E402
from image import guest, packages  # noqa: E402
from image.common import BuildError, TREE, sha256  # noqa: E402
from image.root import Root  # noqa: E402

VERSION = '1.0.5-1ubuntu3.3'
DSC = 'pipewire_%s.dsc' % VERSION
DSC_SHA256 = '8c9f84687253a01bd787431bf8ef04f4c9306db1a7c0dda6c9564f17da6a7c02'
SOURCES = TREE / 'downloads/pipewire'
PATCHES = TREE / 'rootfs/patches/pipewire'
PATCH = '0001-bluez5-cancel-RegisterApplication-on-adapter-free.patch'
CHANGELOG = 'changelog-jnr1.txt'
INDEX = TREE / 'artifacts/graphics-desktop/noble-index-20261012'
SUITES = ('noble', 'noble-updates', 'noble-security')
PORTS = 'http://ports.ubuntu.com/ubuntu-ports/'
TOOLS = ['build-essential', 'fakeroot']


def dsc_files(text):
    """[(sha256, size, name)] of the Checksums-Sha256 field."""
    m = re.search(r'^Checksums-Sha256:\s*\n((?: .*\n)+)', text, re.M)
    return [(h, int(n), f) for h, n, f in (l.split() for l in m[1].splitlines())] if m else []


def fetch_source():
    SOURCES.mkdir(parents=True, exist_ok=True)

    def get(name, want):
        if not ((SOURCES / name).is_file() and sha256(SOURCES / name) == want):
            ubuntu_debs.fetch(ubuntu_debs.LAUNCHPAD + name, SOURCES / name, want)
    get(DSC, DSC_SHA256)
    files = dsc_files((SOURCES / DSC).read_text())
    if len(files) < 2:
        raise BuildError('%s names no files' % DSC)
    for h, _, name in files:
        get(name, h)
    return [DSC] + [n for _, _, n in files]


def resolve(work, status):
    """The packages to add to Ubuntu Base (STATUS is its dpkg record) for this build: [index entry]."""
    apt = work / 'apt'
    for d in ('state/lists/partial', 'cache/archives/partial', 'etc/none'):
        (apt / d).mkdir(parents=True, exist_ok=True)
    index = {}
    for suite in SUITES:
        shutil.copyfile(INDEX / suite / 'InRelease',
                        apt / ('state/lists/ports.ubuntu.com_ubuntu-ports_dists_%s_InRelease' % suite))
        for comp in ('main', 'universe'):
            data = gzip.decompress((INDEX / suite / comp / 'Packages.gz').read_bytes())
            (apt / ('state/lists/ports.ubuntu.com_ubuntu-ports_dists_%s_%s_binary-arm64_Packages' % (suite, comp))
             ).write_bytes(data)
            for block in data.decode().split('\n\n'):
                f = dict(re.findall(r'^([A-Za-z0-9-]+): (.*)$', block, re.M))
                if 'Package' in f:
                    index.setdefault((f['Package'], f['Version']), f)
    (apt / 'sources.list').write_text(''.join('deb [arch=arm64] %s %s main universe\n' % (PORTS, s) for s in SUITES))
    shutil.copyfile(status, apt / 'status')
    opts = ['Dir::State=%s/state' % apt, 'Dir::State::status=%s/status' % apt, 'Dir::Cache=%s/cache' % apt,
            'Dir::Etc::sourcelist=%s/sources.list' % apt, 'Dir::Etc::sourceparts=%s/etc/none' % apt,
            'Dir::Etc::preferences=/dev/null', 'Dir::Etc::preferencesparts=%s/etc/none' % apt,
            'Dir::Etc::parts=%s/etc/none' % apt, 'APT::Architecture=arm64', 'APT::Architectures=arm64',
            'Debug::NoLocking=1', 'APT::Install-Recommends=false']
    base = ['apt-get'] + [x for o in opts for x in ('-o', o)]
    env = dict(os.environ, LC_ALL='C')

    def simulate(args):
        r = subprocess.run(base + ['-s'] + args, capture_output=True, text=True, env=env)
        if r.returncode:
            raise BuildError('apt-get %s: %s' % (' '.join(args), (r.stdout + r.stderr)[-2000:]))
        return dict(re.findall(r'^Inst (\S+) (?:\[\S+\] )?\((\S+) ', r.stdout, re.M))
    deps = simulate(['build-dep', '%s/%s' % (SOURCES, DSC)])
    want = simulate(['install'] + TOOLS + ['%s=%s' % kv for kv in sorted(deps.items())])
    return [index[kv] for kv in sorted(want.items())]


def fetch_debs(rows, cache):
    cache.mkdir(parents=True, exist_ok=True)

    def one(f):
        dest = cache / f['Filename'].rsplit('/', 1)[1]
        if dest.is_file() and sha256(dest) == f['SHA256']:
            return dest
        have = packages.CACHE / dest.name
        if have.is_file() and sha256(have) == f['SHA256']:
            shutil.copyfile(have, dest)
        else:
            ubuntu_debs.fetch(PORTS + f['Filename'], dest, f['SHA256'])
        return dest
    with ThreadPoolExecutor(4) as pool:
        return list(pool.map(one, rows))


BUILD = r'''set -e
export DEBIAN_FRONTEND=noninteractive
cd /build
printf '#!/bin/sh\nexit 101\n' > /usr/sbin/policy-rc.d; chmod 755 /usr/sbin/policy-rc.d
apt-get -o Dir::Etc::SourceList=/dev/null -o Dir::Etc::SourceParts=/dev/null -o APT::Sandbox::User=root \
    -o Dpkg::Options::=--force-unsafe-io -o Dpkg::Use-Pty=false install -y --no-install-recommends $(cat debs.txt)
rm -rf pipewire
dpkg-source --no-check -x "$1" pipewire
cd pipewire
cp "/patches/$2" "debian/patches/${2#0001-}"
echo "${2#0001-}" >> debian/patches/series
patch -p1 --fuzz=0 --no-backup-if-mismatch < "/patches/$2"
{ cat "/patches/$3"; echo; cat debian/changelog; } > /build/changelog
cp /build/changelog debian/changelog
DEB_BUILD_OPTIONS="parallel=$4" dpkg-buildpackage -b -us -uc
'''


def remove(path):
    """Files of the root belong to a user namespace: remove them from inside one."""
    if path.exists():
        subprocess.run(['unshare', '--user', '--map-root-user', 'rm', '-rf', str(path)], check=True)


def build(out, work, cache, jobs):
    guest.check_host()
    base = sorted(TREE.glob('downloads/ubuntu-base-24.04.*-base-arm64.tar.gz'))
    if not base or not (INDEX / 'noble/InRelease').is_file():
        raise BuildError('run scripts/fetch-sources.py and scripts/fetch-ubuntu-index.py first (docs/BUILD.md)')
    if out.exists() and any(out.iterdir()):
        raise BuildError('%s is not empty' % out)
    if work.exists():
        raise BuildError('%s exists: remove it first' % work)
    lock = json.loads(packages.LOCK.read_text())['rebuilt']['pipewire']
    files = fetch_source()
    tree = work / 'build'
    tree.mkdir(parents=True)
    (work / 'root').mkdir()
    root = Root(work / 'root')
    packages.unpack_base(root, base[-1])
    rows = resolve(work, root.path / 'var/lib/dpkg/status')
    debs = fetch_debs(rows, cache)
    (tree / 'debs.txt').write_text('\n'.join('/debs/' + d.name for d in debs) + '\n')
    for f in files:
        shutil.copyfile(SOURCES / f, tree / f)
    entry = (PATCHES / CHANGELOG).read_text()
    epoch = int(parsedate_to_datetime(re.search(r'^ -- .*>  (.*)$', entry, re.M)[1]).timestamp())
    print('build dependencies: %d packages; log: %s' % (len(rows), work / 'build.log'), flush=True)
    with guest.Guest(root.path, epoch, work / 'build.log') as g:
        g.run(['bash', '-c', BUILD, 'build', DSC, PATCH, CHANGELOG, jobs],
              binds=[(tree, '/build'), (cache, '/debs'), (PATCHES, '/patches')])
    got = {d.name.split('_')[0]: d for d in tree.glob('*.deb')}
    want = sorted(r['package'] for r in lock['ubuntu'])
    out.mkdir(parents=True, exist_ok=True)
    sums = []
    for name in want:
        if name not in got:
            raise BuildError('the build made no %s' % name)
        version = subprocess.run(['dpkg-deb', '-f', got[name], 'Version'], check=True, capture_output=True, text=True).stdout.strip()
        if version != lock['version']:
            raise BuildError('%s has version %s, not %s' % (name, version, lock['version']))
        shutil.copyfile(got[name], out / got[name].name)
        sums.append('%s  %s\n' % (sha256(out / got[name].name), got[name].name))
    (out / 'SHA256SUMS').write_text(''.join(sums))
    (out / 'build.json').write_text(json.dumps({
        'version': lock['version'], 'source': {f: sha256(SOURCES / f) for f in files},
        'patch_sha256': sha256(PATCHES / PATCH), 'changelog_sha256': sha256(PATCHES / CHANGELOG), 'source_date_epoch': epoch,
        'build_packages': ['%s=%s' % (r['Package'], r['Version']) for r in rows]}, indent=1) + '\n')
    remove(work)
    print('%d packages in %s' % (len(want), out))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('out', nargs='?', type=Path, default=TREE / 'artifacts/pipewire-jnr1')
    ap.add_argument('--work', type=Path, default=TREE / 'output/pipewire-build')
    ap.add_argument('--cache', type=Path, default=TREE / 'cache/pipewire-build-debs')
    ap.add_argument('--jobs', type=int, default=os.cpu_count())
    a = ap.parse_args(argv)
    try:
        build(a.out.resolve(), a.work.resolve(), a.cache.resolve(), a.jobs)
    except (BuildError, guest.GuestError, RuntimeError) as e:
        print('build-pipewire:', e, file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
