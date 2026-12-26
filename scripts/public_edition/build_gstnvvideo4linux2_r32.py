#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Nano Reborn contributors
"""Build the R32.7.6 libgstnvvideo4linux2.so for Ubuntu 24.04 from NVIDIA's published LGPL source.

  build_gstnvvideo4linux2_r32.py OUT_DIR

Inputs, each checked against a lock file:
- gst-nvvideo4linux2_src.tbz2 inside downloads/nvidia-r32.7.6-public_sources.tbz2 (manifests/nvidia-media-source.lock.json);
- the patches bsp/patches/media/0001 to 0004;
- Ubuntu headers and libraries (manifests/runtime-*.lock.json, fetched with scripts/fetch-runtime-layer.py);
- libnvbuf_utils.so and libnvbufsurface.so from NVIDIA's driver package, which the plugin is linked against
  (manifests/nvidia-gfx-bundles.lock.json).

The source paths in the library are mapped to /usr/src and /usr, so the result does not depend on where it is built.
Writes OUT_DIR/libgstnvvideo4linux2.so and OUT_DIR/BUILD.json.
"""
import hashlib
import io
import json
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts'))
import nvidia_gfx_bundle as bundle

MEDIA_LOCK = ROOT / 'manifests/nvidia-media-source.lock.json'
PATCHES = sorted((ROOT / 'bsp/patches/media').glob('000[1-4]-*.patch'))
LIBDIR = 'usr/lib/aarch64-linux-gnu'
VENDOR = ['libnvbuf_utils.so.1.0.0', 'libnvbufsurface.so.1.0.0']
LIBRARIES = VENDOR + ['libgstvideo-1.0.so.0', 'libgstallocators-1.0.so.0', 'libgstbase-1.0.so.0', 'libgstreamer-1.0.so.0',
                      'libgobject-2.0.so.0', 'libgmodule-2.0.so.0', 'libglib-2.0.so.0', 'libv4l2.so.0']
CFLAGS = ['-std=gnu11', '-O2', '-fPIC', '-Wall', '-Werror=implicit-function-declaration',
          '-Werror=incompatible-pointer-types', '-Werror=int-conversion', '-Werror=return-type', '-pthread',
          '-DEXPLICITLY_ADDED=1', '-DGETTEXT_PACKAGE=1', '-DHAVE_LIBV4L2=1', '-DUSE_V4L2_TARGET_NV=1']
LDFLAGS = ['-shared', '-Wl,--no-undefined', '-Wl,-z,relro,-z,now']


def run(argv):
    r = subprocess.run([str(a) for a in argv], capture_output=True, text=True)
    if r.returncode:
        raise SystemExit('%s: exit %d\n%s%s' % (argv[0], r.returncode, r.stdout, r.stderr))
    return r.stdout


def unpack_source(dest):
    """Unpack the plugin source and check every file against the lock."""
    lock = json.loads(MEDIA_LOCK.read_text())
    outer = ROOT / lock['outer_archive']
    if bundle.sha(outer) != lock['outer_sha256']:
        raise SystemExit(outer.name + ': SHA-256 differs from the lock')
    row = next(s for s in lock['sources'] if s['member'].endswith('gst-nvvideo4linux2_src.tbz2'))
    with tarfile.open(outer) as t:
        inner = t.extractfile(row['member']).read()
    if hashlib.sha256(inner).hexdigest() != row['sha256']:
        raise SystemExit(row['member'] + ': SHA-256 differs from the lock')
    with tarfile.open(fileobj=io.BytesIO(inner)) as t:
        t.extractall(dest, filter='data')
    want = {f['path']: f['sha256'] for f in row['files']}
    have = {p.relative_to(dest).as_posix(): bundle.sha(p) for p in dest.rglob('*') if p.is_file()}
    if have != want:
        raise SystemExit('the plugin source differs from the lock')
    return row


def build(out):
    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='gstv4l2-') as tmp:
        tmp = Path(tmp)
        src, headers, libs = tmp / 'source', tmp / 'headers', tmp / 'libs'
        row = unpack_source(src)
        for p in PATCHES:
            run(['patch', '--batch', '--fuzz=0', '-d', src, '-p1', '-i', p])
        headers.mkdir()
        for e in json.loads((ROOT / 'manifests/runtime-gst-dev.lock.json').read_text())['packages']:
            run(['dpkg-deb', '-x', bundle.noble_deb(e), headers])
        # one directory with every Ubuntu runtime library; the linker needs the closure of what it links
        libs.mkdir()
        dirs = sorted((ROOT / '.local/runtime-layers').glob('*/*/' + LIBDIR)) + [bundle.base_libdir()]
        for d in dirs:
            for f in d.iterdir():
                if '.so.' in f.name and f.is_file() and not (libs / f.name).exists():
                    shutil.copyfile(f.resolve(), libs / f.name)
        vendor = tmp / 'vendor'
        vendor.mkdir()
        for name, data in bundle.vendor_files('r32', {'lib/' + n for n in VENDOR}).items():
            (vendor / Path(name).name).write_bytes(data)
        cc = [ROOT / 'tools/with-env', 'aarch64-linux-gnu-gcc', '--sysroot=' + str(ROOT / '.local/toolchain')]
        maps = ['-ffile-prefix-map=%s=/usr/src/gst-nvvideo4linux2' % src, '-ffile-prefix-map=%s/usr=/usr' % headers]
        inc = [src / 'gst-v4l2', src, headers / 'usr/include', headers / 'usr/include/glib-2.0',
               headers / LIBDIR / 'glib-2.0/include', headers / 'usr/include/gstreamer-1.0',
               headers / 'usr/include/orc-0.4']
        objs = []
        for c in sorted((src / 'gst-v4l2').glob('*.c')):
            objs.append(tmp / (c.stem + '.o'))
            run(cc + CFLAGS + ['-I%s' % i for i in inc] + maps + ['-c', c, '-o', objs[-1]])
        so = out / 'libgstnvvideo4linux2.so'
        run(cc + LDFLAGS + ['-o', so] + objs + ['-L%s' % libs, '-L%s' % vendor, '-Wl,-rpath-link,%s' % libs,
                                               '-Wl,-rpath-link,%s' % vendor]
            + ['-l:' + n for n in LIBRARIES] + ['-lm', '-pthread'])
        if str(tmp).encode() in so.read_bytes():
            raise SystemExit('the library names the build directory')
        version = run(cc + ['--version']).splitlines()[0]
    rec = {'output': {'file': so.name, 'sha256': bundle.sha(so), 'size': so.stat().st_size},
           'inputs': {'member': row['member'], 'member_sha256': row['sha256'],
                      'patches': {p.relative_to(ROOT).as_posix(): bundle.sha(p) for p in PATCHES},
                      'headers_lock': 'manifests/runtime-gst-dev.lock.json'},
           'toolchain': version, 'cflags': CFLAGS, 'ldflags': LDFLAGS, 'libraries': LIBRARIES,
           'source_paths': {'plugin source': '/usr/src/gst-nvvideo4linux2', 'Ubuntu headers': '/usr'},
           'licence': 'LGPL-2.0-or-later (file headers)'}
    (out / 'BUILD.json').write_text(json.dumps(rec, indent=1, sort_keys=True) + '\n')
    print(json.dumps(rec['output']))


if __name__ == '__main__':
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    build(Path(sys.argv[1]).resolve())
