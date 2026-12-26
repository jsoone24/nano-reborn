#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Nano Reborn contributors
"""Choose NVIDIA's compute libraries for /opt/nano-reborn/sdk/<edition>/lib from published packages.

  nvidia_compute_libs.py make    write manifests/public-edition/compute-libraries.json and
                                 manifests/cuda-runtime-libs.lock.json
  nvidia_compute_libs.py check   derive the set again and compare it with both files (exit 1 when they differ)

The archives are those of manifests/nvidia-build-inputs.lock.json (scripts/stage-nvidia-inputs.py fetches them).
Each file is compared as a whole by SHA-256; member names come from the archive's own list.

The rule:
  1. Components.  CUDA: the runtime, CUPTI and NVRTC of the release's component list (CUDA Toolkit release notes,
     "CUDA Toolkit Major Component Versions"), and the math libraries that the Depends field of NVIDIA's package
     cuda-libraries-11-4 names (Jetson apt repository).  cuDNN and TensorRT: the packages that the Depends fields of
     nvidia-cudnn8 and tensorrt name, without the command-line tools, samples and headers.
  2. All shared libraries of those packages, with the links the packages hold.  The linker name (libX.so) comes from
     the -dev package.
  3. Exceptions, each with its reason, in SKIP.
  4. DLA compiler (Full).  NVIDIA's JetPack page says that TensorRT invokes the DLA compiler, and the Depends field of
     nvidia-jetpack-runtime 6.2.1 (Jetson apt repository, r36.4) names nvidia-l4t-dla-compiler of Jetson Linux 36.4
     beside nvidia-tensorrt.  The version is that of the R36 driver packages (scripts/nvidia_gfx_bundle.py).
  5. nvJitLink (Modern).  The nvJitLink documentation, "Compatibility": the library must be at least as new as the
     newest input and as the version a program was linked with, within one major release.  The inputs come from the
     CUDA 12.9 compiler and from the 12.2 math libraries, so 'nvjitlink_replace' puts the nvJitLink of the toolkit's
     own component list in the place of the 12.2 file.
NPP is on the CUDA list too; it has its own directories in the image (scripts/nano_reborn_sdk/sources.py).  libcuda and
the other driver libraries are not compute libraries: they belong to the driver bundle (scripts/nvidia_gfx_bundle.py).
"""
import hashlib
import json
import re
import subprocess
import sys
import tarfile
from pathlib import Path

import nvidia_gfx_bundle

ROOT = Path(__file__).resolve().parents[1]
INPUTS = ROOT / 'manifests/nvidia-build-inputs.lock.json'
CACHE = ROOT / 'cache/nvidia-build-inputs'
LIBS = ROOT / 'manifests/public-edition/compute-libraries.json'
MEMBERS = ROOT / 'manifests/cuda-runtime-libs.lock.json'

CUDA = ['cuda_cudart', 'cuda_cupti', 'cuda_nvrtc']
MATH = ['libcublas', 'libcufft', 'libcurand', 'libcusolver', 'libcusparse']
# package names; '{dev}' packages give the linker names only
PACKAGES = {
    'full': CUDA + [f'{m}-11-4' for m in MATH] +
            # TensorRT 8.5.2 for Jetson: nvidia-tensorrt -> tensorrt-libs, tensorrt -> these four; libnvinfer8 -> cuDNN 8
            ['libcudnn8', 'libnvinfer8', 'libnvinfer-plugin8', 'libnvonnxparsers8', 'libnvparsers8',
             DLA := 'nvidia-l4t-dla-compiler'],         # rule 4
    # CUDA 12 splits nvJitLink off as a component of its own (CUDA 12.0 release notes); cuDNN 9 is one archive
    'modern': CUDA + [f'{m}-12-2' for m in MATH] + ['libnvjitlink-12-2', 'cudnn']}
DEV = {'full': [f'{m}-dev-11-4' for m in MATH] + ['libcudnn8-dev'],
       'modern': [f'{m}-dev-12-2' for m in MATH] + ['libnvjitlink-dev-12-2']}
SKIP = [(r'libcusolverMg\.so', 'cuSolverMG is the API for a single node with several GPUs (cuSOLVER documentation, '
                               'Introduction); the board has one')]
# NVIDIA's component list of the Modern toolkit release (developer.download.nvidia.com/compute/cuda/redist), and where the
# SDK kit build keeps it and the archive
TOOLKIT = ('cuda-redistrib_12.9.2.json', '236b051e6c7915a31ed9da369ea74ddb5b0fbf77eb1dffc10640e7ce6ed10257')
REDIST = 'https://developer.download.nvidia.com/compute/cuda/redist/'
KIT = [CACHE, ROOT / 'artifacts/nano-reborn-sdk/index', ROOT / 'artifacts/nano-reborn-sdk/src/cuda-redist']
# folder labels of the image, not digests of the present list
IDS = {'full': 'c1-7a3db7f2887e', 'modern': 'c1-6a0df8575d6e'}


