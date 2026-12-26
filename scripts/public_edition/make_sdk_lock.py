#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Nano Reborn contributors
"""The lock of nano-reborn-sdk: which file of which NVIDIA archive goes where on the board.

  make_sdk_lock.py fetch [--cache DIR]             download the archives that no cache folder has, and index them
  make_sdk_lock.py make EDITION OUT [--cache DIR]  write the lock without the project's own SDK files

scripts/public_edition/make_sdk_payload.py packs the project's own files and writes the complete lock; run that one for
an image. Inputs, all in manifests/public-edition:
  sdk-archives.json              the archives (address, size, SHA-256) and where their folders and files go
  compute-libraries.json         the compute libraries in /opt/nano-reborn/sdk/<edition>/lib ("c1" below)
  kit211-installer-rows.tsv      files of the SDK kit by SHA-256; each one is looked up in the archives
  kit211-installer-edits.json    literal replacements the installer makes in two of these files
  sdk-licences.json              the licence texts the installer shows
A file is placed with the bytes of the archive. A row that no archive member matches is reported, never guessed.
By running fetch you download NVIDIA's files under NVIDIA's licences.
"""
import argparse
import collections
import functools
import hashlib
import json
import os
import re
import subprocess
import sys
import tarfile
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
KITROOT = Path(os.environ.get('JNR_SDK_KIT_ROOT', ROOT / 'artifacts/nano-reborn-sdk'))
MANIFESTS = ROOT / 'manifests/public-edition'
ARCHIVES = MANIFESTS / 'sdk-archives.json'
COMPUTE_LIBS = MANIFESTS / 'compute-libraries.json'
KIT_ROWS = MANIFESTS / 'kit211-installer-rows.tsv'
KIT_EDITS = MANIFESTS / 'kit211-installer-edits.json'
LICENCES = MANIFESTS / 'sdk-licences.json'
CACHE = ROOT / 'cache/sdk-archives'
# folders where earlier build steps keep the same archives; a file counts only when its SHA-256 is right
OTHER_CACHES = ('cache/nvidia-build-inputs', 'cache/nvidia-gfx-bundles', 'artifacts/nano-reborn-sdk/src/dl',
                'artifacts/nano-reborn-sdk/src/cuda-redist', 'cache/image-vendor')
PREFIX = {'full': '/opt/nvidia/full', 'modern': '/opt/nvidia/modern'}
SDK_ROOT = '/opt/nano-reborn/sdk'
# exact paths that may come from an archive of the driver layer, whose other files are in the image
DRIVER_MEMBERS = ROOT / 'manifests/public-edition/sdk-driver-members.json'
PIPE_JSON = COMPUTE_LIBS         # has the entry nvjitlink_replace (Modern), which c1_place and c1_not_placed read


def load_c1(ed):
    """{'id', 'files', 'links'} of an edition's compute libraries"""
    return json.loads(COMPUTE_LIBS.read_text())['editions'].get(ed)


# library directories besides the compute libraries; the installer writes them into 01-nano-reborn-sdk.conf
# VPI 2.4.8: our libnvpvaintf.so (examples/nano_reborn_sdk/vpi2), VPI, cuPVA
VPI2_DIRS = ['/opt/nano-reborn/sdk-kit/vpi2/lib',
             '/opt/nvidia/vpi2/lib/aarch64-linux-gnu', '/opt/nvidia/cupva-2.3/lib/aarch64-linux-gnu']
LOADER_DIRS = {
    'full': ['/opt/nvidia/full/npp-11.4.0.287/lib'] + VPI2_DIRS,
    'modern': ['/opt/nvidia/modern/npp-12.3.1.54/lib'] + VPI2_DIRS,
}


def renamer():
    """old image path -> public path (rename-table.json); longest prefix first, path-component boundary"""
    t = json.loads((ROOT / 'manifests/public-edition/rename-table.json').read_text())
    pairs = sorted(((o, n) for o, n in t['paths'] if o.startswith('/')), key=lambda x: -len(x[0]))

    def f(path):
        for o, n in pairs:
            if path == o or path.startswith(o + '/'):
                return None if n is None else n + path[len(o):]
        return path
    return f


def sha_bytes(b):
    return hashlib.sha256(b).hexdigest()


def sha_file(p):
    h = hashlib.sha256()
    with open(p, 'rb') as f:
        for b in iter(lambda: f.read(1 << 20), b''):
            h.update(b)
    return h.hexdigest()


