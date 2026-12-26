#!/usr/bin/env python3
"""Assemble torch-2.7.1-cp312-cp312-linux_aarch64.whl from the finished Full cross build.

  nvidia-full-pytorch-wheel.py SRC BUILD OUT

Does what the packaging part of v2.7.1's setup.py does, without running it, because it would build for the host:
  1. `cmake --install BUILD` into OUT/destdir (files that go to absolute paths land there too);
  2. every *.py of the packages torch, torchgen and functorch, with the CMake install laid over torch/;
  3. setup.py's package_data patterns;
  4. torch._C from torch/csrc/stub.c, and functorch._C from the CMake functorch.so;
  5. version.py with __version__ = '2.7.1';
  6. debug data split into OUT/debug, relative library paths;
  7. the metadata and a zip with fixed dates. OUT/wheel.json records the checks.
"""
import base64
import glob
import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
s = importlib.util.spec_from_file_location('fp', ROOT / 'scripts/nvidia-full-pytorch.py')
fp = importlib.util.module_from_spec(s)
s.loader.exec_module(fp)
tc = fp.tc
EXT = '.cpython-312-aarch64-linux-gnu.so'
TAG = 'cp312-cp312-linux_aarch64'
TOOLBIN = tc.TOOL / 'usr/bin'
TOOL_ENV = {'PATH': f'{TOOLBIN}:/usr/bin:/bin', 'LD_LIBRARY_PATH': str(tc.TOOL / 'usr/lib/x86_64-linux-gnu')}
PACKAGES = ('torch', 'torchgen', 'functorch')
REQUIRES = ['filelock', 'typing-extensions>=4.10.0', 'setuptools ; python_version >= "3.12"', 'sympy>=1.13.3',
            'networkx', 'jinja2', 'fsspec']


