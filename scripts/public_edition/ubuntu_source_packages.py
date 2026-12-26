#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Nano Reborn contributors
"""Source code of the packages that the images carry unchanged.

The GPL (version 2, section 3) and the LGPL ask everybody who passes on a program to make its complete source available,
also when the program is unchanged. A pointer to Ubuntu is not enough: Ubuntu's archive deletes a version as soon as a
newer one replaces it. So the exact source packages are published on the same page as the images. Some packages contain
parts of other source packages, for example a statically linked C library; dpkg's Built-Using field names these, and
they belong to the complete source too.

  list      scripts/build-image.py writes /usr/share/doc/nano-reborn/UBUNTU-SOURCES.tsv with table(), from dpkg's records
  fetch     DIR UBUNTU-SOURCES.tsv...: download the source packages of these lists (both editions) into DIR
  pack      DIR OUT_DIR: put them into tar files below GitHub's 2 GiB limit, with SHA256SUMS

fetch takes Ubuntu's files from the snapshot that manifests/image-packages.lock.json was made from. The signed index of
that day gives their SHA-256. A version that is not in that index comes from Launchpad, Ubuntu's build service, and
the checksums from its .dsc. fetch may be started again: it keeps the complete files.
"""
import argparse
import gzip
import hashlib
import importlib.util
import re
import subprocess
import sys
import tarfile
import threading
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts'))
sys.path.insert(0, str(ROOT / 'scripts/public_edition'))
import ubuntu_debs  # noqa: E402

LIST = '/usr/share/doc/nano-reborn/UBUNTU-SOURCES.tsv'
UBUNTU, XTRADEB, MOZILLA = 'ubuntu-archive', 'XtraDeb PPA (Launchpad)', 'Mozilla APT repository'
NVIDIA = 'NVIDIA container toolkit repository'
XTRADEB_FILES = 'https://launchpad.net/~xtradeb/+archive/ubuntu/apps/+files/'
MOZILLA_FILES = 'https://archive.mozilla.org/pub/firefox/releases/%s/source/'
HEAD = ('# Source packages of the unchanged packages in this image: name, version, publisher, address.\n'
        '# Also those that a package contains parts of (its Built-Using field), so a name can have several versions.\n'
        '# The files are also in nano-reborn-ubuntu-sources-*.tar on the page that the image comes from, except those of\n'
        '# Mozilla (MPL-2.0) and NVIDIA\'s container toolkit (Apache-2.0): their address is the publisher\'s.\n')
VOLUME = 1900 * 1000 * 1000


def address(source, version, origin):
    if origin == UBUNTU:
        return 'https://launchpad.net/ubuntu/+source/%s/%s' % (source, urllib.parse.quote(version, safe=':~+'))
    if origin == XTRADEB:
        return XTRADEB_FILES + urllib.parse.quote(dsc_name(source, version))
    if origin == MOZILLA:
        return MOZILLA_FILES % re.sub(r'~build\d+$', '', version)
    if origin == NVIDIA:
        # both source packages carry the version of the toolkit release
        return 'https://github.com/NVIDIA/%s/tree/v%s' % (source, re.sub(r'-\d+$', '', version))
    raise SystemExit('%s %s: no source address known for packages of %s' % (source, version, origin))


def built_using(status):
    """{(source, version)} of the Built-Using fields of the installed packages. All of them are Ubuntu's."""
    out = set()
    for para in re.split(r'\n\s*\n', re.sub(r'\n[ \t]+', ' ', status)):          # a long field may go on in the next line
        field = re.search(r'^Built-Using:(.*)$', para, re.M)
        if field and re.search(r'^Status: \S+ \S+ installed$', para, re.M):
            for item in filter(None, map(str.strip, field[1].split(','))):
                m = re.fullmatch(r'(\S+) \(= (\S+)\)', item)
                if not m:
                    raise SystemExit('Built-Using field not understood: %s' % item)
                out.add((m[1], m[2]))
    return out


def table(edition, status):
    """The text of UBUNTU-SOURCES.tsv from dpkg's status file. A package of an unknown publisher stops the build."""
    from source_archive import ubuntu_sources
    rows = {(r['source'], r['version'], origin) for origin, rows in ubuntu_sources({edition: status}).items()
            if origin != 'project' for r in rows}
    rows |= {(s, v, UBUNTU) for s, v in built_using(status)}
    return HEAD + ''.join('%s\t%s\t%s\t%s\n' % (s, v, o, address(s, v, o)) for s, v, o in sorted(rows))


def read_tables(paths):
    """{(source, version, publisher)} of several lists."""
    out = set()
    for p in paths:
        for line in Path(p).read_text().splitlines():
            if line and not line.startswith('#'):
                out.add(tuple(line.split('\t')[:3]))
    return sorted(out)


def dsc_name(source, version):
    return '%s_%s.dsc' % (source, version.split(':', 1)[-1])


def sources_index(text):
    """{(source, version): (folder, [(file, SHA-256)])} of a Sources index."""
    out = {}
    for para in text.split('\n\n'):
        name = re.search(r'^Package: (\S+)$', para, re.M)
        if name:
            out[name[1], re.search(r'^Version: (\S+)$', para, re.M)[1]] = (
                re.search(r'^Directory: (\S+)$', para, re.M)[1], checksums(para))
    return out


