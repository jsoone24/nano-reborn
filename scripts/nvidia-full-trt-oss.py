#!/usr/bin/env python3
"""Cross-build the open-source part of TensorRT (OSS) for the Full edition on the build host.

For the Python module of the Full edition use nvidia-full-trt-oss-jetson.py: it runs the `python` step below for TensorRT
8.5.2 with inputs that this tree can fetch. The values below are for TensorRT 8.5.3 and need the inputs in the folders named
at the top of this file.

  nvidia-full-trt-oss.py plugin OUT     libnvinfer_plugin.so.8.5.3 for sm_53 (GPU_ARCHS=53) with
                                        nvcc 11.8 + gcc-11
  nvidia-full-trt-oss.py python OUT     tensorrt.so (cp312, aarch64) from python/ with pybind11 v2.13.6,
                                        then a deterministic tensorrt-8.5.3.1-cp312-none-linux_aarch64 wheel

Inputs (pinned): TensorRT OSS tag 8.5.3 = b0c259a749aab1486ed3b4458e7176555b003497 (shallow, no
submodules; plugins and the bindings need none), pybind11 v2.13.6 = a2e59f0e7065404b44dfe92a28aca47ba1378dc4,
STAGE (CUDA 11.8 cross tree, sbsa TRT/cuDNN libraries and headers), PY (Noble Python 3.12 headers), the gcc-11 cross toolchain. Writes OUT/<step>.json with commands, exit codes and hashes.
"""
import base64
import hashlib
import importlib.util
import json
import os
import re
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / 'artifacts/nvidia-full-src/trt-oss-8.5.3'
SRC_COMMIT = 'b0c259a749aab1486ed3b4458e7176555b003497'
TAG = '8.5.3'
PYBIND = ROOT / 'artifacts/nvidia-full-src/pybind11-v2.13.6'
PYBIND_COMMIT = 'a2e59f0e7065404b44dfe92a28aca47ba1378dc4'
STAGE = ROOT / 'artifacts/nvidia-full-bundle/stage'
GCC11 = ROOT / 'artifacts/nvidia-full-toolchain/gcc11'
PY = ROOT / 'artifacts/nvidia-modern-pytorch-configure/stage/py/usr'

s = importlib.util.spec_from_file_location('tc', ROOT / 'scripts/nvidia-full-toolchain.py')
tc = importlib.util.module_from_spec(s)
s.loader.exec_module(tc)


def sha(p):
    h = hashlib.sha256()
    with open(p, 'rb') as f:
        for b in iter(lambda: f.read(1 << 20), b''):
            h.update(b)
    return h.hexdigest()


def head(repo):
    return subprocess.run(['git', '-C', str(repo), 'rev-parse', 'HEAD'], capture_output=True, text=True,
                          check=True).stdout.strip()


def dyn(p):
    out = subprocess.run(['readelf', '-d', str(p)], capture_output=True, text=True).stdout
    get = lambda tag: [l.split('[')[1].rstrip(']') for l in out.splitlines() if f'({tag})' in l]
    so, rp = get('SONAME'), get('RUNPATH') or get('RPATH')
    return {'soname': so[0] if so else None, 'needed': get('NEEDED'), 'runpath': rp[0] if rp else None}


def setup(build, extra=''):
    if head(SRC) != SRC_COMMIT or head(PYBIND) != PYBIND_COMMIT:
        raise SystemExit('source commit mismatch')
    if build.exists():  # keep every earlier attempt byte-exact
        n = len(list(build.parent.glob(build.name + '-attempt*'))) + 1
        build.rename(build.parent / f'{build.name}-attempt{n}')
    build.mkdir(parents=True)
    roots = {str(SRC): '/src/trt-oss', str(PYBIND): '/src/pybind11', str(build): '/build', str(STAGE): '/stage',
             str(GCC11): '/gcc11', str(tc.TOOL): '/toolchain', str(PY.parent): '/py', str(tc.SHIM): '/shim'}
    w = tc.wrappers(build, roots, GCC11, extra=f'-isystem "{tc.SHIM}" {extra}'.strip())
    cuda = STAGE / 'cuda-11.8'
    tf = build / 'aarch64-full.toolchain.cmake'
    tc.toolchain_file(tf, w['gcc'], w['g++'], cuda, [tc.TOOL, cuda / 'targets/aarch64-linux', STAGE / 'view'])
    (build / 'prefix-map.json').write_text(json.dumps(roots, indent=1) + '\n')
    return tf, cuda


