#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Nano Reborn contributors
"""Common part of the two graphics and video bundles (scripts/nvidia-gfx-r36-bundle.py, nvidia-full-gfx-r32-bundle.py).

  nvidia_gfx_bundle.py fetch --i-accept-nvidia-licences    download the packages the bundles are made from
  nvidia_gfx_bundle.py check                               derive the lock again from those packages and compare
  nvidia_gfx_bundle.py lock                                write the lock again from the packages

manifests/nvidia-gfx-bundles.lock.json names each NVIDIA package (URL, size, SHA-256) and, for each bundle file, the
package member it is copied from. A build copies those members unchanged and checks their SHA-256.

The files are chosen from published package data only: the package list of the Jetson Linux Developer Guide, the Depends
field of each package and its file list. In short: start from the graphics, CUDA and multimedia packages, follow Depends,
and take every library in NVIDIA's driver directories of each package. WANTED, SKIP_PACKAGES, SKIP_FILES and ELEMENTS
below state the start and the exceptions, each with its reason; the lock lists what was left out. 'image_packages' in
the lock names packages that fetch also downloads and that no bundle uses (IMAGE_PACKAGES).

The packages are NVIDIA's and fall under the Jetson Linux licence; read it before you pass --i-accept-nvidia-licences.
"""
import gzip
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ubuntu_debs

ROOT = Path(__file__).resolve().parents[1]
LOCK = ROOT / 'manifests/nvidia-gfx-bundles.lock.json'
CACHE = ROOT / 'cache/nvidia-gfx-bundles'
R32_DEBS = ROOT / 'third_party/sources/nvidia-bsp-r32.7.6/Linux_for_Tegra/nv_tegra/l4t_deb_packages'
NOBLE_DEBS = ROOT / 'cache/runtime-debs'
LIB = 'usr/lib/aarch64-linux-gnu/'
MTIME = 1767225600
VERSION = {'r36': '36.4.4-20250616085344', 'r32': '32.7.6-20241104234540'}

# ---- the rules the lock is made from ----
R36_URL = 'https://repo.download.nvidia.com/jetson/'
R36_KEY_SHA256 = '576f852981855e5c6cfb9b625ffb51b984ca451f1181b2e70435b005034fad55'     # NVIDIA's repository key
R36_PARTS = {'nvidia-l4t-gstreamer': 'common'}  # part of NVIDIA's package repository; 't234' for every other package
# Jetson Linux Developer Guide R36.4.4, "Software Packages and the Update Mechanism", says what each package holds.
WANTED = {
    'nvidia-l4t-3d-core': 'NVIDIA graphics libraries including GL and EGL',
    'nvidia-l4t-cuda': 'CUDA driver',
    'nvidia-l4t-multimedia': 'Jetson Linux multimedia libraries',
}
WHAT = {**WANTED,
        'nvidia-l4t-core': 'core system libraries',
        'nvidia-l4t-multimedia-utils': 'multimedia utility libraries',
        'nvidia-l4t-nvsci': 'NvSci communication interface libraries',
        'nvidia-l4t-wayland': 'Wayland package',
        'nvidia-l4t-gstreamer': 'support library of the GStreamer plugins'}
_NOT_LIBRARIES = {
    'nvidia-l4t-firmware': 'firmware for the kernel, not libraries (see FIRMWARE)',
    'nvidia-l4t-init': 'system init files and systemd services of Jetson Linux',
    'nvidia-l4t-x11': 'X server configuration'}
SKIP_PACKAGES = {  # packages that Depends leads to and that are not taken
    'r32': {**_NOT_LIBRARIES, 'nvidia-l4t-libvulkan': 'the Vulkan loader; Ubuntu has it as libvulkan1'},
    'r36': {**_NOT_LIBRARIES, 'nvidia-l4t-wayland': 'the desktop image installs it in /opt/jnr-gnome-nv'}}
# Packages of the same release that the image step desktop_graphics (scripts/image/steps.py) opens itself. Developer Guide,
# "Software Packages and the Update Mechanism"; both are in the t234 part of NVIDIA's package repository.
IMAGE_PACKAGES = {
    'nvidia-l4t-gbm': 'libnvidia-allocator for the GBM platform of the desktop',
    'nvidia-l4t-wayland': 'libnvidia-egl-wayland for the desktop'}
