# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Nano Reborn contributors
"""Install the locked arm64 packages of an edition into a fresh Ubuntu Base root.

manifests/image-packages.lock.json names every package of the image with version, address, size and SHA-256. One apt
run inside the root installs all of them from a local package folder, without network. Nothing is replayed or patched
afterwards, so dpkg's own records are right.
"""
import gzip
import json
import os
import subprocess
import tarfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import ubuntu_debs

from . import compile_python
from .common import BuildError, TREE, sha256

LOCK = TREE / 'manifests/image-packages.lock.json'
CACHE = TREE / 'cache/image-debs'
# earlier build steps keep packages here; a file is used only when its SHA-256 matches the lock
HAVE = ('cache/rootfs-debs', 'cache/runtime-debs', 'artifacts/jetson-desktop/debs', 'artifacts/jetson-desktop/edition-debs',
        'artifacts/nano-reborn-sdk/src/dl')
REPO = '/run/jnr-repo'
PY3COMPILE = '/usr/bin/py3compile'


def rows_for(lock, edition):
    """The lock rows of one edition, in name order."""
    if edition not in ('full', 'modern'):
        raise BuildError('unknown edition %r' % edition)
    rows = [r for r in lock['packages'] if edition in r.get('editions', (edition,))]
    names = [r['package'] for r in rows]
    if len(set(names)) != len(names):
        raise BuildError('image-packages.lock.json names a package twice for ' + edition)
    return sorted(rows, key=lambda r: r['package'])


def deb_name(row):
    return row['filename'].rsplit('/', 1)[1]


def deb_url(lock, row):
    return lock['archives'][row.get('archive', 'ubuntu')] + row['filename']


def moving_rows(lock, kit_lock):
    """Browsers: their publishers delete old versions, so the versions are the ones the desktop kit step fetched and
    checked against the publishers' signed indexes."""
    have = {}
    for section in kit_lock.values():
        for r in section if isinstance(section, list) else []:
            if isinstance(r, dict) and 'package' in r:
                have[r['package']] = r
    out = []
    for name in lock['moving']['packages']:
        r = have.get(name)
        if not r:
            raise BuildError('the desktop kit has no %s: run scripts/jetson-desktop-kit.py fetch (docs/BUILD.md section 5)' % name)
        out.append({'package': name, 'version': r['version'], 'architecture': r.get('architecture', 'arm64'),
                    'filename': r['filename'], 'size': r['size'], 'sha256': r['sha256'], 'publisher': r.get('repository')})
    return out


def fetch(lock, rows, jobs=4):
    """Put every deb of ROWS into the cache, from an earlier step's folder or from its publisher."""
    CACHE.mkdir(parents=True, exist_ok=True)

    def one(row):
        dest = CACHE / deb_name(row)
        if dest.is_file() and dest.stat().st_size == row['size'] and sha256(dest) == row['sha256']:
            return None
        dest.unlink(missing_ok=True)
        for d in HAVE:
            f = TREE / d / deb_name(row)
            if f.is_file() and f.stat().st_size == row['size'] and sha256(f) == row['sha256']:
                try:
                    os.link(f, dest)
                except FileExistsError:          # another build was faster; DEST may be F itself, so it is not written
                    pass
                except OSError:
                    dest.write_bytes(f.read_bytes())
                return None
        if row.get('publisher'):
            raise BuildError('%s is not in the desktop kit folders' % deb_name(row))
        return ubuntu_debs.fetch(deb_url(lock, row), dest, row['sha256'])

    with ThreadPoolExecutor(jobs) as pool:
        got = [u for u in pool.map(one, rows) if u]
    print('packages: %d, downloaded now: %d' % (len(rows), len(got)), flush=True)


def index(rows, out):
    """A Packages index over the cached debs; apt in the root reads it."""
    def stanza(row):
        f = CACHE / deb_name(row)
        text = subprocess.run(['dpkg-deb', '-f', str(f)], check=True, capture_output=True, text=True).stdout
        fields = dict(l.split(': ', 1) for l in text.splitlines() if ': ' in l and l[0] not in ' \t')
        if (fields['Package'], fields['Version']) != (row['package'], row['version']):
            raise BuildError('%s holds %s %s' % (f.name, fields['Package'], fields['Version']))
        return '%sFilename: ./%s\nSize: %d\nSHA256: %s\n' % (text, f.name, row['size'], row['sha256'])
    with ThreadPoolExecutor(4) as pool:
        text = '\n'.join(pool.map(stanza, rows))
    out.mkdir(parents=True, exist_ok=True)
    (out / 'Packages').write_text(text)
    with open(out / 'Packages.gz', 'wb') as f, gzip.GzipFile(fileobj=f, mode='wb', mtime=0) as z:
        z.write(text.encode())


def unpack_base(root, archive):
    """Unpack Ubuntu Base and record its file owners."""
    with tarfile.open(archive) as tf:
        members = tf.getmembers()
        for m in members:
            if m.pax_headers and any('acl' in k.lower() for k in m.pax_headers):
                raise BuildError('Ubuntu Base has access control lists, which this step would lose')
        tf.extractall(root.path, members=[m for m in members if not (m.isdev() or m.name.startswith(('dev/', './dev/')))],
                      filter='tar')
        for m in members:
            if (m.isfile() or m.isdir()) and (m.uid or m.gid):
                root.set_owner('/' + m.name.lstrip('./'), m.uid, m.gid)
            if m.isfile() or m.isdir():
                p = root.path / m.name
                if p.exists() and (p.stat().st_mode & 0o7777) != m.mode & 0o7777:
                    p.chmod(m.mode & 0o7777)