def archives(ed=None):
    """{SHA-256: row of sdk-archives.json} of one edition, or of both"""
    return {a['sha256']: a for a in json.loads(ARCHIVES.read_text())['archives'] if ed is None or ed in a['editions']}


def archive_file(a, cache):
    """The archive on this computer, or None. The caller checks the SHA-256 when it reads the file."""
    name = urllib.request.unquote(a['url'].rsplit('/', 1)[1])
    for d in [cache] + [ROOT / c for c in OTHER_CACHES]:
        p = d / name
        if p.is_file() and p.stat().st_size == a['size'] and sha_file(p) == a['sha256']:
            return p
    return None


def fetch(a, cache):
    p = archive_file(a, cache)
    if p:
        return p
    cache.mkdir(parents=True, exist_ok=True)
    p = cache / urllib.request.unquote(a['url'].rsplit('/', 1)[1])
    part = p.with_name(p.name + '.part')
    with urllib.request.urlopen(a['url'], timeout=300) as r, open(part, 'wb') as f:
        while b := r.read(1 << 20):
            f.write(b)
    if part.stat().st_size != a['size'] or sha_file(part) != a['sha256']:
        part.unlink()
        raise SystemExit('%s: size or SHA-256 differs from %s' % (a['url'], ARCHIVES.name))
    part.rename(p)
    print('downloaded', p.name, flush=True)
    return p


def iter_members(path):
    """(member path without ./, size, mode, sha256 or None for links, link target) of a .deb or tar archive."""
    proc = None
    if path.endswith('.deb'):
        proc = subprocess.Popen(['dpkg-deb', '--fsys-tarfile', path], stdout=subprocess.PIPE)
        tf = tarfile.open(fileobj=proc.stdout, mode='r|')
    else:
        tf = tarfile.open(path, mode='r|*')
    with tf:
        for m in tf:
            name = m.name[2:] if m.name.startswith('./') else m.name
            if m.isfile():
                h = hashlib.sha256()
                f = tf.extractfile(m)
                for b in iter(lambda: f.read(1 << 20), b''):
                    h.update(b)
                yield name, m.size, m.mode, h.hexdigest(), None
            elif m.issym():
                yield name, 0, m.mode, None, m.linkname
    if proc and proc.wait():
        raise SystemExit(f'dpkg-deb failed on {path}')


def members(a, cache):
    """{member path: {size, mode, sha256 or None, link target or None}} of an archive, kept in cache/index"""
    f = cache / 'index' / (a['sha256'][:16] + '.json')
    if f.is_file():
        j = json.loads(f.read_text())
        if j['archive_sha256'] == a['sha256']:
            return j['members']
    p = fetch(a, cache)
    mem = {n: {'size': s, 'mode': f'{md & 0o7777:04o}', 'sha256': h, 'link': l} for n, s, md, h, l in iter_members(str(p))}
    f.parent.mkdir(parents=True, exist_ok=True)
    part = f.with_name('%s.%d.part' % (f.name, os.getpid()))          # both editions may write it at the same time
    part.write_text(json.dumps({'archive_sha256': a['sha256'], 'file': p.name, 'members': mem}, sort_keys=True))
    part.rename(f)
    return mem


def member_index(sel, cache):
    """({archive sha: members}, {file sha256: [(archive sha, member, size, mode)]}) of the archives in sel"""
    every, idx = {}, collections.defaultdict(list)
    for sha, a in sel.items():
        every[sha] = members(a, cache)
        for n, v in every[sha].items():
            if v['sha256']:
                idx[v['sha256']].append((sha, n, v['size'], v['mode']))
    return every, idx


def licence_member(a, mem):
    """The archive's own licence text: top-level LICENSE, then an EULA, then the package's copyright file. The installer
    shows it before unpacking unless it equals the text accepted first."""
    pkg = a['url'].rsplit('/', 1)[1].split('_')[0]

    def rank(n):
        if re.fullmatch(r'[^/]+/LICENSE(\.txt)?', n):
            return 0
        if re.search(r'(?i)(^|/)[^/]*EULA[^/]*$', n):
            return 1
        if n.endswith(f'/doc/{pkg}/copyright'):
            return 2
        return 3 if re.search(r'/doc/[^/]+/copyright$', n) else None
    found = sorted((rank(n), n) for n, v in mem.items() if v['sha256'] and v['size'] and rank(n) is not None)
    if not found:
        return None
    n = found[0][1]
    return {'archive_sha256': a['sha256'], 'member': n, 'sha256': mem[n]['sha256'], 'size': mem[n]['size']}


