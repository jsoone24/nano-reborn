#!/usr/bin/env python3
"""PyTorch 2.7.1 for the Full edition: aarch64, Python 3.12, CUDA 11.8, cuDNN 8.6.0, code for sm_53 only.

  nvidia-full-pytorch.py configure SRC BUILD      CMake configure (Ninja)
  nvidia-full-pytorch.py build BUILD PREFIX JOBS  ninja, with limits on disk and memory use; log in PREFIX.log
  nvidia-full-pytorch.py wheel SRC BUILD OUT      install into a scratch directory and assemble the wheel

Use nvidia-full-pytorch-kineto.py, which adds CUPTI to the profiler and calls this file. The build runs on x86-64;
PyTorch's source is not changed. Its inputs (docs/BUILD.md, "PyTorch"):
  - SRC: PyTorch v2.7.1 with submodules, from nvidia-pytorch-inputs.py source;
  - compilers: the gcc-11 aarch64 cross compiler (CUDA 11.8 accepts host GCC up to 11) for C, C++ and nvcc's host
    side, with the Ubuntu 24.04 sysroot; CUDA files see the glibc SVE shim in examples/nvidia_full_build;
  - CUDA: x86-64 nvcc 11.8.89 with targets/aarch64-linux, from nvidia-pytorch-inputs.py stage;
  - Python 3.12 headers, numpy 1.26.4 headers and OpenBLAS 0.3.26: Ubuntu packages, in the same tree;
  - SLEEF's generators and protoc built for the host by nvidia-modern-pytorch-native-tools.py.
Off: flash attention, NCCL, distributed, tests, cuFile, cuSPARSELt and cuDSS.
"""
import base64
import hashlib
import importlib.util
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def load(name, file):
    s = importlib.util.spec_from_file_location(name, ROOT / 'scripts' / file)
    m = importlib.util.module_from_spec(s)
    s.loader.exec_module(m)
    return m


tc = load('tc', 'nvidia-full-toolchain.py')
mb = load('mb', 'nvidia-modern-pytorch-build.py')
STAGE = ROOT / 'artifacts/nvidia-full-bundle/stage-pytorch'
GCC11 = ROOT / 'artifacts/nvidia-full-toolchain/gcc11'
PYSTAGE = STAGE / 'python'
PY = PYSTAGE / 'py/usr'
BLAS = PYSTAGE / 'blas'
TAGS = {'e2d141dbde55c2a4370fac5165b0561b6af4798b': '2.7.1'}
NATIVES = {'2.7.1': ROOT / 'artifacts/nvidia-full-pytorch/native-2.7.1'}
NOBLE = tc.PRIMARY / 'output/rootfs/noble-arm64/root'
CUDA = STAGE / 'cuda-11.8'
TGT = CUDA / 'targets/aarch64-linux'


def use_stage(stage):
    """Select the CUDA tree. The choice is recorded in BUILD/full-stage.txt at configure time and read again by build
    and wheel, so a build never mixes two trees."""
    global STAGE, CUDA, TGT
    STAGE = Path(stage).resolve()
    CUDA = STAGE / 'cuda-11.8'
    TGT = CUDA / 'targets/aarch64-linux'


def stage_for_build(bdir):
    f = Path(bdir) / 'full-stage.txt'
    if f.exists():
        use_stage(f.read_text().strip())


def version_of(src):
    head = subprocess.run(['git', '-C', str(src), 'rev-parse', 'HEAD'], capture_output=True, text=True).stdout.strip()
    if head not in TAGS:
        raise SystemExit(f'unpinned source commit {head}')
    return head, TAGS[head]

OPTIONS = {
    'USE_CUDA': 'ON', 'USE_CUDNN': 'ON', 'USE_FLASH_ATTENTION': 'OFF', 'USE_NCCL': 'OFF',
    'USE_DISTRIBUTED': 'OFF', 'BUILD_TEST': 'OFF', 'USE_ROCM': 'OFF', 'USE_XPU': 'OFF', 'USE_MPS': 'OFF',
    'USE_VULKAN': 'OFF', 'BUILD_PYTHON': 'ON', 'USE_NUMPY': 'ON', 'CMAKE_BUILD_TYPE': 'Release',
    'USE_CUFILE': 'OFF', 'USE_CUSPARSELT': 'OFF', 'USE_CUDSS': 'OFF',
}


