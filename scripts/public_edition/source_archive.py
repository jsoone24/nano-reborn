#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Nano Reborn contributors
"""Build the corresponding-source tree for the public Full and Modern images.

  source_archive.py build OUT [--kernels DIR] [--image EDITION=IMG ...] [--dpkg-status EDITION=FILE ...] [--replace]
  source_archive.py check OUT

`build` writes OUT/<component>/ for every GPL/LGPL component:
the upstream archive (hard link or copy of the local download, sha256-checked against the manifest or builder pin that
records it), the project patches in apply order (series files), the build configuration and the build scripts.
Everything comes from this checkout and from what its public steps download: scripts/fetch-sources.py,
scripts/nano-reborn-sdk-kit.py sources and examples/multimedia_gaps2/inputs.py. PipeWire's Ubuntu source package is
downloaded here. The exact kernel configurations are taken from DIR/v116.9/build/.config and DIR/v97/build/.config,
the output folders of scripts/build-release-kernel.sh (default artifacts/release-kernel).

NVIDIA public-source members (R32.7.6 and R36.4.4 public_sources.tbz2) are verified (outer sha256, member sha1 from
NVIDIA's public_sources_sha.txt, member sha256 where a project lock records it) and shipped as an "open" subset:
every file whose licence header is NVIDIA's own non-open licence is left out and listed (path, sha256) in
SOURCES.json, so nothing under that licence is redistributed. The archives themselves are not passed on whole: those
headers forbid distribution without a licence agreement from NVIDIA, and we found no licence text in the archives that
permits it. Our builds do not compile any of the left-out files (left_out_notes).

OUT also gets SOURCES.json (machine-readable list), README.txt, SOURCE.txt (text for
/usr/share/doc/nano-reborn/SOURCE, with a <SOURCE-SHA256> placeholder, which scripts/image/steps.py
fills in with the SHA-256 of SHA256SUMS) and SHA256SUMS.
The tree is built in OUT.partial and renamed to OUT only after the self-checks pass:
  - licence check: no file, and no member of any archive in OUT (recursively), carries an NVIDIA non-open licence
    header (SPDX LicenseRef-Nvidia..., "NVIDIA Proprietary", the "licensors retain all intellectual property" notice);
  - every file listed in SHA256SUMS matches;
  - privacy: no personal e-mail address and no host home-directory path in any file outside the
    pristine upstream archives. An address is upstream when it occurs in a pristine archive of the tree (or sits at a
    non-free-mail domain seen there).
Before the checks, a privacy scrub rewrites the archive's copies of project files (never the repository inputs):
patch authorship lines with a non-upstream address become "Nano Reborn contributors <nano-reborn@invalid>" (tag kept,
code hunks untouched), other personal addresses the same, host paths $NR_BUILD_ROOT/. SOURCES.json "scrubbed" lists
every change. Every patch series is then applied to its pristine tree in a temporary directory; a scrubbed patch is
first dry-run in its pinned and its scrubbed form and both must give the same result.
The report goes to OUT.parent/<OUT.name>-checks.json.

`--image full=PATH.img` reads /var/lib/dpkg/status from the image's root partition with debugfs (no mount, no root)
to list the Ubuntu archive source packages the image ships unchanged; `--dpkg-status full=FILE` takes the file
directly. Without either, SOURCES.json points to the list in the image: scripts/image/steps.py writes
UBUNTU-SOURCES.tsv from the packages of the finished image.

Deterministic: files are written in sorted order, every tar this script creates is sorted, owned by 0:0 with mtime
SOURCE_DATE_EPOCH, and xz-compressed with a fixed preset.
"""
import argparse
import ast
import bz2
import hashlib
import io
import json
import lzma
import os
import re
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(1, str(ROOT / 'examples/multimedia_gaps2'))
import inputs as media_inputs  # noqa: E402
sys.path.append(str(ROOT / 'scripts'))
import build_nvidia_lgpl as lgpl  # noqa: E402
from kernel_sources import (KERNEL_CHAIN, KERNELS, SOURCE_DATE_EPOCH, Repo, _patch, kernel_src_pin,  # noqa: E402
                            linux_files, lock_sha, nvidia_files, sha256_bytes, sha256_file, write_tar_xz)
from prepare_swaps import NVGST, NVGST_SOURCE  # noqa: E402

SCHEMA = 'nano-reborn-sources-v1'
EDITIONS = ('full', 'modern')
BOTH = list(EDITIONS)

# ---------------------------------------------------------------------------------------------------------------
# Licence markers. A hit in a file (or archive member) means NVIDIA's own non-open licence: never shipped.
# The names are report codes; they must not match the patterns themselves (SOURCES.json carries them). This file is in the
# archive too, so the patterns must not match their own text.
LICENCE_MARKERS = [
    ('spdx-licenceref-nv', re.compile(rb'SPDX-License-Identifier:[^\n]*LicenseRef-N[v]idia', re.I)),
    ('spdx-nv-prop', re.compile(rb'SPDX-License-Identifier:[^\n]*NVIDIA[ _-]*Proprietary', re.I)),
    ('nv-licensors-notice',
     re.compile(rb'NVIDIA[\s*#/;!-]+CORPORATION[\s*#/;!-]+and[\s*#/;!-]+its[\s*#/;!-]+licensors[\s*#/;!-]+retain[\s*#/;!-]+all',
                re.I)),
    # a header line that starts with the label (comment leaders allowed); identifiers such as
    # VK_DRIVER_ID_NVIDIA_PROPRIETARY in FFmpeg's Vulkan code do not match
    ('nv-prop-header-line', re.compile(rb'^[ \t*#/;!-]*NVIDIA[ \t]+Proprietary\b', re.I | re.M)),
]
SCAN_BYTES = 1 << 20          # licence headers sit at the top; read at most 1 MiB of each file
ARCHIVE_SUFFIXES = ('.tar', '.tar.xz', '.txz', '.tar.gz', '.tgz', '.tar.bz2', '.tbz2', '.tbz')
EMAIL = re.compile(rb'[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}')


def licence_hit(data):
    """First licence marker found in data (bytes), or None."""
    head = data[:SCAN_BYTES]
    for name, rx in LICENCE_MARKERS:
        if rx.search(head):
            return name
    return None


def is_archive_name(name):
    return name.lower().endswith(ARCHIVE_SUFFIXES)


def open_tar_bytes(data):
    """tarfile over bytes with any supported compression; None if it is not a tar archive."""
    try:
        return tarfile.open(fileobj=io.BytesIO(data), mode='r:*')
    except (tarfile.TarError, EOFError, OSError, lzma.LZMAError):
        return None


def scan_tar(tf, where, hits, depth=0):
    """Licence scan of every regular member of an open tarfile, recursing into nested archives."""
    for m in tf:
        if not m.isfile():
            continue
        f = tf.extractfile(m)
        if f is None:
            continue
        name = f'{where}!{m.name}'
        if is_archive_name(m.name) and depth < 4:
            data = f.read()
            inner = open_tar_bytes(data)
            if inner is not None:
                with inner:
                    scan_tar(inner, name, hits, depth + 1)
                continue
        else:
            data = f.read(SCAN_BYTES)
        hit = licence_hit(data)
        if hit:
            hits.append({'file': name, 'marker': hit})


def scan_path(p, rel, hits):
    if is_archive_name(p.name):
        try:
            tf = tarfile.open(p, mode='r:*')
        except (tarfile.TarError, OSError, lzma.LZMAError, EOFError):
            tf = None
        if tf is not None:
            with tf:
                scan_tar(tf, rel, hits)
            return
    with open(p, 'rb') as f:
        hit = licence_hit(f.read(SCAN_BYTES))
    if hit:
        hits.append({'file': rel, 'marker': hit})


def licence_check(out):
    """All licence hits in the tree (files and archive members, recursively)."""
    hits = []
    for p in sorted(Path(out).rglob('*')):
        if p.is_file() and not p.is_symlink():
            scan_path(p, str(p.relative_to(out)), hits)
    return hits


# ---------------------------------------------------------------------------------------------------------------
# Privacy scrub: no personal names or e-mail addresses and no host paths in the archive.
# Applied only to the copies the archive writes; the repository's pinned inputs are never changed.

PLACEHOLDER_ADDR = b'nano-reborn@invalid'
PLACEHOLDER_ID = b'Nano Reborn contributors <nano-reborn@invalid>'
HOST_REPL = b'$NR_BUILD_ROOT/'
HOST_PATHS = [re.compile(rb'/home/[A-Za-z0-9._-]+/'),
              re.compile(rb'/mnt/[a-z]/Users/[^/\s\'"]+/'),
              re.compile(rb'\b[A-Za-z]:(?:\\\\|\\|/)Users(?:\\\\|\\|/)[^\\/\s\'"]+(?:\\\\|\\|/)')]
# free-mail providers: an address there is personal unless that exact address is in a pristine upstream archive
FREEMAIL = {'gmail.com', 'googlemail.com', 'outlook.com', 'hotmail.com', 'live.com', 'msn.com', 'yahoo.com',
            'icloud.com', 'me.com', 'mac.com', 'protonmail.com', 'proton.me', 'pm.me', 'qq.com', '163.com', '126.com',
            'naver.com', 'daum.net', 'hanmail.net', 'kakao.com', 'gmx.de', 'gmx.net', 'web.de', 'mail.ru', 'yandex.ru',
            'aol.com', 'fastmail.com', 'zoho.com', 'foxmail.com', 'sina.com'}
# systemd instance names such as getty@tty1.service look like addresses
UNIT_SUFFIXES = ('.service', '.target', '.socket', '.timer', '.path', '.mount', '.device', '.slice', '.scope',
                 '.swap', '.automount')
TAG_LINE = re.compile(rb'^(From|Author|Signed-off-by|Co-developed-by|Reviewed-by|Tested-by|Acked-by|Reported-by|'
                      rb'Suggested-by|Co-Authored-By|Cc)(:[ \t]*)([^\n]*)$', re.I | re.M)
NAME_ADDR = re.compile(rb"(?:(?:[A-Z][\w.'-]*[ \t]+){1,4})?<(" + EMAIL.pattern + rb')>')


def header_overlays(repo):
    """-> the device tree sources of the 40-pin header, as paths in the repository."""
    return [str(p.relative_to(repo.root)) for p in sorted(repo.path('kernel/dt/jetson-io').glob('*.dts*'))]


class Allow:
    """Upstream addresses: every address that occurs in a pristine upstream archive of the tree."""

    def __init__(self, addrs):
        self.addrs = {a.lower() for a in addrs}
        self.domains = {a.split('@', 1)[1] for a in self.addrs} - FREEMAIL

    @staticmethod
    def is_address(addr):
        return not addr.lower().endswith(UNIT_SUFFIXES)

    def upstream(self, addr):
        """Exact rule (patch authorship lines): the address itself occurs in a pristine archive."""
        return addr.lower() in self.addrs

    def personal(self, addr):
        """General rule: not an upstream address and not at an upstream/vendor domain (free-mail never counts)."""
        a = addr.lower()
        if not self.is_address(a) or a in self.addrs:
            return False
        dom = a.split('@', 1)[1]
        return dom in FREEMAIL or dom not in self.domains


def addresses_in(data):
    return {m.decode('latin-1').lower() for m in EMAIL.findall(data)}


def archive_addresses(path):
    """Every address in a file or in every member of a tar archive (one level of nested archives)."""
    found = set()
    path = Path(path)
    if is_archive_name(path.name):
        with tarfile.open(path, mode='r:*') as tf:
            for m in tf:
                if not m.isfile():
                    continue
                data = tf.extractfile(m).read()
                inner = open_tar_bytes(data) if is_archive_name(m.name) else None
                if inner is not None:
                    with inner:
                        for im in inner:
                            if im.isfile():
                                found |= addresses_in(inner.extractfile(im).read())
                else:
                    found |= addresses_in(data)
    else:
        found |= addresses_in(path.read_bytes())
    return found


def is_patch_name(rel):
    return rel.endswith(('.patch', '.diff'))


