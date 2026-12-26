#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Nano Reborn contributors
"""The project's own SDK files of an edition, and the complete lock of nano-reborn-sdk.

  make_sdk_payload.py EDITION [OUT_DIR] [--cache DIR] [--allow-missing NAME]...

Writes OUT_DIR/EDITION.tar and OUT_DIR/sdk-lock.json (OUT_DIR: artifacts/public-edition/sdk/EDITION). The image carries
both: nano-reborn-sdk places NVIDIA's files from NVIDIA's archives and unpacks this tar beside them.

The tar holds programs that were built from source and need CUDA to work: PyTorch, torchvision, torchaudio, CuPy, PyCUDA,
ONNX Runtime, OpenCV with CUDA, the CUDA backends of llama.cpp and whisper.cpp, jetson-utils, and jetson-inference (Full),
Numba (Modern), the CUDA samples of NVIDIA's public GitHub repository with ready programs, and the SDK kit's tools. INPUTS names each
input and the command that makes it (docs/BUILD.md section 5). With several builds of one component the newest is taken.

No file with an NVIDIA proprietary notice goes into the tar. CUDA headers that a wheel brings along become links to the
same header of the installed CUDA toolkit, or are left out when the edition has no such toolkit; public_textscan.py reads
the finished tar and stops the build when it finds such a notice.
"""
import argparse
import base64
import configparser
import glob
import hashlib
import importlib.util
import io
import json
import os
import re
import subprocess
import sys
import tarfile
import zipfile
from importlib._bootstrap_external import _code_to_hash_pyc
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import make_sdk_lock as L  # noqa: E402
import public_textscan  # noqa: E402
from kit_installer_extras import UBUNTU_DEBS, deb_members  # noqa: E402
from sdk_payload_rules import FRONT, FRONT_PROFILE, FRONT_README, PAYLOAD_FIX, PAYLOAD_FIX_ABS, helper_math_notice, record_line_fix  # noqa: E402

ROOT = HERE.parents[1]
ART = 'artifacts/nano-reborn-sdk/'
WHEELS = ART + 'src/edition-wheels/'
KIT = 'python3 scripts/nano-reborn-sdk-kit.py '
OUT = ROOT / 'artifacts/public-edition/sdk'
TARGET = '/usr/share/nano-reborn/gpu-payload/%s.tar'
EPOCH = 1767225600                     # 2026-01-01: the same input gives the same tar
CUDA = {'full': '11.8', 'modern': '12.9'}
SITE = '/usr/local/lib/python3.12/dist-packages/'
CV = '/opt/nano-reborn/opencv-cuda'
KITDIR = '/opt/nano-reborn/sdk-kit'
APACHE = '/usr/share/common-licenses/Apache-2.0'
HELPER_MATH = ROOT / 'examples/nano_reborn_sdk/LICENSE.cuda-helper-math'