def archive_name(url):
    """-> (package, version) of a .deb or a CUDA/cuDNN redist archive."""
    fn = url.rsplit('/', 1)[1]
    m = re.fullmatch(r'([^_]+)_(.+)_(arm64|all)\.deb', fn) or re.fullmatch(r'(\w+)-linux-aarch64-([\d.]+).*\.tar\.xz', fn)
    return m.groups()[:2] if m else (None, None)


def inputs(ed):
    out = {}
    for a in json.loads(INPUTS.read_text())['archives']:
        name, ver = archive_name(a['url'])
        if name and ed in a['editions']:
            out[name] = dict(a, file=a['url'].rsplit('/', 1)[1], version=ver)
    return out


def libraries(path, hashes):
    """name -> {'member', 'size', 'sha256'} or {'link'} for each shared library of an archive, leaving out stubs."""
    out = {}

    def read(t):
        for m in t:
            n = Path(m.name).name
            if not re.fullmatch(r'lib[\w+-]+\.so(\.[\d.]+)?', n) or '/stubs/' in m.name or '/samples/' in m.name:
                continue
            if m.issym():
                out[n] = {'link': Path(m.linkname).name}
            elif m.isfile():
                row = {'member': m.name[2:] if m.name.startswith('./') else m.name, 'size': m.size}
                if hashes:
                    h, f = hashlib.sha256(), t.extractfile(m)
                    while b := f.read(1 << 22):
                        h.update(b)
                    row['sha256'] = h.hexdigest()
                out[n] = row
    if path.suffix == '.deb':
        p = subprocess.Popen(['dpkg-deb', '--fsys-tarfile', str(path)], stdout=subprocess.PIPE)
        with tarfile.open(fileobj=p.stdout, mode='r|') as t:
            read(t)
        p.stdout.read()
        if p.wait():
            raise SystemExit(f'{path.name}: dpkg-deb failed')
    else:
        with tarfile.open(path, 'r|xz') as t:
            read(t)
    return out


def choose(packages, dev, skip=SKIP):
    """packages: name -> libraries() of the runtime packages; dev: the same for the -dev packages.
    -> (files: name -> (package, row), links: name -> target, left out: name -> reason)"""
    files, links, out = {}, {}, {}

    def skipped(n):
        return next((w for pat, w in skip if re.match(pat, n)), None)
    for pkg, rows in packages.items():
        for n, r in rows.items():
            why = skipped(n)
            if why:
                out[n] = why
            elif 'link' in r:
                links[n] = r['link']
            else:
                files[n] = (pkg, r)
    for rows in dev.values():
        for n, r in rows.items():
            if 'link' in r and n.endswith('.so') and n not in files and not skipped(n):
                links.setdefault(n, r['link'])

    def ends(n, seen=()):
        return n in files or (n in links and n not in seen and ends(links[n], (*seen, n)))
    bad = sorted(n for n in links if not ends(n))
    if bad:
        raise SystemExit(f'links without a file: {bad}')
    return files, links, out


def derive(ed, hashes=True):
    have = inputs(ed)
    if DLA in PACKAGES[ed] and have[DLA]['version'] != nvidia_gfx_bundle.VERSION['r36']:
        raise SystemExit(f'{DLA} is not of the Jetson Linux release of the driver')
    lib = {}
    for name in PACKAGES[ed] + DEV[ed]:
        a = have[name]
        p = CACHE / a['file']
        if p.stat().st_size != a['size']:
            raise SystemExit(f'{p.name}: not the locked size')
        lib[name] = libraries(p, hashes and name in PACKAGES[ed])
    files, links, out = choose({n: lib[n] for n in PACKAGES[ed]}, {n: lib[n] for n in DEV[ed]})
    rows = []
    for n, (pkg, r) in sorted(files.items()):
        a = have[pkg]
        deb = a['file'].endswith('.deb')
        src = {'kind': 'jetson-deb', 'package': pkg, 'version': a['version'], 'deb_sha256': a['sha256']} if deb else \
              {'kind': 'redist', 'archive': a['file'], 'version': a['version'], 'archive_sha256': a['sha256']}
        rows.append({'file': n, 'sha256': r.get('sha256'), 'size': r['size'], 'source': {**src, 'member': r['member']}})
    return rows, [{'link': k, 'target': v} for k, v in sorted(links.items())], out


def number(version):
    return tuple(int(x) for x in version.split('-')[0].split('.'))


def kept(name, sha256, url):
    """A file that the SDK kit build downloaded, checked by its hash."""
    for d in KIT:
        if (d / name).is_file():
            with open(d / name, 'rb') as f:
                if hashlib.file_digest(f, 'sha256').hexdigest() == sha256:
                    return d / name
    raise SystemExit(f'{name} is missing: download {url} to {CACHE}')