def patch_header_end(data):
    """Offset where the diff starts (first 'diff ' line, 'Index: ' line or '--- '/'+++ ' pair)."""
    lines = data.splitlines(keepends=True)
    off = 0
    for i, line in enumerate(lines):
        if line.startswith((b'diff ', b'Index: ')) or (
                line.startswith(b'--- ') and i + 1 < len(lines) and lines[i + 1].startswith(b'+++ ')):
            return off
        off += len(line)
    return len(data)


def _scrub_text(data, allow, changes):
    def name_addr(m):
        if allow.personal(m.group(1).decode('latin-1')):
            changes['personal-email'] = changes.get('personal-email', 0) + 1
            return PLACEHOLDER_ID
        return m.group(0)

    def bare(m):
        if allow.personal(m.group(0).decode('latin-1')):
            changes['personal-email'] = changes.get('personal-email', 0) + 1
            return PLACEHOLDER_ADDR
        return m.group(0)

    data = NAME_ADDR.sub(name_addr, data)
    data = EMAIL.sub(bare, data)
    for rx in HOST_PATHS:
        data, n = rx.subn(HOST_REPL, data)
        if n:
            changes['host-path'] = changes.get('host-path', 0) + n
    return data


def scrub_bytes(rel, data, allow):
    """(new bytes, {kind: count}). Patches: only the header (mail headers, commit message, diffstat) changes;
    authorship lines whose address is not an upstream address become the project identity, tag kept."""
    changes = {}
    if not is_patch_name(rel):
        return _scrub_text(data, allow, changes), changes
    k = patch_header_end(data)
    head, body = data[:k], data[k:]

    def tag(m):
        addrs = [a.decode('latin-1') for a in EMAIL.findall(m.group(3))]
        if any(Allow.is_address(a) and not allow.upstream(a) for a in addrs):
            changes['patch-authorship-line'] = changes.get('patch-authorship-line', 0) + 1
            return m.group(1) + b': ' + PLACEHOLDER_ID
        return m.group(0)

    head = TAG_LINE.sub(tag, head)
    head = _scrub_text(head, allow, changes)
    return head + body, changes


def privacy_counts(data, allow):
    emails = sum(1 for a in EMAIL.findall(data) if allow.personal(a.decode('latin-1')))
    paths = sum(len(rx.findall(data)) for rx in HOST_PATHS)
    return emails, paths


def privacy_check(out, pristine, allow):
    """Personal e-mail addresses and host paths in every file of the tree that is not a pristine upstream archive
    (archives made by the project are read member by member)."""
    rows = []
    out = Path(out)
    for p in sorted(out.rglob('*')):
        rel = str(p.relative_to(out))
        if not p.is_file() or rel in pristine:
            continue
        if is_archive_name(p.name):
            with tarfile.open(p, mode='r:*') as tf:
                for m in tf:
                    if m.isfile():
                        e, h = privacy_counts(tf.extractfile(m).read(), allow)
                        if e or h:
                            rows.append({'file': f'{rel}!{m.name}', 'personal_emails': e, 'host_paths': h})
            continue
        e, h = privacy_counts(p.read_bytes(), allow)
        if e or h:
            rows.append({'file': rel, 'personal_emails': e, 'host_paths': h})
    return rows


# ---------------------------------------------------------------------------------------------------------------
# Patch series apply check (scrubbed patches must apply exactly as the pinned ones)

def series_lines(path):
    return [l.strip() for l in Path(path).read_text().splitlines() if l.strip() and not l.startswith('#')]


def apply_series(tree, comp_dir, names, originals, tmp):
    """Apply names (series entries relative to comp_dir) to tree in order. For a scrubbed patch, first dry-run
    the pinned bytes and the archive bytes and require the same exit code and output. Returns a record."""
    rec = {'patches': len(names), 'applied': 0, 'scrubbed_compared': 0, 'compared': [], 'failures': []}
    for n in names:
        pfile = Path(comp_dir) / n
        rel = f'{Path(comp_dir).name}/{n}'
        if rel in originals:
            orig = Path(tmp) / 'pinned.patch'
            orig.write_bytes(originals[rel])
            a, b = _patch(tree, orig, True), _patch(tree, pfile, True)
            same = a[0] == b[0] and a[1].replace(str(orig).encode(), b'') == b[1].replace(str(pfile).encode(), b'')
            rec['scrubbed_compared'] += 1
            rec['compared'].append(rel)
            if not same:
                rec['failures'].append({'patch': rel, 'why': 'dry-run differs between pinned and scrubbed bytes'})
        rc, out = _patch(tree, pfile, False)
        if rc:
            rec['failures'].append({'patch': rel, 'why': 'does not apply', 'output': out.decode(errors='replace')[-600:]})
            break
        rec['applied'] += 1
    return rec


# ---------------------------------------------------------------------------------------------------------------
# Deterministic tar writing

def tar_entries_from(tf, keep=None):
    """Regular files and symlinks of an open tarfile as write_tar_xz entries (keep(name, data) -> bool filter)."""
    rows = []
    for m in tf:
        if m.isdir():
            continue
        if m.issym():
            rows.append({'name': m.name, 'data': None, 'link': m.linkname})
            continue
        if not m.isfile():
            continue
        data = tf.extractfile(m).read()
        if keep is None or keep(m.name, data):
            rows.append({'name': m.name, 'data': data, 'mode': 0o755 if m.mode & 0o111 else 0o644})
    return rows


# ---------------------------------------------------------------------------------------------------------------
# Output tree

class Tree:
    def __init__(self, out):
        self.out = Path(out)
        self.project_files = set()      # files authored by the project (privacy scrub scope)
        self.pristine = set()           # upstream archives/files as published (address allowlist source)
        self.recs = {}                  # rel -> record dict of write() (updated in place by the scrub)
        self.originals = {}             # rel -> bytes before the scrub (only for changed files)

    def _dst(self, rel):
        d = self.out / rel
        d.parent.mkdir(parents=True, exist_ok=True)
        if d.exists():
            raise SystemExit(f'{rel}: written twice')
        return d

    def write(self, rel, data, mode=0o644, project=False):
        if isinstance(data, str):
            data = data.encode()
        d = self._dst(rel)
        d.write_bytes(data)
        os.chmod(d, mode)
        os.utime(d, (SOURCE_DATE_EPOCH, SOURCE_DATE_EPOCH))
        rec = {'file': rel, 'sha256': sha256_bytes(data), 'bytes': len(data)}
        if project:
            self.project_files.add(rel)
            self.recs[rel] = rec
        return rec

    def rewrite(self, rel, data):
        """Replace a written project file (privacy scrub); the record keeps the pinned input's sha256."""
        d = self.out / rel
        rec = self.recs[rel]
        mode = d.stat().st_mode & 0o777
        self.originals[rel] = d.read_bytes()
        d.write_bytes(data)
        os.chmod(d, mode)
        os.utime(d, (SOURCE_DATE_EPOCH, SOURCE_DATE_EPOCH))
        rec['pinned_sha256'] = rec['sha256']
        rec['sha256'] = sha256_bytes(data)
        rec['bytes'] = len(data)
        rec['scrubbed'] = True

    def place(self, rel, src, want_sha, pristine=True):
        """Hard-link (else copy) a cached upstream file after checking its sha256."""
        if pristine:
            self.pristine.add(rel)
        src = Path(src)
        if not src.is_file():
            raise FileNotFoundError(str(src))
        got = sha256_file(src)
        if got != want_sha:
            raise SystemExit(f'{src}: sha256 {got} != recorded {want_sha}')
        d = self._dst(rel)
        try:
            os.link(src, d)
        except OSError:
            shutil.copyfile(src, d)
            os.chmod(d, 0o644)
            os.utime(d, (SOURCE_DATE_EPOCH, SOURCE_DATE_EPOCH))
        return {'file': rel, 'sha256': got, 'bytes': d.stat().st_size}

    def tar_xz(self, rel, entries, project=False, pristine=False):
        d = self._dst(rel)
        write_tar_xz(d, entries)
        if project:
            self.project_files.add(rel)
        if pristine:
            self.pristine.add(rel)
        return {'file': rel, 'sha256': sha256_file(d), 'bytes': d.stat().st_size}


# ---------------------------------------------------------------------------------------------------------------
# NVIDIA public sources: verified members, open subsets

def read_outer_members(outer, want):
    """{member: bytes} for the wanted members of an outer public_sources.tbz2 (one streaming pass)."""
    got = {}
    with tarfile.open(outer, mode='r|bz2') as tf:
        for m in tf:
            if m.name in want and m.isfile():
                got[m.name] = tf.extractfile(m).read()
    missing = sorted(set(want) - set(got))
    if missing:
        raise SystemExit(f'{outer}: members not found: {missing}')
    return got


def sha1_table(text):
    rows = {}
    for line in text.decode().splitlines():
        parts = line.split()
        if len(parts) == 2:
            rows[parts[1].lstrip('*')] = parts[0]
    return rows


def open_subset(member_bytes, prefixes=None):
    """Split an NVIDIA source member into the open files and the files under NVIDIA's own licence.
    Returns (entries, removed). A nested archive with any hit is removed whole. prefixes limits the kept paths."""
    tf = open_tar_bytes(member_bytes)
    if tf is None:
        raise SystemExit('not a tar archive')
    removed = []

    def keep(name, data):
        if prefixes is not None and not name.startswith(tuple(prefixes)):
            return False
        hit = None
        if is_archive_name(name):
            inner = open_tar_bytes(data)
            if inner is not None:
                hits = []
                with inner:
                    scan_tar(inner, name, hits)
                hit = hits[0]['marker'] if hits else None
        else:
            hit = licence_hit(data)
        if hit:
            removed.append({'path': name, 'sha256': sha256_bytes(data), 'reason': hit})
            return False
        return True

    with tf:
        rows = tar_entries_from(tf, keep)
    if prefixes is not None:
        rows = [r for r in rows if r['name'].startswith(tuple(prefixes))]
    return rows, sorted(removed, key=lambda r: r['path'])


MMAPI = 'nvidia-l4t-jetson-multimedia-api'


def left_out_notes(up, avoided=(), how='', reads=(), others='No step of our build uses {them}.'):
    """What the files left out of a member mean for the build of its component.
    up: record of nvidia_subset(). avoided: left-out files that NVIDIA's build compiles or includes and ours does not,
    with the reason in how. reads: interface headers under NVIDIA's own licence that our build includes, left out here or
    from elsewhere. others: what is said of the remaining left-out files."""
    gone = [r['path'] for r in up['derived_from']['left_out_nvidia_licence']]
    names = {Path(p).name for p in gone}
    if set(avoided) - names:
        raise SystemExit(f'{up["file"]}: not among the left-out files: {sorted(set(avoided) - names)}')
    notes = []
    if gone:
        notes.append(f'Left out, because {"it is" if len(gone) == 1 else "they are"} under NVIDIA\'s own licence: '
                     + ', '.join(gone) + '. NVIDIA publishes them in the archive named under derived_from.')
    if avoided:
        notes.append(f'NVIDIA\'s build uses {" and ".join(avoided)}; ours does not: {how}')
    rest = [p for p in gone if Path(p).name not in set(avoided) | set(reads)]
    if rest:
        notes.append(others.format(them='the other left-out files' if len(rest) < len(gone) else 'the left-out files'))
    if reads:
        notes.append(f'The build includes interface headers that are under NVIDIA\'s own licence and not in this archive: '
                     f'{", ".join(sorted(reads))}. {HEADERS_FROM}')
    return notes


HEADERS_FROM = (f'NVIDIA publishes nvbufsurface.h, nvbufsurftransform.h and gstnvdsseimeta.h in the package {MMAPI} of R36.4.4, '
                f'nvbuf_utils.h in the same package of R32.7.6, the R32.7.6 nvbufsurface.h in gst-nvvideo4linux2_src.tbz2 '
                f'of its public sources, and cuda.h and cudaGL.h in the CUDA Toolkit (for R32.7.6 the package cuda-cudart-dev-10-2).')


