#!/usr/bin/env python3
"""Parts of the cross toolchain of the Full edition: gcc-11 for aarch64 and CMake files for it.

  nvidia-full-toolchain.py gcc11 OUT          extract the hash-pinned Noble gcc-11 aarch64 cross debs into
                                              OUT/gcc11 (CUDA 11.8 nvcc accepts host GCC <= 11)
  nvidia-full-toolchain.py view STAGE         STAGE/view/{include,lib}: Debian alternatives that dpkg-deb -x
                                              does not run (cudnn.h -> cudnn_v8.h, ...) and onnx/NvOnnxParser.h

Library use (import): wrappers(build, roots) writes prefix-mapped gcc-11 compiler wrappers;
toolchain_file(...) writes a CMake cross toolchain for aarch64 + nvcc 11.8.

Toolchain layout: gcc-11 drivers/cc1plus/libstdc++-11 headers from the debs; glibc headers, crt
objects, runtime libraries and binutils are the locked Noble cross sysroot
(.local/toolchain, read only) reached through per-entry symlinks; nothing in it is modified.
"""
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ubuntu_debs

ROOT = Path(__file__).resolve().parents[1]
PRIMARY = ROOT
TOOL = PRIMARY / '.local/toolchain'
SHIM = ROOT / 'examples/nvidia_full_build/cuda-glibc-shim'
GCC11_VERSION = '11.5.0-1ubuntu1~24.04.1cross1'
# sha256 from the signed Noble apt indices (apt-cache show, noble-updates/universe)
GCC11_DEBS = {
    'cpp-11-aarch64-linux-gnu_11.5.0-1ubuntu1~24.04.1cross1_amd64.deb': '364669c01071466ee90083487e51b43d47728f462671ac3e05e995834652d53d',
    'g++-11-aarch64-linux-gnu_11.5.0-1ubuntu1~24.04.1cross1_amd64.deb': 'cfb1b334436072f1957b0cc76048efee4366086cd011ec45d25632cfd4f64c2e',
    'gcc-11-aarch64-linux-gnu-base_11.5.0-1ubuntu1~24.04.1cross1_amd64.deb': 'b92cc19d637c5ff9eacaeab255df36576330eb93931c723540569e6954c0ee19',
    'gcc-11-aarch64-linux-gnu_11.5.0-1ubuntu1~24.04.1cross1_amd64.deb': 'c0047533110158bbc3331c7086cdbd953b95a6b9d979719e2a79e04361e7486f',
    'gcc-11-cross-base_11.5.0-1ubuntu1~24.04.1cross1_all.deb': '4843aadce64c97f5f9c1c64ef71112a75a87397540445d50f52b1cde630142b4',
    'libgcc-11-dev-arm64-cross_11.5.0-1ubuntu1~24.04.1cross1_all.deb': '250af17b2ac608b1ac5b36532116241019b23b9d36ce3e46d54a4978327c5ebe',
    'libstdc++-11-dev-arm64-cross_11.5.0-1ubuntu1~24.04.1cross1_all.deb': 'b4cf2d638d9af11e635b79c30b376c600691f12c6526384f8d6486c1ae37d56e',
}


def sha(p):
    h = hashlib.sha256()
    with open(p, 'rb') as f:
        for b in iter(lambda: f.read(1 << 20), b''):
            h.update(b)
    return h.hexdigest()


def gcc11(out):
    out = Path(out).resolve()
    debs, g = out / 'debs', out / 'gcc11'
    if g.exists():
        raise SystemExit(f'{g} exists')
    missing = [n for n in GCC11_DEBS if not (debs / n).exists()]
    if missing:
        for n in missing:
            ubuntu_debs.fetch('http://archive.ubuntu.com/ubuntu/pool/universe/g/gcc-11-cross/' + n, debs / n, GCC11_DEBS[n])
    for n, h in GCC11_DEBS.items():
        if sha(debs / n) != h:
            raise SystemExit(f'{n}: sha256 mismatch')
        subprocess.run(['dpkg-deb', '-x', str(debs / n), str(g)], check=True)
    tgt = g / 'usr/aarch64-linux-gnu'
    links = []
    for name in ('bin', 'lib'):
        (tgt / name).symlink_to(TOOL / 'usr/aarch64-linux-gnu' / name)
        links.append(name)
    for e in sorted((TOOL / 'usr/aarch64-linux-gnu/include').iterdir()):
        if e.name != 'c++':
            (tgt / 'include' / e.name).symlink_to(e)
            links.append('include/' + e.name)
    rec = {'version': GCC11_VERSION, 'debs': GCC11_DEBS, 'sysroot': str(TOOL), 'linked_from_sysroot': len(links)}
    (out / 'gcc11.json').write_text(json.dumps(rec, indent=1, sort_keys=True) + '\n')
    print(g, len(links), 'sysroot links')
    return rec


