"""CuPy 13.6.0 for each edition, built from source on the build host (QEMU runs the upstream setup.py).

Why from source: CuPy's own architecture list (install/cupy_builder/_compiler.py, _nvcc_gencode_options) has no sm_53
entry, so its published wheels have no machine code for the Nano's GPU.  CuPy 14 needs NumPy 2; the system NumPy is
1.26.4 (OpenCV ABI), so 13.6.x is the last fitting line.
How: as pyext.py builds torchvision: the Noble arm64 python3.12 runs setup.py under qemu-aarch64; every compiler
it spawns is an x86-64 host program (the cross g++ wrappers; the edition nvcc with -ccbin the wrapper).
- CUPY_NVCC_GENERATE_CODE=arch=compute_53,code=sm_53: the precompiled kernels (cupy/_core, CUB, Thrust, cuRAND
  device API) are sm_53 SASS only, no PTX (check_wheel / ok()).
- cupy_builder's configure step compiles small probe programs and *runs* them (they print header macros such as
  CUDA_VERSION).  They are aarch64 programs; the QEMU guest cannot execve them on the x86 host, so the boot code routes
  an aarch64 ELF given to subprocess through qemu-aarch64 (host program) - only the probes are affected.
- The headers are the edition toolkit plus the kit's Jetson -dev headers of the exact c1 math libraries (build.py
  install_dev: Full cuBLAS 11.6.6 / cuFFT 10.6 / cuSPARSE 11.6 / cuSOLVER 11.2 / cuRAND 10.2.5 of CUDA 11.4 with the
  11.8 runtime and NVRTC; Modern the 12.2 math libraries with the 12.9 runtime and NVRTC), and the dev links resolve
  to the c1 files, so the wheel links the edition's own libraries.  ok() requires that each extension module of the
  wheel imports under QEMU with those libraries.
- Run-time kernels (ElementwiseKernel, RawKernel, reductions) are compiled by the edition's NVRTC; CuPy asks NVRTC
  for a cubin of the device's sm_53 (CUPY_COMPILE_WITH_PTX unset), never PTX.
"c1" is the folder of the edition's CUDA run-time libraries, see build.py. The build host has no GPU, so no kernel runs here.
"""
import json
import re
import shutil
import tarfile
import zipfile
from pathlib import Path

from . import build as B
from .common import ART, QEMU, REF, SRC, SVE_SHIM, fetch, gfx_bundle, jobs, run, sha, utc, write_json
from .opencv import NUMPY_SHA, NUMPY_WHEEL
from .pyext import BASE_ROOT, check_wheel, dev_root, wrappers

VERSION = '13.6.0'
CUPY = ('https://files.pythonhosted.org/packages/a7/95/c2c7b5dca22dd7409308d076c33c681f810efd77e2b62e5107027cc98597/cupy-13.6.0.tar.gz',
        '3cba30ae3dd32b5d5c6536e710cb98015227cd4ba83c46b3f1825a7ae55b6667', 3319720)
# build-time wheels (pyproject: Cython>=3,<3.2, fastrlock>=0.5); fastrlock is also the run-time dependency
CYTHON = ('https://files.pythonhosted.org/packages/bf/e0/97031ea58d8e68d9465039a9cb7ef0f94dae301907fc352d69f973587008/'
          'cython-3.1.8-cp312-cp312-manylinux2014_aarch64.manylinux_2_17_aarch64.manylinux_2_28_aarch64.whl',
          'd9cd8d1194ab8f52898be10d252ff17360e0af0e2a6662a8d9688fdd8e4cdd7e', 3163833)
FASTRLOCK = ('https://files.pythonhosted.org/packages/e2/d6/1787fe9817df70bba9431f9df087f9bf5e2d07ae90c6b56182f17c60c4a8/'
             'fastrlock-0.8.4-cp312-cp312-manylinux2014_aarch64.manylinux_2_17_aarch64.manylinux_2_28_aarch64.whl',
             '914f3ca2904ba7297c70ca0949481c82906ddcef408709445060f62981bd9977', 61838)
# pyproject requires setuptools>=77 (PEP 639 license = "MIT"); the pyext 75.8.0 pin rejects it
SETUPTOOLS = ('https://files.pythonhosted.org/packages/a3/dc/17031897dae0efacfea57dfd3a82fdd2a2aeb58e0ff71b77b87e44edc772/'
              'setuptools-80.9.0-py3-none-any.whl', '062d34222ad13e0cc312a4c02d73f059e86a4acbfbdea8f8f76b28c99f306922', 1201486)
GENCODE = 'arch=compute_53,code=sm_53'
# the R36 libcuda.so.1 of the image's graphics bundle, for the import checks under QEMU
GFX_R36 = gfx_bundle('bundle-h9') / 'lib'

