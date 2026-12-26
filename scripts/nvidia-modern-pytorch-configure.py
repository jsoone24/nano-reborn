#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Configure PyTorch 2.14.1 for the Modern edition: aarch64, Python 3.12, CUDA 12.9, cuDNN 9.10.2, code for sm_53 only.

  nvidia-modern-pytorch-configure.py native    SRC           host SLEEF generators and protoc
  nvidia-modern-pytorch-configure.py configure SRC BUILD     CMake configure (Ninja); log in BUILD/configure.log

The build runs on x86-64; PyTorch's source is not changed. Its inputs (docs/BUILD.md, "PyTorch"):
  - SRC: PyTorch v2.14.1 with submodules, from nvidia-pytorch-inputs.py source;
  - compilers: the gcc-13 aarch64 cross compiler and sysroot in .local/toolchain;
  - CUDA 12.9 with cuDNN, Python 3.12 and numpy headers and OpenBLAS: the tree of nvidia-pytorch-inputs.py stage modern.
Build with nvidia-modern-pytorch-build.py and assemble the wheel with nvidia-modern-pytorch-wheel.py.
"""
import importlib.util
import json
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def load(name, file):
    s = importlib.util.spec_from_file_location(name, ROOT / 'scripts' / file)
    m = importlib.util.module_from_spec(s)
    s.loader.exec_module(m)
    return m


tc = load('tc', 'nvidia-full-toolchain.py')
mb = load('mb', 'nvidia-modern-pytorch-build.py')
COMMIT = '5c4886908584029761b579af026dcfb627c84070'
STAGE = mb.STAGE
NATIVE = ROOT / 'artifacts/nvidia-modern-pytorch/native-2.14.1'
NOBLE = ROOT / 'output/rootfs/noble-arm64/root'
CUDA = STAGE / 'cuda-12.9'
TGT = CUDA / 'targets/aarch64-linux'
PY = STAGE / 'py/usr'
BLAS = STAGE / 'blas'
OPTIONS = {
    'USE_CUDA': 'ON', 'USE_CUDNN': 'ON', 'USE_FLASH_ATTENTION': 'OFF', 'USE_NCCL': 'OFF', 'USE_DISTRIBUTED': 'OFF',
    'BUILD_TEST': 'OFF', 'USE_ROCM': 'OFF', 'USE_XPU': 'OFF', 'USE_MPS': 'OFF', 'USE_VULKAN': 'OFF',
    'BUILD_PYTHON': 'ON', 'USE_NUMPY': 'ON', 'USE_CUFILE': 'OFF', 'USE_CUSPARSELT': 'OFF', 'USE_CUDSS': 'OFF',
    'USE_KINETO': 'ON', 'CMAKE_BUILD_TYPE': 'Release', 'BLAS': 'OpenBLAS',
}


def wrappers(build, roots):
    """Compiler wrappers with the sysroot and neutral source paths (-ffile-prefix-map) in __FILE__ and debug data."""
    maps = ' '.join(f'-ffile-prefix-map={k}={v}' for k, v in roots.items())
    for name in ('gcc', 'g++'):
        w = build / f'aarch64-linux-gnu-{name}-pm'
        w.write_text('#!/bin/sh\n'
                     f'LD_LIBRARY_PATH="{tc.TOOL}/usr/lib/x86_64-linux-gnu${{LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}}" '
                     f'exec "{tc.TOOL}/usr/bin/aarch64-linux-gnu-{name}" --sysroot="{tc.TOOL}" '
                     f'-idirafter "{PY / "include"}" {maps} "$@"\n')
        w.chmod(0o755)
    return build / 'aarch64-linux-gnu-gcc-pm', build / 'aarch64-linux-gnu-g++-pm'


def configure(src, build):
    src, build = Path(src).resolve(), Path(build).resolve()
    head = subprocess.run(['git', '-C', str(src), 'rev-parse', 'HEAD'], capture_output=True, text=True).stdout.strip()
    if head != COMMIT:
        raise SystemExit(f'{src}: commit {head}, expected {COMMIT}')
    build.mkdir(parents=True, exist_ok=True)
    roots = {str(src): '.', str(build): '/build', str(STAGE): '/stage', str(NATIVE): '/native', str(tc.TOOL): '/toolchain',
             str(NOBLE): '/rootfs'}
    (build / 'prefix-map.json').write_text(json.dumps(roots, indent=1) + '\n')
    cc, cxx = wrappers(build, roots)
    tf = build / 'aarch64-modern-sm53.toolchain.cmake'
    tc.toolchain_file(tf, cc, cxx, CUDA, [tc.TOOL, TGT, CUDA, PY.parent, NOBLE])
    rpl = ' '.join(f'-Wl,-rpath-link,{d}' for d in (TGT / 'lib', BLAS / 'view/lib', BLAS / 'usr/lib/aarch64-linux-gnu'))
    lib = tc.TOOL / 'usr/aarch64-linux-gnu/lib'
    opts = dict(OPTIONS)
    opts.update({
        # pybind11's install rule keeps the prefix of the configure step; the wheel step installs to the same one
        'CMAKE_INSTALL_PREFIX': '/torch',
        'Python_EXECUTABLE': '/usr/bin/python3',
        'Python_INCLUDE_DIR': f'{PY}/include/python3.12',
        'Python_LIBRARY': str(NOBLE / 'usr/lib/aarch64-linux-gnu/libpython3.12.so.1.0'),
        'Python_NumPy_INCLUDE_DIR': f'{PY}/lib/python3/dist-packages/numpy/core/include',
        'CUDA_TOOLKIT_ROOT_DIR': str(CUDA), 'CUDA_NVCC_EXECUTABLE': str(CUDA / 'bin/nvcc'),
        'CUDNN_INCLUDE_DIR': str(TGT / 'include'), 'CUDNN_LIBRARY': str(TGT / 'lib'),
        # libm.so is a linker script with absolute names; ld adds the sysroot only to scripts inside the sysroot
        'LIBM': str(lib / 'libm.so'), 'LIBRT': str(lib / 'librt.a'), 'CUDAToolkit_rt_LIBRARY': str(lib / 'librt.a'),
        'CUDA_cuda_driver_LIBRARY': str(TGT / 'lib/stubs/libcuda.so'),
        'CMAKE_EXE_LINKER_FLAGS': rpl, 'CMAKE_SHARED_LINKER_FLAGS': rpl, 'CMAKE_MODULE_LINKER_FLAGS': rpl,
    })
    for a in json.loads((NATIVE / 'native-tools.json').read_text())['configure_args']:
        k, _, v = a.removeprefix('-D').partition('=')
        opts[k] = v
    cmd = [str(ROOT / 'tools/with-env'), 'cmake', '-S', str(src), '-B', str(build), '-G', 'Ninja',
           f'-DCMAKE_TOOLCHAIN_FILE={tf}'] + [f'-D{k}={v}' for k, v in opts.items()]
    with open(build / 'configure.log', 'w') as log:
        code = subprocess.run(cmd, stdout=log, stderr=subprocess.STDOUT, env=mb.env_for(build, STAGE, 1)).returncode
    text = (build / 'configure.log').read_text(errors='replace')
    ninja = (build / 'build.ninja').read_text(errors='replace') if (build / 'build.ninja').exists() else ''
    res = {'exit_code': code, 'command': cmd, 'commit': head, 'errors': re.findall(r'CMake Error.*?(?:\n\n|\Z)', text, re.S)[:20],
           'device_targets': sorted(set(re.findall(r'compute_\d+,code=\w+', ninja))),
           'cupti': 'Using Kineto with CUPTI support' in text}
    (build / 'configure.json').write_text(json.dumps(res, indent=1) + '\n')
    print(build / 'configure.log', 'exit code', code, res['device_targets'], 'CUPTI', res['cupti'])
    for e in res['errors']:
        print(e)
    return code or int(res['device_targets'] != ['compute_53,code=sm_53'] or not res['cupti'])


if __name__ == '__main__':
    a = sys.argv[1:]
    if len(a) == 2 and a[0] == 'native':
        sys.exit(load('nt', 'nvidia-modern-pytorch-native-tools.py').main(a[1], NATIVE))
    if len(a) == 3 and a[0] == 'configure':
        sys.exit(configure(a[1], a[2]))
    print(__doc__, file=sys.stderr)
    sys.exit(64)