BOTH, FULL, MODERN = ('full', 'modern'), ('full',), ('modern',)
# name -> (editions, path pattern, command)
INPUTS = {
    'torch': (BOTH, {'full': WHEELS + 'full-f6k/torch-2.7.1-*.whl', 'modern': WHEELS + 'modern/torch-2.14.1-*.whl'},
              'the PyTorch steps, ending with nvidia-pytorch-inputs.py wheelhouse'),
    'torchvision': (BOTH, ART + 'pyext-*/{ed}/torchvision/dist/torchvision-*.whl', KIT + 'pyext'),
    'torchaudio': (BOTH, ART + 'pyext-*/{ed}/torchaudio/dist/torchaudio-*.whl', KIT + 'pyext'),
    'cupy': (BOTH, ART + 'cupy-*/{ed}/dist/cupy-*.whl', KIT + 'cupy'),
    'pycuda': (BOTH, ART + 'pycuda-*/{ed}/dist/pycuda-*.whl', KIT + 'pycuda'),
    'onnxruntime': (BOTH, ART + 'ort-*/wheels/{ed}/onnxruntime_gpu-*.whl', KIT + 'ort'),
    'tensorrt': (FULL, 'artifacts/public-edition/tensorrt-python/python/tensorrt-*.whl',
                 'python3 scripts/nvidia-full-trt-oss-jetson.py artifacts/public-edition/tensorrt-python'),
    'opencv': (BOTH, ART + 'opencv5-*/{ed}/install', KIT + 'opencv5'),
    'llama': (BOTH, ART + 'ggmlapps-*/{ed}/llama.cpp/install/opt/llama.cpp/lib/libggml-cuda.so', KIT + 'ggmlapps'),
    'whisper': (BOTH, ART + 'ggmlapps-*/{ed}/whisper.cpp/install/opt/whisper.cpp/lib/libggml-cuda.so', KIT + 'ggmlapps'),
    'jetson-utils': (MODERN, ART + 'jetson-utils-*/{ed}/install/usr/local', KIT + 'jetson-utils'),
    'jetson-inference': (FULL, ART + 'jetson-inference-*/{ed}/install/usr/local', KIT + 'jetson-inference'),
    'samples': (BOTH, ART + 'samples-*/{ed}/tree', KIT + 'samples'),
    'tools': (BOTH, ART + 'build-*/{ed}/bin/jsdk_gl_interop', KIT + 'build'),
    'vpi': (BOTH, ART + 'build-*/vpi1-build/jsdk_vpi1_algos/jsdk_vpi1_algos', KIT + 'build'),
    'vpi2': (BOTH, ART + 'vpi2-*/stage/vpi2', KIT + 'vpi2'),
    'ncurses': (BOTH, ART + 'src/jammy-debs', KIT + 'sources'),
    'libcudla': (FULL, 'artifacts/public-libcudla/libcudla.so.1.0.0',
                 'tools/with-env bash examples/public_libcudla/build.sh artifacts/public-libcudla'),
}
# wheels from PyPI: name -> editions; numpy, sympy and the other wheels of the image itself are not here
PYPI = {'coloredlogs': FULL, 'humanfriendly': FULL, 'flatbuffers': BOTH, 'protobuf': BOTH,
        'fastrlock': BOTH, 'mako': BOTH, 'packaging': BOTH, 'platformdirs': BOTH, 'pytools': BOTH, 'siphash24': BOTH,
        'cuda_bindings': MODERN, 'cuda_core': MODERN, 'cuda_pathfinder': MODERN, 'llvmlite': MODERN, 'numba': MODERN,
        'numba_cuda': MODERN}
PYPI_FROM = {'coloredlogs': WHEELS + 'sdk', 'humanfriendly': WHEELS + 'sdk', 'flatbuffers': WHEELS + 'sdk',
             'protobuf': WHEELS + 'sdk'}

NVCC = '''#!/bin/sh
# Nano Reborn: nvcc on the default PATH. nvcc locates nvcc.profile relative to the path it is started from,
# so this is an exec wrapper rather than a symlink. Default target: NVCC_PREPEND_FLAGS=-arch=sm_53 (see /etc/environment).
exec /usr/local/cuda/bin/nvcc "$@"
'''
VPI_DEMO = '''[Desktop Entry]
Type=Application
Name=VPI 1.2 %s Demo
Comment=VPI on the GPU: %s
Exec=/usr/local/bin/jsdk-vpi1-demo %s
Icon=applications-science
Categories=Development;
Terminal=false
'''
CAFFE = '''/* GNU ld script (Nano Reborn): stock alias of libnvparsers.so */
INPUT(-lnvparsers)
'''
SCRIPT = '''#!/usr/bin/python3
# -*- coding: utf-8 -*-
import re
import sys
from {module} import {first}
if __name__ == '__main__':
    sys.argv[0] = re.sub(r'(-script\\.pyw|\\.exe)?$', '', sys.argv[0])
    sys.exit({call}())
'''
OPENCV414 = ('calib3d', 'core', 'dnn', 'features2d', 'flann', 'gapi', 'highgui', 'imgcodecs', 'imgproc', 'ml', 'objdetect',
             'photo', 'stitching', 'video', 'videoio')


# The FFmpeg libraries of Ubuntu 24.04 by SONAME, and the codec libraries that make them a GPL build
GPL_LIBRARY = re.compile(r'lib(?:avcodec\.so\.60|avformat\.so\.60|avutil\.so\.58|avfilter\.so\.9|avdevice\.so\.60|swscale\.so\.7|'
                         r'swresample\.so\.4|postproc\.so\.\d+|x264\.so\.\d+|x265\.so\.\d+|xvidcore\.so\.\d+)')


