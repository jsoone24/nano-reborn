#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Nano Reborn contributors
"""Licence table of the SDK lock: the text shown before download, per licence.

  make_sdk_licences.py write OUT      fetch each pinned text with the installer's own code and write the table
  make_sdk_licences.py verify TABLE   fetch again and compare (the installer does the same)
  make_sdk_licences.py save OUT_DIR   save the licence texts that an image carries beside NVIDIA's files as
                                      OUT_DIR/ID.txt (scripts/build-image.py reads artifacts/public-edition/licence-texts)

Plain-text files are pinned by size and sha256; documentation pages by the sha256 of their normalised text (the
installer's norm_text), because NVIDIA rebuilds those pages. The expected values are those of 2026-12-19; a
difference stops the script. No NVIDIA licence text is written into git, only URLs and hashes.
"""
import hashlib
import importlib.machinery
import importlib.util
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
INSTALLER = ROOT / 'examples/public_edition/sdk_installer/nano-reborn-sdk'

TABLE = [
    {'id': 'cuda', 'title': 'NVIDIA CUDA Toolkit End User License Agreement',
     'pre': {'url': 'https://developer.download.nvidia.com/compute/cuda/redist/cuda_cudart/LICENSE.txt',
             'size': 63021, 'sha256': 'e2c71babfd18a8e69542dd7e9ca018f9caa438094001a58e6bc4d8c999bf0d07'},
     'note': 'This is the current CUDA EULA. Some downloads carry an older dated version of it; if so, that text is '
             'shown too before anything is unpacked.'},
    {'id': 'cudnn9', 'title': 'NVIDIA cuDNN Software License Agreement',
     'pre': {'url': 'https://developer.download.nvidia.com/compute/cudnn/redist/cudnn/LICENSE.txt',
             'size': 29662, 'sha256': '4fce5a3b1ecaf4d7d202478e969e4563c7220db2718a76067e286c0202e1195f'}},
    {'id': 'cudnn8', 'title': 'NVIDIA cuDNN 8.6.0 Software License Agreement',
     'pre': {'url': 'https://archive.docs.nvidia.com/deeplearning/cudnn/archives/cudnn-860/sla/index.html',
             'text_sha256': 'daecf842edf2d03999584f69004d3568169de9fb920acddc9f9b5d73d554b9bc'}},
    {'id': 'cuda-10.2', 'title': 'NVIDIA CUDA 10.2 End User License Agreement',
     'pre': {'url': 'https://docs.nvidia.com/cuda/archive/10.2/eula/index.html',
             'text_sha256': 'e9b195d1bc288cd5dca6975e118bdaaf7c507d966da1e615dfe7110003d9290e'}},
    {'id': 'vpi', 'title': 'NVIDIA VPI Software License Agreement',
     'pre': {'url': 'https://docs.nvidia.com/vpi/3.2/EULA.html',
             'text_sha256': '835d8d573fcc45f7d545c6c8e222d602afb797ab309e46f91ad322e06ce217a9'}},
    {'id': 'cupva-2.3', 'title': 'NVIDIA cuPVA 2.3.0 Software License Agreement',
     'note': 'Read clause 1.1(a) of the text inside the package: it allows cuPVA 2.3.0 for test and development of'
             ' your systems, not for production-level systems. VPI 2 does not start without cuPVA. If you do not '
             'accept it, everything else is still installed.'},
    {'id': 'jetson-linux-r36.4.4', 'title': 'NVIDIA Jetson Linux (Tegra) Software License Agreement, r36.4.4',
     'pre': {'url': 'https://developer.download.nvidia.com/embedded/L4T/r36_Release_v4.4/release/Tegra_Software_License_Agreement-Tegra-Linux.txt',
             'size': 22742, 'sha256': '608b4d67aa47337bc9bd50425647715db99eec08a9c02e59e3abe258681fbb5b'}},
    {'id': 'jetson-linux-r32.7.6', 'title': 'NVIDIA Jetson Linux (Tegra) Software License Agreement, r32.7.6',
     'pre': {'url': 'https://developer.download.nvidia.com/embedded/L4T/r32_Release_v7.6/T210/Tegra_Software_License_Agreement-Tegra-Linux.txt',
             'size': 22742, 'sha256': 'db57cfd6ae651bc148b796526ea98a04de5e6320b2f53badf9bea20b73accfcb'}},
    {'id': 'tensorrt-8.2', 'title': 'NVIDIA TensorRT 8.2.1 Software License Agreement',
     'note': 'NVIDIA no longer publishes the TensorRT 8.2.1 agreement as a page of its own. The '
             'documentation package carries a notice that refers to it; that notice is shown before '
             'anything is unpacked. The agreement itself is in the package: pdf/TensorRT-SLA.pdf.'},
    {'id': 'tensorrt-8.5', 'title': 'NVIDIA TensorRT 8.5.2 Software License Agreement',
     'note': 'NVIDIA no longer publishes the TensorRT 8.5.2 agreement. The TensorRT packages carry a notice that refers '
             'to it; that notice is shown before anything is unpacked.'},
    {'id': 'visionworks-1.6', 'title': 'NVIDIA VisionWorks 1.6 Software License Agreement',
     'note': 'NVIDIA publishes this agreement only inside the VisionWorks packages. It is shown before anything is unpacked.'},
]