def sha(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def is_elf(p):
    with open(p, 'rb') as f:
        return f.read(4) == b'\x7fELF'


def setup_package_data(src):
    """torch_package_data / torchgen_package_data from the pinned setup.py, evaluated for this build
    (not BUILD_LIBTORCH_WHL, not BUILD_PYTHON_ONLY, USE_KINETO=ON, USE_TENSORPIPE=OFF)."""
    text = (src / 'setup.py').read_text()
    block = text.split('torch_package_data = [', 1)[1].split(']', 1)[0]
    torch = re.findall(r'"([^"]+)"', block)
    torch += ['lib/libtorch_python.so', 'lib/*.so*', 'include/kineto/*.h', 'include/kineto/**/*.h']
    return {'torch': torch, 'torchgen': ['packaged/*', 'packaged/**/*']}


def package_dirs(base, name):
    out, stack = [], [base / name]
    while stack:
        d = stack.pop()
        if (d / '__init__.py').exists():
            out.append(d)
            stack.extend(sorted(x for x in d.iterdir() if x.is_dir() and not x.is_symlink()))
    return out


def main(src, bdir, out):
    src, bdir, out = Path(src).resolve(), Path(bdir).resolve(), Path(out).resolve()
    commit, version = fp.version_of(src)
    fp.stage_for_build(bdir)
    out.mkdir(parents=True, exist_ok=True)
    dest = out / 'destdir'
    if dest.exists():
        shutil.rmtree(dest)
    log = {'steps': []}
    p = subprocess.run(['cmake', '--install', str(bdir), '--prefix', '/torch'], capture_output=True, text=True,
                       env=dict(os.environ, DESTDIR=str(dest)))
    (out / 'install.log').write_text(p.stdout + p.stderr)
    if p.returncode:
        raise SystemExit(f'cmake --install failed: {p.stderr[-2000:]}')
    log['steps'].append('cmake --install into DESTDIR')
    # merged view: SRC packages, CMake install overlaid on torch/, absolute installs mapped back
    merged = out / 'merged'
    if merged.exists():
        shutil.rmtree(merged)
    for pkg in PACKAGES:
        shutil.copytree(src / pkg, merged / pkg, symlinks=False, ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
    shutil.copytree(dest / 'torch', merged / 'torch', dirs_exist_ok=True)
    mirrored = dest / str(src).lstrip('/')
    absolute = sorted(str(x.relative_to(mirrored)) for x in mirrored.rglob('*') if x.is_file()) if mirrored.exists() else []
    log['steps'].append(f'absolute-destination installs under DESTDIR/<src>: {absolute}')
    root = out / 'root'
    if root.exists():
        shutil.rmtree(root)
    root.mkdir()
    picked = set()
    for pkg in PACKAGES:
        for d in package_dirs(merged, pkg):
            for f in d.glob('*.py'):
                picked.add(f.relative_to(merged))
    pdata = setup_package_data(src)
    for pkg, pats in pdata.items():
        for pat in pats:
            for m in glob.glob(pat, root_dir=merged / pkg, recursive=True):
                if (merged / pkg / m).is_file():
                    picked.add(Path(pkg) / m)
    for rel in sorted(picked):
        d = root / rel
        d.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2((merged / rel).resolve(), d)
    log['steps'].append(f'{len(picked)} files selected by setup.py package/package_data rules')
    # torch._C from stub.c (setup.py Extension), functorch._C from the CMake functorch.so
    cc = bdir / 'aarch64-linux-gnu-gcc-11-pm'
    c_out = root / f'torch/_C{EXT}'
    cmd = [str(cc), '-shared', '-fPIC', '-O2', '-Wall', '-Wextra', '-Wno-strict-overflow', '-Wno-unused-parameter',
           '-Wno-missing-field-initializers', '-Wno-unknown-pragmas', '-fno-strict-aliasing',
           f'-I{fp.PY}/include/python3.12', str(src / 'torch/csrc/stub.c'), f'-L{root / "torch/lib"}', '-ltorch_python',
           f'-Wl,-rpath-link,{root / "torch/lib"}', f'-Wl,-rpath-link,{fp.TGT / "lib"}',
           f'-Wl,-rpath-link,{fp.STAGE / "view/lib"}', f'-Wl,-rpath-link,{fp.BLAS / "view/lib"}',
           f'-Wl,-rpath-link,{fp.BLAS / "usr/lib/aarch64-linux-gnu"}', '-Wl,-rpath,$ORIGIN/lib', '-o', str(c_out)]
    p = subprocess.run(cmd, capture_output=True, text=True)
    log['torch_C'] = {'command': [c.replace(str(ROOT), '.') for c in cmd], 'exit_code': p.returncode,
                      'stderr': p.stderr[-2000:]}
    if p.returncode:
        raise SystemExit('torch._C link failed: ' + p.stderr[-2000:])
    fso = [x for x in [mirrored / 'functorch/functorch.so', merged / 'functorch/functorch.so'] if x.exists()]
    if not fso:
        raise SystemExit('functorch.so not found')
    shutil.copy2(fso[0], root / f'functorch/_C{EXT}')
    (root / 'functorch/functorch.so').unlink(missing_ok=True)
    # version.py
    vp = root / 'torch/version.py'
    text = vp.read_text()
    text = re.sub(r"__version__ = '[^']*'", f"__version__ = '{version}'", text)
    vp.write_text(text)
    log['version_py'] = text
    # debug split + RUNPATH
    elves = sorted(p for p in root.rglob('*') if p.is_file() and is_elf(p))
    dbg = out / 'debug'
    if dbg.exists():
        shutil.rmtree(dbg)
    dbg.mkdir()
    for e in elves:
        d = dbg / (e.relative_to(root).as_posix().replace('/', '__') + '.debug')
        subprocess.run([str(TOOLBIN / 'aarch64-linux-gnu-objcopy'), '--only-keep-debug', str(e), str(d)], check=True, env=TOOL_ENV)
        subprocess.run([str(TOOLBIN / 'aarch64-linux-gnu-strip'), '--strip-debug', str(e)], check=True, env=TOOL_ENV)

    def want(rel):
        if rel.startswith('torch/lib/'):
            return '$ORIGIN'
        if rel.startswith('torch/bin/'):
            return '$ORIGIN/../lib'
        if rel == f'torch/_C{EXT}':
            return '$ORIGIN/lib'
        if rel == f'functorch/_C{EXT}':
            return '$ORIGIN/../torch/lib'
        raise SystemExit(f'unexpected ELF location: {rel}')
    lines = []
    for e in elves:
        r = want(e.relative_to(root).as_posix())
        if 'RUNPATH' in subprocess.run(['readelf', '-d', str(e)], capture_output=True, text=True).stdout:
            lines.append(f'file(RPATH_SET FILE "{e}" NEW_RPATH "{r.replace("$", chr(92) + "$")}")')
    (out / 'rpath.cmake').write_text('\n'.join(lines) + '\n')
    subprocess.run(['cmake', '-P', str(out / 'rpath.cmake')], check=True)
    # dist-info
    di = root / f'torch-{version}.dist-info'
    di.mkdir()
    shutil.copy2(src / 'LICENSE', di / 'LICENSE')
    meta = ['Metadata-Version: 2.1', 'Name: torch', f'Version: {version}',
            'Summary: Tensors and Dynamic neural networks in Python with strong GPU acceleration',
            'Home-page: https://pytorch.org/', 'Author: PyTorch Team', 'Author-email: packages@pytorch.org',
            'License: BSD-3-Clause', 'Requires-Python: >=3.9.0']
    meta += [f'Requires-Dist: {d}' for d in REQUIRES]
    meta += ['', f'Local cross build of the v{version} tag (git {commit}) for the Jetson Nano (Full edition):',
             'aarch64, CUDA 11.8, cuDNN 8.6.0, TORCH_CUDA_ARCH_LIST=5.3, OpenBLAS. Not an official PyTorch wheel.',
             'CUDA, cuDNN and OpenBLAS come from the target system.']
    (di / 'METADATA').write_text('\n'.join(meta) + '\n')
    (di / 'WHEEL').write_text(f'Wheel-Version: 1.0\nGenerator: nvidia-full-pytorch-wheel.py\nRoot-Is-Purelib: false\nTag: {TAG}\n')
    (di / 'entry_points.txt').write_text('[console_scripts]\ntorchrun = torch.distributed.run:main\n\n'
                                         '[torchrun.logs_specs]\ndefault = torch.distributed.elastic.multiprocessing:DefaultLogsSpecs\n')
    (di / 'top_level.txt').write_text('functorch\ntorch\ntorchgen\n')
    files = sorted(p for p in root.rglob('*') if p.is_file())
    rec_rel = f'torch-{version}.dist-info/RECORD'
    rec = [f'{p.relative_to(root).as_posix()},sha256={base64.urlsafe_b64encode(hashlib.sha256(p.read_bytes()).digest()).rstrip(b"=").decode()},{p.stat().st_size}'
           for p in files] + [f'{rec_rel},,']
    (root / rec_rel).write_text('\n'.join(rec) + '\n')
    whl = out / f'torch-{version}-{TAG}.whl'
    whl.unlink(missing_ok=True)
    dist = f'torch-{version}.dist-info/'
    ordered = [p for p in files if not p.relative_to(root).as_posix().startswith(dist)]
    ordered += [p for p in files if p.relative_to(root).as_posix().startswith(dist)] + [root / rec_rel]
    with zipfile.ZipFile(whl, 'w', zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        for p in ordered:
            zi = zipfile.ZipInfo(p.relative_to(root).as_posix(), date_time=(2026, 1, 1, 0, 0, 0))
            zi.compress_type = zipfile.ZIP_DEFLATED
            zi.external_attr = ((0o755 if os.access(p, os.X_OK) else 0o644) | 0o100000) << 16
            z.writestr(zi, p.read_bytes())
    # static verification
    v = {'wheel': whl.name, 'sha256': sha(whl), 'bytes': whl.stat().st_size, 'files': len(ordered)}
    with zipfile.ZipFile(whl) as z:
        v['zip_testzip'] = z.testzip()
        names = z.namelist()
    runpaths = {}
    for e in elves:
        d = subprocess.run(['readelf', '-d', str(e)], capture_output=True, text=True).stdout
        m = re.search(r'\((?:RUNPATH|RPATH)\)\s+Library r(?:un)?path: \[([^\]]*)\]', d)
        runpaths[e.relative_to(root).as_posix()] = m.group(1) if m else None
    v['runpaths'] = runpaths
    v['runpaths_ok'] = all(rp in (None, '$ORIGIN', '$ORIGIN/lib', '$ORIGIN/../lib', '$ORIGIN/../torch/lib') for rp in runpaths.values())
    v['device_targets'] = sorted(set(re.findall(r'compute_\d+,code=\w+', (bdir / 'build.ninja').read_text())))
    v['foreign_runtime_libs_in_wheel'] = [n for n in names if re.search(
        r'lib(cuda|cudart|cublas|cudnn|cufft|curand|cusolver|cusparse|nvrtc|cupti|nvinfer|openblas|gomp|gfortran)\b', n.split('/')[-1])]
    stage_hashes = {sha(p) for p in fp.TGT.joinpath('lib').glob('*.so*') if p.is_file() and not p.is_symlink()}
    v['stage_lib_hashes_in_wheel'] = sorted(p.relative_to(root).as_posix() for p in files if p.suffix != '.py' and sha(p) in stage_hashes)
    v['files_with_build_paths'] = [p.relative_to(root).as_posix() for p in files if str(ROOT).encode() in p.read_bytes()]
    v['log'] = log
    (out / 'wheel.json').write_text(json.dumps(v, indent=1) + '\n')
    (out / 'wheel.files.txt').write_text('\n'.join(names) + '\n')
    shutil.rmtree(merged)
    print(whl, v['sha256'])
    bad = [k for k in ('foreign_runtime_libs_in_wheel', 'stage_lib_hashes_in_wheel', 'files_with_build_paths') if v[k]]
    bad += [] if v['runpaths_ok'] else ['runpaths']
    bad += [] if v['device_targets'] == ['compute_53,code=sm_53'] else ['device_targets']
    print('checks failed: ' + ', '.join(bad) if bad else 'checks passed', '(wheel.json)')
    return int(bool(bad))


if __name__ == '__main__':
    if len(sys.argv) != 4:
        print(__doc__, file=sys.stderr)
        sys.exit(64)
    sys.exit(main(*sys.argv[1:]))