def gpl_links(folder):
    """{library: GPL libraries that it is linked to} of the project's own OpenCV build with CUDA. The GPL
    asks for the source of the whole program, which does not exist for NVIDIA's libraries."""
    bad = {}
    for p in sorted(Path(folder).rglob('*.so*')):
        if p.is_symlink() or not p.is_file():
            continue
        out = subprocess.run(['readelf', '-dW', str(p)], capture_output=True, text=True, env=dict(os.environ, LC_ALL='C'), check=True)
        hit = [n for n in re.findall(r'\(NEEDED\)[^\[]*\[([^\]]+)\]', out.stdout) if GPL_LIBRARY.fullmatch(n)]
        if hit:
            bad[p.name] = hit
    return bad


class Payload:
    """path -> ('host', file, mode) | ('data', bytes, mode) | ('link', target, 0o777)"""

    def __init__(self):
        self.files = {}

    def _add(self, path, row):
        if path in self.files:
            raise SystemExit('%s: two inputs bring this file' % path)
        self.files[path] = row

    def host(self, path, src, mode=None):
        src = Path(src)
        self._add(path, ('host', src, mode if mode is not None else 0o755 if src.stat().st_mode & 0o100 else 0o644))

    def data(self, path, data, mode=0o644):
        self._add(path, ('data', data.encode() if isinstance(data, str) else data, mode))

    def link(self, path, target):
        self._add(path, ('link', target, 0o777))

    def tree(self, path, src, skip=None):
        src = Path(src)
        for p in sorted(src.rglob('*')):
            rel = str(p.relative_to(src))
            if (p.is_dir() and not p.is_symlink()) or '__pycache__' in p.parts or (skip and re.search(skip, rel)):
                continue
            if p.is_symlink():
                self.link('%s/%s' % (path, rel), os.readlink(p))
            else:
                self.host('%s/%s' % (path, rel), p)

    def read(self, path):
        kind, val, _ = self.files[path]
        return val if kind == 'data' else Path(val).read_bytes()


def record_row(path, data):
    return '%s,sha256=%s,%d\n' % (path, base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b'=').decode(), len(data))


def add_wheel(pay, wheel):
    """The files of a wheel as pip lays them out in /usr/local."""
    with zipfile.ZipFile(wheel) as z:
        names = [n for n in z.namelist() if not n.endswith('/')]
        info = next(n.rsplit('/', 1)[0] for n in names if re.fullmatch(r'[^/]+\.dist-info/METADATA', n))
        extra = ''
        for n in names:
            data, mode = z.read(n), (z.getinfo(n).external_attr >> 16) & 0o777
            m = re.fullmatch(r'[^/]+\.data/(purelib|platlib|scripts|data)/(.+)', n)
            if n == info + '/RECORD':
                continue
            if not m:
                pay.data(SITE + n, data, 0o755 if mode & 0o100 else 0o644)
            elif m[1] in ('purelib', 'platlib'):
                pay.data(SITE + m[2], data, 0o755 if mode & 0o100 else 0o644)
            else:
                path = '/usr/local/' + ('bin/' if m[1] == 'scripts' else '') + m[2]
                if m[1] == 'scripts':
                    data = re.sub(rb'^#!python[^\n]*', b'#!/usr/bin/python3', data)
                pay.data(path, data, 0o755 if m[1] == 'scripts' or mode & 0o100 else 0o644)
                extra += record_row(os.path.relpath(path, SITE), data)
        ep = configparser.ConfigParser(delimiters=('=',), strict=False)
        ep.optionxform = str
        if info + '/entry_points.txt' in names:
            ep.read_string(z.read(info + '/entry_points.txt').decode())
        for name, target in sorted(ep['console_scripts'].items() if ep.has_section('console_scripts') else ()):
            module, call = re.fullmatch(r'([\w.]+)\s*:\s*([\w.]+)(?:\s*\[.*\])?', target).groups()
            data = SCRIPT.format(module=module, first=call.split('.')[0], call=call).encode()
            pay.data('/usr/local/bin/' + name, data, 0o755)
            extra += record_row(os.path.relpath('/usr/local/bin/' + name, SITE), data)
        pay.data(SITE + info + '/INSTALLER', 'pip\n')
        rows = [r for r in z.read(info + '/RECORD').decode().splitlines()
                if not re.match(r'[^/]+\.data/(scripts|data)/|%s/(RECORD|INSTALLER),' % re.escape(info), r)]
        rows = [re.sub(r'^[^/]+\.data/(?:purelib|platlib)/', '', r) for r in rows]
        pay.data(SITE + info + '/RECORD', '\n'.join(rows) + '\n' + extra + record_row(info + '/INSTALLER', b'pip\n') +
                 info + '/RECORD,,\n')


