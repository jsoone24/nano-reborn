#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Nano Reborn contributors
"""Build nvgstcapture-1.0, the camera application of the images, from NVIDIA's published source.

  prepare_swaps.py [OUT_DIR]     default artifacts/public-edition/nvgstcapture

The source is nvgstapps_src.tbz2 inside the Jetson Linux R32.7.6 public sources that scripts/fetch-sources.py downloads.
The patches in examples/public_camera_app join the threads before the teardown and write an EXIF block into the photos
(examples/camera_exif). The arm64 headers and libraries (GStreamer 1.24, GLib, X11, Xext) are Ubuntu packages that
examples/multimedia_gaps2/inputs.py fetches and checks.
"""
import hashlib
import os
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
M = 'aarch64-linux-gnu'
R32_SOURCES = ROOT / 'downloads/nvidia-r32.7.6-public_sources.tbz2'
NVGST_MEMBER = 'Linux_for_Tegra/source/public/nvgstapps_src.tbz2'
NVGST_SOURCE = '605d352fef7782c1d9a4715a07584e8b227c70c058df9611c1dabf0a742cb5f3'
NVGST = ['/opt/nano-reborn/sdk-kit/argus-r32/bin/nvgstcapture-1.0', '/opt/nvidia/jetson-desktop/nvgst/bin/nvgstcapture-1.0']


def source_member(outer, dest):
    """nvgstapps_src.tbz2 from the public sources archive, checked by SHA-256."""
    if not Path(outer).is_file():
        raise SystemExit('%s is missing: run scripts/fetch-sources.py' % outer)
    with tarfile.open(outer, 'r|bz2') as tf:
        for m in tf:
            if m.name.removeprefix('./') == NVGST_MEMBER:
                data = tf.extractfile(m).read()
                break
        else:
            raise SystemExit('%s has no %s' % (outer, NVGST_MEMBER))
    if hashlib.sha256(data).hexdigest() != NVGST_SOURCE:
        raise SystemExit('%s: other SHA-256 than recorded' % NVGST_MEMBER)
    Path(dest).write_bytes(data)
    return dest


def cross(argv):
    tc = ROOT / '.local/toolchain'
    subprocess.run([str(tc / ('usr/bin/%s-gcc-13' % M)), '--sysroot=%s' % tc, '-B%s/usr/lib/gcc-cross/%s/13' % (tc, M)] + argv,
                   check=True, env=dict(os.environ, LD_LIBRARY_PATH=str(tc / 'usr/lib/x86_64-linux-gnu')))


def build_camera(tarball, dev, out):
    lib = '%s/usr/lib/%s' % (dev, M)
    with tempfile.TemporaryDirectory(prefix='nvgst-') as tmp:
        subprocess.run(['tar', 'xjf', str(tarball), '-C', tmp], check=True)
        src = Path(tmp) / 'nvgstapps_src'
        for p in sorted((ROOT / 'examples/public_camera_app').glob('0*.patch')):
            subprocess.run(['patch', '--batch', '--fuzz=0', '-s', '-p1', '-d', str(src), '-i', str(p)], check=True)
        d = src / 'nvgst_sample_apps/nvgstcapture-1.0'
        cross(['-O2', '-s', '-w', '-ffile-prefix-map=%s=.' % d] +
              ['-I%s' % (ROOT / 'examples/camera_exif')] +
              ['-I%s/usr/%s' % (dev, i) for i in ('include', 'include/gstreamer-1.0', 'include/glib-2.0',
                                                  'lib/%s/glib-2.0/include' % M)] +
              [str(d / 'nvgstcapture.c'), str(d / 'nvgst_x11_common.c'), '-o', str(out), '-Wl,-rpath-link,' + lib,
               '-Wl,--as-needed', '-Wl,--build-id=sha1', '-Wl,--allow-shlib-undefined'] +
              ['%s/%s' % (lib, x) for x in ('libgstvideo-1.0.so', 'libgstpbutils-1.0.so', 'libgstbase-1.0.so',
                                            'libgstreamer-1.0.so', 'libgobject-2.0.so', 'libglib-2.0.so', 'libX11.so',
                                            'libXext.so')] + ['-ldl'])


def main(argv):
    if len(argv) > 2 or argv[1:2] in (['-h'], ['--help']):
        print(__doc__)
        return 0 if len(argv) == 2 else 64
    out = Path(argv[1] if len(argv) == 2 else ROOT / 'artifacts/public-edition/nvgstcapture').resolve()
    sys.path.insert(0, str(ROOT / 'examples/multimedia_gaps2'))
    import inputs
    dev = inputs.sysroot()
    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='nvgst-src-') as tmp:
        build_camera(source_member(R32_SOURCES, Path(tmp) / 'nvgstapps_src.tbz2'), dev, out / 'nvgstcapture-1.0')
    print(hashlib.sha256((out / 'nvgstcapture-1.0').read_bytes()).hexdigest(), out / 'nvgstcapture-1.0')
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