# guest boot: the setuptools site, then aarch64 probe programs through qemu (cupy_builder build_and_run)
BOOT = r'''
import os, subprocess, sys, site, runpy
site.addsitedir(sys.argv[1])
QEMU, BASE = sys.argv[2], sys.argv[3]
_orig = subprocess.check_output
def _aarch64(p):
    try:
        with open(p, 'rb') as f:
            h = f.read(20)
        return h[:4] == b'\x7fELF' and h[18:20] == b'\xb7\x00'
    except OSError:
        return False
def check_output(args, *a, **k):
    if isinstance(args, str) and os.path.isfile(args) and _aarch64(args):
        args = [QEMU, '-L', BASE, '-E', 'LD_LIBRARY_PATH=' + os.environ.get('JSDK_QLIB', ''), args]
    return _orig(args, *a, **k)
subprocess.check_output = check_output
import setuptools
sys.argv = sys.argv[4:]
# as `python3 setup.py`: the script directory first on sys.path (PyCUDA imports aksetup_helper from it)
sys.path.insert(0, os.path.dirname(os.path.abspath(sys.argv[0])))
runpy.run_path(sys.argv[0], run_name='__main__')
'''

# QEMU import check: every extension module of the wheel, with the edition's libraries
IMPORT_CHECK = r'''
import importlib, json, os, sys
site = sys.argv[1]
sys.path.insert(0, site)
mods = []
for root, _, files in os.walk(site):
    for f in files:
        if f.endswith('.so') and '.cpython-312-' in f:
            rel = os.path.relpath(os.path.join(root, f), site)
            if rel.split('/')[0] in ('cupy', 'cupyx', 'cupy_backends'):
                mods.append(rel.split('.cpython')[0].replace('/', '.'))
res = {}
for m in sorted(mods):
    try:
        importlib.import_module(m)
        res[m] = 'ok'
    except Exception as e:
        res[m] = f'{type(e).__name__}: {e}'[:300]
import cupy
r = {'version': cupy.__version__, 'modules': res, 'n': len(res), 'failed': sorted(k for k, v in res.items() if v != 'ok')}
try:
    cupy.cuda.runtime.getDeviceCount()
    r['device'] = 'unexpected'
except Exception as e:
    r['device'] = f'{type(e).__name__}: {e}'[:200]
print('JSDK_CUPY_IMPORT=' + json.dumps(r, sort_keys=True))
'''


def site_dir(work):
    site = work / 'site'
    shutil.rmtree(site, ignore_errors=True)
    rec = {}
    for name, (url, h, n) in (('cython', CYTHON), ('fastrlock', FASTRLOCK), ('setuptools', SETUPTOOLS)):
        w = fetch(url, SRC / 'dl' / Path(url).name, h, n)
        zipfile.ZipFile(w).extractall(site)
        rec[name] = {'wheel': w.name, 'sha256': h, 'size': n, 'url': url}
    if sha(NUMPY_WHEEL) != NUMPY_SHA:
        raise SystemExit('numpy wheel pin')
    zipfile.ZipFile(NUMPY_WHEEL).extractall(site)
    rec['numpy'] = {'wheel': NUMPY_WHEEL.name, 'sha256': NUMPY_SHA}
    return site, rec


def nvrtc_headers(ed, top):
    """include/nvrtc.h from the edition redist cuda_nvrtc archive (sha256 from the pinned redist manifest): CuPy's jitify
    and NVRTC wrappers compile against it.  The archive's libnvrtc is compared with the link-time stage file."""
    m, _ = B.redist_manifest(ed)
    arc, e = B.redist_archive(m, 'cuda_nvrtc')
    inc = top / 'targets/aarch64-linux/include'
    rec = {'component': 'cuda_nvrtc', 'version': m['cuda_nvrtc']['version'], 'archive': arc.name, 'sha256': e['sha256'],
           'headers': {}, 'lib_sha256': {}}
    with tarfile.open(arc) as t:
        for mem in t.getmembers():
            rel = mem.name.split('/', 1)[1] if '/' in mem.name else ''
            if rel.startswith('include/') and mem.isfile():
                dst = inc / rel[len('include/'):]
                if dst.exists() or dst.is_symlink():
                    raise SystemExit(f'{ed}: {rel} collides with the toolkit')
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.write_bytes(t.extractfile(mem).read())
                rec['headers'][rel] = sha(dst)
            elif re.fullmatch(r'lib/libnvrtc\.so\.\d[\d.]*', rel) and mem.isfile():
                import hashlib
                rec['lib_sha256'][rel] = hashlib.sha256(t.extractfile(mem).read()).hexdigest()
    if 'include/nvrtc.h' not in rec['headers']:
        raise SystemExit(f'{ed}: no nvrtc.h in {arc.name}')
    return rec