def place_rules(ed, sel, every, place, plinks):
    """The 'place' rules of sdk-archives.json. A rule names a file or a folder; every rule must match something."""
    for sha, a in sel.items():
        for src, dest in a.get('place', {}).get(ed, []):
            n = 0
            for m, v in sorted(every[sha].items()):
                if m != src and not m.startswith(src + '/'):
                    continue
                n += 1
                path = dest + m[len(src):]
                if v['link'] is not None:
                    plinks[path] = v['link']
                else:
                    place[sha].append({'member': m, 'path': path, 'sha256': v['sha256'], 'size': v['size'], 'mode': v['mode']})
            if not n:
                raise SystemExit('%s: no member %s' % (a['name'], src))


def fat16_files(sel, every, place):
    """The 'fat16_files' rules: files of a FAT16 image that an archive holds. The installer finds the image by its
    SHA-256 and checks each file that it takes out of it."""
    for sha, a in sel.items():
        r = a.get('fat16_files')
        if not r:
            continue
        img = every[sha].get(r['image'])
        if not img or not img['sha256']:
            raise SystemExit('%s: no member %s' % (a['name'], r['image']))
        for name, to, size, h in r['files']:
            place[sha].append({'member': r['image'], 'path': '%s/%s' % (r['to'], to), 'sha256': h, 'size': size, 'mode': '0644',
                               'fat16': {'image_sha256': img['sha256'], 'name': name}})


def archive_kind(url):
    return 'deb' if url.endswith('.deb') else 'tar.xz' if url.endswith('.tar.xz') else 'tar.gz'


def whole_archive(a, mem):
    """The component of an archive that is unpacked whole ('unpack_to'). It has no list of files."""
    if not a['unpack_to'].startswith(SDK_ROOT + '/'):
        raise SystemExit('%s: unpack_to is not below %s' % (a['name'], SDK_ROOT))
    return {'name': a['name'], 'version': a['version'], 'licence': a['licence'], 'dest': a['unpack_to'],
            'licence_member': licence_member(a, mem), 'installed_bytes': sum(v['size'] for v in mem.values()),
            'archives': [{'url': a['url'], 'size': a['size'], 'sha256': a['sha256'], 'kind': archive_kind(a['url'])}]}


C1_DRIVER_KINDS = {'l4t-deb', 'l4t-deb-extraction'}   # driver files: in the image (R36 driver bundle, H6_LIB), not placed by the installer


def c1_place(ed, c1, pipe, sel, idx):
    """c1 library set -> (archive sha, place entry) at /opt/nano-reborn/sdk/<ed>/lib, unmodified vendor bytes."""
    newlib = f'{SDK_ROOT}/{ed}/lib'
    out, notes = [], []
    swap = {}
    if ed == 'modern':
        r = pipe['nvjitlink_replace']['editions']['modern']
        for rel, v in r['files'].items():
            swap[v['replaces'].split('/', 1)[1]] = (r['archive_sha256'], rel.split('/', 1)[1], v['sha256'], v['member'])
    for f in c1['files']:
        src = f['source']
        if src.get('kind') in C1_DRIVER_KINDS:
            continue
        if src.get('kind') == 'built-from-source':
            notes.append(f"{f['file']}: project build, ships in the gpu-payload, not downloaded")
            continue
        if f['file'] in swap:
            a, name, h, member = swap[f['file']]
            size = next((v['size'] for v in [idx_entry(idx, h, a)] if v), None)
            out.append((a, {'member': member, 'path': f'{newlib}/{name}', 'sha256': h, 'size': size, 'mode': '0755'}))
            continue
        a = src.get('deb_sha256') or src.get('archive_sha256')
        if a not in sel:
            notes.append(f"{f['file']}: source archive {a} not among the installer rows")
            continue
        h = f['sha256']
        member = src.get('member') or next((m for x, m, *_ in sorted(idx.get(h, [])) if x == a), None)
        size = (idx_entry(idx, h, a) or f).get('size')
        out.append((a, {'member': member, 'path': f"{newlib}/{f['file']}", 'sha256': h, 'size': size, 'mode': '0755' if f['file'].endswith('.so') or '.so.' in f['file'] else '0644'}))
    links = {}
    for l in c1['links']:
        links[f"{newlib}/{l['link']}"] = l['target']
    for name in c1.get('driver_links', []):
        links[f'{newlib}/{name}'] = DRIVER_LINK
    if ed == 'modern':
        for rel, v in pipe['nvjitlink_replace']['editions']['modern'].get('links', {}).items():
            links[f"{newlib}/{rel.split('/', 1)[1]}"] = v['target']
    driver = {f['file'] for f in c1['files'] if f['source'].get('kind') in C1_DRIVER_KINDS}
    c1links = {l['link']: l['target'] for l in c1['links']}

    def final(name, depth=0):
        return final(c1links[name], depth + 1) if name in c1links and depth < 10 else name
    out_links = {}
    for k, v in links.items():
        if v == DRIVER_LINK:
            out_links[k] = f'{H6_LIB}/libcuda.so.1'
            continue
        if Path(k).name in driver:
            continue                    # a driver file's own name: the driver bundle has it
        if final(v) in driver:
            # a link to a driver library: the SONAME link (libcuda.so.1 -> .so.1.1, which jsdk-cdi-gen requires in the
            # compute directory) and dev links (libcuda.so -> libcuda.so.1, so -lcuda through this directory still
            # links) point at the same target name in the R36 driver bundle
            if v not in h6_names():
                raise SystemExit(f'{k} -> {v}: the R36 driver bundle has no {v}')
            out_links[k] = f'{H6_LIB}/{v}'
            continue
        out_links[k] = v
    return out, out_links, notes