def env_for(build, jobs=8):
    return dict(os.environ, TORCH_CUDA_ARCH_LIST='5.3', USE_FLASH_ATTENTION='0', USE_NCCL='0',
                USE_DISTRIBUTED='0', BUILD_TEST='0', MAX_JOBS=str(jobs),
                CUDA_TOOLKIT_ROOT=str(CUDA),            # FindCUDA's cross-build path
                LD=str(tc.TOOL / 'usr/bin/aarch64-linux-gnu-ld'),   # linker script of the sysroot
                OpenBLAS_HOME=str(BLAS / 'view'),
                CCACHE_DIR=str(Path(build).parent / 'ccache'), CCACHE_MAXSIZE='10G')


def roots_for(src, build):
    native = NATIVES[version_of(src)[1]]
    return {str(src): '.', str(build): '/build', str(STAGE): '/stage', str(native): '/native',
            str(tc.TOOL): '/toolchain', str(GCC11): '/gcc11', str(PYSTAGE): '/pystage', str(NOBLE): '/rootfs',
            str(tc.SHIM): '/shim'}


def configure(src, build, reuse=False, stage=None):
    src, build = Path(src).resolve(), Path(build).resolve()
    commit, version = version_of(src)
    if stage:
        use_stage(stage)
    else:
        stage_for_build(build)
    if reuse and (build / 'configure.log').exists():
        # in-place reconfigure: keep every earlier record byte-exact
        n = len(list(build.glob('configure-*.log'))) + 1
        (build / 'configure.log').rename(build / f'configure-{n}.log')
        (build / 'configure.json').rename(build / f'configure-{n}.json')
    build.mkdir(parents=True, exist_ok=reuse)
    (build / 'full-stage.txt').write_text(str(STAGE) + '\n')
    roots = roots_for(src, build)
    (build / 'prefix-map.json').write_text(json.dumps(roots, indent=1) + '\n')
    w = tc.wrappers(build, roots, GCC11, extra=f'-isystem "{tc.SHIM}" -idirafter "{PY / "include"}"')
    tf = build / 'aarch64-full-sm53.toolchain.cmake'
    tc.toolchain_file(tf, w['gcc'], w['g++'], CUDA, [tc.TOOL, TGT, CUDA, PY.parent, NOBLE, STAGE / 'view'])
    opts = dict(OPTIONS)
    rpl = ' '.join(f'-Wl,-rpath-link,{d}' for d in (TGT / 'lib', STAGE / 'view/lib', BLAS / 'view/lib',
                                                      BLAS / 'usr/lib/aarch64-linux-gnu'))
    native = json.loads((NATIVES[version] / 'native-tools.json').read_text())
    opts.update({
        # pybind11's install rule keeps the prefix of the configure step; the wheel step installs to the same one
        'CMAKE_INSTALL_PREFIX': '/torch',
        'Python_EXECUTABLE': '/usr/bin/python3',
        'Python_INCLUDE_DIR': f'{PY}/include/python3.12',
        'Python_LIBRARY': str(NOBLE / 'usr/lib/aarch64-linux-gnu/libpython3.12.so.1.0'),
        'Python_NumPy_INCLUDE_DIR': f'{PY}/lib/python3/dist-packages/numpy/core/include',
        'CUDA_TOOLKIT_ROOT_DIR': str(CUDA), 'CUDA_NVCC_EXECUTABLE': str(CUDA / 'bin/nvcc'),
        'CUDNN_INCLUDE_DIR': str(STAGE / 'view/include'), 'CUDNN_LIBRARY': str(STAGE / 'view/lib'),
        'BLAS': 'OpenBLAS',
        # libm.so is a linker script that names /lib/aarch64-linux-gnu/libm.so.6, and ld adds the sysroot only to
        # scripts inside the sysroot. So take libm, librt and the libcuda stub from the sysroot and the CUDA tree.
        'LIBM': str(tc.TOOL / 'usr/aarch64-linux-gnu/lib/libm.so'),
        'LIBRT': str(tc.TOOL / 'usr/aarch64-linux-gnu/lib/librt.a'),
        'CUDAToolkit_rt_LIBRARY': str(tc.TOOL / 'usr/aarch64-linux-gnu/lib/librt.a'),
        'CUDA_cuda_driver_LIBRARY': str(TGT / 'lib/stubs/libcuda.so'),
        'CMAKE_EXE_LINKER_FLAGS': rpl, 'CMAKE_SHARED_LINKER_FLAGS': rpl, 'CMAKE_MODULE_LINKER_FLAGS': rpl,
    })
    for a in native['configure_args']:
        k, _, v = a.removeprefix('-D').partition('=')
        opts[k] = v
    env = env_for(build)
    cmd = [str(tc.PRIMARY / 'tools/with-env'), 'cmake', '-S', str(src), '-B', str(build), '-G', 'Ninja',
           f'-DCMAKE_TOOLCHAIN_FILE={tf}'] + [f'-D{k}={v}' for k, v in opts.items()]
    with open(build / 'configure.log', 'w') as log:
        p = subprocess.run(cmd, stdout=log, stderr=subprocess.STDOUT, env=env, timeout=5400)
    text = (build / 'configure.log').read_text(errors='replace')
    keys = ['USE_CUDA', 'USE_CUDNN', 'USE_FLASH_ATTENTION', 'USE_MEM_EFF_ATTENTION', 'USE_KINETO', 'USE_MKLDNN',
            'USE_FBGEMM', 'USE_XNNPACK', 'USE_NNPACK', 'USE_OPENMP', 'BLAS', 'USE_CUSPARSELT', 'USE_CUDSS', 'USE_CUFILE',
            'TORCH_CUDA_ARCH_LIST', 'CUDA_VERSION', 'CUDAToolkit_VERSION', 'CUDNN_VERSION', 'CMAKE_CUDA_COMPILER_VERSION',
            'Python_VERSION', 'USE_LAPACK', 'BUILD_FUNCTORCH']
    cache = {}
    if (build / 'CMakeCache.txt').exists():
        for line in (build / 'CMakeCache.txt').read_text(errors='replace').splitlines():
            m = re.match(r'^([A-Za-z0-9_]+):[A-Z]+=(.*)$', line)
            if m and m.group(1) in keys:
                cache[m.group(1)] = m.group(2)
    res = {'exit_code': p.returncode, 'command': cmd, 'source_commit': commit, 'version': version,
           'env': {k: env[k] for k in ('TORCH_CUDA_ARCH_LIST', 'CUDA_TOOLKIT_ROOT', 'LD', 'OpenBLAS_HOME', 'CCACHE_DIR')},
           'errors': re.findall(r'CMake Error.*?(?:\n\n|\Z)', text, re.S)[:20],
           'gencode': sorted(set(re.findall(r'-gencode;?\s*arch=compute_\d+,code=sm_\d+', text)))[:5],
           'summary': text[text.find('******** Summary ********'):][:20000] if '******** Summary' in text else '',
           'cache': cache}
    (build / 'configure.json').write_text(json.dumps(res, indent=1) + '\n')
    print(build / 'configure.json', p.returncode, cache)
    return res