# ---------------------------------------------------------------------------------------------------------------
# Kernel build chain

KERNEL_BUILDS = 'artifacts/release-kernel'          # scripts/build-release-kernel.sh SOURCES DIR/<kernel> <kernel>


# Comments of project files as they are published: file name -> [(old, new)]
PROJECT_TEXT = {}


def published(rel, data):
    """The bytes of a project file as published (PROJECT_TEXT)."""
    for old, new in PROJECT_TEXT.get(Path(rel).name, ()):
        if data.count(old.encode()) != 1:
            raise SystemExit(f'{rel}: {old[:50]!r} not found once')
        data = data.replace(old.encode(), new.encode())
    return data


# ---------------------------------------------------------------------------------------------------------------
# Ubuntu archive packages (dpkg status)

def parse_dpkg_status(text):
    pkgs = []
    for para in re.split(r'\n\s*\n', text):
        f = {}
        key = None
        for line in para.splitlines():
            if line[:1] in (' ', '\t') and key:
                continue
            k, sep, v = line.partition(':')
            if sep:
                key = k.strip()
                f[key] = v.strip()
        if not f.get('Package'):
            continue
        status = f.get('Status', '').split()
        if status[-1:] != ['installed']:
            continue
        src, ver = f['Package'], f.get('Version', '')
        if f.get('Source'):
            m = re.match(r'(\S+)(?:\s+\((\S+)\))?', f['Source'])
            src = m.group(1)
            if m.group(2):
                ver = m.group(2)
        pkgs.append({'package': f['Package'], 'version': f.get('Version', ''), 'source': src, 'source_version': ver,
                     'maintainer': f.get('Maintainer', '')})
    return pkgs


def classify(pkg):
    """Where an installed package comes from: project, a named third-party repository, or the Ubuntu archive."""
    m, v = pkg['maintainer'].lower(), pkg['version']
    if 'jnr' in v or 'nano reborn' in m:
        return 'project'
    if 'xtradeb' in v or 'xtradeb' in m:
        return 'XtraDeb PPA (Launchpad)'
    if '~mt' in v:
        return 'Mozilla Team PPA (Launchpad)'
    if m.startswith('mozilla <'):
        return 'Mozilla APT repository'
    if m.startswith('nvidia'):
        return 'NVIDIA container toolkit repository'
    return 'ubuntu-archive'


def ubuntu_sources(statuses):
    """statuses: {edition: dpkg status text}. Source packages per origin, with the editions that ship them."""
    rows = {}
    for ed, text in sorted(statuses.items()):
        for p in parse_dpkg_status(text):
            origin = classify(p)
            key = (origin, p['source'], p['source_version'])
            r = rows.setdefault(key, {'source': p['source'], 'version': p['source_version'], 'origin': origin,
                                      'editions': set(), 'binaries': set()})
            r['editions'].add(ed)
            r['binaries'].add(p['package'])
    out = {}
    for (origin, _, _), r in sorted(rows.items()):
        out.setdefault(origin, []).append({'source': r['source'], 'version': r['version'],
                                           'editions': sorted(r['editions']), 'binary_packages': sorted(r['binaries'])})
    return out


def dpkg_status_from_image(img):
    """/var/lib/dpkg/status of the root partition of a disk image, read with debugfs (no mount)."""
    sf = subprocess.run(['/sbin/sfdisk', '-J', str(img)], capture_output=True, text=True)
    if sf.returncode:
        raise SystemExit(f'sfdisk {img}: {sf.stderr.strip()}')
    table = json.loads(sf.stdout)['partitiontable']
    parts = table['partitions']
    root = next((p for p in parts if p.get('name') == 'JNR-ROOT'), parts[0])
    off = root['start'] * table.get('sectorsize', 512)
    r = subprocess.run(['/sbin/debugfs', '-R', 'cat /var/lib/dpkg/status', f'{img}?offset={off}'], capture_output=True)
    if r.returncode or not r.stdout:
        raise SystemExit(f'debugfs {img}: {r.stderr.decode(errors="replace").strip()}')
    return r.stdout.decode('utf-8', errors='replace')


# ---------------------------------------------------------------------------------------------------------------
# Inputs (pins come from the manifests / builder files that record them)

# arguments of left_out_notes() for both nveglglessink builds
NO_JITTER = (['gstegljitter.c', 'gstegljitter.h'],
             'jnr_frame_time.h, which is ours (MIT), measures the frame times for the property "profile" instead.')

DTBS = ['tegra210-p3450-0000-nvgpu-argus.dtb', 'tegra210-p3450-0000-nvgpu.dtb', 'tegra210-p3450-0000-nvmap.dtb',
        'tegra210-p3450-0000.dtb']
# built only by the kernels that have its patch
OC1_DTB = 'tegra210-p3450-0000-nvgpu-argus-oc1.dtb'
OC1_PATCH = '/0206-nano-over-current-alarm-1-in-a-separate-device-tree.patch'


def kernel_dtbs(series):
    """The device trees of the kernel with this patch list."""
    return DTBS + [OC1_DTB] * any(l.endswith(OC1_PATCH) for l in series.splitlines())


KIT_DOWNLOADS = 'artifacts/nano-reborn-sdk/src'      # scripts/nano-reborn-sdk-kit.py
# noble-updates source package of PipeWire; the other files are checked against its Checksums-Sha256
PIPEWIRE = ('pipewire', '1.0.5-1ubuntu3.3', '8c9f84687253a01bd787431bf8ef04f4c9306db1a7c0dda6c9564f17da6a7c02')
LAUNCHPAD = 'https://launchpad.net/ubuntu/+archive/primary/+files/'
R32_OUTER = 'downloads/nvidia-r32.7.6-public_sources.tbz2'
R36_OUTER = 'downloads/nvidia-r36.4.4-public_sources.tbz2'       # examples/multimedia_gaps2/inputs.py nveglglessink
R32_PREFIX = 'Linux_for_Tegra/source/public/'
R36_PREFIX = 'Linux_for_Tegra/source/'
R32_URL = 'https://developer.nvidia.com/downloads/embedded/l4t/r32_release_v7.6/sources/t210/public_sources.tbz2'
BUILD_TOOLS = ['tools/with-env', 'tools/labprocess.py', 'tools/labpaths.py', 'tools/build_diagnostics.py']


# The build scripts of the components and of the steps before them (docs/BUILD.md). build-tools/checkout/ gets them at their
# paths in the repository, with every project module they import, every lock file they name and the project files of the
# components. The kernel patches are not there: build-release-kernel.sh reads them from the archive itself.
CHECKOUT = ['scripts/bootstrap-user-tools.py', 'scripts/fetch-sources.py', 'scripts/prepare-sources.py', 'scripts/build-proot',
            'scripts/rootfs-tool.py', 'scripts/fetch-ubuntu-index.py', 'scripts/fetch-runtime-layer.py', 'scripts/kernel_sources.py',
            'scripts/build-release-kernel.sh', 'scripts/jetson-desktop-kit.py', 'scripts/image/kernel.py', 'scripts/build-pipewire.py',
            'scripts/nvidia_gfx_bundle.py', 'scripts/build-noble-nvvideo.py', 'scripts/nano-reborn-sdk-kit.py',
            'scripts/public_edition/build_gstnvvideo4linux2_r32.py', 'scripts/public_edition/build_libnvv4l2_r32.py',
            'scripts/public_edition/build_nvidia_lgpl.py', 'scripts/public_edition/prepare_swaps.py',
            'examples/multimedia_gaps2/d05_build_nveglglessink.sh', 'examples/multimedia_gaps2/inputs.py',
            'examples/graphics_desktop/egl_gbm/build-egl-gbm.sh',
            # files that these scripts read and no component names
            'rootfs/recipe.json', 'scripts/image/owner_shim.c',
            'examples/nano_reborn_sdk/src/ffmpeg/jnr_stdout_guard_test.cpp',
            'docs/BUILD.md', 'LICENSE', 'NOTICE'] + BUILD_TOOLS
MODULE_DIRS = ('scripts', 'scripts/public_edition', 'examples/multimedia_gaps2', 'tools')     # what the scripts put on sys.path


def project_imports(root, rel):
    """The project files that the Python file REL imports, and the ones it loads by path."""
    root, here = Path(root), Path(rel).parent
    text = (root / rel).read_text()
    names = set()

    def add(base, parts):
        for p in (base.joinpath(*parts).with_suffix('.py'), base.joinpath(*parts, '__init__.py')):
            if parts and (root / p).is_file():
                names.add(p.as_posix())
    for node in ast.walk(ast.parse(text)):
        if isinstance(node, ast.Import):
            wanted, level = [a.name.split('.') for a in node.names], 0
        elif isinstance(node, ast.ImportFrom):
            mod, level = (node.module or '').split('.') if node.module else [], node.level
            wanted = [mod] + [mod + [a.name] for a in node.names if a.name != '*']
        else:
            continue
        bases = [here.parents[level - 2] if level > 1 else here] if level else [here, *map(Path, MODULE_DIRS)]
        for base in bases:
            for parts in wanted:
                for n in range(1, len(parts) + 1):
                    add(base, parts[:n])
            if level and (root / base / '__init__.py').is_file():
                names.add((base / '__init__.py').as_posix())
    names.update(p for p in re.findall(r"'((?:scripts|examples|tools)/[\w./-]+\.py)'", text) if (root / p).is_file())
    return names


def checkout_files(root, entries=CHECKOUT):
    """ENTRIES, the project files they import (transitively) and the lock files under manifests/ that any of them names."""
    root, todo, seen = Path(root), list(entries), set()
    while todo:
        rel = todo.pop()
        if rel not in seen:
            seen.add(rel)
            if rel.endswith('.py'):
                todo += project_imports(root, rel)
    locks = set()
    for rel in seen:
        locks.update(re.findall(r'manifests/[\w./-]+\.json', (root / rel).read_text()))
    locks.update(p.relative_to(root).as_posix() for p in (root / 'manifests').glob('runtime-*.lock.json'))
    return sorted(seen | {p for p in locks if (root / p).is_file()})


def py_closure(repo, entry, package_dir):
    """entry plus the package modules it imports relatively (from . import x / from .x import y), transitively."""
    todo, seen = [entry], {}
    while todo:
        rel = todo.pop()
        if rel in seen:
            continue
        data = repo.path(rel).read_bytes()
        seen[rel] = data
        text = data.decode()
        mods = set(re.findall(r'^from \.(\w+) import', text, re.M))
        for grp in re.findall(r'^from \. import ([^\n(]+|\([^)]*\))', text, re.M):
            for part in grp.strip('()').split(','):
                name = part.strip().split(' as ')[0].strip()
                if name:
                    mods.add(name)
        for m in sorted(mods):
            cand = f'{package_dir}/{m}.py'
            if repo.path(cand).is_file():
                todo.append(cand)
    init = f'{package_dir}/__init__.py'
    if repo.path(init).is_file():
        seen[init] = repo.path(init).read_bytes()
    return dict(sorted(seen.items()))


def parse_py_pins(text):
    """FFMPEG sha256/size/url and the GIT commit/tree pins of scripts/nano_reborn_sdk/ffmpeg.py."""
    ff = re.search(r"FFMPEG = \{(.*?)\}\n", text, re.S).group(1)
    pins = {'ffmpeg': {k: re.search(rf"'{k}': '([^']+)'", ff).group(1) for k in ('url', 'file', 'sha256', 'version')}}
    pins['ffmpeg']['size'] = int(re.search(r"'size': (\d+)", ff).group(1))
    for name in ('jetson-ffmpeg', 'jetson-nvmpi'):
        blk = re.search(rf"'{name}': \{{(.*?)\}}", text, re.S).group(1)
        pins[name] = {k: re.search(rf"'{k}': '([^']+)'", blk).group(1) for k in ('repo', 'tag', 'commit', 'tree')}
    for var in ('NVMPI_PATCHES', 'AVCODEC_PATCHES'):
        blk = re.search(rf'{var} = \[(.*?)\]\n', text, re.S).group(1)
        pins[var] = re.findall(r"\('([^']+)',\s*'([0-9a-f]{64})'\)", blk)
        if len(pins[var]) != blk.count('.patch'):
            raise SystemExit(f'ffmpeg.py {var}: {len(pins[var])} pins read, {blk.count(".patch")} patches named')
    return pins