def qlib_path(ed, qlibs, extra=()):
    return ':'.join(str(p) for p in [*extra, *B.EDITIONS[ed]['stage_libs'], qlibs / 'usr/lib/aarch64-linux-gnu',
                                     BASE_ROOT / 'usr/lib/aarch64-linux-gnu'])


def build_one(ed, out):
    work = out / ed
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)
    top, tk = B.assemble_toolkit(ed, work)
    B.deterministic_nvvm(top)
    dev = B.install_dev(ed, top)
    # NVRTC is linked by cupy_backends.cuda.libs.nvrtc; the kit toolkit has no libnvrtc.so dev link (DEV_LIBS), so it is
    # added here
    files, links = B.c1_members(ed)
    nvf = [f for f in files if re.fullmatch(r'libnvrtc\.so\.\d[\d.]*', f)]
    if len(nvf) != 1:
        raise SystemExit(f'{ed}: c1 NVRTC files {nvf}')
    cand = [d / nvf[0] for d in B.EDITIONS[ed]['stage_libs'] if (d / nvf[0]).is_file()]
    if not cand:
        raise SystemExit(f'{ed}: no stage {nvf[0]}')
    names = sorted(n for n in links if n != 'libnvrtc.so' and B.c1_soname_file(ed, n)[0] == nvf[0])   # the lock's link names
    nv = top / 'targets/aarch64-linux/lib/libnvrtc.so'
    if nv.exists() or nv.is_symlink():
        raise SystemExit(f'{ed}: toolkit already has libnvrtc.so')
    nv.symlink_to(cand[0].resolve())
    dev['dev_links']['libnvrtc.so'] = {'c1_file': nvf[0], 'c1_sha256': files[nvf[0]], 'link_names': names,
                                       'link_time_file': str(cand[0]), 'link_time_sha256': sha(cand[0]),
                                       'card_target': f"{B.EDITIONS[ed]['c1_prefix']}/lib/{nvf[0]}"}
    dev['nvrtc_headers'] = nvrtc_headers(ed, top)
    site, wrec = site_dir(work)
    devroot, qlibs, debs = dev_root(work)
    wbin = wrappers(ed, work, devroot, top)
    arc = fetch(CUPY[0], SRC / 'dl' / Path(CUPY[0]).name, CUPY[1], CUPY[2])
    sd = work / 'src'
    sd.mkdir()
    with tarfile.open(arc) as t:
        t.extractall(sd, filter='data')
    srcdir = sd / f'cupy-{VERSION}'
    env = {'PATH': f'{wbin}:{top}/bin:/usr/bin:/bin', 'HOME': str(work / 'home'), 'LANG': 'C.UTF-8',
           'PYTHONDONTWRITEBYTECODE': '1', 'CUDA_PATH': str(top), 'CUDA_HOME': str(top),
           'NVCC': f'{top}/bin/nvcc -ccbin {wbin}/cxx', 'CC': str(wbin / 'cc'), 'CXX': str(wbin / 'cxx'),
           'LDSHARED': f"{wbin / 'cc'} -shared", 'LDCXXSHARED': f"{wbin / 'cxx'} -shared",
           'CUPY_NVCC_GENERATE_CODE': GENCODE, 'CUPY_NUM_BUILD_JOBS': jobs(10), 'CUPY_NUM_NVCC_THREADS': '2',
           'NVCC_PREPEND_FLAGS': '-target-dir aarch64-linux' + (f' -I{SVE_SHIM}' if ed == 'full' else ''),
           'SOURCE_DATE_EPOCH': '1760313600', 'GIT_CEILING_DIRECTORIES': str(work),
           # cupy_builder adds RPATH=<CUDA_PATH>/lib64 unless told not to: the board resolves through ld.so.conf (c1)
           'CUPY_INSTALL_NO_RPATH': '1',
           # libcuda: the toolkit stub at link time, the R36 driver on the board
           'LDFLAGS': f'-L{top}/targets/aarch64-linux/lib/stubs',
           # cupy_builder probe programs (CUDA/cuDNN version queries) run under qemu with the toolkit cudart first
           'JSDK_QLIB': qlib_path(ed, qlibs, [top / 'targets/aarch64-linux/lib'])}
    (work / 'home').mkdir()
    (work / 'boot.py').write_text(BOOT)
    ld = BASE_ROOT / 'usr/lib/ld-linux-aarch64.so.1'
    dist = work / 'dist'
    r = run([QEMU, '-L', BASE_ROOT, ld, '--library-path', qlib_path(ed, qlibs), BASE_ROOT / 'usr/bin/python3.12',
             work / 'boot.py', site, QEMU, BASE_ROOT, 'setup.py', 'bdist_wheel', '-d', dist],
            cwd=srcdir, env=env, timeout=6 * 3600)
    (work / 'setup.log').write_text(r['stdout'] + '\n--- stderr\n' + r['stderr'])
    whls = sorted(dist.glob('*.whl')) if dist.exists() else []
    rec = {'edition': ed, 'cupy': {'url': CUPY[0], 'sha256': CUPY[1], 'size': CUPY[2]}, 'build_wheels': wrec,
           'env': {k: v for k, v in env.items() if k in ('CUPY_NVCC_GENERATE_CODE', 'CUPY_INSTALL_NO_RPATH', 'NVCC_PREPEND_FLAGS')},
           'exit_code': r['exit_code'], 'dev_debs': debs, 'dev_links': dev['dev_links'],
           'toolkit': {k: tk[k] for k in ('redist_manifest', 'nvcc_version')}, 'log': str(work / 'setup.log')}
    if r['exit_code'] or not whls:
        rec['log_tail'] = (r['stdout'] + r['stderr'])[-4000:]
        return rec
    rec['wheel'] = check_wheel(whls[0], ed)
    rec['wheel_path'] = str(whls[0])
    rec['wheel_sha256'] = sha(whls[0])
    rec.update(import_check(ed, work, whls[0], qlibs))
    shutil.rmtree(srcdir / 'build', ignore_errors=True)
    return rec


