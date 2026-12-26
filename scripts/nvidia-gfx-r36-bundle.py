#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Nano Reborn contributors
"""Build the graphics and video bundle from NVIDIA's Jetson Linux R36.4.4 packages (/opt/nvidia-gfx-r36).

  nvidia_gfx_bundle.py fetch --i-accept-nvidia-licences
  public_edition/build_nvidia_lgpl.py LGPL_DIR gstnvvideo4linux2-r36
  nvidia-gfx-r36-bundle.py build OUT [LGPL_DIR]     default artifacts/public-edition/nvidia-lgpl

NVIDIA files are copied unchanged. gst/libgstnvvideo4linux2.so is built from the source NVIDIA publishes. The loader finds lib/ through /etc/ld.so.conf.d/00-nano-reborn-gfx-r36.conf, and
NVIDIA's libv4l2 finds the codec plugin at its usual path, where the image links it (system_v4l_plugin_links).
OUT receives gfx-r36-<id>/, a reproducible tar.gz of it, the tar's member list and build.json.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import nvidia_gfx_bundle as bundle

REVISION = 'H11-public'
LGPL_DIR = Path(__file__).resolve().parents[1] / 'artifacts/public-edition/nvidia-lgpl'
PLUGINS = '/usr/lib/aarch64-linux-gnu/libv4l/plugins/nv'
CURRENT = '/opt/nvidia-gfx-r36/current/lib'


def build(out, lgpl):
    b = bundle.Bundle('r36', out)
    b.add_vendor()
    b.add_built('gst/libgstnvvideo4linux2.so', lgpl / 'gstnvvideo4linux2-r36', 'scripts/public_edition/build_nvidia_lgpl.py')
    # Ubuntu's libdrm: the loader cache of the image would give the EGL library NVIDIA's R32 libdrm instead
    b.add_noble([('libdrm2', 'libdrm.so.2', 'lib')])
    return b.finish(REVISION, 'jnr-r36-gfx', generation='L4T R36.4.4 (libcuda 36.4.4, CUDA 12.6 driver API; GL 540.4.0)',
                    nvidia_files_unmodified=True, v4l_plugin_dir=PLUGINS,
                    system_v4l_plugin_links={PLUGINS + '/libv4l2_nvvideocodec.so': CURRENT + '/libv4l2_nvvideocodec.so'},
                    loader_conf={'/etc/ld.so.conf.d/00-nano-reborn-gfx-r36.conf': CURRENT})


if __name__ == '__main__':
    if len(sys.argv) not in (3, 4) or sys.argv[1] != 'build':
        sys.exit(__doc__)
    build(sys.argv[2], Path(sys.argv[3]) if len(sys.argv) == 4 else LGPL_DIR)