DRIVER_LINK = object()                        # compute-libraries.json 'driver_links'
H6_LIB = '/opt/nvidia-gfx-r36/current/lib'      # the R36 driver bundle of the image
H6_BUNDLE = ROOT / 'artifacts/public-edition/bundle-h9'   # made by scripts/nvidia-gfx-r36-bundle.py


@functools.lru_cache(maxsize=None)
def h6_names():
    """file and link names in the lib directory of the R36 driver bundle (its members list)"""
    meta = json.loads((H6_BUNDLE / 'build.json').read_text())
    mem = json.loads((H6_BUNDLE / f"nvidia-gfx-r36-{meta['id'].split('-')[-1]}.members.json").read_text())['members']
    return {Path(m['path']).name for m in mem if os.path.dirname(m['path']) == f"{meta['id']}/lib"}


def c1_not_placed(ed, c1, pipe):
    """c1 files the lock does not place, by reason: 'driver' (the driver bundle has them), 'replaced' (Modern: the
    nvJitLink swap places another NVIDIA file), 'own' (built from source by the project:
    make_sdk_payload.py puts them in the tar)."""
    replaced = set()
    if ed == 'modern':
        replaced |= {v['replaces'].split('/', 1)[1]
                     for v in pipe['nvjitlink_replace']['editions']['modern']['files'].values()}
    out = {'driver': [], 'replaced': [], 'own': []}
    for f in c1['files']:
        k = f['source'].get('kind')
        if k in C1_DRIVER_KINDS:
            out['driver'].append(f['file'])
        elif f['file'] in replaced:
            out['replaced'].append(f['file'])
        elif k == 'built-from-source':
            out['own'].append(f['file'])
    return out


def idx_entry(idx, h, a):
    for x in idx.get(h, []):
        if x[0] == a:
            return {'size': x[2]}
    return None


# Files that the SDK kit leaves to the installer. Manifest columns (manifests/public-edition/kit211-installer-rows.tsv):
KIT_ROW_COLUMNS = ('component', 'edition', 'kind', 'dest', 'mode', 'sha256_or_target', 'origin')
KIT_ROW_ORIGINS = {'nvidia', 'nvidia-patched', 'own', 'ubuntu', 'link'}


def read_kit_rows(path):
    """manifest -> (header {key: value} from '# key value' lines, [row dict])"""
    hdr, rows = {}, []
    for n, line in enumerate(Path(path).read_text().splitlines(), 1):
        if line.startswith('#'):
            m = re.match(r'# kit tar (\S+) sha256 ([0-9a-f]{64})$', line)
            if m:
                hdr['kit_tar'], hdr['kit_tar_sha256'] = m.group(1), m.group(2)
            m = re.match(r'# kit commit ([0-9a-f]{7,40})$', line)
            if m:
                hdr['kit_commit'] = m.group(1)
            continue
        f = line.split('\t')
        if len(f) != len(KIT_ROW_COLUMNS):
            raise SystemExit(f'{path}:{n}: {len(f)} columns, want {len(KIT_ROW_COLUMNS)}')
        r = dict(zip(KIT_ROW_COLUMNS, f))
        if r['kind'] not in ('file', 'link') or r['origin'] not in KIT_ROW_ORIGINS or not r['dest'].startswith('/') or \
                (r['kind'] == 'file') != (r['origin'] != 'link') or \
                (r['kind'] == 'file' and not re.fullmatch(r'[0-9a-f]{64}', r['sha256_or_target'])):
            raise SystemExit(f'{path}:{n}: bad row')
        rows.append(r)
    return hdr, rows