# ---------------------------------------------------------------------------------------------------------------
# Builder

class Builder:
    def __init__(self, repo, out, statuses, kernels=None):
        self.repo = repo
        self.kernels = Path(kernels) if kernels else repo.path(KERNEL_BUILDS)
        self.t = Tree(out)
        self.statuses = statuses
        self.components = []
        self.missing = []
        self.uncertain = []
        self.not_included = []
        self.notes = {}
        self.log = []
        self.r32 = None
        self.r36 = None
        self.allow = None
        self.scrubbed = []
        self.repo_files = set()         # project files in the components, by their path in the repository
        self.apply_result = None

    def say(self, msg):
        self.log.append(msg)
        print(msg, flush=True)

    # -- helpers -------------------------------------------------------------------------------------------------
    def put_project(self, comp, rel, data, mode=0o644):
        data = published(rel, data if isinstance(data, bytes) else data.encode())
        return self.t.write(f'{comp}/{rel}', data, mode, project=True)

    def put_repo_file(self, comp, dest, src_rel):
        p = self.repo.path(src_rel)
        data = p.read_bytes()
        rec = self.put_project(comp, dest, data, 0o755 if os.access(p, os.X_OK) or data[:2] == b'#!' else 0o644)
        rec['from'] = src_rel
        self.repo_files.add(src_rel)
        return rec

    def put_module(self, comp, entry):
        """A module of the SDK kit builder and the modules it imports."""
        return [self.put_repo_file(comp, f'build/nano_reborn_sdk/{Path(r).name}', r)
                for r in py_closure(self.repo, entry, 'scripts/nano_reborn_sdk')]

    def nvidia_members(self):
        if self.r32 is not None:
            return
        lock = json.loads(self.repo.path('manifests/sources.lock.json').read_text())
        r32 = lock_sha(lock, 'nvidia-r32.7.6-public_sources.tbz2')
        url36, sha36 = media_inputs.PUBLIC_SOURCES
        self.say('verifying R32.7.6 and R36.4.4 public_sources (sha256)')
        for rel, want in ((R32_OUTER, r32['sha256']), (R36_OUTER, sha36)):
            if not self.repo.path(rel).is_file():
                raise SystemExit(f'{rel} is missing (docs/BUILD.md section 2; examples/multimedia_gaps2/inputs.py)')
            got = sha256_file(self.repo.path(rel))
            if got != want:
                raise SystemExit(f'{rel}: sha256 {got} != recorded {want}')
        names32 = ['kernel_src', 'gst-nvvideo4linux2_src', 'v4l2_libs_src', 'gstjpeg_src', 'gstegl_src', 'nvgstapps_src',
                   'gst-nvarguscamera_src']
        names36 = ['gst-nvvideo4linux2_src', 'v4l2_libs_src', 'gstegl_src', 'libgstnvvideosinks_src']
        self.say('reading NVIDIA public-source members')
        m32 = read_outer_members(self.repo.path(R32_OUTER),
                                 [R32_PREFIX + n + '.tbz2' for n in names32] + [R32_PREFIX + 'public_sources_sha.txt'])
        m36 = read_outer_members(self.repo.path(R36_OUTER),
                                 [R36_PREFIX + n + '.tbz2' for n in names36] + [R36_PREFIX + 'public_sources_sha.txt'])
        self.r32 = {'outer': r32, 'members': m32, 'sha1': sha1_table(m32[R32_PREFIX + 'public_sources_sha.txt']),
                    'prefix': R32_PREFIX, 'release': 'R32.7.6', 'outer_file': Path(R32_OUTER).name}
        self.r36 = {'outer': {'url': url36, 'sha256': sha36, 'size': self.repo.path(R36_OUTER).stat().st_size},
                    'members': m36, 'sha1': sha1_table(m36[R36_PREFIX + 'public_sources_sha.txt']),
                    'prefix': R36_PREFIX, 'release': 'R36.4.4', 'outer_file': 'public_sources.tbz2'}

    def nvidia_subset(self, comp, rel, name, want_sha256=None, lock_note=None, prefixes=None):
        """Verified open subset of one NVIDIA member -> OUT/comp/<name>-<release>-open.tar.xz; upstream record."""
        self.nvidia_members()
        src = rel
        member = src['prefix'] + name + '.tbz2'
        data = src['members'][member]
        sha256 = sha256_bytes(data)
        sha1 = hashlib.sha1(data).hexdigest()
        if src['sha1'].get(name + '.tbz2') != sha1:
            raise SystemExit(f'{member}: sha1 {sha1} != public_sources_sha.txt')
        if want_sha256 and sha256 != want_sha256:
            raise SystemExit(f'{member}: sha256 {sha256} != recorded {want_sha256}')
        entries, removed = open_subset(data, prefixes)
        rec = self.t.tar_xz(f'{comp}/{name}-{src["release"].lower()}-open.tar.xz', entries, pristine=True)
        self.say(f'  {comp}: {name} {src["release"]}: {len(entries)} files kept, {len(removed)} left out')
        return {
            'file': rec['file'], 'sha256': rec['sha256'], 'bytes': rec['bytes'], 'files': len(entries),
            'derived_from': {
                'archive': src['outer_file'], 'url': src['outer']['url'], 'archive_sha256': src['outer']['sha256'],
                'member': member, 'member_sha256': sha256, 'member_sha1': sha1,
                'verified': ['archive sha256 = manifest pin', 'member sha1 = NVIDIA public_sources_sha.txt']
                + ([f'member sha256 = {lock_note}'] if want_sha256 else []),
                'kept_paths': prefixes or 'all',
                'left_out_nvidia_licence': removed,
            },
        }

    def component(self, **kw):
        kw.setdefault('editions', BOTH)
        kw.setdefault('delivered_in', 'image')
        self.components.append(kw)

    # -- components ----------------------------------------------------------------------------------------------
    def linux(self):
        comp = 'linux'
        self.say('linux: Linux 7.2.8 tarball, patch chains, configs')
        lock = json.loads(self.repo.path('manifests/sources.lock.json').read_text())
        e = lock_sha(lock, 'linux-7.2.8.tar.xz')
        up = self.t.place(f'{comp}/linux-7.2.8.tar.xz', self.repo.path('downloads/linux-7.2.8.tar.xz'), e['sha256'])
        up.update(url=e['url'], verified='manifests/sources.lock.json')
        files, counts = linux_files(self.repo)
        recs = {n: self.put_project(comp, n, d) for n, d in files.items()}
        variants = []
        for label, k in KERNELS.items():
            src = self.kernels / label / 'build/.config'
            if not src.is_file():
                raise SystemExit(f'{src} is missing: build the kernel {label} with scripts/build-release-kernel.sh '
                                 '(docs/BUILD.md section 3) or name its folder with --kernels')
            data = src.read_bytes()
            if f'CONFIG_LOCALVERSION="-{k["release"].split("-", 1)[1]}"\n'.encode() not in data:
                raise SystemExit(f'{src} is not the configuration of {k["release"]}')
            cfg = self.t.write(f'{comp}/config/{label}.config', data)
            variants.append({'kernel': label, 'release': k['release'], 'boot_label': k['boot_label'],
                             'patch_count': counts[label], 'series': recs[f'series-{label}']['file'],
                             'fragments': recs[f'fragments-{label}']['file'], 'chain': recs[f'chain-{label}.json']['file'],
                             'config': cfg, 'chain_manifest': KERNEL_CHAIN,
                             'dtbs': kernel_dtbs(files[f'series-{label}'].decode())})
        pool_recs = [recs[n] for n in sorted(recs) if n.startswith(('patches/', 'config/'))]
        # device trees: v97 NVJPG override (fdtput) and the hdr40 overlay builder
        dto = self.put_repo_file(comp, 'config/dt-overrides.json', 'kernel/dt/dt-overrides.json')
        addons = [self.put_repo_file(comp, f'config/jetson-io/{Path(p).name}', p) for p in header_overlays(self.repo)]
        scripts = [self.put_repo_file(comp, f'build/{Path(s).name}', s) for s in
                   ('scripts/build-release-kernel.sh', 'scripts/jetson-desktop-kit.py')]
        self.component(
            id=comp, name='Linux kernel 7.2.8 (kernels v116.9 and v97) and device trees',
            licence='GPL-2.0-only WITH Linux-syscall-note', version='7.2.8',
            upstream=[up], patches=pool_recs, kernels=variants, configs=[v['config'] for v in variants] + [dto] + addons,
            build_scripts=scripts + [{'file': f'build-tools/{Path(x).name}'} for x in BUILD_TOOLS],
            corresponds_to=[
                'kernel Image, in-tree modules and the DTBs of 7.2.8-jnr116 (boot entry jnr-v1169, 3 DTBs) and 7.2.8-jnr97 '
                '(fallback jnr-v97, 2 DTBs)',
                'the header folders /usr/src/linux-headers-7.2.8-jnr116 and -jnr97, made by '
                'build-tools/checkout/scripts/image/kernel.py',
                'v97 DTBs: NVJPG node disabled with fdtput (config/dt-overrides.json)',
                'tegra210-p3450-0000-jnr-hdr40.dtbo and -m2ke.dtbo, built from the R32.7.6 header DT sources (component '
                'nvidia-kernel-r32, hardware/) by build/jetson-desktop-kit.py hdr40_from_source',
                'the other tegra210-p3450-0000-jnr-*.dtbo (add-on boards), built from config/jetson-io/ by '
                'build/jetson-desktop-kit.py build_addon_dtbos'],
            rebuild='build/build-release-kernel.sh SOURCES OUT v116.9 (or v97), run in a checkout of the project, does all of '
                    'this: unpack linux-7.2.8.tar.xz, unpack the patched nvmap tree '
                    '(nvidia-kernel-r32/nvmap-staged.tar.xz) into drivers/video/tegra/, apply series-<kernel>, copy '
                    'config/<kernel>.config to .config, then make ARCH=arm64 Image modules dtbs. The kernels name '
                    'their build host root@nrhost in the version banner: set KBUILD_BUILD_USER=root '
                    'KBUILD_BUILD_HOST=nrhost for the same banner.')

    def nvidia_kernel(self):
        comp = 'nvidia-kernel-r32'
        self.say('nvidia-kernel-r32: nvmap and nvgpu')
        self.nvidia_members()
        up = self.nvidia_subset(comp, self.r32, 'kernel_src', want_sha256=kernel_src_pin(self.repo),
                                lock_note='scripts/prepare-sources.py pin',
                                prefixes=['kernel/nvgpu/', 'kernel/nvidia/', 'hardware/nvidia/'])
        files, rows = nvidia_files(self.repo, self.r32['members'][R32_PREFIX + 'kernel_src.tbz2'])
        staged_recs = [self.t.tar_xz(f'{comp}/nvmap-staged.tar.xz', rows)]
        recs = {n: self.put_project(comp, n, d) for n, d in files.items()}
        pool_recs = [recs[n] for n in sorted(recs) if n.startswith('patches/')]
        s_recs = [r for n, r in recs.items() if n.startswith('series-')]
        texts = [self.put_repo_file(comp, dest, s) for dest, s in
                 (('patches/README.md', 'kernel/README.md'), ('LICENSE.nvgpu', 'kernel/LICENSE.nvgpu'))]
        scripts = [self.put_repo_file(comp, f'build/{Path(s).name}', s) for s in
                   ('scripts/build-release-kernel.sh', 'scripts/kernel_sources.py')]
        self.component(
            id=comp, name='NVIDIA kernel code from Jetson Linux R32.7.6: nvmap (built in) and nvgpu.ko',
            licence='GPL-2.0-only (nvmap, the Linux part of nvgpu) AND MIT (most nvgpu files)', version='R32.7.6',
            upstream=[up], patches=pool_recs, series=s_recs,
            prepared_trees=staged_recs, licence_texts=texts,
            build_scripts=scripts + [{'file': f'build-tools/{Path(x).name}'} for x in BUILD_TOOLS],
            corresponds_to=['nvmap, built into both kernel Images', 'nvgpu.ko for 7.2.8-jnr116 and 7.2.8-jnr97',
                            'hdr40 and m2ke overlay DT sources (hardware/nvidia/platform/t210/porg/kernel-dts)'],
            notes=left_out_notes(up) + [
                   'nvmap-staged.tar.xz is the nvmap tree that the kernel build starts from: the pristine files plus '
                   'series-nvmap and the generated in-tree Makefile. linux/series-<kernel> changes it further.',
                   'patches/README.md names the origin and the licence of the kernel patches here and in linux/.',
                   'Only kernel/nvgpu, kernel/nvidia and hardware/nvidia of kernel_src.tbz2 are kept; the R32 4.9 '
                   'kernel tree is not used by these images.'],
            rebuild='Unpack the open kernel_src subset, apply series-nvmap to kernel/nvidia and series-nvgpu-<kernel> '
                    'to kernel/nvgpu, then build nvgpu as an external module against the matching kernel tree. '
                    'build/build-release-kernel.sh does this, with -ffile-prefix-map so that no build path is left in '
                    'the module.')

    def libnvv4l2_r32(self):
        comp = 'libnvv4l2-r32'
        self.say('libnvv4l2-r32')
        lock = json.loads(self.repo.path('manifests/public-edition/libnvv4l2-r32.lock.json').read_text())
        up = self.nvidia_subset(comp, self.r32 or self._r32(), 'v4l2_libs_src', lock['v4l2_libs_src_sha256'],
                                'manifests/public-edition/libnvv4l2-r32.lock.json')
        patch = self.put_repo_file(comp, 'patches/libnvv4l2-r32-plugin-dir.patch',
                                   'scripts/public_edition/patches/libnvv4l2-r32-plugin-dir.patch')
        series = self.put_project(comp, 'series', '# apply inside the unpacked v4l2_libs_src with patch -p1\n'
                                  'patches/libnvv4l2-r32-plugin-dir.patch\n')
        lockf = self.put_repo_file(comp, 'libnvv4l2-r32.lock.json', 'manifests/public-edition/libnvv4l2-r32.lock.json')
        script = self.put_repo_file(comp, 'build/build_libnvv4l2_r32.py', 'scripts/public_edition/build_libnvv4l2_r32.py')
        _, convert = self.lgpl_target(comp, 'libnvv4lconvert-r32')
        self.component(
            id=comp, name='libnvv4l2 and libnvv4lconvert from Jetson Linux R32.7.6',
            licence='LGPL-2.1-only; mr97310a.c LGPL-2.0-only; tinyjpeg.c BSD-3-Clause; jidctflt.c IJG',
            version='R32.7.6', upstream=[up], patches=[patch, series], configs=[lockf], build_scripts=[script, convert],
            corresponds_to=['R32 libnvv4l2.so (project build, plugin directory /opt/nvidia-gfx-r32/current/v4lnv)',
                            'R32 libnvv4lconvert.so (project build, no patch)'],
            notes=left_out_notes(up),
            rebuild='In a checkout of the project: first scripts/public_edition/build_nvidia_lgpl.py OUT1 libnvv4lconvert-r32, '
                    'then scripts/public_edition/build_libnvv4l2_r32.py OUT2 --libv4lconvert '
                    'OUT1/libnvv4lconvert-r32/libnvv4lconvert.so, which compiles '
                    'libv4l2/{libv4l2,log,v4l2convert,v4l2-plugin}.c with the patch applied.')

    def lgpl_target(self, comp, target):
        """Patches of a target of build_nvidia_lgpl.py: (records, record of the script)."""
        t = lgpl.TARGETS[target]
        files = [self.put_repo_file(comp, f'patches/{Path(p).name}', p) for _, p in t.get('patches', [])]
        if files:
            d = t['patches'][0][0].strip('./')
            where = f'in {d}/ of' if d else 'inside'
            files.append(self.put_project(comp, 'series', f'# {target}: apply {where} the unpacked {t["member"]} with patch -p1, in order\n'
                                          + ''.join(f'patches/{Path(p).name}\n' for _, p in t['patches'])))
        return files, self.put_repo_file(comp, 'build/build_nvidia_lgpl.py', 'scripts/public_edition/build_nvidia_lgpl.py')

    def lgpl_project(self, comp, target):
        """Our own files that a target of build_nvidia_lgpl.py compiles or includes."""
        t = lgpl.TARGETS[target]
        return [self.put_repo_file(comp, f'src/{Path(p).name}', p) for p in t.get('project_sources', []) + t.get('project_headers', [])]

    def _r32(self):
        self.nvidia_members()
        return self.r32

    def gst_v4l2_r32(self):
        comp = 'gst-nvvideo4linux2-r32'
        self.say('gst-nvvideo4linux2-r32')
        lockf = self.repo.path('manifests/nvidia-media-source.lock.json')
        lock = json.loads(lockf.read_text())
        pin = next(s['sha256'] for s in lock['sources'] if s['member'].endswith('gst-nvvideo4linux2_src.tbz2'))
        up = self.nvidia_subset(comp, self._r32(), 'gst-nvvideo4linux2_src', pin, 'manifests/nvidia-media-source.lock.json')
        patches = []
        for p in sorted(self.repo.path('bsp/patches/media').glob('*.patch')):
            patches.append(self.put_repo_file(comp, f'patches/{p.name}', f'bsp/patches/media/{p.name}'))
        series = self.put_project(comp, 'series', '# apply inside gst-v4l2/ with patch -p1, in this order\n'
                                  + ''.join(f'patches/{Path(p["file"]).name}\n' for p in patches))
        lk = self.put_repo_file(comp, 'nvidia-media-source.lock.json', 'manifests/nvidia-media-source.lock.json')
        script = self.put_repo_file(comp, 'build/build-noble-nvvideo.py', 'scripts/build-noble-nvvideo.py')
        pub = self.put_repo_file(comp, 'build/build_gstnvvideo4linux2_r32.py',
                                 'scripts/public_edition/build_gstnvvideo4linux2_r32.py')
        self.component(
            id=comp, name='gst-nvvideo4linux2 (GStreamer V4L2 codec plugin) from Jetson Linux R32.7.6',
            licence='LGPL-2.0-or-later (GStreamer plugin)', version='R32.7.6', upstream=[up],
            patches=patches + [series], configs=[lk],
            build_scripts=[script, pub] + [{'file': f'build-tools/{Path(x).name}'} for x in BUILD_TOOLS],
            corresponds_to=['R32 libgstnvvideo4linux2.so of the images, built by build/build_gstnvvideo4linux2_r32.py'],
            notes=left_out_notes(up, reads=['nvbufsurface.h', 'nvbuf_utils.h']),
            rebuild='build/build_gstnvvideo4linux2_r32.py OUT, run in a checkout of the project, applies the patches of series '
                    'and compiles gst-v4l2/*.c.')

    def nvgstcapture(self):
        comp = 'nvgstcapture-r32'
        self.say('nvgstcapture-r32')
        up = self.nvidia_subset(comp, self._r32(), 'nvgstapps_src', NVGST_SOURCE,
                                'scripts/public_edition/prepare_swaps.py', ['nvgstapps_src/nvgst_sample_apps/nvgstcapture-1.0/'])
        d = self.repo.path('examples/public_camera_app')
        patches = [self.put_repo_file(comp, f'patches/{p.name}', f'examples/public_camera_app/{p.name}') for p in sorted(d.glob('0*.patch'))]
        series = self.put_project(comp, 'series', '# apply inside nvgstapps_src/ with patch -p1 --fuzz=0, in order\n'
                                  + ''.join(f'{Path(p["file"]).parent.name}/{Path(p["file"]).name}\n' for p in patches))
        headers = [self.put_repo_file(comp, f'src/{n}', f'examples/camera_exif/{n}') for n in ('jnr_exif.h', 'jnr_capture_meta.h')]
        script = self.put_repo_file(comp, 'build/prepare_swaps.py', 'scripts/public_edition/prepare_swaps.py')
        self.component(
            id=comp, name='nvgstcapture-1.0 (camera application) from Jetson Linux R32.7.6', licence='MIT',
            version='R32.7.6', upstream=[up], patches=patches + [series], project_sources=headers, build_scripts=[script],
            corresponds_to=[f'{p} (project build)' for p in NVGST], notes=left_out_notes(up),
            rebuild='build/prepare_swaps.py: nvgstcapture.c and nvgst_x11_common.c with GStreamer 1.24, '
                    'GLib, X11 and Xext.')

    def libcudla(self):
        """The project's own libcudla, when the tree has it."""
        d = self.repo.path('examples/public_libcudla')
        if not d.is_dir():
            return
        comp = 'libcudla-stand-in'
        self.say(comp)
        srcs = [self.put_repo_file(comp, str(p.relative_to(d)), str(p.relative_to(self.repo.root)))
                for p in sorted(d.rglob('*')) if p.is_file() and '__pycache__' not in p.parts]
        self.component(id=comp, name='libcudla.so.1 for a board without a DLA (project code)', licence='MIT', version='1',
                       editions=['full'], delivered_in='gpu-payload', upstream=[], project_sources=srcs,
                       corresponds_to=['libcudla.so.1.0.0 of the Full edition'], rebuild='See the files.')

    def ffmpeg(self):
        comp = 'ffmpeg'
        self.say('ffmpeg: FFmpeg 9.0.2, jetson-ffmpeg, jetson-nvmpi')
        pins = parse_py_pins(self.repo.path('scripts/nano_reborn_sdk/ffmpeg.py').read_text())
        f = pins['ffmpeg']
        src = self.repo.path(f'{KIT_DOWNLOADS}/dl-ffmpeg') / f['file']
        up = [self.t.place(f'{comp}/{f["file"]}', src, f['sha256'])]
        if up[0]['bytes'] != f['size']:
            raise SystemExit('ffmpeg tarball size differs from the pin')
        up[0].update(url=f['url'], verified='scripts/nano_reborn_sdk/ffmpeg.py FFMPEG pin')
        for name in ('jetson-ffmpeg', 'jetson-nvmpi'):
            g = pins[name]
            d = self.repo.path(f'{KIT_DOWNLOADS}/ffmpeg-nvmpi') / f'{name}-{g["commit"]}'
            tree = subprocess.run(['git', '-C', str(d), 'rev-parse', f'{g["commit"]}^{{tree}}'], capture_output=True,
                                  text=True).stdout.strip()
            if tree != g['tree']:
                raise SystemExit(f'{name}: tree {tree} != pin {g["tree"]}')
            arch = subprocess.run(['git', '-C', str(d), 'archive', '--format=tar', f'--prefix={name}-{g["commit"][:12]}/',
                                   g['commit']], capture_output=True)
            if arch.returncode:
                raise SystemExit(f'{name}: git archive failed')
            with tarfile.open(fileobj=io.BytesIO(arch.stdout)) as tf:
                rows = tar_entries_from(tf)
            rec = self.t.tar_xz(f'{comp}/{name}-{g["tag"]}-{g["commit"][:12]}.tar.xz', rows, pristine=True)
            rec.update(url=g['repo'], tag=g['tag'], commit=g['commit'], tree=g['tree'],
                       verified='git tree hash = ffmpeg.py GIT pin; tar written from git archive of that commit')
            up.append(rec)
        patches, series = [], {}
        for var, sub in (('NVMPI_PATCHES', 'nvmpi'), ('AVCODEC_PATCHES', 'avcodec')):
            names = []
            for name, pin in pins[var]:
                rel = f'examples/nano_reborn_sdk/src/ffmpeg/patches/{name}'
                self.repo.pinned(rel, pin)
                patches.append(self.put_repo_file(comp, f'patches/{sub}/{name}', rel))
                names.append(f'patches/{sub}/{name}')
            series[sub] = names
        s1 = self.put_project(comp, 'series-nvmpi',
                              '# jetson-nvmpi: apply to the checkout copy with patch -p1 --fuzz=0, before the in-script\n'
                              '# QUERY_EDITS/DEC_INIT_EDITS and the PLANE_GUARD edit of build/nano_reborn_sdk/ffmpeg.py\n'
                              + ''.join(f'{n}\n' for n in series['nvmpi']))
        s2 = self.put_project(comp, 'series-ffmpeg',
                              '# FFmpeg 9.0.2, in this order:\n'
                              '# 1. jetson-ffmpeg ffmpeg/patches/ffmpeg9.0_nvmpi.patch (inside the jetson-ffmpeg tar)\n'
                              '# 2. SHIM_EDITS of build/nano_reborn_sdk/ffmpeg.py and src/jnrhwenc.c as libavcodec/jnrhwenc.c\n'
                              '# 3. these patches with patch -p1 --fuzz=0:\n'
                              + ''.join(f'{n}\n' for n in series['avcodec']))
        srcs = [self.put_repo_file(comp, f'src/{n}', f'examples/nano_reborn_sdk/src/ffmpeg/{n}') for n in
                ('jnrhwenc.c', 'jnr_nvmpi_refuse.cpp', 'jnr_nvmpi_stdout_guard.cpp', 'nr_nvbufsurf_destroy.cpp')]
        scripts = self.put_module(comp, 'scripts/nano_reborn_sdk/ffmpeg.py')
        self.component(
            id=comp, name='FFmpeg 9.0.2 with jetson-ffmpeg nvmpi decoders, jetson-nvmpi (libnvmpi) and jnr-hwenc encoders',
            licence='LGPL-2.1-or-later (FFmpeg, LGPL build; src/jnrhwenc.c); MIT (jetson-ffmpeg, jetson-nvmpi, other project files)',
            version='9.0.2', delivered_in='SDK kit (/opt/nano-reborn/sdk-kit/ffmpeg)', upstream=up,
            patches=patches + [s1, s2], project_sources=srcs, build_scripts=scripts,
            corresponds_to=['libavcodec, libavformat, libavutil, libavfilter, libavdevice, libswscale, libswresample, '
                            'ffmpeg and ffprobe under /opt/nano-reborn/sdk-kit/ffmpeg', 'libnvmpi.so.1 (decode only)'],
            notes=['src/nr_nvbufsurf_destroy.cpp is compiled instead of NVIDIA\'s NvBufSurface.cpp.',
                   'libnvmpi also compiles NVIDIA Multimedia API common classes (NvBuffer, NvElement, '
                   'NvElementProfiler, NvLogging, NvV4l2Element, NvVideoDecoder, NvV4l2ElementPlane) from the R36.4.4 '
                   'nvidia-l4t-jetson-multimedia-api deb. They are not in this archive (see not_included).'],
            rebuild='build/nano_reborn_sdk/ffmpeg.py (kit builder module): configure FFmpeg as an '
                    'LGPL build (no --enable-gpl, no --enable-nonfree, --disable-autodetect).')
        self.not_included.append({'component': comp, 'item': 'NVIDIA Multimedia API common classes (R36.4.4 '
                                  'nvidia-l4t-jetson-multimedia-api, samples/common/classes)',
                                  'why': 'compiled into libnvmpi (MIT), not into FFmpeg; the deb also holds files '
                                         'under NVIDIA\'s own licence. Not a GPL/LGPL obligation.'})

    def pipewire(self):
        comp = 'pipewire'
        name, ver, dsc_sha = PIPEWIRE
        self.say(f'{name} {ver}+jnr1')
        cache = self.repo.path('downloads/pipewire')
        cache.mkdir(parents=True, exist_ok=True)

        def get(n, want):
            media_inputs.fetch(LAUNCHPAD + n, cache / n, want)
            rec = self.t.place(f'{comp}/{n}', cache / n, want)
            rec['url'] = LAUNCHPAD + n
            up.append(rec)
        up = []
        dsc = f'{name}_{ver}.dsc'
        get(dsc, dsc_sha)
        for sha, _, n in sorted(re.findall(r'^ ([0-9a-f]{64}) (\d+) (\S+)$', (cache / dsc).read_text(), re.M),
                                key=lambda x: x[2]):
            get(n, sha)
            up[-1]['verified'] = f'Checksums-Sha256 of {dsc}'
        d = 'rootfs/patches/pipewire/'
        files = [self.put_repo_file(comp, f'patches/{n}', d + n) for n in
                 ('0001-bluez5-cancel-RegisterApplication-on-adapter-free.patch', 'changelog-jnr1.txt')]
        scripts = [self.put_repo_file(comp, f'build/{Path(s).name}', s) for s in ('scripts/build-pipewire.py', 'scripts/ubuntu_debs.py')]
        eds = [ed for ed, text in sorted(self.statuses.items()) if re.search(
            rf'^Package: pipewire\n(?:.+\n)*?Version: {re.escape(ver)}\+jnr1$', text, re.M)]
        self.component(
            id=comp, name=f'PipeWire {ver}+jnr1 (Ubuntu source package plus one patch)',
            licence='MIT; parts LGPL-2.1-or-later and GPL-2.0', version=f'{ver}+jnr1',
            editions=eds or BOTH, upstream=up, patches=files, build_scripts=scripts,
            corresponds_to=[f'every package of version {ver}+jnr1 in the image'],
            rebuild=f'dpkg-source -x {dsc}; in the unpacked tree copy the patch to debian/patches/ and add its name at the '
                    'end of debian/patches/series, put changelog-jnr1.txt in front of debian/changelog, then '
                    'dpkg-buildpackage -b on Ubuntu 24.04 arm64. build/build-pipewire.py, run in a checkout of the project, does all of this.')

    def egl_gbm(self):
        comp = 'egl-gbm'
        self.say('egl-gbm 1.1.0')
        url, pin = media_inputs.EGL_GBM
        up = self.t.place(f'{comp}/egl-gbm-1.1.0.tar.gz', self.repo.path('artifacts/multimedia-inputs/egl-gbm-1.1.0.tar.gz'), pin)
        up.update(url=url, verified='examples/multimedia_gaps2/inputs.py EGL_GBM')
        patch = self.put_repo_file(comp, 'patches/0001-choose-config-attrib-count.patch',
                                   'examples/graphics_desktop/egl_gbm/0001-choose-config-attrib-count.patch')
        script = self.put_repo_file(comp, 'build/build-egl-gbm.sh', 'examples/graphics_desktop/egl_gbm/build-egl-gbm.sh')
        self.component(
            id=comp, name='egl-gbm 1.1.0 with the eGbmChooseConfigHook fix', licence='MIT', version='1.1.0',
            upstream=[up], patches=[patch], build_scripts=[script],
            corresponds_to=['/opt/jnr-gnome-nv libnvidia-egl-gbm.so.1 (project build)'],
            notes=['MIT: no copyleft obligation; shipped because the binary is a project build.'],
            rebuild='examples/graphics_desktop/egl_gbm/build-egl-gbm.sh [OUTDIR] in a checkout of the project.')

    def nveglglessink(self):
        comp = 'gst-egl-r36'
        self.say('gst-egl-r36: gstegl_src R36.4.4 and the nveglglessink rebuild')
        up = self.nvidia_subset(comp, self._r36(), 'gstegl_src', media_inputs.GSTEGL[1],
                                'examples/multimedia_gaps2/inputs.py GSTEGL')
        d = 'examples/multimedia_gaps2/'
        sh = self.repo.path(d + 'd05_build_nveglglessink.sh').read_text()
        names = re.findall(r'\$PD/([\w.-]+\.patch)', sh)
        patches = [self.put_repo_file(comp, f'patches/{n}', d + n) for n in names]
        series = self.put_project(comp, 'series', '# nveglglessink rebuild: apply inside gstegl_src/ with patch -p1, in order\n'
                                  + ''.join(f'patches/{n}\n' for n in names))
        scripts = [self.put_repo_file(comp, f'build/{n}', d + n) for n in ('d05_build_nveglglessink.sh', 'inputs.py')]
        scripts.append(self.lgpl_target(comp, 'libgstnvegl')[1])
        self.component(
            id=comp, name='gst-egl from Jetson Linux R36.4.4 (libgstnvegl, nveglglessink)',
            licence='LGPL-2.0-only (libgstnvegl); MIT (nveglglessink)',
            version='R36.4.4', delivered_in='image (R36 GStreamer) and SDK kit', upstream=[up],
            patches=patches + [series], build_scripts=scripts,
            project_sources=[self.put_repo_file(comp, 'src/jnr_frame_time.h', d + 'jnr_frame_time.h')],
            corresponds_to=['libgstnveglglessink.so (project rebuild)',
                            'libgstnvegl-1.0.so.0 in the R36 folder of the SDK kit and beside the R32 camera programs (project '
                            'build, no patch; egl.c and egl.h are the same in R32.7.6)'],
            notes=left_out_notes(up, *NO_JITTER, reads=['nvbufsurface.h', 'cuda.h', 'cudaGL.h']) + [
                   'xdg-shell.xml and presentation-time.xml come from Ubuntu\'s wayland-protocols, ivi-application.xml '
                   'from Ubuntu\'s weston source; both are in the Ubuntu archive (build/inputs.py checks them).',
                   'The plugin uses the CUDA driver API of libcuda.so.1 and holds no code of the CUDA Toolkit.'],
            rebuild='In a checkout of the project, after the inputs of docs/BUILD.md section 5: first '
                    'scripts/public_edition/build_nvidia_lgpl.py artifacts/public-edition/nvidia-lgpl libgstnvegl for the library, '
                    'then examples/multimedia_gaps2/d05_build_nveglglessink.sh [OUTDIR] for the plugin, which links it.')

    def _r36(self):
        self.nvidia_members()
        return self.r36

    def nvidia_lgpl_builds(self):
        """The other libraries of build_nvidia_lgpl.py, one component each."""
        rows = [
            ('gst-nvvideo4linux2-r36', 'gstnvvideo4linux2-r36', self._r36(),
             'gst-nvvideo4linux2 (GStreamer V4L2 codec plugin) from Jetson Linux R36.4.4',
             'R36 libgstnvvideo4linux2.so (project build)',
             dict(avoided=['wsl_utils.c', 'wsl_utils.h'], how='our patch removes the check for the Windows Subsystem for Linux.',
                  reads=['nvbufsurface.h', 'nvbufsurftransform.h', 'gstnvdsseimeta.h'])),
            ('gst-egl-r32', 'nveglglessink-r32', self._r32(), 'nveglglessink from Jetson Linux R32.7.6',
             'R32 libgstnveglglessink.so of the camera programs (project build)',
             dict(zip(('avoided', 'how'), NO_JITTER), reads=['nvbufsurface.h', 'cuda.h', 'cudaGL.h'])),
            ('gstjpeg-r32', 'nvjpeg-r32', self._r32(), 'gst-jpeg (nvjpeg GStreamer plugin) from Jetson Linux R32.7.6',
             'R32 libgstnvjpeg.so of the camera programs (project build)', {}),
            ('gst-nvarguscamera-r32', 'nvarguscamerasrc-r32', self._r32(), 'gst-nvarguscamera (camera source) from Jetson Linux R32.7.6',
             'R32 libgstnvarguscamerasrc.so of the camera programs (project build)', dict(reads=['nvbufsurface.h', 'nvbuf_utils.h'])),
            ('gst-nv3dsink-r36', 'nv3dsink-r36', self._r36(), 'nv3dsink (GStreamer video sink) from Jetson Linux R36.4.4',
             'R36 libgstnvvideosinks.so (project build)',
             dict(avoided=['window_x11.c', 'window_x11.h'], how='jnr_x11_window.c, which is ours (MIT), makes the window.',
                  reads=['nvbufsurface.h', 'cuda.h', 'cudaGL.h'])),
        ]
        extra = {'gstjpeg-r32': [
            'NVIDIA\'s published makefile (Makefile.tmk) builds this plugin with HAVE_EXIFMETA, which needs gstnvexifmeta.h. That file '
            'is in neither the R32.7.6 nor the R36.4.4 public sources and in none of the NVIDIA packages we use. Our nvjpegenc writes '
            'the EXIF block of a photo with jnr_exif.h from the capture data that nvarguscamerasrc puts on the frame.'],
            'gst-nvarguscamera-r32': [
            'Two patches, in the order of the series file: the first one ends the stream with an error message when the camera '
            'service stops, and limits the time of a stop; the second one puts the capture data of each frame on its buffer.']}
        for comp, target, rel, title, what, left in rows:
            t = lgpl.TARGETS[target]
            self.say(comp)
            up = self.nvidia_subset(comp, rel, t['member'], lgpl.MEMBERS[t['release'], t['member']],
                                    'scripts/public_edition/build_nvidia_lgpl.py')
            files, script = self.lgpl_target(comp, target)
            self.component(id=comp, name=title, licence=t['licence'], version=rel['release'], upstream=[up], patches=files,
                           project_sources=self.lgpl_project(comp, target), build_scripts=[script], corresponds_to=[what],
                           notes=left_out_notes(up, **left) + extra.get(comp, []),
                           rebuild=f'scripts/public_edition/build_nvidia_lgpl.py OUT {target} in a checkout of the project.')

    def nvidia_unchanged(self):
        comp = 'nvidia-r36-v4l2-libs'
        self.say(comp + ' (NVIDIA binaries, unchanged)')
        up = self.nvidia_subset(comp, self._r36(), 'v4l2_libs_src')
        self.component(
            id=comp, name='libnvv4l2 and libnvv4lconvert from Jetson Linux R36.4.4',
            licence='LGPL-2.1-or-later; mr97310a.c LGPL-2.0-or-later; tinyjpeg.c BSD-3-Clause; jidctflt.c IJG', version='R36.4.4',
            upstream=[up], corresponds_to=['R36 libnvv4l2.so and libnvv4lconvert.so (NVIDIA binaries, unchanged)'],
            unchanged_binary=True, notes=left_out_notes(up, others='They are the makefiles for PC graphics cards; the makefiles for '
                                                        'Jetson and all C files are here.'),
            rebuild='make in libv4lconvert/ and libv4l2/. We changed nothing: the binaries are the ones NVIDIA published, and '
                    'NVIDIA names this archive as their source.')

    def small_components(self):
        self.say('glibc shim, oem-config')
        rel = 'examples/nvidia_full_build/cuda-glibc-shim/bits/math-vector.h'
        hdr = self.put_repo_file('glibc-math-vector-shim', 'bits/math-vector.h', rel)
        self.component(
            id='glibc-math-vector-shim', name='bits/math-vector.h for the CUDA front end with glibc 2.39 (project file)',
            licence='MIT', version='project', delivered_in='installer payload (with CUDA)',
            upstream=[], project_sources=[hdr],
            corresponds_to=['bits/math-vector.h used by nvcc in the CUDA payload'],
            notes=['The header is ours. It includes a header of the installed glibc and holds no text of glibc.'])
        files = []
        base = self.repo.path('examples/oem_config')
        for p in sorted(base.rglob('*')):
            if p.is_file():
                files.append(self.put_repo_file('oem-config', str(p.relative_to(base)), str(p.relative_to(self.repo.root))))
        self.component(
            id='oem-config', name='First-boot setup (oem-config) files', licence='GPL-2.0-only, GPL-2.0-or-later, '
            'BSD-3-Clause (see NOTICE)', version='project', upstream=[{'note': 'adapted from nvidia-l4t-oem-config '
                                                                               '32.7.6 and Ubuntu ubiquity 24.04.5 (NOTICE)'}],
            project_sources=files, corresponds_to=['the jnr-oem-config scripts, units and ubiquity plugins in the image'],
            notes=['The files are scripts: they are their own source.'])

    def build_tools(self):
        for rel in BUILD_TOOLS:
            self.put_repo_file('build-tools', Path(rel).name, rel)

    def checkout(self):
        """The part of the repository that the build scripts need. Runs after the components."""
        for rel in sorted(set(checkout_files(self.repo.root)) | self.repo_files):
            self.put_repo_file('build-tools', 'checkout/' + rel, rel)

    def ubuntu(self):
        if not self.statuses:
            self.notes['ubuntu_archive'] = {'note': 'The images carry packages of Ubuntu and other publishers unchanged. '
                                            '/usr/share/doc/nano-reborn/UBUNTU-SOURCES.tsv in each image lists their '
                                            'source packages; the source packages are in nano-reborn-ubuntu-sources-*.tar '
                                            'beside this archive.'}
            return
        rows = ubuntu_sources(self.statuses)
        self.notes['ubuntu_archive'] = {
            'note': 'Binary packages installed unchanged from the Ubuntu 24.04 archive. Their complete source is in '
                    'nano-reborn-ubuntu-sources-*.tar beside this archive, and on Launchpad: '
                    'https://launchpad.net/ubuntu/+source/SOURCE/VERSION.',
            'sources': rows.get('ubuntu-archive', []),
        }
        self.notes['third_party_packages'] = {
            'note': 'Unchanged packages from other repositories; their sources are offered by those publishers.',
            'sources': [dict(r, origin=o) for o, lst in sorted(rows.items())
                        if o not in ('ubuntu-archive', 'project') for r in lst]}
        self.notes['project_packages'] = [r for r in rows.get('project', [])]
        self.not_included.append({'item': 'cuda-gdb (GPL-3.0)',
                                  'why': 'leaves the image with CUDA (first-boot installer); not in the image.'})

    # -- privacy scrub and apply check --------------------------------------------------------------------------
    def allowlist(self):
        self.say('collecting upstream addresses from the pristine archives')
        addrs = set()
        for rel in sorted(self.t.pristine):
            addrs |= archive_addresses(self.t.out / rel)
        self.allow = Allow(addrs)
        return self.allow

    def scrub(self):
        self.say('privacy scrub of the project files')
        rows = []
        for rel in sorted(self.t.recs):
            p = self.t.out / rel
            data = p.read_bytes()
            new, changes = scrub_bytes(rel, data, self.allow)
            if new != data:
                self.t.rewrite(rel, new)
                rows.append({'file': rel, 'original_sha256': sha256_bytes(data), 'sha256': sha256_bytes(new),
                             'changes': [{'kind': k, 'count': v} for k, v in sorted(changes.items())]})
        self.scrubbed = rows
        self.say(f'  {len(rows)} files changed')
        return rows

    def apply_checks(self):
        """Apply the kernel, nvgpu and nvmap series to pristine trees in a temporary directory;
        every scrubbed patch is dry-run in its pinned and archive form first (same result required)."""
        self.say('apply check of the patch series on pristine trees')
        out = self.t.out
        tmp = out.parent / f'.{out.name}-applycheck'
        if tmp.exists():
            shutil.rmtree(tmp)
        tmp.mkdir()
        res = []
        try:
            lx = tmp / 'linux'
            lx.mkdir()
            subprocess.run(['nice', '-n', '15', 'tar', '-xJf', str(out / 'linux/linux-7.2.8.tar.xz'), '-C', str(lx)],
                           check=True)
            tree = lx / 'linux-7.2.8'
            # build-release-kernel.sh copies the staged nvmap tree in before the first patch
            staged = sorted((out / 'nvidia-kernel-r32').glob('nvmap-staged*.tar.xz'))[0]
            (tree / 'drivers/video/tegra').mkdir(parents=True, exist_ok=True)
            subprocess.run(['tar', '-xJf', str(staged), '-C', str(tree / 'drivers/video/tegra')], check=True)
            s97 = series_lines(out / 'linux/series-v97')
            s116 = series_lines(out / 'linux/series-v116.9')
            # both series start with the same patches; the rest of each goes on a tree of its own
            n = next((i for i, (a, b) in enumerate(zip(s97, s116)) if a != b), min(len(s97), len(s116)))
            shared = apply_series(tree, out / 'linux', s97[:n], self.t.originals, tmp)
            if shared['failures']:
                raise SystemExit('apply check failed: ' + json.dumps(shared)[:3000])
            tree97 = lx / 'v97'
            subprocess.run(['cp', '-a', str(tree), str(tree97)], check=True)
            for label, names, t in (('v97', s97, tree97), ('v116.9', s116, tree)):
                r = apply_series(t, out / 'linux', names[n:], self.t.originals, tmp)
                res.append(dict(r, series=f'linux/series-{label}', patches=len(names), applied=r['applied'] + n,
                                note=f'the first {n} patches are the same in both series and were applied once'))
            res[0]['scrubbed_compared'] += shared['scrubbed_compared']
            res[0]['compared'] = shared['compared'] + res[0]['compared']
            shutil.rmtree(tree97)
            nv = tmp / 'nv'
            nv.mkdir()
            ks = next((out / 'nvidia-kernel-r32').glob('kernel_src-*-open.tar.xz'))
            subprocess.run(['nice', '-n', '15', 'tar', '-xJf', str(ks), '-C', str(nv)], check=True)
            for label in KERNELS:
                t = tmp / f'nvgpu-{label}'
                shutil.copytree(nv / 'kernel/nvgpu', t, symlinks=True)
                (t / 'compat/include/soc/tegra').mkdir(parents=True)
                shutil.copyfile(nv / 'kernel/nvidia/include/soc/tegra/tegra_bpmp.h',
                                t / 'compat/include/soc/tegra/tegra_bpmp.h')
                r = apply_series(t, out / 'nvidia-kernel-r32', series_lines(out / f'nvidia-kernel-r32/series-nvgpu-{label}'),
                                 self.t.originals, tmp)
                res.append(dict(r, series=f'nvidia-kernel-r32/series-nvgpu-{label}'))
            r = apply_series(nv / 'kernel/nvidia/drivers/video/tegra/nvmap', out / 'nvidia-kernel-r32',
                             series_lines(out / 'nvidia-kernel-r32/series-nvmap'), self.t.originals, tmp)
            res.append(dict(r, series='nvidia-kernel-r32/series-nvmap'))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        scrubbed_patches = {r['file'] for r in self.scrubbed if is_patch_name(r['file'])}
        compared = sum(r['scrubbed_compared'] for r in res)
        for r in res:
            self.say(f'  {r["series"]}: {r["applied"]}/{r["patches"]} applied, {r["scrubbed_compared"]} scrubbed '
                     f'compared, {len(r["failures"])} failures')
        self.apply_result = {'series': res, 'scrubbed_patches': len(scrubbed_patches),
                             'scrubbed_patches_compared': compared,
                             'ok': all(not r['failures'] and r['applied'] == r['patches'] for r in res)}
        missed = sorted(scrubbed_patches - {x for r in res for x in r['compared']})
        if missed:
            self.apply_result['ok'] = False
            self.apply_result['not_compared'] = missed
        return self.apply_result

    def documents(self):
        comps = [c['id'] for c in self.components]
        where = []
        for c in self.components:
            for u in c.get('upstream', []):
                df = u.get('derived_from')
                if df:
                    where.append(f'  {u["file"]}: the left-out files are in {Path(df["member"]).name} '
                                 f'(sha256 {df["member_sha256"]}) inside NVIDIA\'s public_sources.tbz2, {df["url"]} '
                                 f'(sha256 {df["archive_sha256"]}).')
        readme = README_TEXT.format(components='\n'.join(
            f'  {c["id"]:<26} {c["name"]}' for c in self.components), nvidia_where='\n'.join(where))
        self.t.write('README.txt', readme, project=True)
        for p in sorted(self.repo.path('LICENSES').glob('*GPL*.txt')) + [self.repo.path('LICENSES/MIT.txt')]:
            self.t.write('LICENSES/' + p.name, p.read_bytes(), project=True)
        self.t.write('SOURCE.txt', SOURCE_TEXT, project=True)
        doc = {
            'schema': SCHEMA,
            'generated_by': 'scripts/public_edition/source_archive.py',
            'source_date_epoch': SOURCE_DATE_EPOCH,
            'editions': BOTH,
            'components': self.components,
            'missing': self.missing,
            'uncertain': self.uncertain,
            'not_included': self.not_included,
        }
        doc.update(self.notes)
        doc['scrub_policy'] = (
            'Privacy scrub of the copies in this archive (the project repository keeps the pinned inputs): in patch '
            'headers, authorship lines (From, Author, Signed-off-by, Co-developed-by, Reviewed-by, Tested-by, '
            'Acked-by, Reported-by, Suggested-by, Co-Authored-By, Cc) whose address does not occur in a pristine '
            'upstream archive of this tree read "Nano Reborn contributors <nano-reborn@invalid>"; other personal '
            'addresses the same; host home-directory paths read $NR_BUILD_ROOT/. Code hunks are never changed. '
            'pinned_sha256 in a file record is the repository input, sha256 the file here.')
        doc['scrubbed'] = self.scrubbed
        doc['scrub_apply_check'] = self.apply_result
        doc['pristine_archives'] = sorted(self.t.pristine)
        doc['component_ids'] = comps
        self.t.write('SOURCES.json', json.dumps(doc, indent=1) + '\n', project=True)

    def checksums(self):
        rows = []
        for p in sorted(self.t.out.rglob('*')):
            if p.is_file() and p.name != 'SHA256SUMS':
                rows.append(f'{sha256_file(p)}  {p.relative_to(self.t.out)}\n')
        self.t.write('SHA256SUMS', ''.join(rows))

    def run(self):
        self.build_tools()
        self.linux()
        self.nvidia_kernel()
        self.libnvv4l2_r32()
        self.gst_v4l2_r32()
        self.nvgstcapture()
        self.libcudla()
        self.ffmpeg()
        self.pipewire()
        self.egl_gbm()
        self.nveglglessink()
        self.nvidia_lgpl_builds()
        self.nvidia_unchanged()
        self.small_components()
        self.checkout()
        self.ubuntu()
        self.allowlist()
        self.scrub()
        res = self.apply_checks()
        if not res['ok']:
            raise SystemExit('apply check failed: ' + json.dumps(res)[:3000])
        self.documents()
        self.checksums()


