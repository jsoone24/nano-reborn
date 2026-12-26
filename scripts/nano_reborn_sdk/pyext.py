"""torchvision and torchaudio for each edition's own torch (cross-build on the build host; QEMU runs the upstream setup.py).

Why from source: the editions' torch builds are not PyPI's.  Full torch 2.7.1 was built with _GLIBCXX_USE_CXX11_ABI=0
(PyPI aarch64 2.7.x wheels use the CXX11 ABI) and both editions need CUDA kernels for sm_53, while PyPI's aarch64
torchvision/torchaudio wheels are CPU-only.  So each package is built against the edition's own torch wheel (from
scripts/nvidia-pytorch-inputs.py wheelhouse) with the edition's nvcc and host compiler.

How: the upstream build runs unchanged.  The Noble arm64 python3.12 of the base rootfs runs setup.py under
qemu-aarch64 user mode and imports the edition torch; every program setup.py spawns (the compiler wrappers, nvcc,
ninja, cmake) is a host x86-64 executable, which the host kernel runs natively.  The wrappers call the aarch64
cross compilers (Full: g++-11 + the glibc SVE shim, as the Full edition's nvcc does; Modern: g++-13) with --sysroot,
replace the guest's /usr/include/python3.12 with the Noble arm64 python3.12 headers, and carry -ffile-prefix-map.
nvcc is the edition toolkit tree of build.py (x86 front end, aarch64 targets, library headers);
TORCH_CUDA_ARCH_LIST=5.3 gives sm_53 SASS only.  torchaudio 2.7.1's CMake build gets a cross toolchain file through a
`cmake` wrapper.
"""
import json
import os
import re
import shutil
import stat
import subprocess
import tarfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

from . import build as B
from . import sources as S
from .common import ART, GCC11, PR, QEMU, REF, ROOT, SRC, SVE_SHIM, TC, deb_extract, fetch, gfx_bundle, jobs, load_json, run, sha, utc, write_json

BASE_ROOT = PR / 'output/rootfs/noble-arm64/root'
# SRC/edition-wheels/<name>, written by scripts/nvidia-pytorch-inputs.py wheelhouse
WHEEL_CACHE = {'full': 'full-f6k', 'modern': 'modern'}
# file name, and a sha256 only where one fixed wheel is wanted: a rebuilt torch has another hash, and requirements.lock
# holds the hash of the wheel in use
TORCH = {'full': ('torch-2.7.1-cp312-cp312-linux_aarch64.whl', None),
         'modern': ('torch-2.14.1-cp312-cp312-linux_aarch64.whl', None)}
SOURCES = {  # github.com/pytorch/<repo> tag archives, sha256 pinned at first download
    'vision-v0.22.1': ('vision', 'v0.22.1', 'fa1b0a58e13c08329bcff8d52607b4e25944fd074c01dee1b501c8158fadcdec', '59a3e1f9f78c'),
    'vision-v0.29.1': ('vision', 'v0.29.1', '0a14655bd32095148d93fa595f93aba45dda0d13b25cc7fe86a041340e4a4862', '1f1a920d685d'),
    'audio-v2.7.1': ('audio', 'v2.7.1', 'fc8159476d1b3b5978d5e66746fc34be168170800ff4c5e356433d8c9c57cbea', '95c61b4168fc'),
    'audio-v2.11.0': ('audio', 'v2.11.0', '599ec24e7e1eef476ef21f0178e33da00e2434f930ba42e9cc20bf4002220486', '34c52a67e894'),
}
PLAN = {   # edition -> package -> (source, env)
    'full': {'torchvision': ('vision-v0.22.1', {'FORCE_CUDA': '1', 'TORCHVISION_USE_NVJPEG': '0', 'TORCHVISION_USE_VIDEO_CODEC': '0',
                                                'TORCHVISION_USE_FFMPEG': '0'}),
             'torchaudio': ('audio-v2.7.1', {'USE_CUDA': '1', 'BUILD_SOX': '0', 'USE_FFMPEG': '0', 'BUILD_CUDA_CTC_DECODER': '1'})},
    'modern': {'torchvision': ('vision-v0.29.1', {'FORCE_CUDA': '1', 'TORCHVISION_USE_NVJPEG': '0', 'TORCHVISION_USE_VIDEO_CODEC': '0',
                                                  'TORCHVISION_USE_FFMPEG': '0'}),
               # NDEBUG: assert() in GPU code would put the path of its source file on this computer into the library
               'torchaudio': ('audio-v2.11.0', {'USE_CUDA': '1', 'BUILD_CUDA_CTC_DECODER': '1', 'NVCC_APPEND_FLAGS': '-DNDEBUG'})},
}
DEV_DEBS = ['libpython3.12-dev', 'python3.12-dev', 'libpng-dev', 'libjpeg-turbo8-dev', 'libjpeg8-dev', 'libwebp-dev',
            'libsharpyuv-dev', 'zlib1g-dev', 'libpng16-16t64', 'libjpeg-turbo8', 'libjpeg8', 'libwebp7', 'libwebpdemux2',
            'libwebpmux3', 'libsharpyuv0', 'zlib1g']