DRIVER_DIRS = {'r32': r'tegra(-egl)?', 'r36': r'(nvidia|tegra-egl)'}  # NVIDIA's /etc/ld.so.conf.d/nvidia-tegra.conf
# NVIDIA driver README, "Listing of Installed Components": libGLX_nvidia is the vendor library for GLX (OpenGL on X11), and
# libnvidia-tls serves libGLX_nvidia, libnvidia-glcore and the X server module. The bundles give EGL and OpenGL ES.
_GLX = 'GLX (OpenGL on X11), not part of this bundle'
SKIP_FILES = {
    'r32': [(r'lib(GLX_nvidia|nvidia-glcore|nvidia-tls)\.so', _GLX),
            (r'libnvv4l2\.so$', 'built from the published source instead (build_libnvv4l2_r32.py)'),
            (r'libnvv4lconvert\.so$', 'built from the published source instead (build_nvidia_lgpl.py)')],
    'r36': [(r'lib(GLX_nvidia|nvidia-glcore|nvidia-tls)\.so', _GLX)]}
# Developer Guide, "Accelerated GStreamer": nvv4l2decoder and the nvv4l2 encoders, and the converter nvvidconv. The codec
# plugins are built from the published source. The other plugins of nvidia-l4t-gstreamer (camera sources, video sinks,
# compositor) are no part of a codec bundle, so the package's own Depends (camera) are not followed.
ELEMENTS = {'r32': ['libgstnvvidconv.so'], 'r36': ['libgstnvvidconv.so']}
# Links that the R32 packages leave to ldconfig, with the public place that gives the name.
R32_LINKS = {
    'lib/libcuda.so.1': ('libcuda.so.1.1', 'CUDA driver library name (CUDA C++ Programming Guide)'),
    'lib/libnvidia-egl-wayland.so.1': ('libnvidia-egl-wayland.so', 'egl-wayland source (github.com/NVIDIA/egl-wayland)'),
    'lib/libnvidia-ptxjitcompiler.so.1': ('libnvidia-ptxjitcompiler.so.440.18', 'nvidia-container-toolkit library list'),
    'lib/libv4lconvert.so.0': ('libnvv4lconvert.so', 'v4l-utils source'),
    'lib/libv4lconvert.so.0.0.999999': ('libnvv4lconvert.so', 'link of nvidia-l4t-multimedia'),
    'lib/libv4l2.so.0': ('libnvv4l2.so', 'v4l-utils source'),
    'lib/libv4l2.so.0.0.999999': ('libnvv4l2.so', 'link of nvidia-l4t-multimedia'),
}
# firmware names the Linux VIC, NVDEC and NVENC drivers ask for -> file of nvidia-l4t-firmware R32.7.6. The package has
# one file for each of the three engines in tegra21x/. NVIDIA's GPL kernel source for R32.7.6 names vic04_ucode.bin and
# nvhost_nvenc050.fw and gives NVDEC version 2.0 (drivers/video/tegra/host/t210/t210.c).
FIRMWARE = [('nvidia/tegra210/vic04_ucode.bin', 'tegra21x/vic04_ucode.bin'),
            ('nvidia/tegra210/nvdec.bin', 'tegra21x/nvhost_nvdec020_ns.fw'),
            ('nvidia/tegra210/nvenc.bin', 'tegra21x/nvhost_nvenc050.fw')]
# ---- Ubuntu files that both bundles carry, so that an image needs no Mesa for them ----
NOBLE_FILES = [('libglvnd0', 'libGLdispatch.so.0', 'lib'), ('libegl1', 'libEGL.so.1', 'lib'),
               ('libgles2', 'libGLESv2.so.2', 'lib'),
               ('libgstreamer-plugins-bad1.0-0', 'libgstcodecparsers-1.0.so.0', 'lib'),
               ('gstreamer1.0-plugins-bad', 'gstreamer-1.0/libgstvideoparsersbad.so', 'gst'),
               ('gstreamer1.0-plugins-base', 'gstreamer-1.0/libgstvideotestsrc.so', 'gst'),
               ('gstreamer1.0-plugins-base', 'gstreamer-1.0/libgstrawparse.so', 'gst')]