def checksums(text):
    """[(file, SHA-256)] of the Checksums-Sha256 field of a .dsc or of an index entry."""
    m = re.search(r'^Checksums-Sha256:[ ]*\n((?: .*\n?)+)', text, re.M)
    if not m:
        raise SystemExit('no Checksums-Sha256 field')
    rows = [(n, h) for h, n in re.findall(r'^ ([0-9a-f]{64}) \d+ (\S+)$', m[1], re.M)]
    if any('/' in n or n.startswith('.') for n, _ in rows):
        raise SystemExit('a source package names a file outside its folder')
    return rows


def snapshot_index(folder):
    """The Sources indexes of the pinned snapshot; each must match the InRelease file that fetch-ubuntu-index.py pins."""
    spec = importlib.util.spec_from_file_location('fetch_ubuntu_index', ROOT / 'scripts/fetch-ubuntu-index.py')
    fui = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fui)
    out = {}
    for suite, pin in fui.INRELEASE.items():
        rel = folder / suite / 'InRelease'
        ubuntu_debs.fetch('%sdists/%s/InRelease' % (fui.SNAPSHOT, suite), rel, pin)
        subprocess.run(['gpgv', '--keyring', fui.KEYRING, str(rel)], check=True, capture_output=True)
        for comp in ('main', 'universe'):
            path = comp + '/source/Sources.gz'
            want = re.search(r'^ ([0-9a-f]{64}) +\d+ %s$' % re.escape(path), rel.read_text(), re.M)[1]
            f = folder / suite / (comp + '-Sources.gz')
            if not have(f, want):
                ubuntu_debs.fetch('%sdists/%s/%s' % (fui.SNAPSHOT, suite, path), f, want)
            out.update(sources_index(gzip.decompress(f.read_bytes()).decode()))
    return out


def have(path, sha256):
    if not path.is_file():
        return False
    with path.open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest() == sha256


def fetch(out, lists, jobs=4):
    out = Path(out)
    index = snapshot_index(out / 'index')
    rows = read_tables(lists)
    alone = {source: threading.Lock() for source, _, _ in rows}      # versions of one source package share files

    def one(row):
        with alone[row[0]]:
            return complete(row)

    def complete(row):
        source, version, origin = row
        if origin not in (UBUNTU, XTRADEB):
            return None                          # address() names the publisher's place
        folder = out / 'files' / source
        folder.mkdir(parents=True, exist_ok=True)
        if origin == UBUNTU and (source, version) in index:
            place, files = index[source, version]
            base = ubuntu_debs.SNAPSHOT + urllib.parse.quote(place) + '/'
        else:
            base = XTRADEB_FILES if origin == XTRADEB else ubuntu_debs.LAUNCHPAD
            dsc = folder / dsc_name(source, version)
            if not dsc.is_file():
                with urllib.request.urlopen(base + urllib.parse.quote(dsc.name), timeout=60) as r:
                    data = r.read()
                checksums(data.decode())         # refuse an error page
                dsc.write_bytes(data)
            files = checksums(dsc.read_text())
        for name, sha256 in files:
            if not have(folder / name, sha256):
                ubuntu_debs.fetch(base + urllib.parse.quote(name), folder / name, sha256)
        return source

    failed, done = [], 0
    with ThreadPoolExecutor(jobs) as pool:
        for row, job in [(r, pool.submit(one, r)) for r in rows]:
            try:
                done += job.result() is not None
            except (OSError, RuntimeError, SystemExit) as e:
                failed.append('%s %s: %s' % (row[0], row[1], e))
    print('source packages: %d complete, %d failed' % (done, len(failed)))
    if failed:
        raise SystemExit('\n'.join(failed))


def volumes(files, limit):
    """Split [(name, size)] into lists that stay below LIMIT, in the given order. A tar has up to 1 KiB more per file."""
    out, room = [], 0
    for name, size in files:
        need = size + 2048
        if need > limit:
            raise SystemExit('%s is larger than one volume' % name)
        if need > room:
            out.append([])
            room = limit
        out[-1].append(name)
        room -= need
    return out


def pack(src, out, limit=VOLUME):
    top, out = Path(src) / 'files', Path(out)
    files = [(str(p.relative_to(top)), p.stat().st_size) for p in sorted(top.rglob('*')) if p.is_file()]
    if any(n.endswith('.partial') for n, _ in files):
        raise SystemExit('unfinished downloads in %s: run fetch again' % top)
    out.mkdir(parents=True, exist_ok=True)
    sums = []
    for i, names in enumerate(volumes(files, limit), 1):
        path = out / ('nano-reborn-ubuntu-sources-%02d.tar' % i)
        with tarfile.open(path, 'w', format=tarfile.GNU_FORMAT) as tf:
            for n in names:
                ti = tf.gettarinfo(top / n, n)
                ti.uid = ti.gid = ti.mtime = 0
                ti.uname = ti.gname = ''
                ti.mode = 0o644
                with (top / n).open('rb') as f:
                    tf.addfile(ti, f)
        with path.open('rb') as f:
            sums.append('%s  %s\n' % (hashlib.file_digest(f, 'sha256').hexdigest(), path.name))
    (out / 'SHA256SUMS').write_text(''.join(sums))
    print('%d files in %d volumes' % (len(files), len(sums)))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest='cmd', required=True)
    f = sub.add_parser('fetch')
    f.add_argument('dir')
    f.add_argument('lists', nargs='+', help='UBUNTU-SOURCES.tsv of each image')
    f.add_argument('--jobs', type=int, default=4)
    p = sub.add_parser('pack')
    p.add_argument('dir')
    p.add_argument('out')
    a = ap.parse_args(argv)
    if a.cmd == 'fetch':
        fetch(a.dir, a.lists, a.jobs)
    else:
        pack(a.dir, a.out)


if __name__ == '__main__':
    main()