QEMU_LIBS = ['libopenblas0-pthread', 'libgfortran5']     # libraries our torch links that the base rootfs lacks
# torch's own headers include pybind11; torch 2.7.1 vendors pybind11 v2.13.6 (its third_party/pybind11). A Full wheel
# without torch/include/pybind11 gets these headers for the build here. cppext.py checks the wheel as it is.
FULL_PYBIND11 = ('https://files.pythonhosted.org/packages/13/2f/0f24b288e2ce56f51c920137620b4434a38fd80583dbbe24fc2a1656c388/pybind11-2.13.6-py3-none-any.whl',
                 '237c41e29157b962835d356b370ededd57594a26d5894a795960f0047cb5caf5', 243282)
# build-only: the upstream setup.py files still import pkg_resources, which setuptools >= 81 (the edition's 84.0.0)
# no longer has; the build runs with this setuptools ahead of the edition site (never shipped)
BUILD_SETUPTOOLS = ('https://files.pythonhosted.org/packages/69/8a/b9dc7678803429e4a3bc9ba462fa3dd9066824d3c607490235c6a796be5a/setuptools-75.8.0-py3-none-any.whl',
                    'e3982f444617239225d675215d51f6ba05f845d4eec313da4418fdbb56fb27e3', 1228782)


def source_tree(key, dest):
    repo, tag, h, commit = SOURCES[key]
    arc = fetch(f'https://github.com/pytorch/{repo}/archive/refs/tags/{tag}.tar.gz', SRC / 'dl' / f'{repo}-{tag}.tar.gz', h)
    shutil.rmtree(dest, ignore_errors=True)
    dest.mkdir(parents=True)
    with tarfile.open(arc) as t:
        t.extractall(dest, filter='data')
    top = next(dest.iterdir())
    return top, {'repo': repo, 'tag': tag, 'sha256': h, 'commit_prefix': commit}


def pybind11_headers():
    """{'pybind11/<header>': bytes} of the pybind11 release the Full torch 2.7.1 vendors (2.13.6), from its PyPI wheel."""
    url, h, n = FULL_PYBIND11
    with zipfile.ZipFile(fetch(url, SRC / 'dl' / Path(url).name, h, n)) as z:
        return {m[len('pybind11/include/'):]: z.read(m) for m in sorted(z.namelist())
                if m.startswith('pybind11/include/pybind11/') and not m.endswith('/')}