def find(name, ed):
    eds, pattern, _ = INPUTS[name]
    if ed not in eds:
        return None
    pattern = pattern[ed] if isinstance(pattern, dict) else pattern.format(ed=ed)
    hits = sorted(glob.glob(str(ROOT / pattern)))
    return Path(hits[-1]) if hits else None


def pypi(name):
    hits = sorted(glob.glob(str(ROOT / PYPI_FROM.get(name, ART + 'src/dl') / ('%s-*.whl' % name))))
    return Path(hits[-1]) if hits else None


def inputs(ed, allow):
    """{name: path} of every input of the edition; stops with the commands of the missing ones"""
    got, bad = {}, []
    for name, (eds, _, cmd) in INPUTS.items():
        if ed in eds:
            got[name] = find(name, ed)
            if not got[name] and name not in allow:
                bad.append('%s: %s' % (name, cmd.format(ed=ed)))
    for name, eds in PYPI.items():
        if ed in eds:
            got[name] = pypi(name)
            if not got[name] and name not in allow:
                bad.append('%s: %s' % (name, 'python3 scripts/fetch-python-wheels.py' if name in PYPI_FROM else
                                       KIT + ('numba' if MODERN == eds else 'cupy and pycuda')))
    if bad:
        raise SystemExit('missing inputs, made by:\n  ' + '\n  '.join(bad))
    return got


def own_files(pay, ed, got):
    """The SDK kit's tools and their sources, and what they need."""
    ex, build = ROOT / 'examples/nano_reborn_sdk', None
    for t in ('jsdk-cuda-gdb10', 'jsdk-cuda-memcheck10', 'jsdk-cudagdb10-build', 'jsdk-vpi1-run', 'jsdk-vpi1-demo',
              'jsdk-visionworks-run', 'jsdk-visionworks-samples', 'jnr-r32-run', 'jnr-samples'):
        pay.host('%s/bin/%s' % (KITDIR, t), ex / 'tools' / t, 0o755)
    for n, what in (('stereo', 'depth from a stereo video'), ('remap', 'a video through a changing lens')):
        pay.data('/usr/local/share/applications/jsdk-vpi1-demo-%s.desktop' % n, VPI_DEMO % (n.capitalize(), what, n))
    for t in ('jsdk-vpi1-run', 'jsdk-vpi1-demo', 'jsdk-visionworks-run', 'jsdk-visionworks-samples', 'jnr-samples'):
        pay.link('/usr/local/bin/' + t, '%s/bin/%s' % (KITDIR, t))
    for p in ('cudart-10.2', 'visionworks'):
        pay.host('%s/visionworks-r32/lib/pkgconfig/%s.pc' % (KITDIR, p), ex / 'pkgconfig' / (p + '.pc'), 0o644)
        pay.link('/usr/lib/pkgconfig/%s.pc' % p, '%s/visionworks-r32/lib/pkgconfig/%s.pc' % (KITDIR, p))
    if got['samples']:
        pay.tree(KITDIR + '/src/r32-uapi', got['samples'].parents[1] / 'r32-uapi')
    if got['tools']:
        for t in ('jsdk_cupti_probe', 'jsdk_gl_interop'):
            pay.host('%s/bin/%s' % (KITDIR, t), got['tools'].with_name(t), 0o755)
    for s in ('jsdk_cupti_probe.cu', 'jsdk_vpi1_algos.c', 'jsdk_vpi1_check.c', 'jsdk_vpi1_demo.c', 'lower_ptx_version.c', 'cudagdb10/jsdk_cudagdb10_dbg.cu',
              'cudagdb10/jsdk_matmul10.cu', 'cudagdb10/jsdk_oob10.cu'):
        pay.host('%s/src/%s' % (KITDIR, s), ex / 'src' / s, 0o644)
    shim = ROOT / 'examples/nvidia_full_build/cuda-glibc-shim/bits/math-vector.h'
    pay.host(KITDIR + '/src/cudagdb10/cuda-glibc-shim/bits/math-vector.h', shim, 0o644)
    if got['vpi']:
        build = got['vpi'].parents[1]
        for t in ('jsdk_vpi1_algos', 'jsdk_vpi1_check', 'jsdk_vpi1_demo'):
            pay.host('%s/vpi1-r32/bin/%s' % (KITDIR, t), build / t / t, 0o755)
    if got['vpi2']:
        pay.tree(KITDIR + '/vpi2', got['vpi2'])
        for n in ('vpi.py', 'vpi2.py', '_vpi2'):
            pay.link(SITE + n, '%s/vpi2/python/%s' % (KITDIR, n))
    for m in OPENCV414:
        pay.link('%s/vpi1-opencv/lib/libopencv_%s.so.414' % (KITDIR, m), '/usr/local/lib/libopencv_%s.so.414' % m)
    if got['ncurses']:
        compat = KITDIR + '/cudagdb10-r32/compat/'
        copyright = None
        for lib, (pkg, ver, sha) in sorted(UBUNTU_DEBS.items(), reverse=True):      # libtinfo5 first: it has the copyright file
            deb = got['ncurses'] / ('%s_%s_arm64.deb' % (pkg, ver))
            if L.sha_file(deb) != sha:
                raise SystemExit('%s: differs from the pinned SHA-256' % deb)
            mem = deb_members(deb)
            pay.data(compat + lib, next(v for k, v in mem.items() if k.endswith('/' + lib)))
            copyright = mem.get('usr/share/doc/libtinfo5/copyright', copyright)
            pay.data(compat + 'copyright-' + pkg, copyright)
    return shim