def view(stage):
    stage = Path(stage).resolve()
    v = stage / 'view'
    inc, lib = v / 'include', v / 'lib'
    (inc / 'onnx').mkdir(parents=True, exist_ok=True)
    lib.mkdir(parents=True, exist_ok=True)
    sinc = stage / 'sbsa/usr/include/aarch64-linux-gnu'
    slib = stage / 'sbsa/usr/lib/aarch64-linux-gnu'
    made = []
    for h in sorted(sinc.iterdir()):
        name = h.name.replace('_v8.h', '.h') if h.name.startswith('cudnn') else h.name
        (inc / name).symlink_to(h)
        made.append(name)
    (inc / 'onnx/NvOnnxParser.h').symlink_to(sinc / 'NvOnnxParser.h')
    for so in sorted(slib.iterdir()):
        (lib / so.name).symlink_to(so)
    print(v, len(made), 'headers')
    return made


def wrappers(build, roots, gcc11_root, extra=''):
    """aarch64-linux-gnu-{gcc,g++}-11-pm: gcc-11 with the Noble sysroot, binutils library path and
    -ffile-prefix-map for every host root (so __FILE__/debug strings carry neutral names)."""
    g = Path(gcc11_root)
    maps = ' '.join(f'-ffile-prefix-map={k}={v}' for k, v in roots.items())
    out = {}
    for name, real in (('gcc', 'aarch64-linux-gnu-gcc-11'), ('g++', 'aarch64-linux-gnu-g++-11')):
        w = Path(build) / f'aarch64-linux-gnu-{name}-11-pm'
        w.write_text('#!/bin/sh\n'
                     f'LD_LIBRARY_PATH="{TOOL}/usr/lib/x86_64-linux-gnu${{LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}}" '
                     f'exec "{g}/usr/bin/{real}" --sysroot="{TOOL}" {extra} {maps} "$@"\n')
        w.chmod(0o755)
        out[name] = w
    return out


def toolchain_file(path, cc, cxx, cuda, find_roots):
    text = f'''# generated by scripts/nvidia-full-toolchain.py
set(CMAKE_SYSTEM_NAME Linux)
set(CMAKE_SYSTEM_PROCESSOR aarch64)
set(TRT_PLATFORM_ID "aarch64")
set(CMAKE_SYSROOT "{TOOL}")
set(CMAKE_C_COMPILER "{cc}")
set(CMAKE_CXX_COMPILER "{cxx}")
set(CMAKE_CUDA_COMPILER "{cuda}/bin/nvcc")
set(CMAKE_CUDA_HOST_COMPILER "{cxx}")
set(CUDAToolkit_ROOT "{cuda}")
set(CMAKE_FIND_ROOT_PATH {' '.join(f'"{r}"' for r in find_roots)})
set(CMAKE_FIND_ROOT_PATH_MODE_PROGRAM NEVER)
set(CMAKE_FIND_ROOT_PATH_MODE_LIBRARY BOTH)
set(CMAKE_FIND_ROOT_PATH_MODE_INCLUDE BOTH)
set(CMAKE_FIND_ROOT_PATH_MODE_PACKAGE BOTH)
'''
    Path(path).write_text(text)
    return text


if __name__ == '__main__':
    if len(sys.argv) == 3 and sys.argv[1] == 'gcc11':
        gcc11(sys.argv[2])
    elif len(sys.argv) == 3 and sys.argv[1] == 'view':
        view(sys.argv[2])
    else:
        print(__doc__, file=sys.stderr)
        sys.exit(64)
