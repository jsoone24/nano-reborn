#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Nano Reborn contributors
"""The kit installer rows that are not unmodified NVIDIA archive members.

  kit_installer_extras.py edits KALL ROWS OUT_JSON
  kit_installer_extras.py payload-extra KALL ROWS OUT_TSV

KALL is the SDK kit's assembled tree with every row (nano-reborn-sdk-kit-all: install-map.tsv and the files), read
only; ROWS the pinned installer rows manifest (kit211-installer-rows.tsv). No step of docs/BUILD.md makes KALL: the
results of the two commands are in manifests/public-edition (kit211-installer-edits.json, kit211-payload-extra.tsv).

edits: the public image ships no modified NVIDIA file. For every 'nvidia-patched' row the installer places NVIDIA's
original member and then applies literal replacements (activation step kind 'edit'). The original comes from the kit's
own extraction of the archive (KITROOT/src/extract/<input>/tree, checked against its MEMBERS.json); each replacement
carries just enough unchanged context to occur once; applying them in order must give the kit file's sha256.

payload-extra: the kit's own files and the two Ubuntu compat libraries ship in the public gpu-payload tar, so they
appear on install and go on remove. Files are copied to artifacts/public-edition/payload-extra/<kit tar sha8>/ and
listed with mode and sha256; the Ubuntu ones get their Debian copyright file beside them. Loader confs are not
shipped: the rows' directories must be among the lock's lib_dirs (01-nano-reborn-sdk.conf), recorded in the header.
An own program whose library search path still names a private path is refused. No binary is changed here.
"""
import difflib
import hashlib
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE))
import make_sdk_lock as L  # noqa: E402

PAYLOAD_EXTRA = ROOT / 'artifacts/public-edition/payload-extra'
# patched row (public dest) -> kit extraction input and the original member path
PATCH_SOURCES = {
    '/usr/src/jetson_multimedia_api/samples/Rules.mk': ('mmapi-r36', 'usr/src/jetson_multimedia_api/samples/Rules.mk'),
    '/opt/nano-reborn/sdk-kit/vpi1-r32/lib64/cmake/vpi/vpi-config.cmake': ('vpi1-dev', 'usr/share/vpi1/cmake/vpi-config.cmake'),
}
# Ubuntu rows: jammy-updates universe arm64 debs the kit pins (kit sources.JAMMY), in KITROOT/src/jammy-debs
UBUNTU_DEBS = {
    'libncurses.so.5.9': ('libncurses5', '6.3-2ubuntu0.3', '1f6c7f7375b9b4e98621a925047c1fd904e7bc58672797cc8ffedfba483cb959'),
    'libtinfo.so.5.9': ('libtinfo5', '6.3-2ubuntu0.3', 'a87dad04d7291e8648947d600cead7d5cf054191854b940142c5ece8b260172c'),
}
UBUNTU_DEBS_BY_PKG = {p: (v, s) for p, v, s in UBUNTU_DEBS.values()}
DOC_LINK = {'libncurses5': 'libtinfo5'}
EXTRA_COLUMNS = ('dest', 'edition', 'kind', 'mode', 'sha256', 'host', 'source')
OPTIONAL_COLUMNS = ('kit_sha256',)
PRIVATE_SEARCH = re.compile(r'(?i)jetpack|/home/')


def elf_search_paths(data):
    """[(tag, value)] for DT_RPATH (15) and DT_RUNPATH (29) of a little-endian ELF64; [] for anything else"""
    if data[:4] != b'\x7fELF' or data[4] != 2 or data[5] != 1 or len(data) < 64:
        return []
    phoff = struct.unpack_from('<Q', data, 32)[0]
    phentsize, phnum = struct.unpack_from('<HH', data, 54)
    loads, dyn = [], None
    for i in range(phnum):
        o = phoff + i * phentsize
        if o + 56 > len(data):
            return []
        pt, _fl, off, va, _pa, fsz = struct.unpack_from('<IIQQQQ', data, o)
        if pt == 1:
            loads.append((va, off, fsz))
        elif pt == 2:
            dyn = (off, fsz)
    if not dyn:
        return []
    ents = []
    for i in range(dyn[0], min(dyn[0] + dyn[1], len(data)) - 15, 16):
        t, v = struct.unpack_from('<qQ', data, i)
        if t == 0:
            break
        ents.append((t, v))
    strtab = next((v for t, v in ents if t == 5), None)
    so = next((off + strtab - va for va, off, fsz in loads if strtab is not None and va <= strtab < va + fsz), None)
    if so is None:
        return []
    return [(t, data[so + v:data.index(b'\0', so + v)].decode('utf-8', 'replace')) for t, v in ents if t in (15, 29)]