def cuda_root(pay, ed, lock, shim):
    """/usr/local/cuda. CUDA 11.8 needs GCC 11 and a header shim: its folder is the project's own, with links."""
    real = '/usr/local/cuda-' + CUDA[ed]
    pay.data('/usr/local/bin/nvcc', NVCC, 0o755)
    if ed == 'modern':
        pay.link('/usr/local/cuda', 'cuda-' + CUDA[ed])
        return
    front = FRONT % CUDA[ed]
    names = {p['path'] for c in lock['components'] for a in c['archives'] for p in a.get('place', [])} | set(lock['payload_links'])
    names = {p[len(real) + 1:] for p in names | set(pay.files) if p.startswith(real + '/')}
    for n in sorted({n.split('/')[0] for n in names} - {'bin'}):
        pay.link('%s/%s' % (front, n), '%s/%s' % (real, n))
    for n in sorted({n.split('/')[1] for n in names if n.startswith('bin/')} - {'nvcc.profile'}):
        pay.link('%s/bin/%s' % (front, n), '%s/bin/%s' % (real, n))
    pay.data(front + '/bin/nvcc.profile', FRONT_PROFILE)
    pay.data(front + '/README', FRONT_README % {'ver': CUDA[ed], 'real': real})
    pay.host(front + '/glibc-shim/bits/math-vector.h', shim, 0o644)
    for t in ('gcc', 'g++'):
        pay.link('%s/hostcc/%s' % (front, t), '/usr/bin/%s-11' % t)
    pay.link('/usr/local/cuda', front)
    pay.data('/usr/lib/aarch64-linux-gnu/libnvcaffe_parser.so', CAFFE)