def resolve_link_path(p, links, depth=0):
    """path with every link component resolved through links {path: target}"""
    cur = ''
    for c in p.strip('/').split('/'):
        cur = cur + '/' + c
        if cur in links and depth < 40:
            t = links[cur]
            cur = resolve_link_path(os.path.normpath(t if t.startswith('/') else os.path.join(os.path.dirname(cur), t)),
                                    links, depth + 1)
    return cur


# NVIDIA's libnvinfer8 package installs this library in /usr/lib/aarch64-linux-gnu under its full version name only,
# without the version link its other libraries have. The project keeps the file in the SDK directory, so a link at the
# package's own path keeps the file available there. Project-owned link, removed with the SDK.
DLOPEN_BY_FILE_NAME = re.compile(r'^libnvinfer_builder_resource\.so\.[0-9.]+$')
DLOPEN_LINK_DIR = '/usr/lib/aarch64-linux-gnu'


def add_dlopen_links(place, plinks):
    """plinks gets DLOPEN_LINK_DIR/<name> -> <placed path> for every placed DLOPEN_BY_FILE_NAME file."""
    for e in sorted((e for v in place.values() for e in v), key=lambda e: e['path']):
        n = os.path.basename(e['path'])
        if DLOPEN_BY_FILE_NAME.match(n) and not e['path'].startswith(DLOPEN_LINK_DIR + '/'):
            plinks.setdefault('%s/%s' % (DLOPEN_LINK_DIR, n), e['path'])