def edition_wheels(ed, out, pybind11=True):
    """The edition's wheel set (torch and what it needs), each wheel checked against requirements.lock."""
    d = SRC / 'edition-wheels' / WHEEL_CACHE[ed]
    req = (d / 'requirements.lock').read_text() if (d / 'requirements.lock').exists() else ''
    if not req:
        raise SystemExit(f'{d}/requirements.lock is missing; make the wheel set first:\n'
                         f'  python3 scripts/nvidia-pytorch-inputs.py wheelhouse {ed} PATH/{TORCH[ed][0]}')
    pins = dict(re.findall(r'--hash=sha256:([0-9a-f]{64})\s+#\s+(\S+\.whl)', req))
    pins = {v: k for k, v in pins.items()}
    wheels = {}
    for w in sorted(d.glob('*.whl')):
        if 'tensorrt' in w.name:
            continue
        if pins.get(w.name) != sha(w):
            raise SystemExit(f'{w.name}: not the edition wheelhouse pin')
        wheels[w.name] = pins[w.name]
    if TORCH[ed][1] and wheels.get(TORCH[ed][0]) != TORCH[ed][1]:
        raise SystemExit(f'{TORCH[ed][0]}: {wheels.get(TORCH[ed][0])} is not the pinned edition torch {TORCH[ed][1]}')
    site = out / 'site'
    shutil.rmtree(site, ignore_errors=True)
    for w in sorted(d.glob('*.whl')):
        if 'tensorrt' not in w.name and 'setuptools' not in w.name:
            zipfile.ZipFile(w).extractall(site)
    url, h, n = BUILD_SETUPTOOLS
    zipfile.ZipFile(fetch(url, SRC / 'dl' / Path(url).name, h, n)).extractall(site)
    if ed == 'full' and pybind11 and not (site / 'torch/include/pybind11').exists():
        for rel, data in pybind11_headers().items():
            t = site / 'torch/include' / rel
            t.parent.mkdir(parents=True, exist_ok=True)
            t.write_bytes(data)
    return site, wheels


def dev_root(out):
    r = out / 'devroot'
    shutil.rmtree(r, ignore_errors=True)
    rec = []
    for pkg in DEV_DEBS:
        deb, e = S.noble_deb(pkg)
        deb_extract(deb, r, lambda rel: rel.startswith(('usr/include/', 'usr/lib/aarch64-linux-gnu/', 'usr/bin/libpng')))
        rec.append({k: e[k] for k in ('package', 'version', 'sha256')})
    q = out / 'qemu-libs'
    shutil.rmtree(q, ignore_errors=True)
    for pkg in QEMU_LIBS:
        deb, e = S.noble_deb(pkg)
        deb_extract(deb, q)
        rec.append({'package': pkg, 'deb': deb.name, 'sha256': e['sha256'], 'use': 'qemu import only'})
    return r, q, rec


WRAP = '''#!/bin/sh
# generated by scripts/nano_reborn_sdk/pyext.py: guest paths -> cross paths, then the aarch64 cross compiler
# (the guest python include dir may arrive as /usr/include/python3.12 or under the qemu base root, -I or -isystem form)
LD_LIBRARY_PATH="{tc}/usr/lib/x86_64-linux-gnu"; export LD_LIBRARY_PATH
case "$*" in -v|--version|-dumpversion|-dumpfullversion|-dumpmachine) exec "{real}" "$@" ;; esac
n=$#
while [ "$n" -gt 0 ]; do
  a=$1; shift; n=$((n - 1))
  case "$a" in
    -I/usr/include/python3.12) a="-I{pyinc}" ;;
    /usr/include/python3.12|{base}/usr/include/python3.12) a="{pyinc}" ;;
    -I{base}/usr/include/python3.12) a="-I{pyinc}" ;;
    /usr/include/python3.12/*) a="{pyinc}/${{a#/usr/include/python3.12/}}" ;;
  esac
  set -- "$@" "$a"
done
LD_LIBRARY_PATH="{tc}/usr/lib/x86_64-linux-gnu"; export LD_LIBRARY_PATH
exec "{real}" --sysroot="{tc}" {extra} "$@"
'''


