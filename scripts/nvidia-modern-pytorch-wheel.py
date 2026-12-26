#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Assemble torch-2.14.1-cp312-cp312-linux_aarch64.whl from the finished Modern cross build.

  nvidia-modern-pytorch-wheel.py SRC BUILD OUT

Does what PyTorch's own build back end (scikit-build-core, [tool.scikit-build.wheel] in pyproject.toml) does, without
running it, because it would configure for the host:
  1. `cmake --install BUILD` into OUT/destdir;
  2. the source packages torch, torchgen and functorch (files git tracks and .gitignore does not name), with the CMake
     install laid over torch/;
  3. drops what `wheel.exclude` in pyproject.toml names;
  4. splits debug data into OUT/debug and sets relative library paths;
  5. writes the metadata and a zip with fixed dates. OUT/wheel.json records the checks.
The wheel holds no NVIDIA library; the checks refuse one.
"""
import base64
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tomllib
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VERSION = '2.14.1'
COMMIT = '5c4886908584029761b579af026dcfb627c84070'
TAG = 'cp312-cp312-linux_aarch64'
EXT = '.cpython-312-aarch64-linux-gnu.so'
TOOL = ROOT / '.local/toolchain'
TOOL_ENV = {'PATH': f'{TOOL}/usr/bin:/usr/bin:/bin', 'LD_LIBRARY_PATH': str(TOOL / 'usr/lib/x86_64-linux-gnu')}
FOREIGN = re.compile(r'lib(cuda|cudart|cublas|cublasLt|cudnn\w*|cufft|curand|cusolver|cusparse|nvrtc|nvJitLink|cupti|openblas|'
                     r'gomp|gfortran)[-.]')


def sha(p):
    with open(p, 'rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def is_elf(p):
    with open(p, 'rb') as f:
        return f.read(4) == b'\x7fELF'


def matcher(patterns):
    """gitignore-style patterns as scikit-build-core applies them: the last pattern that matches decides."""
    rules = []
    for p in patterns:
        keep = p.startswith('!')
        rx, rest = '', p.lstrip('!')
        while rest:
            if rest.startswith('**/'):
                rx, rest = rx + '(?:.*/)?', rest[3:]
            elif rest == '**':
                rx, rest = rx + '.+', ''
            elif rest[0] == '*':
                rx, rest = rx + '[^/]*', rest[1:]
            else:
                rx, rest = rx + re.escape(rest[0]), rest[1:]
        rules.append((re.compile(rx + '(?:/.*)?'), keep))

    def excluded(name):
        out = False
        for rx, keep in rules:
            if rx.fullmatch(name):
                out = not keep
        return out
    return excluded


def source_files(src, packages):
    git = lambda *a, **k: subprocess.run(['git', '-C', str(src), *a], capture_output=True, **k).stdout
    tracked = git('ls-files', '-z', '--', *packages)
    ignored = set(git('ls-files', '-z', '-c', '-i', '--exclude-standard', '--', *packages).split(b'\0'))
    return sorted(os.fsdecode(n) for n in tracked.split(b'\0') if n and n not in ignored)


def metadata(src, project):
    deps = re.search(r'BASE_DEPENDENCIES = \[(.*?)\]', (src / 'tools/metadata/dependencies.py').read_text(), re.S).group(1)
    licences = sorted({p.relative_to(src).as_posix() for g in project['license-files'] for p in src.glob(g) if p.is_file()})
    a = project['authors'][0]
    lines = ['Metadata-Version: 2.4', 'Name: torch', f'Version: {VERSION}', f'Summary: {project["description"]}',
             f'Author-email: {a["name"]} <{a["email"]}>', f'License-Expression: {project["license"]}']
    lines += [f'License-File: {n}' for n in licences]
    lines += [f'Requires-Python: {project["requires-python"]}']
    lines += [f'Requires-Dist: {d}' for d in re.findall(r'"([^"]+)"', deps)]
    lines += ['', f'Local cross build of the v{VERSION} tag (git {COMMIT}) for the Jetson Nano: aarch64,',
              'CUDA 12.9, TORCH_CUDA_ARCH_LIST=5.3, cuDNN 9.10.2, OpenBLAS. Not an official PyTorch wheel.',
              'CUDA, cuDNN and OpenBLAS come from the target system.']
    points = ['[console_scripts]'] + [f'{k} = {v}' for k, v in project['scripts'].items()]
    for group, rows in project['entry-points'].items():
        points += ['', f'[{group}]'] + [f'{k} = {v}' for k, v in rows.items()]
    return '\n'.join(lines) + '\n', '\n'.join(points) + '\n', licences


def runpath(rel):
    if rel.startswith('torch/lib/'):
        return '$ORIGIN'
    if rel.startswith('torch/bin/'):
        return '$ORIGIN/../lib'
    if rel == f'torch/_C{EXT}':
        return '$ORIGIN/lib'
    raise SystemExit(f'unexpected program or library in the wheel: {rel}')


def main(src, build, out):
    src, build, out = Path(src).resolve(), Path(build).resolve(), Path(out).resolve()
    head = subprocess.run(['git', '-C', str(src), 'rev-parse', 'HEAD'], capture_output=True, text=True).stdout.strip()
    if head != COMMIT:
        raise SystemExit(f'{src}: commit {head}, expected {COMMIT}')
    out.mkdir(parents=True)
    conf = tomllib.loads((src / 'pyproject.toml').read_text())
    wheel = conf['tool']['scikit-build']['wheel']
    with open(out / 'install.log', 'w') as log:
        subprocess.run(['cmake', '--install', str(build), '--prefix', '/torch'], check=True, stdout=log,
                       stderr=subprocess.STDOUT, env=dict(os.environ, DESTDIR=str(out / 'destdir')))
    # some install rules name the source tree; DESTDIR puts those files under OUT/destdir/<SRC>
    installed = {}
    for base, prefix in ((out / 'destdir' / str(src).lstrip('/'), ''), (out / 'destdir/torch', 'torch/')):
        installed.update({prefix + p.relative_to(base).as_posix(): p for p in base.rglob('*') if p.is_file()})
    count = sum(p.is_file() for p in (out / 'destdir').rglob('*'))
    stray = [n for n in installed if n.split('/')[0] not in wheel['packages']]
    if stray or count != len(installed):
        raise SystemExit(f'files installed outside the packages: {count - len(installed)} {stray[:5]}')
    files = {n: src / n for n in source_files(src, wheel['packages'])}
    files.update({n: p for n, p in installed.items() if '__pycache__' not in p.parts})
    excluded = matcher(wheel['exclude'])
    root = out / 'root'
    for name, p in sorted(files.items()):
        if excluded(name):
            continue
        # CMake names the module for the host interpreter's rules when it cross-compiles
        dest = root / (f'torch/_C{EXT}' if name == 'torch/_C.so' else name)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(p, dest)
    version = (root / 'torch/version.py').read_text()
    if f"__version__ = '{VERSION}'" not in version or "'12.9'" not in version:
        raise SystemExit('torch/version.py does not name this release:\n' + version)
    elves = sorted(p for p in root.rglob('*') if p.is_file() and is_elf(p))
    lines = []
    (out / 'debug').mkdir()
    for e in elves:
        rel = e.relative_to(root).as_posix()
        subprocess.run(['aarch64-linux-gnu-objcopy', '--only-keep-debug', str(e),
                        str(out / 'debug' / (rel.replace('/', '__') + '.debug'))], check=True, env=TOOL_ENV)
        subprocess.run(['aarch64-linux-gnu-strip', '--strip-debug', str(e)], check=True, env=TOOL_ENV)
        if '(RUNPATH)' in subprocess.run(['readelf', '-d', str(e)], capture_output=True, text=True).stdout:
            lines.append(f'file(RPATH_SET FILE "{e}" NEW_RPATH "{runpath(rel).replace("$", chr(92) + "$")}")')
        else:
            runpath(rel)
    (out / 'rpath.cmake').write_text('\n'.join(lines) + '\n')
    subprocess.run(['cmake', '-P', str(out / 'rpath.cmake')], check=True)
    info = root / f'torch-{VERSION}.dist-info'
    info.mkdir()
    meta, points, licences = metadata(src, conf['project'])
    (info / 'METADATA').write_text(meta)
    (info / 'entry_points.txt').write_text(points)
    (info / 'WHEEL').write_text(f'Wheel-Version: 1.0\nGenerator: {Path(__file__).name}\nRoot-Is-Purelib: false\nTag: {TAG}\n')
    (info / 'top_level.txt').write_text('functorch\ntorch\ntorchgen\n')
    for n in licences:
        (info / 'licenses' / n).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src / n, info / 'licenses' / n)
    order = sorted((p for p in root.rglob('*') if p.is_file()), key=lambda p: (info in p.parents, p.relative_to(root).as_posix()))
    record = info / 'RECORD'
    b64 = lambda p: base64.urlsafe_b64encode(bytes.fromhex(sha(p))).rstrip(b'=').decode()
    record.write_text(''.join(f'{p.relative_to(root).as_posix()},sha256={b64(p)},{p.stat().st_size}\n' for p in order)
                      + f'{record.relative_to(root).as_posix()},,\n')
    whl = out / f'torch-{VERSION}-{TAG}.whl'
    with zipfile.ZipFile(whl, 'w', zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        for p in [*order, record]:
            zi = zipfile.ZipInfo(p.relative_to(root).as_posix(), date_time=(2026, 1, 1, 0, 0, 0))
            zi.compress_type = zipfile.ZIP_DEFLATED
            zi.external_attr = ((0o755 if os.access(p, os.X_OK) else 0o644) | 0o100000) << 16
            z.writestr(zi, p.read_bytes())
    foreign = [p.name for p in order if FOREIGN.match(p.name)]
    home = str(ROOT).encode()
    leaks = [p.relative_to(root).as_posix() for p in order if home in p.read_bytes()]
    rec = {'wheel': whl.name, 'sha256': sha(whl), 'size': whl.stat().st_size, 'files': len(order) + 1,
           'libraries_of_others': foreign, 'files_with_build_paths': leaks}
    (out / 'wheel.json').write_text(json.dumps(rec, indent=1) + '\n')
    print(json.dumps(rec, indent=1))
    return int(bool(foreign or leaks))


if __name__ == '__main__':
    if len(sys.argv) != 4:
        print(__doc__, file=sys.stderr)
        sys.exit(64)
    sys.exit(main(*sys.argv[1:]))