def add_kit_rows(ed, rows, idx, explain, place, plinks, relink=lambda t: t, path_idx=None, edits=None, extra=None,
                 conf_dirs=None):
    """Place the kit installer rows of edition `ed` (and 'common') into `place` {archive sha: [entry]} and `plinks`
    {path: target}, both already in public paths. A file is placed only from an archive member with its sha256 (idx:
    sha256 -> [(archive sha, member, size, mode)] over the selected archives, the member with the same file name first); a link
    is placed as a link, its target through relink (the c1 directory move). Nothing is guessed: files without a member
    go to the report, NVIDIA ones under 'unresolved' (explain(sha256) says why, e.g. the archive that has it is not an
    installer archive), the kit's own files and other non-NVIDIA files under 'not_nvidia' by origin. A path the lock
    already places with other bytes or another target is a conflict: the lock entry stays. Kit links whose target the
    lock does not place are listed in 'links_to_unplaced'. Returns the report.

    Rows handled otherwise, each only when it matches exactly:
      path_idx {dest: [(archive sha, member, size, mode, sha256)]}  members of a driver-layer archive allowed for it
                                                            (sdk-driver-members.json); the sha256 must match
      edits {dest: edit}      'nvidia-patched' rows: NVIDIA's original (edit before_sha256) is placed and the edit,
                              whose after_sha256 must be the row's, goes to rep['edits'] (activation step 'edit')
      extra {dest: sha256}    files the payload brings
      conf_dirs {dest: dirs}  the kit's loader confs whose directories the installer's 01-nano-reborn-sdk.conf lists"""
    path_idx, edits, extra, conf_dirs = path_idx or {}, edits or {}, extra or {}, conf_dirs or {}
    placed = {e['path']: e['sha256'] for v in place.values() for e in v}
    rep = {'rows': 0, 'files_placed': 0, 'files_already_in_lock': 0, 'links_placed': 0, 'links_already_in_lock': 0,
           'placed_bytes': 0, 'archives': collections.Counter(), 'unresolved': [], 'not_nvidia': collections.defaultdict(list),
           'conflicts': [], 'driver_members': [], 'edits': [], 'payload_extra': 0, 'lib_dirs_confs': []}
    kit_links = []
    for r in rows:
        if r['edition'] not in (ed, 'common'):
            continue
        rep['rows'] += 1
        dest, val = r['dest'], r['sha256_or_target']
        if r['kind'] == 'link':
            val = relink(val)
            kit_links.append(dest)
            if dest in plinks or dest in placed:
                if plinks.get(dest) != val:
                    rep['conflicts'].append({'path': dest, 'lock': plinks.get(dest) or placed.get(dest), 'kit': val})
                else:
                    rep['links_already_in_lock'] += 1
                continue
            plinks[dest] = val
            rep['links_placed'] += 1
            continue
        if dest in placed or dest in plinks:
            if placed.get(dest) != val:
                rep['conflicts'].append({'path': dest, 'lock': placed.get(dest) or plinks.get(dest), 'kit': val})
            else:
                rep['files_already_in_lock'] += 1
            continue
        row = {'component': r['component'], 'path': dest, 'sha256': val}
        if dest in extra:
            if extra[dest] != val:
                rep['conflicts'].append({'path': dest, 'payload_extra': extra[dest], 'kit': val})
            else:
                rep['payload_extra'] += 1
            continue
        if dest in conf_dirs and r['origin'] == 'own':
            rep['lib_dirs_confs'].append({'path': dest, 'dirs': conf_dirs[dest]})
            continue
        want = val
        if r['origin'] == 'nvidia-patched' and dest in edits:
            e = edits[dest]
            if e['after_sha256'] != val:
                rep['conflicts'].append({'path': dest, 'edit_after': e['after_sha256'], 'kit': val})
                continue
            want = e['before_sha256']
        cand = idx.get(want) or [x[:4] for x in path_idx.get(dest, []) if x[4] == want]
        if not cand:
            if r['origin'] == 'nvidia':
                rep['unresolved'].append(dict(row, why=explain(val)))
            else:
                rep['not_nvidia'][r['origin']].append(row)
            continue
        a, member, size, mode = sorted(cand, key=lambda x: (Path(x[1]).name != Path(dest).name, x[1]))[0]
        if want != val:
            rep['edits'].append({'kind': 'edit', 'archive_sha256': a, 'path': dest, 'before_sha256': want,
                                 'after_sha256': val, 'replace': edits[dest]['replace']})
        if want not in idx:
            rep['driver_members'].append({'path': dest, 'archive_sha256': a, 'member': member})
        place.setdefault(a, []).append({'member': member, 'path': dest, 'sha256': want, 'size': size,
                                        'mode': f"{int(r['mode'], 8) & 0o7777:04o}"})
        placed[dest] = want
        rep['files_placed'] += 1
        rep['placed_bytes'] += size or 0
        rep['archives'][a] += 1
    anc = ancestors(set(placed) | set(extra))
    rep['links_to_unplaced'] = []
    for p in sorted(kit_links):
        t = resolve_link_path(p, plinks)
        if t not in placed and t not in extra and t not in anc:
            rep['links_to_unplaced'].append({'path': p, 'resolved': t})
    rep['archives'] = dict(rep['archives'])
    rep['not_nvidia'] = {k: sorted(v, key=lambda x: x['path']) for k, v in sorted(rep['not_nvidia'].items())}
    return rep


def ancestors(paths):
    out = set()
    for f in paths:
        d = os.path.dirname(f)
        while d not in ('/', '') and d not in out:
            out.add(d)
            d = os.path.dirname(d)
    return out