def wrappers(ed, out, devroot, top):
    w = out / 'bin'
    shutil.rmtree(w, ignore_errors=True)
    w.mkdir(parents=True)
    pyinc = devroot / 'usr/include/python3.12'
    gxx = GCC11 / 'aarch64-linux-gnu-g++-11' if ed == 'full' else TC / 'usr/bin/aarch64-linux-gnu-g++'
    gcc = GCC11 / 'aarch64-linux-gnu-gcc-11' if ed == 'full' else TC / 'usr/bin/aarch64-linux-gnu-gcc'
    # the last matching map wins; the compiler folders map to nothing, so their headers read /usr/...
    maps = (f'-ffile-prefix-map={ROOT}=/nano-reborn -ffile-prefix-map={TC}= -ffile-prefix-map={GCC11.parents[1]}= '
            f'-ffile-prefix-map={out}=/nano-reborn-sdk-pyext -ffile-prefix-map={top}=/usr/local/cuda')
    inc = f'-idirafter {devroot}/usr/include -idirafter {devroot}/usr/include/aarch64-linux-gnu'
    if ed == 'full':
        inc = f'-isystem {SVE_SHIM} ' + inc
    # link-time only (ignored by -c compiles): torch's own NEEDED libraries (c1 math, OpenBLAS) are run-time
    # dependencies of torch, not of the extension; the linker need not resolve them
    lnk = (f'-L{devroot}/usr/lib/aarch64-linux-gnu -Wl,-rpath-link,{top}/c1-link -Wl,-rpath-link,{devroot}/usr/lib/aarch64-linux-gnu '
           f'-Wl,--allow-shlib-undefined -Wl,--build-id=none')
    for name, real, extra in (('cc', gcc, f'{inc} {maps} {lnk}'), ('cxx', gxx, f'{inc} {maps} {lnk}'),
                              ('ldshared', gxx, f'-shared {lnk}'), ('ldcc', gcc, f'-shared {lnk}')):
        p = w / name
        p.write_text(WRAP.format(pyinc=pyinc, real=real, tc=TC, extra=extra, base=BASE_ROOT))
        p.chmod(0o755)
    # libpng-config for torchvision (prints the cross paths)
    (w / 'libpng-config').write_text(f'#!/bin/sh\ncase "$1" in --version) echo 1.6.43 ;; --I_opts) echo -I{devroot}/usr/include/libpng16 ;; '
                                     f'--libdir) echo {devroot}/usr/lib/aarch64-linux-gnu ;; esac\n')
    (w / 'libpng-config').chmod(0o755)
    # cmake wrapper: add the cross toolchain file to configure runs (torchaudio 2.7.1)
    tcf = out / 'aarch64.toolchain.cmake'
    tcf.write_text(f'''set(CMAKE_SYSTEM_NAME Linux)
set(CMAKE_SYSTEM_PROCESSOR aarch64)
set(CMAKE_C_COMPILER "{w}/cc")
set(CMAKE_CXX_COMPILER "{w}/cxx")
set(CMAKE_CUDA_COMPILER "{top}/bin/nvcc")
set(CMAKE_CUDA_HOST_COMPILER "{w}/cxx")
set(CMAKE_CUDA_FLAGS_INIT "-target-dir aarch64-linux{' -I' + str(SVE_SHIM) if ed == 'full' else ''}")
set(CUDAToolkit_ROOT "{top}")
set(CUDA_TOOLKIT_ROOT_DIR "{top}")
set(CMAKE_FIND_ROOT_PATH "{TC}" "{top}/targets/aarch64-linux" "{top}" "{devroot}" "{out}/site")
set(CMAKE_FIND_ROOT_PATH_MODE_PROGRAM NEVER)
set(CMAKE_FIND_ROOT_PATH_MODE_LIBRARY BOTH)
set(CMAKE_FIND_ROOT_PATH_MODE_INCLUDE BOTH)
set(CMAKE_FIND_ROOT_PATH_MODE_PACKAGE BOTH)
set(CMAKE_SHARED_LINKER_FLAGS_INIT "{lnk}")
''')
    (w / 'cmake').write_text(f'#!/bin/sh\ncase "$1" in --build|--install|-E|--version) exec /usr/bin/cmake "$@" ;; esac\n'
                             f'exec /usr/bin/cmake -DCMAKE_TOOLCHAIN_FILE={tcf} "$@"\n')
    (w / 'cmake').chmod(0o755)
    return w