README_TEXT = """Nano Reborn: corresponding source for the Full and Modern images

This archive holds the source code of the free-software parts of the Nano Reborn
images that we build or change ourselves, and of the two NVIDIA libraries under
the LGPL that the images ship unchanged (libnvv4l2 and libnvv4lconvert R36.4.4).
One archive serves both editions.

What is here
------------
Each directory is one component:

{components}

In each directory you find:
  - the upstream source as published (tarball or source package), unchanged,
    except for the NVIDIA files left out as described below;
  - our patches, with a "series" file that gives the order to apply them;
  - the build configuration (for the kernels: the exact .config of each build);
  - the scripts we used to build it (build/).
build-tools/ holds helper programs the build scripts call. build-tools/checkout/
is the part of our repository that these builds need: the build scripts at their
paths, the project modules they import, the lock files they read, our patches
and sources, and docs/BUILD.md with the steps. Where a "rebuild" entry says "in
a checkout of the project", use that folder. It has no kernel patches: give
build-release-kernel.sh the top folder of this archive as SOURCES_DIR.

LICENSES/ has the texts of the GNU GPL, the GNU LGPL and the MIT licence.
SOURCES.json lists every component: its licence, upstream file and sha256, each
patch with its sha256, the configuration and scripts, and the binaries or
packages in the image that it corresponds to. It also says which edition uses
which component.

The images also carry packages of Ubuntu, and Chromium, unchanged. Their source
packages are in the files nano-reborn-ubuntu-sources-*.tar beside this archive.
/usr/share/doc/nano-reborn/UBUNTU-SOURCES.tsv in the image lists them.

Changed files
-------------
A file that a patch here names is not the original file: it was changed for Nano
Reborn in 2026. The patch shows the change. The files in nvmap-staged.tar.xz
already have the changes of nvidia-kernel-r32/series-nvmap.

NVIDIA public sources
---------------------
Some components start from NVIDIA's Jetson Linux public sources
(public_sources.tbz2 for R32.7.6 and R36.4.4). Some files in those archives are
under NVIDIA's own licence: makefiles, headers such as nvbufsurface.h, and a few
C files. Their licence text forbids distribution without an agreement with
NVIDIA, so we leave them out. Our builds do not compile any of the left-out C
files: a patch removes the need for them, or a file of our own takes their
place. Some builds include interface headers of NVIDIA's system libraries that
are not here. The notes of each component in SOURCES.json name the left-out
files, say what they mean for the build, and say where NVIDIA publishes the
headers. SOURCES.json also gives the sha256 of each left-out file and the URL
and sha256 of NVIDIA's archive, so you can get them from NVIDIA directly:

{nvidia_where}

How to rebuild, in short
------------------------
1. Kernel: unpack linux-7.2.8.tar.xz, then unpack
   nvidia-kernel-r32/nvmap-staged.tar.xz into its drivers/video/tegra/. After
   that, apply linux/series-v116.9 (or -v97), copy linux/config/v116.9.config
   (or v97.config) to .config, and build Image, modules and DTBs for arm64.
   nvmap needs headers of kernel/nvidia in kernel_src-r32.7.6-open.tar.xz: give
   make the option srctree.nvidia=<folder>/kernel/nvidia. The full command
   lines are in linux/build/build-release-kernel.sh.
2. nvgpu: apply nvidia-kernel-r32/series-nvgpu-<kernel> to kernel/nvgpu and
   build it as an external module against that kernel.
3. Libraries and plugins: unpack the upstream source, apply the series, run the
   script in build/. Each component's "rebuild" entry in SOURCES.json says how.
4. PipeWire: dpkg-source -x the Ubuntu .dsc in pipewire/. In the unpacked tree,
   copy the patch to debian/patches/ and add its name at the end of
   debian/patches/series, put changelog-jnr1.txt in front of debian/changelog,
   then run dpkg-buildpackage -b on Ubuntu 24.04 arm64.

SHA256SUMS checks every file in this archive.
"""

