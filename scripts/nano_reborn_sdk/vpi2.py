"""VPI 2.4.8 for the Nano: our "no PVA" library, the test programs and the Python modules vpi and vpi2 (HOST cross-build).

NVIDIA's libraries (libnvvpi2, cuPVA 2.3) are not touched and not packed: nano-reborn-sdk downloads them on the board after
the user accepts their licences. They need libnvpvaintf.so, NVIDIA's driver for an engine that the Nano does not have;
examples/nano_reborn_sdk/vpi2/vpi2_nopva.c is our own library in its place. SOURCES.md there says where each name comes from.

Output: OUT/stage/vpi2, laid out as /opt/nano-reborn/sdk-kit/vpi2: lib/, bin/, python/, src/, LICENSES/, SOURCES.md
"""
import concurrent.futures
import re
import shutil
import sys
from pathlib import Path

from . import mmapi as M
from . import sources as S
from .common import ART, EX, TC, deb_extract, jobs, run, sha, utc, write_json
from .pyext import pybind11_headers

HERE = EX / 'vpi2'
PATCH = 'vpi3-python-src-3.0.10-for-vpi-2.4.8.patch'
INPUTS = ('vpi2-lib', 'vpi2-dev', 'cupva-2.3', 'vpi3-python-src', 'cudart-dev-11-4', 'cuda-driver-dev-11-4',
          'cuda-nvcc-inc-11-4')
CUDA_INC = 'usr/local/cuda-11.4/targets/aarch64-linux/include'
BINDINGS = 'opt/nvidia/vpi3/src/python'
MODULE = 'vpi.cpython-312-aarch64-linux-gnu.so'
PROGRAMS = ('vpi2_algos', 'vpi2_backends', 'cuda_probe')


def tool(name, *args, cwd=None):
    r = run([TC / 'usr/bin' / ('aarch64-linux-gnu-' + name), f'--sysroot={TC}', *args], env=M.env(), cwd=cwd, timeout=3600)
    if r['exit_code']:
        raise SystemExit('%s failed: %s' % (name, (r['stdout'] + r['stderr'])[-3000:]))


def nopva(dest):
    """The library without build id or paths: the same source gives the same file."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    tool('gcc', '-std=c11', '-Wall', '-Wextra', '-Werror', '-O2', '-fPIC', '-fvisibility=hidden', '-shared', '-s',
         '-Wl,-soname,libnvpvaintf.so', '-Wl,--build-id=none', HERE / 'vpi2_nopva.c', '-o', dest)


def programs(dest, inc, vpi):
    dest.mkdir(parents=True, exist_ok=True)
    for n in PROGRAMS:
        libs = [vpi, '-lm'] if n != 'cuda_probe' else ['-Wno-deprecated-non-prototype', '-ldl']
        tool('gcc', '-std=gnu11', '-Wall', '-Wextra', '-Werror', '-O2', '-s', f'-I{inc}', HERE / (n + '.c'), '-o', dest / n,
             *libs, '-Wl,--build-id=none', '-Wl,--allow-shlib-undefined')
    shutil.copyfile(HERE / 'vpi2_python.py', dest / 'vpi2_python.py')
    (dest / 'vpi2_python.py').chmod(0o755)


def python_module(out, dest, ins, inc, vpi):
    """NVIDIA's BSD-licensed bindings with our patch, one compiler process per file."""
    src, obj, dev = out / 'bindings', out / 'obj', out / 'pydev'
    shutil.copytree(ins['vpi3-python-src'][0] / 'tree' / BINDINGS, src)
    r = run(['patch', '-p1', '--fuzz=0', '-i', HERE / PATCH], cwd=src)
    if r['exit_code']:
        raise SystemExit('%s does not apply: %s' % (PATCH, r['stdout']))
    for rel, data in pybind11_headers().items():
        p = dev / 'include' / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
    deb, rec = S.noble_deb('libpython3.12-dev')
    deb_extract(deb, dev, lambda rel: rel.startswith('usr/include/'))
    listed = re.search(r'pybind11_add_module\(vpi_python MODULE(.*?)\)', (src / 'CMakeLists.txt').read_text(), re.S)[1]
    files = [src / f for f in sorted(set(listed.split()))] + [HERE / 'cuda_min.cpp']
    flags = ['-std=gnu++17', '-O2', '-fPIC', '-fvisibility=hidden', '-DNDEBUG', '-Wno-deprecated-declarations',
             f'-ffile-prefix-map={out}=.', f'-ffile-prefix-map={HERE}=.', f'-I{dev}/include', f'-I{dev}/usr/include/python3.12',
             f'-I{dev}/usr/include', f'-I{inc}', f'-I{ins["cudart-dev-11-4"][0] / "tree" / CUDA_INC}',
             f'-I{ins["cuda-driver-dev-11-4"][0] / "tree" / CUDA_INC}', f'-I{ins["cuda-nvcc-inc-11-4"][0] / "tree" / CUDA_INC}']
    obj.mkdir()
    with concurrent.futures.ThreadPoolExecutor(int(jobs(3))) as pool:
        list(pool.map(lambda f: tool('g++', *flags, '-c', f, '-o', obj / (f.stem + '.o')), files))
    dest.mkdir(parents=True)
    (dest / '_vpi2').mkdir()
    tool('g++', '-shared', '-s', '-Wl,--build-id=none', '-Wl,-z,lazy', '-Wl,--allow-shlib-undefined',
         *[obj / (f.stem + '.o') for f in files], vpi, '-o', dest / '_vpi2' / MODULE)
    for n in ('vpi.py', 'vpi2.py'):
        shutil.copyfile(HERE / n, dest / n)
    return {'python_dev': rec, 'files': len(files)}


def main(argv):
    if sys.version_info < (3, 12):
        raise SystemExit('Python 3.12 or later is needed')
    out = Path(argv[0]).resolve() if argv else ART / f'vpi2-{utc()}'
    out.mkdir(parents=True)
    ins = {n: S.jetson_deb(n) for n in INPUTS}
    st = out / 'stage/vpi2'
    inc = ins['vpi2-dev'][0] / 'tree/opt/nvidia/vpi2/include'
    vpi = ins['vpi2-lib'][0] / 'tree/opt/nvidia/vpi2/lib/aarch64-linux-gnu/libnvvpi.so.2.4.8'
    nopva(st / 'lib/libnvpvaintf.so')
    programs(st / 'bin', inc, vpi)
    rec = python_module(out, st / 'python', ins, inc, vpi)
    (st / 'src').mkdir()
    (st / 'LICENSES').mkdir()
    for p in sorted(HERE.iterdir()):
        if p.suffix in ('.c', '.cpp', '.patch'):
            shutil.copyfile(p, st / 'src' / p.name)
    shutil.copyfile(HERE / 'SOURCES.md', st / 'SOURCES.md')
    for n in ('VPI-Python-bindings.txt', 'pybind11.txt'):
        shutil.copyfile(HERE / 'LICENSES' / n, st / 'LICENSES' / n)
    write_json(out / 'build.json', {'class': 'HOST cross-build (no Nano)', 'inputs': {n: m['sha256'] for n, (_, m) in ins.items()},
                                    'python': rec, 'files': {str(p.relative_to(st)): sha(p) for p in sorted(st.rglob('*')) if p.is_file()}})
    print(st)
    return 0