def qemu_setup(ed, out, srcdir, site, qlibs, top, wbin, env_extra, cmd):
    lp = ':'.join(str(p) for p in [site / 'torch/lib', *B.EDITIONS[ed]['stage_libs'], gfx_bundle('bundle-h9') / 'lib',
                                   qlibs / 'usr/lib/aarch64-linux-gnu/openblas-pthread', qlibs / 'usr/lib/aarch64-linux-gnu',
                                   BASE_ROOT / 'usr/lib/aarch64-linux-gnu'])
    env = {'PATH': f'{wbin}:{top}/bin:/usr/bin:/bin', 'HOME': str(out / 'home'), 'LANG': 'C.UTF-8',
           'PYTHONDONTWRITEBYTECODE': '1', 'CUDA_HOME': str(top), 'CUDA_PATH': str(top),
           'CC': str(wbin / 'cc'), 'CXX': str(wbin / 'cxx'), 'LDSHARED': f"{wbin / 'cc'} -shared", 'LDCXXSHARED': f"{wbin / 'cxx'} -shared",
           'TORCH_CUDA_ARCH_LIST': '5.3', 'MAX_JOBS': jobs(10), 'SOURCE_DATE_EPOCH': '1760313600',
           'NVCC_PREPEND_FLAGS': '-target-dir aarch64-linux' + (f' -I{SVE_SHIM}' if ed == 'full' else ''),
           'CMAKE_BUILD_PARALLEL_LEVEL': '10', 'BUILD_VERSION': None, **env_extra}
    env = {k: v for k, v in env.items() if v is not None}
    (out / 'home').mkdir(exist_ok=True)
    ld = BASE_ROOT / 'usr/lib/ld-linux-aarch64.so.1'
    # site.addsitedir processes the wheel site's .pth files (setuptools' distutils shim: Python 3.12 has no distutils)
    boot = ('import sys, site, runpy; site.addsitedir(sys.argv[1]); import setuptools; '
            'sys.argv = sys.argv[2:]; runpy.run_path(sys.argv[0], run_name="__main__")')
    return run([QEMU, '-L', BASE_ROOT, ld, '--library-path', lp, BASE_ROOT / 'usr/bin/python3.12', '-c', boot, site, *cmd],
               cwd=srcdir, env=env, timeout=4 * 3600)


def check_wheel(whl, ed):
    """aarch64 ELF objects, sm_53 SASS only, no PTX, NEEDED torch/c1 names; normalise nvcc temp names in place."""
    rec = {'wheel': whl.name, 'objects': {}}
    tmp = whl.parent / (whl.stem + '.x')
    shutil.rmtree(tmp, ignore_errors=True)
    zipfile.ZipFile(whl).extractall(tmp)
    for p in sorted(tmp.rglob('*.so*')):
        if p.is_symlink() or not p.is_file():
            continue
        n = B.normalise(p)
        info = B.elf_info(p)
        info['tmpxft_normalised'] = n
        rec['objects'][p.relative_to(tmp).as_posix()] = info
    shutil.rmtree(tmp)
    return rec


DEFORM_KERNELS = ('deformable_im2col_kernel', 'deformable_col2im_kernel', 'deformable_col2im_coord_kernel')