SOURCE_TEXT = """Nano Reborn: where to get the source code

This system includes free software under the GNU GPL and LGPL and other
licences. You can download the complete source code, at no charge, from the
page that this image comes from, for as long as the image is there:

  nano-reborn-sources-*           what the project built or changed
  nano-reborn-ubuntu-sources-*    the packages that are unchanged from Ubuntu,
                                  and Chromium

The file SHA256SUMS in the first archive has this SHA-256:
  <SOURCE-SHA256>

SOURCES.json in this directory lists each component in the first archive, its
licence, the upstream source it starts from, our patches and the build
configuration. It also lists the files under NVIDIA's own licence that the
archive leaves out, and where NVIDIA publishes them.

UBUNTU-SOURCES.tsv in this directory lists the source packages of the second
archive with their exact versions and their address at the publisher. It also
says where Mozilla publishes the source of Firefox (MPL-2.0).
"""


# ---------------------------------------------------------------------------------------------------------------

def total_size(out):
    return sum(p.stat().st_size for p in Path(out).rglob('*') if p.is_file())


def verify_sums(out):
    bad = []
    out = Path(out)
    for line in (out / 'SHA256SUMS').read_text().splitlines():
        h, rel = line.split('  ', 1)
        if sha256_file(out / rel) != h:
            bad.append(rel)
    return bad