MIN_FREE, MAX_BUILD, MIN_AVAIL = 10 << 30, 40 << 30, 3 << 29


def build(bdir, prefix, jobs, targets=()):
    """Run ninja; stop it when free space < 10 GiB, build + ccache > 40 GiB or MemAvailable < 1.5 GiB."""
    bdir = Path(bdir).resolve()
    stage_for_build(bdir)
    env = env_for(bdir, jobs)
    # '--keep-going' (survey only): ninja -k 0 compiles every edge that does not depend on a failed one,
    # so one run lists every failing translation unit instead of only the first
    keep = '--keep-going' in targets
    targets = [t for t in targets if t != '--keep-going']
    cmd = [str(tc.PRIMARY / 'tools/with-env'), 'ninja', '-C', str(bdir), '-j', str(jobs), '-k', '0' if keep else '1', *targets]
    du = lambda: mb.du(bdir, bdir.parent / 'ccache')
    res = {'command': cmd, 'jobs': jobs, 'targets': list(targets), 'samples': 0, 'peak_tree_rss': 0,
           'min_mem_available': None, 'min_free': None, 'max_build_bytes': du(), 'abort': None}
    if not targets:
        # CMake writes macros.h again after the first code generation, so build c10 first, then replace the host paths
        pre = subprocess.run(cmd + ['c10'], capture_output=True, text=True, env=env)
        Path(f'{prefix}.pre.log').write_text(pre.stdout + pre.stderr)
        res['pre_c10_exit_code'] = pre.returncode
        res['macros_sanitize_before'] = mb.sanitize_macros(bdir)
    log = open(f'{prefix}.log', 'w')
    t0 = time.time()
    p = subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT, env=env, start_new_session=True)
    n = 0
    while p.poll() is None:
        time.sleep(5)
        n += 1
        avail = mb.mem_available()
        st = os.statvfs(bdir)
        free = st.f_bavail * st.f_frsize
        rss = mb.tree_rss(p.pid)
        res['samples'] = n
        res['peak_tree_rss'] = max(res['peak_tree_rss'], rss)
        res['min_mem_available'] = avail if res['min_mem_available'] is None else min(res['min_mem_available'], avail)
        res['min_free'] = free if res['min_free'] is None else min(res['min_free'], free)
        if n % 24 == 0:
            res['max_build_bytes'] = max(res['max_build_bytes'], du())
        reason = (f'free {free} < {MIN_FREE}' if free < MIN_FREE else
                  f'build {res["max_build_bytes"]} > {MAX_BUILD}' if res['max_build_bytes'] > MAX_BUILD else
                  f'MemAvailable {avail} < {MIN_AVAIL}' if avail < MIN_AVAIL else None)
        if reason:
            res['abort'] = reason
            os.killpg(p.pid, signal.SIGTERM)
            try:
                p.wait(60)
            except subprocess.TimeoutExpired:
                os.killpg(p.pid, signal.SIGKILL)
            break
        if n % 12 == 0:
            with open(f'{prefix}.log', 'rb') as fh:
                fh.seek(max(0, fh.seek(0, 2) - 20000))
                prog = re.findall(r'^\[(\d+)/(\d+)\]', fh.read().decode(errors='replace'), re.M)
            if prog:
                res['progress'] = [int(prog[-1][0]), int(prog[-1][1])]
            res['wall_seconds'] = round(time.time() - t0, 1)
            Path(f'{prefix}.json').write_text(json.dumps(res, indent=1) + '\n')
    p.wait()
    log.close()
    res['exit_code'] = p.returncode
    res['wall_seconds'] = round(time.time() - t0, 1)
    res['max_build_bytes'] = max(res['max_build_bytes'], du())
    text = open(f'{prefix}.log', errors='replace').read()
    prog = re.findall(r'^\[(\d+)/(\d+)\]', text, re.M)
    res['progress'] = [int(prog[-1][0]), int(prog[-1][1])] if prog else None
    res['failed'] = re.findall(r'^FAILED: .*$', text, re.M)[:400]
    res['errors'] = sorted(set(re.findall(r'^\S+?:\d+:\d+: error: .*$|^\S+?\(\d+\): error: .*$', text, re.M)))[:400]
    m = re.search(r'^FAILED: .*?(?=^\[\d+/\d+\]|^ninja: build stopped|\Z)', text, re.S | re.M)
    res['first_failure_excerpt'] = m.group(0)[-6000:] if m else None
    roots = json.loads((bdir / 'prefix-map.json').read_text())
    if (bdir / 'caffe2/core/macros.h').exists():
        res['macros_host_paths_after'] = sum((bdir / 'caffe2/core/macros.h').read_text().count(k) for k in roots)
    Path(f'{prefix}.json').write_text(json.dumps(res, indent=1) + '\n')
    print(f'{prefix}.json', res['exit_code'], res['abort'], res['progress'])
    return res


if __name__ == '__main__':
    a = sys.argv[1:]
    if a[:1] == ['configure'] and len(a) >= 3:
        opt = a[3:]
        stage = opt[opt.index('--stage') + 1] if '--stage' in opt else None
        sys.exit(configure(a[1], a[2], reuse='--reuse' in opt, stage=stage)['exit_code'])
    elif a[:1] == ['build'] and len(a) >= 4:
        r = build(a[1], a[2], int(a[3]), a[4:])
        sys.exit(3 if r['abort'] else (1 if r['exit_code'] else 0))
    elif a[:1] == ['wheel'] and len(a) == 4:
        sys.exit(load('fw', 'nvidia-full-pytorch-wheel.py').main(*a[1:]))
    else:
        print(__doc__, file=sys.stderr)
        sys.exit(64)