def patch_deform_launch_bounds(top):
    """torchvision deform_conv2d on sm_53.

    The kernels launch 512 threads per block (GET_THREADS). The 64-bit-index test `num_kernels > (1 << 31)` compares
    with an int that overflows to INT_MIN, so the int64_t variants always run.  A launch fails when a kernel
    needs more registers than a block of that size can have (CUDA C++ Programming Guide). __launch_bounds__(512)
    makes ptxas fit each kernel to that launch (it spills instead of failing); other GPUs are unaffected in behaviour.
    """
    f = top / 'torchvision/csrc/ops/cuda/deform_conv2d_kernel.cu'
    t = f.read_text()
    before = sha(f)
    n = 0
    for k in DEFORM_KERNELS:
        old = f'__global__ void {k}('
        if t.count(old) != 1:
            raise SystemExit(f'deform patch anchor {k}')
        t = t.replace(old, f'__global__ void __launch_bounds__(512) {k}(')
        n += 1
    f.write_text(t)
    return {'file': 'torchvision/csrc/ops/cuda/deform_conv2d_kernel.cu', 'kernels': n, 'before_sha256': before,
            'after_sha256': sha(f), 'change': '__launch_bounds__(512) on ' + ', '.join(DEFORM_KERNELS)}


def build_one(ed, pkg, out):
    src_key, env_extra = PLAN[ed][pkg]
    work = out / ed / pkg
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)
    top, tk = B.assemble_toolkit(ed, work)
    B.deterministic_nvvm(top)          # reproducible CUDA module ids (no process id in anonymous-namespace symbols)
    dev = B.install_dev(ed, top)
    site, wheels = edition_wheels(ed, work)
    devroot, qlibs, debs = dev_root(work)
    wbin = wrappers(ed, work, devroot, top)
    srcdir, srec = source_tree(src_key, work / 'src')
    if pkg == 'torchvision':
        srec['patch'] = patch_deform_launch_bounds(srcdir)
    env_extra = dict(env_extra)
    env_extra['JSDK_MODID_ROOT'] = str(srcdir)
    # the tarball is extracted inside this repository's worktree: without a ceiling, upstream setup.py's
    # `git rev-parse HEAD` reports this repository's commit as the package's git_version
    env_extra['GIT_CEILING_DIRECTORIES'] = str(work)
    if pkg == 'torchvision':
        env_extra['TORCHVISION_INCLUDE'] = f'{devroot}/usr/include:{devroot}/usr/include/aarch64-linux-gnu'
        env_extra['TORCHVISION_LIBRARY'] = f'{devroot}/usr/lib/aarch64-linux-gnu'
    env_extra['BUILD_VERSION'] = SOURCES[src_key][1].lstrip('v')
    dist = work / 'dist'
    r = qemu_setup(ed, work, srcdir, site, qlibs, top, wbin, env_extra, ['setup.py', 'bdist_wheel', '-d', str(dist)])
    (work / 'setup.log').write_text(r['stdout'] + '\n--- stderr\n' + r['stderr'])
    whls = sorted(dist.glob('*.whl')) if dist.exists() else []
    rec = {'edition': ed, 'package': pkg, 'source': srec, 'env': env_extra, 'exit_code': r['exit_code'],
           'torch_wheel': TORCH[ed][0], 'edition_wheels': wheels, 'dev_debs': debs,
           'toolkit': {k: tk[k] for k in ('redist_manifest', 'nvcc_version')}, 'log': str(work / 'setup.log')}
    if r['exit_code'] or not whls:
        rec['log_tail'] = (r['stdout'] + r['stderr'])[-4000:]
        return rec
    rec['wheel'] = check_wheel(whls[0], ed)
    rec['wheel_path'] = str(whls[0])
    return rec


def main(argv):
    out = Path(argv[0]).resolve() if argv else ART / f'pyext-{utc()}'
    which = argv[1:] or ['full:torchvision', 'full:torchaudio', 'modern:torchvision', 'modern:torchaudio']
    out.mkdir(parents=True, exist_ok=True)
    res = {}
    for item in which:
        ed, pkg = item.split(':')
        res[item] = build_one(ed, pkg, out)
        print(item, res[item]['exit_code'], res[item].get('wheel', {}).get('wheel'), flush=True)
        write_json(out / 'pyext.json', res)
    return 0 if all(v['exit_code'] == 0 and v.get('wheel') for v in res.values()) else 1