def run_checks(out, pristine=None, allow=None, apply_result=None):
    """Licence scan, SHA256SUMS, privacy (personal addresses and host paths outside the pristine archives)."""
    out = Path(out)
    doc = json.loads((out / 'SOURCES.json').read_text())
    if pristine is None:
        pristine = set(doc.get('pristine_archives', []))
    if allow is None:
        addrs = set()
        for rel in sorted(pristine):
            addrs |= archive_addresses(out / rel)
        allow = Allow(addrs)
    hits = licence_check(out)
    bad = verify_sums(out)
    privacy = privacy_check(out, pristine, allow)
    apply_result = apply_result if apply_result is not None else doc.get('scrub_apply_check')
    return {'licence_hits': hits, 'checksum_mismatches': bad,
            'personal_emails': sum(r['personal_emails'] for r in privacy),
            'host_paths': sum(r['host_paths'] for r in privacy), 'privacy': privacy,
            'upstream_addresses_known': len(allow.addrs), 'upstream_domains_known': len(allow.domains),
            'scrubbed_files': len(doc.get('scrubbed', [])),
            'scrubbed_by_kind': _kinds(doc.get('scrubbed', [])),
            'apply_check_ok': bool(apply_result and apply_result.get('ok')),
            'total_bytes': total_size(out), 'files': sum(1 for p in out.rglob('*') if p.is_file())}