def notices(pay, ed, lock):
    """Files with NVIDIA's proprietary notice: links to the installed toolkit, or left out. Returns {path: what was done}."""
    placed = {p['path'] for c in lock['components'] for a in c['archives'] for p in a.get('place', [])}
    inc = '/usr/local/cuda-%s/targets/aarch64-linux/include/' % CUDA[ed]
    rules = [(re.compile(re.escape(SITE) + r), a) for r, a in PAYLOAD_FIX] + [(re.compile(r), a) for r, a in PAYLOAD_FIX_ABS]
    done = {}
    for p in sorted(pay.files):
        if p in placed:
            del pay.files[p]
            done[p] = 'comes from an NVIDIA archive'
            continue
        m, act = next(((m, a) for rx, a in rules if (m := rx.search(p))), (None, None))
        if act == 'link_cuda12' and CUDA[ed].startswith('12.') and inc + m[1] in placed:
            pay.files[p] = ('link', inc + m[1], 0o777)
            done[p] = 'link to the CUDA toolkit'
        elif act in ('drop', 'link_cuda12'):
            del pay.files[p]
            done[p] = 'left out'
        elif act == 'apache':
            data = Path(APACHE).read_bytes()
            pay.files[p] = ('data', data, 0o644)
            info = os.path.dirname(p)
            rec = record_line_fix(pay.read(info + '/RECORD').decode(), os.path.basename(info) + '/LICENSE.txt', data)
            pay.files[info + '/RECORD'] = ('data', rec.encode(), 0o644)
            done[p] = 'licence of the open-source bindings'
        elif act == 'helper_math':
            pay.files[p] = ('data', helper_math_notice(pay.read(p), HELPER_MATH.read_text()), 0o644)
            done[p] = "NVIDIA's BSD notice of the same code"
    return done


def collect(ed, cache, allow=()):
    """(Payload, lock without the payload step, {input: path}, {path: change}) of an edition"""
    got, pay = inputs(ed, allow), Payload()
    for name in list(PYPI) + ['torch', 'torchvision', 'torchaudio', 'cupy', 'pycuda', 'onnxruntime', 'tensorrt']:
        if got.get(name):
            add_wheel(pay, got[name])
    if got['opencv']:
        src = got['opencv'] / CV.lstrip('/')
        if not src.is_dir():
            raise SystemExit('%s: built for another folder than %s; run %sopencv5 again' % (got['opencv'], CV, KIT))
        gpl = gpl_links(src / 'lib')
        if gpl:
            raise SystemExit('%s: linked to GPL libraries: %s; run %sffmpeg and %sopencv5 again' % (got['opencv'], gpl, KIT, KIT))
        pay.tree(CV, src)
        pth = CV + '/share/nano-reborn/00-nano-reborn-opencv-cuda.pth'
        cv2 = sorted((src / 'lib').glob('python3*/*-packages/cv2'))
        if len(cv2) != 1:
            raise SystemExit('%s: %d cv2 folders' % (src, len(cv2)))
        pay.data(pth, '%s/%s\n' % (CV, cv2[0].parent.relative_to(src)))
        pay.link(SITE + '00-nano-reborn-opencv-cuda.pth', pth)
    for name in ('llama', 'whisper'):
        if got[name]:
            pay.host('/opt/%s.cpp/lib/libggml-cuda.so' % name, got[name])
    jetson = got.get('jetson-inference') or got.get('jetson-utils')
    if jetson:
        # the image has the Jetson package folder already, from Jetson.GPIO
        # the image has its own l4t_version.sh in /usr/bin; one in /usr/local/bin would hide it
        pay.tree('/usr/local', jetson, r'dist-packages/Jetson/__init__\.py$|^bin/l4t_version\.sh$')
    if got['samples']:
        pay.tree('/usr/local/cuda-%s/samples' % CUDA[ed], got['samples'])
    c1 = L.load_c1(ed)
    if got.get('libcudla'):
        pay.host('%s/%s/lib/libcudla.so.1.0.0' % (L.SDK_ROOT, ed), got['libcudla'], 0o755)
    pay.data('%s/%s/MANIFEST.json' % (L.SDK_ROOT, ed), json.dumps({'id': c1['id'], 'edition': ed}, indent=1) + '\n')
    shim = own_files(pay, ed, got)
    lock = L.make(ed, cache, own=set(pay.files))
    cuda_root(pay, ed, lock, shim)
    done = notices(pay, ed, lock)
    compile_torch(pay)
    both = set(pay.files) & set(lock['payload_links'])
    if both:
        raise SystemExit('in the tar and in the lock: %s' % sorted(both)[:5])
    return pay, lock, got, done