def undo_minimize(root, guest):
    """Ubuntu Base leaves out manuals, documents and translations. Lift that before the first package is installed."""
    for p in ('/etc/dpkg/dpkg.cfg.d/excludes', '/etc/update-motd.d/60-unminimize', '/usr/local/sbin/unminimize',
              '/usr/bin/unminimize'):
        if root.exists(p):
            root.remove(p)
    div = guest.run(['dpkg-divert', '--list', '/usr/bin/man'], capture=True).stdout
    if div.strip():
        if root.exists('/usr/bin/man'):
            root.remove('/usr/bin/man')
        guest.run(['dpkg-divert', '--quiet', '--remove', '--rename', '/usr/bin/man'], capture=True)


def add_groups(guest, groups):
    """Groups with fixed numbers. They come before the packages, whose own groups then take other numbers."""
    for name, gid in sorted(groups.items()):
        guest.run(['groupadd', '--system', '--gid', gid, name])


def installed(root):
    """{package: version} of the root's dpkg records."""
    out = {}
    for p in root.read('/var/lib/dpkg/status').decode().split('\n\n'):
        f = dict(l.split(': ', 1) for l in p.splitlines() if ': ' in l and l[0] != ' ')
        if f.get('Status') == 'install ok installed':
            out[f['Package']] = f['Version']
    return out


def install(root, guest, lock, rows, work):
    """Install ROWS with apt and check that the root holds exactly these versions."""
    base = installed(root)
    for name, version in lock['base_only'].items():
        if base.get(name) != version:
            raise BuildError('Ubuntu Base has %s %s, the lock expects %s' % (name, base.get(name), version))
    index(rows, work / 'repo')
    apt = ['-o', 'Dir::Etc::SourceList=/run/jnr-index/sources.list', '-o', 'Dir::Etc::SourceParts=/dev/null',
           '-o', 'Dir::State::Lists=/run/apt/lists', '-o', 'Dir::Cache=/run/apt/cache', '-o', 'APT::Sandbox::User=root',
           '-o', 'APT::Install-Recommends=false', '-o', 'Dpkg::Options::=--force-unsafe-io',
           '-o', 'Dpkg::Options::=--force-confnew', '-o', 'Dpkg::Use-Pty=false', '-o', 'Acquire::Languages=none',
           '-o', 'Dir::Etc::Preferences=/dev/null', '-o', 'Dir::Etc::PreferencesParts=/dev/null',
           '-o', 'Dir::Log=/run/apt/log']
    (work / 'repo/sources.list').write_text('deb [trusted=yes] file:/run/jnr-repo ./\n')
    # the index sits beside the debs only inside the root's own view of the folder
    binds = [(CACHE, REPO), (work / 'repo', '/run/jnr-index'),
             (Path(__file__).with_name('compile_python.py'), '/run/jnr-compile.py')]
    want = ['%s=%s' % (r['package'], r['version']) for r in rows]
    (work / 'repo/want').write_text('\n'.join(want) + '\n')
    # without SOURCE_DATE_EPOCH here: with it Python writes compiled files of another kind (checked by hash)
    script = '''set -e
unset SOURCE_DATE_EPOCH
mkdir -p /run/apt/lists/partial /run/apt/cache/archives/partial /run/apt/log
printf '#!/bin/sh\\nexit 101\\n' > /usr/sbin/policy-rc.d; chmod 755 /usr/sbin/policy-rc.d
apt-get "$@" update
# compile_python.py explains the stand-in for py3compile
dpkg-divert --quiet --local --rename --divert @TOOL@.real --add @TOOL@
printf '#!/bin/sh\\nfor a; do printf "%%s\\\\t" "$a"; done >> /run/jnr-py3compile; echo >> /run/jnr-py3compile\\n' > @TOOL@; chmod 755 @TOOL@
xargs -a /run/jnr-index/want apt-get "$@" install -y --reinstall --allow-downgrades --no-remove
rm @TOOL@
dpkg-divert --quiet --local --rename --divert @TOOL@.real --remove @TOOL@
python3 /run/jnr-compile.py list @TOOL@ /run/jnr-py3compile > /run/jnr-index/python-files
rm -f /usr/sbin/policy-rc.d
dpkg --audit > /run/audit; cat /run/audit; test ! -s /run/audit
'''.replace('@TOOL@', PY3COMPILE)
    for f in ('Packages', 'Packages.gz'):
        binds.append((work / 'repo' / f, REPO + '/' + f))
        (CACHE / f).touch()
    guest.run(['sh', '-c', script, 'install'] + apt, binds=binds)
    compile_python.compile_all(root, (work / 'repo/python-files').read_text().splitlines(), work)
    got = installed(root)
    expect = dict(lock['base_only'], **{r['package']: r['version'] for r in rows})
    if got != expect:
        diff = sorted(set(got.items()) ^ set(expect.items()))
        raise BuildError('installed packages differ from the lock: %s' % diff[:20])
    (work / 'packages.json').write_text(json.dumps(got, indent=1, sort_keys=True) + '\n')
    return got