def sha(p):
    with open(p, 'rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def deb_members(deb, want=None):
    """{name: row} of a package's data archive; file content only for the names in want."""
    p = subprocess.Popen(['dpkg-deb', '--fsys-tarfile', str(deb)], stdout=subprocess.PIPE)
    out = {}
    with tarfile.open(fileobj=p.stdout, mode='r|') as t:
        for m in t:
            name = m.name.removeprefix('./')
            if m.issym():
                out[name] = {'link': m.linkname}
            elif m.isreg():
                out[name] = {'mode': 0o755 if m.mode & 0o111 else 0o644, 'size': m.size}
                if want is None or name in want:
                    out[name]['data'] = t.extractfile(m).read()
    p.stdout.close()
    if p.wait():
        raise SystemExit('%s: dpkg-deb failed' % deb)
    return out


def follow(members, name):
    """The regular file a package symlink leads to, or None."""
    for _ in range(8):
        row = members.get(name)
        if row is None:
            return None
        if 'link' not in row:
            return name
        t = row['link']
        name = t.lstrip('/') if t.startswith('/') else os.path.normpath(os.path.join(os.path.dirname(name), t))
    return None


def read_lock():
    return json.loads(LOCK.read_text())


def package_path(row):
    """Where the package is on disk; the R32 packages are inside NVIDIA's R32.7.6 driver package."""
    return CACHE / row['file'] if 'url' in row else R32_DEBS / row['file']


def checked_package(row):
    p = package_path(row)
    if not p.is_file():
        raise SystemExit('%s is missing: run scripts/%s' % (p, 'nvidia_gfx_bundle.py fetch' if 'url' in row else
                                                           'fetch-sources.py and scripts/prepare-sources.py'))
    if sha(p) != row['sha256']:
        raise SystemExit(p.name + ': SHA-256 differs from the lock')
    return p


def vendor_files(kind, only=None):
    """{bundle path: bytes} of the locked NVIDIA files, each checked against the lock."""
    lock = read_lock()
    packages = {r['package']: r for r in lock['bundles'][kind]['packages']}
    need = {}
    for path, f in lock['bundles'][kind]['files'].items():
        if only is None or path in only:
            need.setdefault(f['package'], {})[f['member']] = (path, f['sha256'])
    out = {}
    for package, members in sorted(need.items()):
        got = deb_members(checked_package(packages[package]), set(members))
        for member, (path, digest) in members.items():
            data = got[member]['data']
            if hashlib.sha256(data).hexdigest() != digest:
                raise SystemExit('%s: %s differs from the lock' % (package, member))
            out[path] = data
    if only is not None and set(out) != set(only):
        raise SystemExit('not in the lock: %s' % sorted(set(only) - set(out)))
    return out


# ---- Ubuntu packages ----
def noble_lock():
    rows = {}
    for f in sorted((ROOT / 'manifests').glob('runtime-*.lock.json')):
        for e in json.loads(f.read_text())['packages']:
            if not e['package'].endswith('-dev'):
                rows[e['package']] = {**e, 'lock': f.name}
    return rows


def noble_deb(e):
    p = NOBLE_DEBS / e['filename']
    if not p.is_file():
        ubuntu_debs.fetch(e['url'], p, e['sha256'])
    if sha(p) != e['sha256']:
        raise SystemExit(p.name + ': SHA-256 differs from the lock')
    return p


def base_libdir():
    """Library directory of the locked Ubuntu root file system (scripts/rootfs-tool.py)."""
    return ROOT / 'output/rootfs/noble-arm64/root' / LIB


# ---- build ----
class Bundle:
    def __init__(self, kind, out):
        self.kind, self.out, self.lock = kind, Path(out).resolve(), read_lock()['bundles'][kind]
        self.tree = self.out / 'tree'
        shutil.rmtree(self.tree, ignore_errors=True)
        self.tree.mkdir(parents=True)
        self.files, self.links = [], []

    def add(self, path, data, mode, **facts):
        p = self.tree / path
        if p.exists() or p.is_symlink():
            raise SystemExit('two files for ' + path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        p.chmod(mode)
        self.files.append({'path': path, 'sha256': hashlib.sha256(data).hexdigest(), 'size': len(data),
                           'mode': '%04o' % mode, **facts})

    def link(self, path, target, kind):
        p = self.tree / path
        p.parent.mkdir(parents=True, exist_ok=True)
        os.symlink(target, p)
        self.links.append({'path': path, 'target': target, 'kind': kind})

    def add_vendor(self, skip=()):
        packages = {r['package']: r for r in self.lock['packages']}
        for path, data in sorted(vendor_files(self.kind).items()):
            if path in skip:
                continue
            f = self.lock['files'][path]
            self.add(path, data, int(f['mode'], 8), reason=f['reason'],
                     origin={'package': f['package'], 'version': VERSION[self.kind], 'member': f['member'],
                             'deb': packages[f['package']]['file'], 'deb_sha256': packages[f['package']]['sha256']})
        for path, row in sorted(self.lock['links'].items()):
            self.link(path, row['target'], row['source'])

    def add_built(self, path, folder, script):
        """A library that SCRIPT built from the source NVIDIA publishes, with the record beside it (BUILD.json)."""
        rec = json.loads((folder / 'BUILD.json').read_text())
        so = folder / Path(path).name
        if sha(so) != rec['output']['sha256']:
            raise SystemExit('%s does not match its BUILD.json' % so)
        self.add(path, so.read_bytes(), 0o644, reason='built from the published source',
                 origin={'project_build': script, 'licence': rec['licence'], 'inputs': rec['inputs']})

    def add_noble(self, extra=()):
        pk = noble_lock()
        for package, name, sub in [*NOBLE_FILES, *extra]:
            e = pk[package]
            mm = deb_members(noble_deb(e))
            real = follow(mm, LIB + name)
            path = '%s/%s' % (sub, Path(real).name)
            self.add(path, mm[real]['data'], 0o644, reason='Ubuntu file, unchanged',
                     origin={'package': package, 'version': e['version'], 'deb': e['filename'], 'deb_sha256': e['sha256'],
                             'deb_url': e['url'], 'lock': e['lock'], 'member': real})
            if Path(name).name != Path(real).name:
                self.link('%s/%s' % (sub, Path(name).name), Path(real).name, 'Ubuntu link (%s)' % package)

    def finish(self, revision, wrapper, **facts):
        src = ROOT / ('examples/nvidia_gfx_%s_bundle' % self.kind)
        self.add('bin/' + wrapper, (src / wrapper).read_bytes(), 0o755, reason='wrapper that selects this bundle',
                 origin={'source': '%s/%s' % (src.relative_to(ROOT), wrapper)})
        (self.tree / 'v4lnv').mkdir(exist_ok=True)
        tools = {}
        (self.tree / 'tools').mkdir()
        for f in ('install.sh', 'rollback.sh', 'verify_bundle.py'):
            shutil.copyfile(src / f, self.tree / 'tools' / f)
            (self.tree / 'tools' / f).chmod(0o755)
            tools[f] = sha(src / f)
        pk = noble_lock()
        man = {'revision': revision, 'files': sorted(self.files, key=lambda e: e['path']),
               'links': sorted(self.links, key=lambda e: e['path']),
               'apt_depends': [{k: pk[p][k] for k in ('package', 'version', 'sha256', 'lock')}
                               for p in self.lock['ubuntu_packages']],
               'apt_test_vector_depends': [], 'firmware_aliases': self.lock['firmware_aliases'],
               'debs': {r['package']: {'file': r['file'], 'sha256': r['sha256'], 'bytes': r['size']}
                        for r in self.lock['packages']},
               'noble_gfx_shipped': {'files': [e['path'] for e in self.files if 'lock' in e['origin']],
                                     'replaces_apt': sorted({p for p, _, _ in NOBLE_FILES}),
                                     'factories': ['h264parse', 'h265parse', 'videotestsrc', 'rawvideoparse']},
               **facts}
        digest = hashlib.sha256(json.dumps(man, sort_keys=True).encode()).hexdigest()
        bid = 'gfx-%s-%s' % (self.kind, digest[:12])
        man.update(id=bid, manifest_body_sha256=digest)
        (self.tree / 'MANIFEST.json').write_text(json.dumps(man, indent=1, sort_keys=True) + '\n')
        (self.tree / 'BUNDLE.json').write_text(json.dumps(
            {'id': bid, 'manifest_sha256': sha(self.tree / 'MANIFEST.json'), 'tools_sha256': tools,
             'generation': man['generation'], 'layout': 'installed by tools/install.sh under /opt/nvidia-gfx-' + self.kind},
            indent=1) + '\n')
        final = self.out / bid
        shutil.rmtree(final, ignore_errors=True)
        self.tree.rename(final)
        r = subprocess.run([sys.executable, final / 'tools/verify_bundle.py', final], capture_output=True, text=True)
        if r.returncode:
            raise SystemExit(r.stdout + r.stderr)
        tar = make_tar(self.out, final)
        summary = {'id': bid, 'revision': revision, 'files': len(self.files), 'links': len(self.links),
                   'tarball': tar['tarball'], 'tarball_sha256': tar['sha256'], 'tarball_bytes': tar['bytes'],
                   'members': len(tar['members']), 'unpacked_bytes': sum(e['size'] for e in self.files),
                   'apt_depends': self.lock['ubuntu_packages'], 'verify': r.stdout.strip()}
        (self.out / 'build.json').write_text(json.dumps(summary, indent=1) + '\n')
        print(json.dumps(summary, indent=1))
        return summary


def make_tar(out, tree):
    """Reproducible tar.gz (sorted names, owner 0, fixed time) and its member list."""
    name = tree.name
    tgz = out / ('nvidia-%s.tar.gz' % name)
    rows = []
    with open(tgz, 'wb') as raw, gzip.GzipFile(fileobj=raw, mode='wb', compresslevel=6, mtime=0, filename='') as gz, \
            tarfile.open(fileobj=gz, mode='w', format=tarfile.GNU_FORMAT) as t:
        for p in [tree] + sorted(tree.rglob('*')):
            ti = tarfile.TarInfo(name if p == tree else '%s/%s' % (name, p.relative_to(tree).as_posix()))
            ti.uid = ti.gid = 0
            ti.uname = ti.gname = 'root'
            ti.mtime = MTIME
            if p.is_symlink():
                ti.type, ti.linkname, ti.mode = tarfile.SYMTYPE, os.readlink(p), 0o777
                t.addfile(ti)
                rows.append({'path': ti.name, 'type': 'symlink', 'target': ti.linkname, 'mode': '0777'})
            elif p.is_dir():
                ti.type, ti.mode = tarfile.DIRTYPE, 0o755
                t.addfile(ti)
                rows.append({'path': ti.name, 'type': 'dir', 'mode': '0755'})
            else:
                ti.size, ti.mode = p.stat().st_size, p.stat().st_mode & 0o777
                with open(p, 'rb') as f:
                    t.addfile(ti, f)
                rows.append({'path': ti.name, 'type': 'file', 'mode': '%04o' % ti.mode, 'size': ti.size, 'sha256': sha(p)})
    rec = {'tarball': tgz.name, 'sha256': sha(tgz), 'bytes': tgz.stat().st_size, 'members': rows}
    (out / ('nvidia-%s.members.json' % name)).write_text(json.dumps(rec, indent=1) + '\n')
    return rec


# ---- packages and lock ----
def download(url, dest, size, digest):
    if dest.is_file() and sha(dest) == digest:
        return 'cached'
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + '.partial')
    with urllib.request.urlopen(url, timeout=300) as r, part.open('wb') as f:
        shutil.copyfileobj(r, f, 1 << 20)
    if part.stat().st_size != size or sha(part) != digest:
        part.unlink()
        raise SystemExit(dest.name + ': size or SHA-256 differs from the lock')
    part.replace(dest)
    return 'downloaded'


def fetch():
    lock = read_lock()
    for rows in [b['packages'] for b in lock['bundles'].values()] + [lock['image_packages']]:
        for r in rows:
            if 'url' in r:
                print(r['file'], download(r['url'], CACHE / r['file'], r['size'], r['sha256']), flush=True)


def bundle_path(member):
    return ('gst/' if '/gstreamer-1.0/' in member else 'lib/') + Path(member).name


def package_index(part):
    """NVIDIA's package index of R36.4, checked against its signed Release file."""
    base = '%s%s/dists/r36.4/' % (R36_URL, part)
    work = CACHE / 'index' / part
    work.mkdir(parents=True, exist_ok=True)
    for name, url in (('key.asc', R36_URL + 'jetson-ota-public.asc'), ('InRelease', base + 'InRelease'),
                      ('Packages.gz', base + 'main/binary-arm64/Packages.gz')):
        with urllib.request.urlopen(url, timeout=120) as r:
            (work / name).write_bytes(r.read())
    if sha(work / 'key.asc') != R36_KEY_SHA256:
        raise SystemExit('%sjetson-ota-public.asc is not the pinned key' % R36_URL)
    subprocess.run(['gpg', '--batch', '--yes', '--dearmor', '-o', str(work / 'key.gpg'), str(work / 'key.asc')], check=True)
    r = subprocess.run(['gpgv', '--keyring', str(work / 'key.gpg'), str(work / 'InRelease')], capture_output=True, text=True)
    if r.returncode or not re.search(r'(?m)^ %s +\d+ main/binary-arm64/Packages\.gz$' % sha(work / 'Packages.gz'),
                                     (work / 'InRelease').read_text()):
        raise SystemExit('%s: package index not covered by a good signature\n%s' % (part, r.stderr))
    rows = {}
    for block in gzip.open(work / 'Packages.gz', 'rt').read().split('\n\n'):
        d = dict(line.split(': ', 1) for line in block.split('\n') if ': ' in line and line[0] != ' ')
        rows[d.get('Package'), d.get('Version')] = d
    return rows


def package_links(members, chosen, taken):
    """Links of a package that lead to a chosen file, placed beside it."""
    out = {}
    for name, row in sorted(members.items()):
        if 'link' in row and name.startswith(LIB) and '.so' in Path(name).name:
            real = follow(members, name)
            if real in chosen:
                path = '%s/%s' % (Path(chosen[real]).parent, Path(name).name)
                if path not in taken and Path(name).name != Path(real).name:
                    out[path] = {'target': Path(real).name, 'source': 'link of the package'}
    return out


def depends(deb):
    """Names in the Depends and Pre-Depends fields of a package, in order; of 'a | b' the first."""
    text = subprocess.run(['dpkg-deb', '-f', str(deb), 'Pre-Depends', 'Depends'], capture_output=True, text=True, check=True).stdout
    text = re.sub(r'(?m)^(Pre-)?Depends: ', ', ', text)
    return list(dict.fromkeys(n for n in (re.split(r'[ |(:]', d.strip())[0] for d in text.split(',')) if n))


def closure(kind, deps):
    """Packages to take: WANTED and the NVIDIA packages Depends leads to. deps(package) gives the names in Depends."""
    out, todo = [], list(WANTED)
    while todo:
        p = todo.pop(0)
        if p in out or p in SKIP_PACKAGES[kind]:
            continue
        out.append(p)
        todo += [d for d in deps(p) if d.startswith('nvidia-l4t-')]
    return sorted([*out, 'nvidia-l4t-gstreamer'])


def choose(kind, package, names):
    """({member: reason}, {member: why not}) for the libraries among a package's file names."""
    take, skip = {}, {}
    for name in sorted(names):
        if re.fullmatch(LIB + DRIVER_DIRS[kind] + r'/lib[^/]+\.so[^/]*', name):
            why = next((w for pattern, w in SKIP_FILES[kind] if re.match(pattern, Path(name).name)), None)
            if why:
                skip[name] = why
            else:
                take[name] = '%s: %s' % (package, WHAT[package])
        elif name.startswith(LIB + 'gstreamer-1.0/') and Path(name).name in ELEMENTS[kind]:
            take[name] = 'video codec and converter elements (Developer Guide, Accelerated GStreamer)'
        elif name == LIB + 'tegra-egl/nvidia.json':
            take[name] = 'EGL vendor file (glvnd)'
        elif re.fullmatch(r'usr/share/doc/nvidia-tegra/(LICENSE|COPYING)\..+', name):
            take[name] = 'licence text that NVIDIA ships with ' + package
        elif re.search(r'^lib.*\.so|\.so$', Path(name).name):
            skip[name] = 'not in a driver directory: X server module, GStreamer plugin or sample'
    return take, skip


def place(member):
    """Path in the bundle."""
    if member.endswith('/nvidia.json'):
        return 'share/glvnd/egl_vendor.d/10_nvidia.json'
    if member.startswith('usr/share/doc/'):
        return 'share/doc/' + member.removeprefix('usr/share/doc/')
    return bundle_path(member)


def r36_package(package):
    """(package row, file): the version VERSION['r36'] from NVIDIA's signed index, downloaded."""
    part = R36_PARTS.get(package, 't234')
    if part not in INDEX:
        INDEX[part] = package_index(part)
    d = INDEX[part][package, VERSION['r36']]
    row = {'package': package, 'file': d['Filename'].rsplit('/', 1)[1], 'url': '%s%s/%s' % (R36_URL, part, d['Filename']),
           'size': int(d['Size']), 'sha256': d['SHA256']}
    download(row['url'], CACHE / row['file'], row['size'], row['sha256'])
    return row, CACHE / row['file']


def r32_package(package):
    """(package row, file): the package inside NVIDIA's R32.7.6 driver package."""
    deb = R32_DEBS / ('%s_%s_arm64.deb' % (package, VERSION['r32']))
    return {'package': package, 'file': deb.name, 'size': deb.stat().st_size, 'sha256': sha(deb),
            'inside': 'jetson-210_linux_r32.7.6_aarch64.tbz2 (manifests/sources.lock.json)'}, deb


INDEX = {}


def derive(kind, package):
    """The bundle's part of the lock; package(name) gives (package row, file)."""
    out = {'packages': [], 'files': {}, 'links': {}, 'left_out': {}, 'left_out_packages': SKIP_PACKAGES[kind]}
    ubuntu = set()
    for name in closure(kind, lambda p: depends(package(p)[1])):
        row, deb = package(name)
        members = deb_members(deb)
        take, skip = choose(kind, name, [n for n, m in members.items() if 'link' not in m])
        chosen = {}
        for member, why in take.items():
            path = chosen[member] = place(member)
            if path in out['files']:
                raise SystemExit('two packages have ' + path)
            out['files'][path] = {'package': name, 'member': member, 'reason': why, 'mode': '%04o' % members[member]['mode'],
                                  'sha256': hashlib.sha256(members[member]['data']).hexdigest()}
        row['depends'] = [d for d in depends(deb) if d.startswith('nvidia-l4t-')]
        out['packages'].append(row)
        out['links'].update(package_links(members, chosen, out['files']))
        if skip:
            out['left_out'][name] = skip
        ubuntu.update(d for d in depends(deb) if not d.startswith('nvidia-l4t-'))
    if kind == 'r32':
        out['links'].update({p: {'target': t, 'source': s} for p, (t, s) in R32_LINKS.items()})
    # Depends names of Ubuntu packages, as far as manifests/runtime-*.lock.json has them; the rest is in every image
    noble = noble_lock()
    out['ubuntu_packages'] = sorted(n for d in ubuntu for n in (d, d + 't64') if n in noble)
    return out


def make_lock(r36=r36_package):
    row, deb = r32_package('nvidia-l4t-firmware')
    members = deb_members(deb, {'lib/firmware/' + t for _, t in FIRMWARE})
    aliases = [{'alias': a, 'target': t, 'sha256': hashlib.sha256(members['lib/firmware/' + t]['data']).hexdigest(),
                'origin': {'deb': deb.name, 'member': 'lib/firmware/' + t}} for a, t in FIRMWARE]
    bundles = {'r32': derive('r32', r32_package), 'r36': derive('r36', r36)}
    bundles['r32']['packages'].append(row)
    for b in bundles.values():
        b['firmware_aliases'] = aliases
        b['packages'].sort(key=lambda r: r['package'])
    return {'schema': 'nano-reborn-nvidia-gfx-bundles-v1',
            'licence': "NVIDIA's packages: Jetson Linux licence. Files are copied unchanged.", 'bundles': bundles,
            'image_packages': [dict(r36(n)[0], reason=why) for n, why in sorted(IMAGE_PACKAGES.items())]}


def write_lock():
    lock = make_lock()
    part = LOCK.with_name(LOCK.name + '.partial')
    part.write_text(json.dumps(lock, indent=1, sort_keys=True) + '\n')
    part.replace(LOCK)
    print(LOCK, {k: (len(b['files']), len(b['links'])) for k, b in lock['bundles'].items()})


def check():
    """Derive the lock again from the locked packages on disk and compare. No download."""
    lock = read_lock()
    locked = {r['package']: r for r in lock['bundles']['r36']['packages'] + lock['image_packages']}

    def package(name):
        if name not in locked:
            raise SystemExit('the rules want %s, which the lock does not have' % name)
        return {k: v for k, v in locked[name].items() if k not in ('depends', 'reason')}, checked_package(locked[name])

    if json.loads(json.dumps(make_lock(package))) != lock:
        raise SystemExit('%s is not what the rules give' % LOCK)
    print('%s: the rules give the same files' % LOCK.name)


if __name__ == '__main__':
    if sys.argv[1:] == ['fetch', '--i-accept-nvidia-licences']:
        fetch()
    elif sys.argv[1:] == ['lock']:
        write_lock()
    elif sys.argv[1:] == ['check']:
        check()
    else:
        sys.exit(__doc__)