def make(ed, cache=CACHE, own=None):
    """The lock of an edition. own: {path: SHA-256} of the kit's own files that the payload brings."""
    man = json.loads(ARCHIVES.read_text())
    sel = archives(ed)
    every, idx = member_index(sel, cache)
    c1 = load_c1(ed)
    place, plinks = collections.defaultdict(list), dict(man['links'][ed])
    c1p, c1links, notes = c1_place(ed, c1, json.loads(PIPE_JSON.read_text()), sel, idx)
    for a, e in c1p:
        place[a].append(e)
    plinks.update(c1links)
    place_rules(ed, sel, every, place, plinks)
    fat16_files(sel, every, place)
    c1dir, c1_new = f"{PREFIX[ed]}/{c1['id']}", f'{SDK_ROOT}/{ed}/lib'
    khdr, krows = read_kit_rows(KIT_ROWS)

    def relink(tgt):
        # the rows name the compute libraries by the kit's folder name; they are in /opt/nano-reborn/sdk/<edition>/lib
        return f'{c1_new}/{Path(tgt).name}' if tgt.startswith(c1dir + '/') else tgt
    path_idx = {}
    for dest, d in json.loads(DRIVER_MEMBERS.read_text())['paths'].items():
        a, v = d['archive_sha256'], None
        if a in sel:
            v = every[a].get(d['member'])
        if not v:
            raise SystemExit(f'{DRIVER_MEMBERS.name}: {dest}: not in {ARCHIVES.name}')
        path_idx[dest] = [(a, d['member'], v['size'], v['mode'], v['sha256'])]
    edits = {e['path']: e for e in json.loads(KIT_EDITS.read_text())['edits'] if e['edition'] in (ed, 'common')}
    own = own or {}
    # the payload's files are built here, so they stand for the row of the same path whatever its SHA-256 is
    extra = {r['dest']: r['sha256_or_target'] for r in krows if r['kind'] == 'file' and r['dest'] in own}
    kit = add_kit_rows(ed, krows, idx, lambda h: 'no archive in %s has it' % ARCHIVES.name, place, plinks, relink, path_idx,
                       edits, extra)
    if kit['unresolved'] or kit['conflicts']:
        raise SystemExit('kit rows: ' + json.dumps({k: kit[k] for k in ('unresolved', 'conflicts')}, indent=1))
    activate = [{'kind': 'edit', 'component': sel[e['archive_sha256']]['name'],
                 **{k: e[k] for k in ('path', 'before_sha256', 'after_sha256', 'replace')}} for e in kit['edits']]
    kit['edits'] = [e['path'] for e in kit['edits']]
    kit['archives'] = {sel[a]['name']: n for a, n in sorted(kit['archives'].items(), key=lambda x: sel[x[0]]['name'])}
    relocated = relocate_prefix_trees(ed, place, plinks)
    add_dlopen_links(place, plinks)
    comps, seen = [], {}
    for a, pl in sorted(place.items(), key=lambda x: sel[x[0]]['name']):
        i, pl2 = sel[a], []
        for e in sorted(pl, key=lambda e: e['path']):
            if e['path'] in seen or e['path'] in plinks:
                if seen.get(e['path']) != e['sha256']:
                    raise SystemExit('%s: placed twice with different contents' % e['path'])
                continue
            seen[e['path']] = e['sha256']
            pl2.append(e)
        if not pl2:
            continue
        comps.append({'name': i['name'], 'version': i['version'], 'licence': i['licence'], 'dest': '/',
                      'licence_member': licence_member(i, every[a]), 'installed_bytes': sum(p['size'] or 0 for p in pl2),
                      'archives': [{'url': i['url'], 'size': i['size'], 'sha256': a, 'kind': archive_kind(i['url']), 'place': pl2}]})
    comps += [whole_archive(a, every[sha]) for sha, a in sel.items() if 'unpack_to' in a]
    flags = {a['name']: {k: True for k in ('documents', 'optional') if a.get(k)} for a in sel.values()}
    comps = sorted((dict(c, **flags[c['name']]) for c in comps), key=lambda c: c['name'])
    names = [c['name'] for c in comps]
    lic = json.loads(LICENCES.read_text())['licences']
    lock = {'schema': 'nano-reborn-sdk-lock-v1', 'edition': ed,
            'generated_from': {p.name: sha_file(p) for p in (ARCHIVES, COMPUTE_LIBS, KIT_ROWS, KIT_EDITS, LICENCES, DRIVER_MEMBERS)},
            'licences': [l for l in lic if l['id'] in {c['licence'] for c in comps}],
            'components': comps, 'payload_links': dict(sorted(plinks.items())),
            'lib_dirs': [f'{SDK_ROOT}/{ed}/lib'] + LOADER_DIRS[ed], 'activate': activate, 'selftest': SELFTEST[ed],
            'report': {'placed_files': len(seen), 'placed_bytes': sum(c['installed_bytes'] for c in comps if not c.get('optional')),
                       'download_bytes': sum(c['archives'][0]['size'] for c in comps if not c.get('optional')),
                       'archives_not_used': sorted(set(i['name'] for i in sel.values()) - set(names)), 'notes': notes,
                       'relocated_dirs': relocated, 'kit_rows': kit,
                       'without_licence_member': sorted(c['name'] for c in comps if not c['licence_member'])}}
    for t in lock['selftest']:
        for n in t['needs']:
            if not any(x.startswith(n) for x in names):
                raise SystemExit('selftest %s: no component named %s...' % (t['name'], n))
    return lock