def compile_torch(pay):
    """Byte code of PyTorch's Python files, so that the first import on the board does not take a minute. It must be made
    by the Python version of the image."""
    if sys.version_info[:2] != (3, 12):
        print('no byte code: this is not Python 3.12', file=sys.stderr)
        return
    for p in sorted(pay.files):
        m = re.fullmatch(re.escape(SITE) + r'((?:torch|functorch|torchgen)/(?:.*/)?)([^/]+)\.py', p)
        if not m:
            continue
        src = pay.read(p)
        try:
            code = compile(src, p, 'exec', dont_inherit=True, optimize=0)
        except SyntaxError:                 # templates that are not Python yet
            continue
        pay.data('%s%s__pycache__/%s.cpython-312.pyc' % (SITE, m[1], m[2]),
                 bytes(_code_to_hash_pyc(code, importlib.util.source_hash(src), False)))


def write_tar(pay, out):
    """Deterministic uncompressed tar with the parent folders, owned by root"""
    dirs = set()
    for p in pay.files:
        while (p := os.path.dirname(p)) != '/':
            dirs.add(p)
    with tarfile.open(out, 'w', format=tarfile.GNU_FORMAT) as tf:
        for p in sorted(dirs) + sorted(pay.files):
            ti = tarfile.TarInfo(p.lstrip('/'))
            ti.mtime, ti.uname, ti.gname = EPOCH, '', ''
            if p in dirs:
                ti.type, ti.mode = tarfile.DIRTYPE, 0o755
                tf.addfile(ti)
                continue
            kind, val, ti.mode = pay.files[p]
            if kind == 'link':
                ti.type, ti.linkname = tarfile.SYMTYPE, val
                tf.addfile(ti)
            elif kind == 'data':
                ti.size = len(val)
                tf.addfile(ti, io.BytesIO(val))
            else:
                ti.size = val.stat().st_size
                with open(val, 'rb') as f:
                    tf.addfile(ti, f)


def with_home_path(tar, home):
    """The files that hold the path of the home folder HOME: a compiler wrote the place of the sources into them."""
    want, out = (str(home).rstrip('/') + '/').encode(), []
    with tarfile.open(tar) as tf:
        for m in tf:
            if m.isfile() and want in tf.extractfile(m).read():
                out.append('/' + m.name)
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('edition', choices=BOTH)
    ap.add_argument('out', nargs='?', type=Path)
    ap.add_argument('--cache', type=Path, default=L.CACHE, help='folder of the NVIDIA archives')
    ap.add_argument('--allow-missing', action='append', default=[], metavar='NAME', help='leave an input out, for tests')
    a = ap.parse_args(argv)
    out = a.out or OUT / a.edition
    out.mkdir(parents=True, exist_ok=True)
    pay, lock, got, done = collect(a.edition, a.cache, a.allow_missing)
    tar = out / (a.edition + '.tar')
    part = tar.with_name(tar.name + '.part')
    write_tar(pay, part)
    bad, _ = public_textscan.judge(public_textscan.scan_tar(part, prefix=''), public_textscan.load_waivers())
    if bad:
        raise SystemExit('files with an NVIDIA proprietary notice:\n  ' + '\n  '.join('%s %s' % (n, h) for n, h, _ in bad[:40]))
    named = with_home_path(part, Path.home())
    if named:
        print('%d files hold the path of your home folder, for example %s. Build in a checkout outside of it before you pass '
              'the result on (docs/BUILD.md, "Folders").' % (len(named), named[0]), file=sys.stderr)
    part.rename(tar)
    lock['activate'].insert(0, {'kind': 'payload_tree', 'tar': TARGET % a.edition, 'sha256': L.sha_file(tar)})
    lock['report']['payload'] = {'files': len(pay.files), 'bytes': tar.stat().st_size, 'changed': done,
                                 'left_out': sorted(n for n, p in got.items() if not p)}
    L.write(lock, out / 'sdk-lock.json')
    print(json.dumps({'tar': str(tar), 'files': len(pay.files), 'bytes': tar.stat().st_size,
                      'left_out': lock['report']['payload']['left_out'], 'files_with_home_path': len(named),
                      'kit_files_not_in_the_sdk': [r['path'] for v in lock['report']['kit_rows']['not_nvidia'].values() for r in v]}, indent=1))


if __name__ == '__main__':
    main()