def _kinds(rows):
    k = {}
    for r in rows:
        for c in r['changes']:
            k[c['kind']] = k.get(c['kind'], 0) + c['count']
    return dict(sorted(k.items()))


def checks_failed(res):
    return bool(res['licence_hits'] or res['checksum_mismatches'] or res['personal_emails'] or res['host_paths']
                or not res['apply_check_ok'])


def parse_kv(items, what):
    out = {}
    for it in items or []:
        k, sep, v = it.partition('=')
        if not sep or k not in EDITIONS:
            raise SystemExit(f'{what}: expected EDITION=PATH with EDITION in {EDITIONS}, got {it!r}')
        out[k] = v
    return out


def cmd_build(args):
    out = Path(args.out).resolve()
    part = out.with_name(out.name + '.partial')
    if out.exists():
        if not args.replace:
            raise SystemExit(f'{out} exists (use --replace)')
    if part.exists():
        shutil.rmtree(part)
    statuses = {}
    for ed, img in parse_kv(args.image, '--image').items():
        statuses[ed] = dpkg_status_from_image(img)
    for ed, f in parse_kv(args.dpkg_status, '--dpkg-status').items():
        statuses[ed] = Path(f).read_text(encoding='utf-8', errors='replace')
    part.mkdir(parents=True)
    b = Builder(Repo(args.repo or ROOT), part, statuses, args.kernels)
    b.run()
    print('self-checks ...', flush=True)
    res = run_checks(part, b.t.pristine, b.allow, b.apply_result)
    checks = out.with_name(out.name + '-checks.json')
    checks.write_text(json.dumps(res, indent=1) + '\n')
    if checks_failed(res):
        print(json.dumps({k: res[k] for k in ('licence_hits', 'checksum_mismatches', 'privacy', 'apply_check_ok')},
                         indent=1)[:4000])
        print(f'FAIL: self-check; tree left in {part}, report {checks}')
        return 1
    if out.exists():
        shutil.rmtree(out)
    part.rename(out)
    print(f'OK: {out}: {res["files"]} files, {res["total_bytes"]} bytes '
          f'({res["total_bytes"] / 1e6:.1f} MB); personal e-mails {res["personal_emails"]}, host paths '
          f'{res["host_paths"]}, scrubbed files {res["scrubbed_files"]} {res["scrubbed_by_kind"]} ({checks.name})')
    return 0


def cmd_check(args):
    out = Path(args.out)
    res = run_checks(out)
    print(json.dumps({k: v for k, v in res.items() if k != 'privacy'}, indent=1))
    return 1 if checks_failed(res) else 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest='cmd', required=True)
    b = sub.add_parser('build')
    b.add_argument('out')
    b.add_argument('--kernels', type=lambda p: Path(p).resolve(),
                   help='folder with the outputs of build-release-kernel.sh (default: %s)' % KERNEL_BUILDS)
    b.add_argument('--image', action='append', help='EDITION=disk image: read the dpkg status from it')
    b.add_argument('--dpkg-status', action='append', help='EDITION=dpkg status file')
    b.add_argument('--replace', action='store_true', help='replace an existing OUT')
    b.add_argument('--repo', help=argparse.SUPPRESS)
    c = sub.add_parser('check')
    c.add_argument('out')
    args = ap.parse_args(argv)
    return cmd_build(args) if args.cmd == 'build' else cmd_check(args)


if __name__ == '__main__':
    sys.exit(main())