def write(lock, out):
    Path(out).write_text(json.dumps(lock, indent=1, sort_keys=True) + '\n')


# Self-test after an install: torch on the GPU, cuDNN through torch, and TensorRT (Full).
# 'needs': component-name prefixes that must be installed for the test to run (a partial install with
# --component skips the others). 'gpu': the test needs the GPU device; the installer skips it where there is none
# (an install test under QEMU). Run as root by nano-reborn-sdk.
SELFTEST = {
    'full': [
        {'name': 'torch-cuda', 'needs': ['libcudnn8', 'CUDA 11.8 toolkit cuda_cudart'], 'gpu': True,
         'argv': ['python3', '-c', 'import torch,sys; sys.exit(0 if torch.cuda.is_available() and '
                  'float((torch.ones(4, device="cuda") * 2).sum()) == 8.0 else 1)']},
        {'name': 'cudnn', 'needs': ['libcudnn8'],
         'argv': ['python3', '-c', 'import torch,sys; sys.exit(0 if torch.backends.cudnn.is_available() and '
                  'torch.backends.cudnn.version() else 1)']},
        {'name': 'tensorrt', 'needs': ['libnvinfer8'], 'gpu': True,
         'argv': ['python3', '-c', 'import tensorrt as t,sys; sys.exit(0 if t.Builder(t.Logger()) else 1)']},
    ],
    'modern': [
        {'name': 'torch-cuda', 'needs': ['cuDNN', 'CUDA 12.9'], 'gpu': True,
         'argv': ['python3', '-c', 'import torch,sys; sys.exit(0 if torch.cuda.is_available() and '
                  'float((torch.ones(4, device="cuda") * 2).sum()) == 8.0 else 1)']},
        {'name': 'cudnn', 'needs': ['cuDNN'],
         'argv': ['python3', '-c', 'import torch,sys; sys.exit(0 if torch.backends.cudnn.is_available() and '
                  'torch.backends.cudnn.version() else 1)']},
    ],
}


def relocate_prefix_trees(ed, place, plinks):
    """The edition's other SDK trees under PREFIX (NPP: /opt/nvidia/<ed>/npp-<version>) move beside the c1 libraries,
    to SDK_ROOT/<ed>/<name>, and a payload link keeps the old directory path. The directory
    SDK_ROOT/<ed> then holds every SDK library directory, so the kit's jsdk-cdi-gen mounts them all;
    the loader configuration lists the old path. The link is relative (../../nano-reborn/sdk/<ed>/<name>). Returns
    {old directory: new directory}."""
    pre = PREFIX[ed] + '/'
    tops = {p['path'][len(pre):].split('/')[0] for v in place.values() for p in v if p['path'].startswith(pre)}
    tops |= {k[len(pre):].split('/')[0] for k in plinks if k.startswith(pre)}
    moved = {}
    for t in sorted(tops):
        old, new = pre + t, f'{SDK_ROOT}/{ed}/{t}'
        if t == 'lib' or re.fullmatch(r'c1-[0-9a-f]{12}', t) or old in plinks:
            raise SystemExit(f'{old}: cannot move to {new}')
        moved[old] = new
    if not moved:
        return moved

    def mv(p):
        for o, n in moved.items():
            if p.startswith(o + '/'):
                return n + p[len(o):]
        return p
    for v in place.values():
        for e in v:
            e['path'] = mv(e['path'])
    for k in [k for k in plinks if mv(k) != k]:
        plinks[mv(k)] = plinks.pop(k)
    for o, n in moved.items():
        plinks[o] = os.path.relpath(n, os.path.dirname(o))     # relative: the same inside a container mount
    return moved


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest='cmd', required=True)
    f = sub.add_parser('fetch')
    m = sub.add_parser('make')
    m.add_argument('edition', choices=sorted(PREFIX))
    m.add_argument('out')
    for p in (f, m):
        p.add_argument('--cache', type=Path, default=CACHE)
    a = ap.parse_args(argv)
    if a.cmd == 'fetch':
        sel = archives()
        member_index(sel, a.cache)
        print(len(sel), 'archives')
        return
    lock = make(a.edition, a.cache)
    write(lock, a.out)
    print(json.dumps({k: v for k, v in lock['report'].items() if k != 'kit_rows'}, indent=1))


if __name__ == '__main__':
    main()