def installer():
    ld = importlib.machinery.SourceFileLoader('nano_reborn_sdk', str(INSTALLER))
    sp = importlib.util.spec_from_loader('nano_reborn_sdk', ld)
    m = importlib.util.module_from_spec(sp)
    ld.exec_module(m)
    return m


def check(table):
    m = installer()
    out = []
    with tempfile.TemporaryDirectory() as td:
        for lic in table:
            pre = lic.get('pre')
            if not pre:
                out.append((lic['id'], 'no pre-download text (archive text only)'))
                continue
            dst = Path(td) / lic['id']
            if pre.get('sha256'):
                m.fetch(pre['url'], dst, pre['size'], pre['sha256'])
            else:
                m.fetch_page(pre['url'], dst)
            h = hashlib.sha256(m.norm_text(dst.read_bytes()).encode()).hexdigest()
            if pre.get('text_sha256') and h != pre['text_sha256']:
                raise SystemExit(f'{lic["id"]}: normalised text changed ({h[:8]} != {pre["text_sha256"][:8]})')
            out.append((lic['id'], 'ok ' + h[:8]))
    return out


def save(out):
    """The Jetson Linux licence texts and the CUDA EULA, byte for byte as NVIDIA publishes them. The CUDA EULA is for the
    static CUDA runtime library inside some programs of the SDK payload."""
    m = installer()
    out.mkdir(parents=True, exist_ok=True)
    for lic in TABLE:
        if lic['id'] != 'cuda' and not lic['id'].startswith('jetson-linux-'):
            continue
        dst, pre = out / (lic['id'] + '.txt'), lic['pre']
        if not (dst.is_file() and hashlib.sha256(dst.read_bytes()).hexdigest() == pre['sha256']):
            m.fetch(pre['url'], dst, pre['size'], pre['sha256'])
        print(dst)


if __name__ == '__main__':
    a = sys.argv[1:]
    if a[:1] == ['write'] and len(a) == 2:
        for r in check(TABLE):
            print(*r)
        Path(a[1]).write_text(json.dumps({'schema': 'nano-reborn-sdk-licences-v1', 'licences': TABLE}, indent=1) + '\n')
    elif a[:1] == ['verify'] and len(a) == 2:
        for r in check(json.loads(Path(a[1]).read_text())['licences']):
            print(*r)
    elif a[:1] == ['save'] and len(a) == 2:
        save(Path(a[1]))
    else:
        print(__doc__, file=sys.stderr)
        sys.exit(64)
