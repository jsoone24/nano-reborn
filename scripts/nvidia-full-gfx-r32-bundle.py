#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Nano Reborn contributors
"""Build the video bundle from NVIDIA's Jetson Linux R32.7.6 driver package (/opt/nvidia-gfx-r32).

  public_edition/build_gstnvvideo4linux2_r32.py GST_DIR
  public_edition/build_nvidia_lgpl.py LGPL_DIR libnvv4lconvert-r32
  nvidia-full-gfx-r32-bundle.py build OUT [--gst GST_DIR] [--lgpl LGPL_DIR]

NVIDIA files are copied unchanged. Three libraries are built from the source NVIDIA publishes:
- gst/libgstnvvideo4linux2.so for Ubuntu 24.04 (default GST_DIR: artifacts/public-edition/gstnvvideo4linux2-r32);
- lib/libnvv4lconvert.so (default LGPL_DIR: artifacts/public-edition/nvidia-lgpl);
- lib/libnvv4l2.so (LGPL-2.1-only), which looks for its plugins in the bundle; its source goes into source/libnvv4l2.
OUT receives gfx-r32-<id>/, a reproducible tar.gz of it, the tar's member list and build.json.
"""
import argparse
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'scripts'), str(ROOT / 'scripts/public_edition')]
import build_libnvv4l2_r32
import nvidia_gfx_bundle as bundle

REVISION = 'G7-public'
GST_DIR = ROOT / 'artifacts/public-edition/gstnvvideo4linux2-r32'
LGPL_DIR = ROOT / 'artifacts/public-edition/nvidia-lgpl'
V4L_PLUGINS = ('libv4l2_nvvidconv.so', 'libv4l2_nvvideocodec.so')


def add_libnvv4l2(b):
    with tempfile.TemporaryDirectory(prefix='libnvv4l2-') as tmp:
        tmp = Path(tmp)
        convert = b.tree / 'lib/libnvv4lconvert.so'
        rec = build_libnvv4l2_r32.build(tmp / 'out', convert)
        inputs = {**rec['inputs'], 'link_against': {'libv4lconvert': 'lib/libnvv4lconvert.so of this bundle',
                                                   'sha256': bundle.sha(convert)}}
        b.add('lib/libnvv4l2.so', (tmp / 'out/libnvv4l2.so').read_bytes(), 0o644,
              reason='built from the published source',
              origin={'project_build': 'scripts/public_edition/build_libnvv4l2_r32.py', 'licence': 'LGPL-2.1-only',
                      'source_in_bundle': 'source/libnvv4l2', 'inputs': inputs})
        src = tmp / 'out/source'
        for f in sorted(p for p in src.rglob('*') if p.is_file()):
            b.add('source/libnvv4l2/' + f.relative_to(src).as_posix(), f.read_bytes(), 0o644,
                  reason='LGPL-2.1-only corresponding source', origin={'source': 'lib/libnvv4l2.so'})


def build(out, gst, lgpl):
    b = bundle.Bundle('r32', out)
    b.add_vendor()
    b.add_built('gst/libgstnvvideo4linux2.so', gst, 'scripts/public_edition/build_gstnvvideo4linux2_r32.py')
    b.add_built('lib/libnvv4lconvert.so', lgpl / 'libnvv4lconvert-r32', 'scripts/public_edition/build_nvidia_lgpl.py')
    add_libnvv4l2(b)
    b.add_noble()
    for n in V4L_PLUGINS:
        b.link('v4lnv/' + n, '../lib/' + n, 'V4L2 plugin')
    return b.finish(REVISION, 'jnr-r32-gfx', generation='L4T R32.7.6 (libcuda 10.2 / 440.18)',
                    v4l_plugin_dir=build_libnvv4l2_r32.PLUGIN_DIR)


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('action', choices=['build'])
    p.add_argument('out')
    p.add_argument('--gst', type=Path, default=GST_DIR)
    p.add_argument('--lgpl', type=Path, default=LGPL_DIR)
    a = p.parse_args()
    build(a.out, a.gst, a.lgpl)