def import_check(ed, work, whl, qlibs):
    """Import every cupy/cupyx/cupy_backends module under QEMU with the edition c1 libraries
    and the R36 libcuda.so.1 of the image's graphics bundle; the device query then fails on the host (no GPU)."""
    isite = work / 'isite'
    shutil.rmtree(isite, ignore_errors=True)
    zipfile.ZipFile(whl).extractall(isite)
    zipfile.ZipFile(SRC / 'dl' / Path(FASTRLOCK[0]).name).extractall(isite)
    zipfile.ZipFile(NUMPY_WHEEL).extractall(isite)
    (work / 'import_check.py').write_text(IMPORT_CHECK)
    ld = BASE_ROOT / 'usr/lib/ld-linux-aarch64.so.1'
    q = run([QEMU, '-L', BASE_ROOT, ld, '--library-path', qlib_path(ed, qlibs, [GFX_R36]), BASE_ROOT / 'usr/bin/python3.12', '-I',
             work / 'import_check.py', isite], env={'PATH': '/usr/bin:/bin', 'HOME': str(work / 'home')},
            timeout=1800)
    line = [x for x in q['stdout'].splitlines() if x.startswith('JSDK_CUPY_IMPORT=')]
    shutil.rmtree(isite, ignore_errors=True)
    return {'import_check': json.loads(line[-1].split('=', 1)[1]) if line else {'error': (q['stdout'] + q['stderr'])[-2000:]},
            'import_libcuda': {'dir': str(GFX_R36), 'libcuda.so.1': sha(GFX_R36 / 'libcuda.so.1')}}


def recheck(out, eds):
    """Re-run only the import check on the wheels of an earlier run (cupy.json updated, the old check kept)."""
    res = json.loads((out / 'cupy.json').read_text())
    for ed in eds:
        e = res['editions'][ed]
        if not e.get('wheel_path'):
            continue
        e.setdefault('earlier_import_checks', []).append(e.get('import_check'))
        e.update(import_check(ed, out / ed, Path(e['wheel_path']), out / ed / 'qemu-libs'))
        e['pass'] = ok(e)
        print(ed, 'recheck pass', e['pass'], flush=True)
    res['pass'] = all(e['pass'] for e in res['editions'].values())
    write_json(out / 'cupy.json', res)
    return 0 if res['pass'] else 1


def ok(rec):
    w = rec.get('wheel')
    if rec.get('exit_code') or not w:
        return False
    dev = {k: v for k, v in w['objects'].items() if v.get('cubins') or v.get('ptx')}
    sass_ok = bool(dev) and all(set(v.get('cubins') or []) <= {'sm_53'} and not v.get('ptx') for v in dev.values())
    ic = rec.get('import_check', {})
    return sass_ok and ic.get('n', 0) > 50 and not ic.get('failed')


def main(argv):
    out = Path(argv[0]).resolve() if argv else ART / f'cupy-{utc()}'
    if argv[1:2] == ['--recheck']:
        return recheck(out, argv[2:] or ['modern', 'full'])
    eds = argv[1:] or ['modern', 'full']
    out.mkdir(parents=True, exist_ok=True)
    res = {'version': VERSION, 'class': 'cross-build on the build host + import under QEMU', 'editions': {}}
    for ed in eds:
        res['editions'][ed] = build_one(ed, out)
        e = res['editions'][ed]
        e['pass'] = ok(e)
        print(ed, 'exit', e['exit_code'], 'pass', e['pass'], flush=True)
        write_json(out / 'cupy.json', res)
    res['pass'] = all(e['pass'] for e in res['editions'].values())
    write_json(out / 'cupy.json', res)
    return 0 if res['pass'] else 1