def run(cmd, log, env=None):
    with open(log, 'w') as f:
        p = subprocess.run(cmd, stdout=f, stderr=subprocess.STDOUT, env=env)
    return p.returncode


def plugin(out):
    out = Path(out).resolve()
    build = out / 'plugin'
    tf, cuda = setup(build)
    tgt = cuda / 'targets/aarch64-linux'
    cfg = ['cmake', '-S', str(SRC), '-B', str(build / 'b'), '-G', 'Ninja', f'-DCMAKE_TOOLCHAIN_FILE={tf}',
           '-DCMAKE_BUILD_TYPE=Release', '-DBUILD_PLUGINS=ON', '-DBUILD_PARSERS=OFF', '-DBUILD_SAMPLES=OFF',
           # 8.5.3's api/InferPlugin.cpp includes and registers the stable-diffusion plugins
           # unconditionally (ENABLE_SM75.. are always defined), but plugin/CMakeLists.txt adds those
           # plugin directories only when some GPU_ARCHS >= 70 (GPU_ARCHS=53 alone fails with
           # 'fmhcaPlugin.h: No such file'). 75 is added so the upstream file set builds unmodified;
           # every classic plugin gets sm_53 SASS, the BERT/SD plugins get sm_75 only.
           '-DGPU_ARCHS=53 75', f'-DTRT_LIB_DIR={STAGE / "view/lib"}', f'-DTRT_OUT_DIR={build / "out"}',
           '-DCUDA_VERSION=11.8', '-DCUDNN_VERSION=8.9', f'-DCUDNN_ROOT_DIR={STAGE / "view"}',
           f'-DCUDA_TOOLKIT_ROOT_DIR={tgt}', f'-DCUDA_INCLUDE_DIRS={tgt / "include"}',
           f'-DCMAKE_CUDA_FLAGS=--target-directory aarch64-linux -I{tgt / "include"}',
           # glibc >= 2.34 merged librt into libc; the Debian cross sysroot has only the empty
           # librt.a stub under usr/aarch64-linux-gnu/lib, which CMake's multiarch search misses
           f'-DRT_LIB={tc.TOOL / "usr/aarch64-linux-gnu/lib/librt.a"}']
    rec = {'step': 'plugin', 'source_commit': SRC_COMMIT, 'configure': cfg}
    rec['configure_exit'] = run(cfg, build / 'configure.log')
    if rec['configure_exit'] == 0:
        cmd = ['cmake', '--build', str(build / 'b'), '--target', 'nvinfer_plugin', '-j', os.environ.get('NR_JOBS', '8')]
        rec['build'] = cmd
        rec['build_exit'] = run(cmd, build / 'build.log')
    lib = build / 'out' / 'libnvinfer_plugin.so.8.5.3'
    if lib.exists():
        cu = subprocess.run([str(ROOT / 'artifacts/nvidia-modern-arch-tools/cuobjdump'), '--list-elf', str(lib)],
                            capture_output=True, text=True).stdout
        arches = sorted(set(re.findall(r'\.(sm_\d+)\.cubin', cu)))
        rec['library'] = {'file': lib.name, 'sha256': sha(lib), 'bytes': lib.stat().st_size, **dyn(lib),
                          'cubins': len(re.findall(r'\.cubin', cu)), 'sass_arches': arches,
                          'host_path_strings': host_paths(lib)}
    (out / 'plugin.json').write_text(json.dumps(rec, indent=1) + '\n')
    print(json.dumps({k: v for k, v in rec.items() if k not in ('configure', 'build')}, indent=1))
    return rec


def host_paths(p):
    data = p.read_bytes()
    return {k: data.count(k.encode()) for k in ('/home/', 'nano-reborn', '/tmp/build', 'nvidia-modern-reference')}