def check_search_path(dest, data):
    """refuses one of our own programs that still names a private directory"""
    bad = [v for _t, v in elf_search_paths(data) if PRIVATE_SEARCH.search(v)]
    if bad:
        raise SystemExit('%s: the library search path %s names a private path' % (dest, bad))


MAX_REPLACED_LINES = 12          # per replacement, old side: more is not a "small literal change"


def sha(b):
    return hashlib.sha256(b).hexdigest()


def kit_rows(rows_path):
    return L.read_kit_rows(rows_path)


def kall_sources(kall):
    """install-map dest -> (src rel, sha256) for file rows"""
    out = {}
    for line in (Path(kall) / 'install-map.tsv').read_text().splitlines():
        f = line.split('\t')
        if len(f) == 7 and f[2] == 'file':
            out[f[4]] = (f[3], f[6])
    return out


def make_replacements(orig, patched):
    """[(old, new)] literal byte replacements turning orig into patched, applied in order, each old occurring once in
    the text it is applied to; context lines are added until it does."""
    a, b = orig.splitlines(keepends=True), patched.splitlines(keepends=True)
    out = []
    cur = orig
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if tag == 'equal':
            continue
        # the text now is b[:j1] + a[i1:]: context before from b, after from a
        for n in range(0, 40):
            before, after = b[max(0, j1 - (n + 1) // 2):j1], a[i2:i2 + n // 2]
            old = ''.join(before + a[i1:i2] + after)
            if old and cur.count(old) == 1:
                break
        else:
            raise SystemExit('no unique context for a change at line %d' % (i1 + 1))
        new = ''.join(before + b[j1:j2] + after)
        cur = cur.replace(old, new, 1)
        out.append((old, new))
    if cur != patched:
        raise SystemExit('replacements do not reproduce the patched file')
    return out


def apply_replacements(data, repl):
    """The installer's rule (nano-reborn-sdk run_step 'edit'): each old must occur exactly once."""
    t = data.decode('utf-8')
    for old, new in repl:
        if t.count(old) != 1:
            raise SystemExit('replacement context occurs %d times' % t.count(old))
        t = t.replace(old, new, 1)
    return t.encode('utf-8')


def cmd_edits(kall, rows_path, out):
    hdr, rows = kit_rows(rows_path)
    src = kall_sources(kall)
    edits, problems = [], []
    for r in rows:
        if r['origin'] != 'nvidia-patched':
            continue
        if r['dest'] not in PATCH_SOURCES:
            problems.append('%s: no original member named in PATCH_SOURCES' % r['dest'])
            continue
        inp, member = PATCH_SOURCES[r['dest']]
        ex = L.KITROOT / 'src/extract' / inp
        mem = json.loads((ex / 'MEMBERS.json').read_text())['members'].get(member)
        orig = (ex / 'tree' / member).read_bytes()
        if not mem or sha(orig) != mem['sha256']:
            raise SystemExit('%s: kit extraction differs from its MEMBERS.json' % member)
        rel, h = src[r['dest']]
        patched = (Path(kall) / rel).read_bytes()
        if sha(patched) != h or h != r['sha256_or_target']:
            raise SystemExit('%s: kit file differs from the rows manifest' % r['dest'])
        repl = make_replacements(orig.decode('utf-8'), patched.decode('utf-8'))
        if sha(apply_replacements(orig, repl)) != h:
            raise SystemExit('%s: replacements do not give the kit sha256' % r['dest'])
        big = [o for o, _ in repl if o.count('\n') > MAX_REPLACED_LINES]
        if big:
            problems.append('%s: a replacement spans %d lines, not a small literal change' % (r['dest'], big[0].count('\n')))
            continue
        edits.append({'path': r['dest'], 'kit_component': r['component'], 'edition': r['edition'],
                      'before_sha256': sha(orig), 'after_sha256': h, 'mode': '%04o' % (int(r['mode'], 8) & 0o7777),
                      'source': {'kit_input': inp, 'member': member, 'archive': json.loads((ex / 'MEMBERS.json').read_text()).get('filename')},
                      'replace': [list(x) for x in repl]})
    if problems:
        raise SystemExit('edits:\n  ' + '\n  '.join(problems))
    doc = {'schema': 'nano-reborn-kit-installer-edits-v1', 'kit_commit': hdr.get('kit_commit'),
           'kit_tar_sha256': hdr.get('kit_tar_sha256'), 'rows_manifest_sha256': L.sha_file(rows_path),
           'note': 'NVIDIA original member placed by the installer, then these literal replacements (activation step '
                   'edit); remove restores the original bytes', 'edits': edits}
    Path(out).write_text(json.dumps(doc, indent=1, sort_keys=True) + '\n')
    print(out, len(edits), 'edits;', sum(len(e['replace']) for e in edits), 'replacements')


def deb_members(deb):
    """{member path: bytes} of a .deb's files"""
    out = {}
    with tempfile.TemporaryDirectory() as d:
        t = Path(d) / 'data.tar'
        with open(t, 'wb') as f:
            subprocess.run(['dpkg-deb', '--fsys-tarfile', str(deb)], check=True, stdout=f)
        with tarfile.open(t) as tf:
            for m in tf:
                if m.isfile():
                    out[m.name[2:] if m.name.startswith('./') else m.name] = tf.extractfile(m).read()
    return out


def read_payload_extra(path):
    """manifest -> (header {'kit_tar_sha256', 'lib_dirs': {conf: [dirs]}}, [row dict])"""
    hdr, rows = {'lib_dirs': {}}, []
    for n, line in enumerate(Path(path).read_text().splitlines(), 1):
        if line.startswith('#'):
            m = re.match(r'# kit tar sha256 ([0-9a-f]{64})$', line)
            if m:
                hdr['kit_tar_sha256'] = m.group(1)
            m = re.match(r'# covered by lib_dirs: (\S+) (\S+)$', line)
            if m:
                hdr['lib_dirs'][m.group(1)] = m.group(2).split(':')
            continue
        f = line.split('\t')
        if not len(EXTRA_COLUMNS) <= len(f) <= len(EXTRA_COLUMNS) + len(OPTIONAL_COLUMNS):
            raise SystemExit('%s:%d: %d columns' % (path, n, len(f)))
        r = dict(zip(EXTRA_COLUMNS + OPTIONAL_COLUMNS, f))
        r['kit_sha256'] = r.get('kit_sha256') or r['sha256']
        if r['kind'] not in ('file', 'link') or not r['dest'].startswith('/') or \
                (r['kind'] == 'file' and not re.fullmatch(r'[0-9a-f]{64}', r['sha256'])) or \
                (r['kind'] == 'file' and not re.fullmatch(r'[0-9a-f]{64}', r['kit_sha256'])):
            raise SystemExit('%s:%d: bad row' % (path, n))
        rows.append(r)
    return hdr, rows


def cmd_payload_extra(kall, rows_path, out):
    hdr, rows = kit_rows(rows_path)
    sha8 = hdr['kit_tar_sha256'][:8]
    dst = PAYLOAD_EXTRA / sha8
    src = kall_sources(kall)
    if dst.exists():
        shutil.rmtree(dst)
    (dst / 'files').mkdir(parents=True)
    out_rows, confs = [], {}
    debs = {}
    for r in rows:
        if r['origin'] not in ('own', 'ubuntu'):
            continue
        d = r['dest']
        if d.startswith('/etc/ld.so.conf.d/'):
            rel, h = src[d]
            dirs = [x.strip() for x in (Path(kall) / rel).read_text().splitlines() if x.strip() and not x.startswith('#')]
            for ed in ('full', 'modern'):
                if r['edition'] in (ed, 'common') and not set(dirs) <= set(L.LOADER_DIRS[ed]):
                    raise SystemExit('%s lists %s, not all in the %s lock lib_dirs' % (d, dirs, ed))
            confs[d] = dirs
            continue
        rel, h = src[d]
        data = (Path(kall) / rel).read_bytes()
        if sha(data) != h or h != r['sha256_or_target']:
            raise SystemExit('%s: kit file differs from the rows manifest' % d)
        source = 'kit %s (own)' % r['component']
        if r['origin'] == 'ubuntu':
            name = Path(d).name
            pkg, ver, dsha = UBUNTU_DEBS[name]
            deb = L.KITROOT / 'src/jammy-debs' / ('%s_%s_arm64.deb' % (pkg, ver))
            if L.sha_file(deb) != dsha:
                raise SystemExit('%s: differs from the pinned sha256' % deb.name)
            mem = debs.setdefault(pkg, deb_members(deb))
            if not any(k.endswith('/' + name) and sha(v) == h for k, v in mem.items()):
                raise SystemExit('%s: not a member of %s' % (d, deb.name))
            source = 'ubuntu-deb %s %s jammy-updates universe arm64 sha256 %s' % (pkg, ver, dsha)
            # libncurses5's /usr/share/doc/libncurses5 is a link to libtinfo5 (same source package, ncurses)
            cpkg = DOC_LINK.get(pkg, pkg)
            cdeb = L.KITROOT / 'src/jammy-debs' / ('%s_%s_arm64.deb' % (cpkg, UBUNTU_DEBS_BY_PKG[cpkg][0]))
            if L.sha_file(cdeb) != UBUNTU_DEBS_BY_PKG[cpkg][1]:
                raise SystemExit('%s: differs from the pinned sha256' % cdeb.name)
            cp = debs.setdefault(cpkg, deb_members(cdeb))['usr/share/doc/%s/copyright' % cpkg]
            cdest = '%s/copyright-%s' % (os.path.dirname(d), pkg)
            hp = dst / 'files' / cdest.lstrip('/')
            hp.parent.mkdir(parents=True, exist_ok=True)
            hp.write_bytes(cp)
            out_rows.append((cdest, r['edition'], 'file', '0644', sha(cp), str(hp.relative_to(ROOT)),
                             'ubuntu-deb %s %s usr/share/doc/%s/copyright%s' % (
                                 cpkg, ver, cpkg, ' (usr/share/doc/%s links there)' % pkg if cpkg != pkg else '')))
        if r['origin'] == 'own':
            check_search_path(d, data)
        hp = dst / 'files' / d.lstrip('/')
        hp.parent.mkdir(parents=True, exist_ok=True)
        hp.write_bytes(data)
        out_rows.append((d, r['edition'], 'file', '%04o' % (int(r['mode'], 8) & 0o7777), sha(data), str(hp.relative_to(ROOT)),
                         source))
    lines = ['# SPDX-License-Identifier: MIT', '# Copyright (c) 2026 Nano Reborn contributors',
             '# kit installer rows that ship in the public SDK payload (make_sdk_payload.py)',
             '# kit commit %s' % hdr.get('kit_commit'), '# kit tar sha256 %s' % hdr['kit_tar_sha256'],
             '# rows manifest sha256 %s' % L.sha_file(rows_path)]
    lines += ['# covered by lib_dirs: %s %s' % (c, ':'.join(v)) for c, v in sorted(confs.items())]
    lines.append('# ' + '\t'.join(EXTRA_COLUMNS) + '\t[' + '\t'.join(OPTIONAL_COLUMNS) + ']')
    Path(out).write_text('\n'.join(lines) + '\n' + ''.join('\t'.join(x) + '\n' for x in sorted(out_rows)))
    print(out, len(out_rows), 'files;', len(confs), 'confs covered by lib_dirs; host files in', dst.relative_to(ROOT))


if __name__ == '__main__':
    a = sys.argv[1:]
    if len(a) == 4 and a[0] == 'edits':
        cmd_edits(*a[1:])
    elif len(a) == 4 and a[0] == 'payload-extra':
        cmd_payload_extra(*a[1:])
    else:
        print(__doc__, file=sys.stderr)
        sys.exit(64)