def linker(index, have):
    """Rule 5: the nvJitLink row of the toolkit's component list."""
    for c in CUDA:
        if index[c]['linux-aarch64']['sha256'] != have[c]['sha256']:
            raise SystemExit(f'{c}: the locked archive is not of the release {TOOLKIT[0]}')
    row = index['libnvjitlink']
    new = number(row['version'])
    for what, v in (('the compiler', index['cuda_nvcc']['version']), ('NVRTC', index['cuda_nvrtc']['version']),
                    ('the math libraries', have['libnvjitlink-12-2']['version'])):
        if new[0] != number(v)[0] or new < number(v):
            raise SystemExit(f'nvJitLink {row["version"]} does not fit {what} {v}')
    return row


def nvjitlink(old, rows):
    """The section 'nvjitlink_replace'.  rows: the derived Modern files.  replaces_sha256 is of the file in the edition's
    library directory, which another build step makes; it is kept."""
    name, want = TOOLKIT
    index = json.loads(kept(name, want, REDIST + name.replace('cuda-', '')).read_text())
    row = linker(index, inputs('modern'))
    a = row['linux-aarch64']
    archive = a['relative_path'].rsplit('/', 1)[1]
    found = libraries(kept(archive, a['sha256'], REDIST + a['relative_path']), True)
    (new, r), = [(n, r) for n, r in found.items() if 'member' in r]
    was = next(x['file'] for x in rows if x['file'].startswith('libnvJitLink.so.'))
    before = [f['replaces_sha256'] for f in old['nvjitlink_replace']['editions']['modern']['files'].values()]
    return {'editions': {'modern': {
        'version': row['version'], 'redist_manifest': name, 'redist_manifest_sha256': want, 'archive': archive,
        'archive_sha256': a['sha256'], 'archive_size': int(a['size']),
        'files': {f'lib/{new}': {'member': r['member'], 'sha256': r['sha256'], 'replaces': f'lib/{was}',
                                 'replaces_sha256': before[0]}},
        'links': {f'lib/{n}': {'target': x['link']} for n, x in found.items() if 'link' in x and not n.endswith('.so')}}}}


def own(old, ed):
    """The project's own library in the present file (kind built-from-source) and its links: kept as they are."""
    e = old['editions'][ed]
    files = [f for f in e['files'] if f['source']['kind'] == 'built-from-source']
    names = {f['file'] for f in files}
    return files, [x for x in e['links'] if x['target'] in names]


NOTE = ('NVIDIA\'s compute libraries of each edition, derived by scripts/nvidia_compute_libs.py: file names, SHA-256, size and '
        'the published archive of each file, and the links beside them. sha256 is that of the unmodified archive member. '
        '\'left_out\': files of the same packages that are not installed, with the reason. \'driver_links\': names in this '
        'directory that point to the driver bundle /opt/nvidia-gfx-r36/current/lib. \'built-from-source\' is a project '
        'build. \'nvjitlink_replace\': nvJitLink of the CUDA 12.9 toolkit in the place of the 12.2 file, because nvJitLink must '
        'be at least as new as its newest input (nvJitLink documentation, Compatibility).')


def documents(old, old_members):
    new = {'schema': old['schema'], 'note': NOTE, 'editions': {}}
    members = {k: old_members[k] for k in ('schema', 'description')}
    for ed in PACKAGES:
        rows, links, out = derive(ed)
        f, l = own(old, ed)
        rows = sorted(rows + f, key=lambda r: r['file'])
        links = sorted(links + l, key=lambda r: r['link'])
        new['editions'][ed] = {'id': IDS[ed], 'files': rows, 'links': links,
                               'left_out': [{'file': k, 'why': v} for k, v in sorted(out.items())],
                               'driver_links': ['libcuda.so', 'libcuda.so.1']}
        mine = {r['file'] for r in f}
        prior = {Path(m['path']).name: m for m in old_members[ed]['members']}
        m = [prior[r['file']] if r['file'] in mine and r['file'] in prior else
             {'path': f"{ed}/lib/{r['file']}", 'type': 'file', 'sha256': r['sha256']} for r in rows]
        m += [{'path': f"{ed}/lib/{x['link']}", 'type': 'symlink', 'target': x['target']} for x in links]
        members[ed] = dict(old_members[ed], members=sorted(m, key=lambda x: x['path']))
        if ed == 'modern':
            new['nvjitlink_replace'] = nvjitlink(old, rows)
    return new, members


def text(d):
    return json.dumps(d, indent=1, ensure_ascii=False) + '\n'


def main(argv):
    if argv not in (['make'], ['check']):
        raise SystemExit(__doc__)
    old = [json.loads(p.read_text()) for p in (LIBS, MEMBERS)]
    new = documents(*old)
    if argv == ['make']:
        for p, d in zip((LIBS, MEMBERS), new):
            tmp = p.with_name(p.name + '.new')
            tmp.write_text(text(d))
            tmp.replace(p)
        return 0
    if list(new) != old:
        print('the rule gives another set than the manifests')
        return 1
    print('the rule gives the same files')
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