def python(out):
    out = Path(out).resolve()
    build = out / 'python'
    # Debian's multiarch pyconfig.h includes <aarch64-linux-gnu/python3.12/pyconfig.h>
    tf, cuda = setup(build, f'-idirafter "{PY / "include"}"')
    tgt = cuda / 'targets/aarch64-linux'
    cfg = ['cmake', '-S', str(SRC / 'python'), '-B', str(build / 'b'), '-G', 'Ninja', f'-DCMAKE_TOOLCHAIN_FILE={tf}',
           '-DCMAKE_BUILD_TYPE=Release', '-DCMAKE_SKIP_RPATH=ON', '-DTARGET=aarch64', '-DPYTHON_MAJOR_VERSION=3', '-DPYTHON_MINOR_VERSION=12',
           f'-DEXT_PATH={build / "ext"}', f'-DPY_INCLUDE={PY / "include/python3.12"}',
           f'-DPY_CONFIG_INCLUDE={PY / "include/aarch64-linux-gnu/python3.12"}',
           f'-DPYBIND11_DIR={PYBIND / "include"}', f'-DONNX_INC_DIR={STAGE / "view/include"}',
           f'-DTENSORRT_ROOT={SRC}', f'-DTENSORRT_BUILD={STAGE / "view/lib"}', f'-DCUDA_INCLUDE_DIRS={tgt / "include"}',
           '-DVERBOSE=1']
    rec = {'step': 'python', 'source_commit': SRC_COMMIT, 'pybind11_commit': PYBIND_COMMIT, 'configure': cfg}
    rec['configure_exit'] = run(cfg, build / 'configure.log')
    if rec['configure_exit'] == 0:
        cmd = ['cmake', '--build', str(build / 'b'), '-j', os.environ.get('NR_JOBS', '8')]
        rec['build'] = cmd
        rec['build_exit'] = run(cmd, build / 'build.log')
    so = build / 'b/tensorrt/tensorrt.so'
    if so.exists():
        rec['module'] = {'sha256': sha(so), 'bytes': so.stat().st_size, **dyn(so), 'host_path_strings': host_paths(so)}
        rec['wheel'] = wheel(build, so)
    (out / 'python.json').write_text(json.dumps(rec, indent=1) + '\n')
    print(json.dumps({k: v for k, v in rec.items() if k not in ('configure', 'build')}, indent=1))
    return rec


def version():
    txt = (SRC / 'include/NvInferVersion.h').read_text()
    get = lambda k: re.search(rf'#define NV_TENSORRT_{k} (\d+)', txt).group(1)
    return f"{get('MAJOR')}.{get('MINOR')}.{get('PATCH')}.{get('BUILD')}", f"{get('MAJOR')}.{get('MINOR')}.{get('PATCH')}"


def wheel(build, so):
    """Deterministic wheel: python/packaging/tensorrt/__init__.py with the version substituted (as
    python/build.sh does) + tensorrt.so; dist-info METADATA/WHEEL/RECORD written here (no setuptools)."""
    ver, majminpatch = version()
    name = f'tensorrt-{ver}-cp312-none-linux_aarch64.whl'
    dist = f'tensorrt-{ver}.dist-info'
    files = {}
    init = (SRC / 'python/packaging/tensorrt/__init__.py').read_text()
    files['tensorrt/__init__.py'] = init.replace('##TENSORRT_VERSION##', ver).replace('##TENSORRT_MAJMINPATCH##', majminpatch).encode()
    files['tensorrt/tensorrt.so'] = so.read_bytes()
    files[f'{dist}/LICENSE.txt'] = (SRC / 'python/packaging/LICENSE.txt').read_bytes()
    files[f'{dist}/METADATA'] = (f'Metadata-Version: 2.1\nName: tensorrt\nVersion: {ver}\n'
                                 f'Summary: TensorRT {TAG} Python bindings (OSS tag {TAG}, cp312 aarch64, Full profile build)\n'
                                 'License: Apache-2.0 (bindings source); TensorRT libraries are proprietary\n'
                                 'Requires-Python: ==3.12.*\n').encode()
    files[f'{dist}/WHEEL'] = b'Wheel-Version: 1.0\nGenerator: nvidia-full-trt-oss\nRoot-Is-Purelib: false\nTag: cp312-none-linux_aarch64\n'
    files[f'{dist}/top_level.txt'] = b'tensorrt\n'
    rec = ''.join(f'{n},sha256={base64.urlsafe_b64encode(hashlib.sha256(d).digest()).rstrip(b"=").decode()},{len(d)}\n'
                  for n, d in files.items()) + f'{dist}/RECORD,,\n'
    files[f'{dist}/RECORD'] = rec.encode()
    dst = build / name
    with zipfile.ZipFile(dst, 'w', zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        for n, d in files.items():
            zi = zipfile.ZipInfo(n, date_time=(2026, 1, 1, 0, 0, 0))
            zi.compress_type = zipfile.ZIP_DEFLATED
            zi.external_attr = (0o755 if n.endswith('.so') else 0o644) << 16
            z.writestr(zi, d)
    return {'file': name, 'sha256': sha(dst), 'bytes': dst.stat().st_size, 'version': ver}


if __name__ == '__main__':
    if len(sys.argv) == 3 and sys.argv[1] in ('plugin', 'python'):
        globals()[sys.argv[1]](sys.argv[2])
    else:
        print(__doc__, file=sys.stderr)
        sys.exit(64)
