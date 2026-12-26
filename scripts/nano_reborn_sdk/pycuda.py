"""PyCUDA 2025.1.3 for each edition, built from source on the build host (QEMU runs the upstream setup.py).

PyPI has no aarch64 PyCUDA wheel (sdist only), so it is built like CuPy (cupy.py, pyext.py): Noble arm64
python3.12 under qemu-aarch64 runs setup.py; the compilers are the x86-64 cross g++ wrappers (Full g++-11 with the
SVE shim, Modern g++-13).  PyCUDA's extension modules are host C++ only (no device code): _driver links the CUDA
driver API through the toolkit's libcuda.so stub (libcuda.so.1 on the board: the R36.4.4 driver) and cuRAND (the
edition c1 libcurand.so.10); boost.python is the shipped bpl-subset.  GL interop is off (CUDA_ENABLE_GL: needs GLX
headers/libGL at build time; GL interop on the Nano goes through EGL).
Kernels: pycuda.compiler.SourceModule runs the edition nvcc on the board with -arch sm_<device> = sm_53 and loads a
cubin (target="cubin" by default), and gpuarray / elementwise / reduction kernels go the same way, so the driver
only receives sm_53 machine code.  2025.1.x is used because it builds with NumPy 1.26.4 (numpy>=1.24,<2.3).
"""
import json
import shutil
import tarfile
import zipfile
from pathlib import Path

from . import build as B
from .common import ART, QEMU, SRC, fetch, jobs, run, sha, utc, write_json
from .cupy import BOOT, GFX_R36, qlib_path
from .opencv import NUMPY_SHA, NUMPY_WHEEL
from .pyext import BASE_ROOT, BUILD_SETUPTOOLS, check_wheel, dev_root, wrappers

VERSION = '2025.1.3'
PYCUDA = ('https://files.pythonhosted.org/packages/09/07/2b1eea34f1b620db10fe05b50d8d7620e858fe2c42da984f07e49021a1e3/pycuda-2025.1.3.tar.gz',
          'ff16d807b4601bb8a5c3adadb6a4726774e5dd8ffdf61c9b23a41858748fd77a', 1690651)
# run-time dependencies (requires_dist: pytools>=2011.2, platformdirs>=2.2.0, mako; pytools -> siphash24, typing-extensions)
RUNTIME = {
    'pytools': ('https://files.pythonhosted.org/packages/bb/45/32a4b57ff351213094a533067db1846494db9bba5f3348b75223b94f3d22/pytools-2026.1.1-py3-none-any.whl',
                '1f6d9a39c871b6dc761893373792f10b67886c83e38f2aa09b66e11f8c021436', 99212),
    'platformdirs': ('https://files.pythonhosted.org/packages/7c/ae/ecbbbfd0e4343a6a521d49b3c8656fb4643dee2a4f6eaf941cf3280391a8/platformdirs-4.14.5-py3-none-any.whl',
                     '8e778c6fa421516f4d3369449f8df3b0e1b72c0e0005fe88e3ec772d0a14e750', 35402),
    'mako': ('https://files.pythonhosted.org/packages/6d/a0/053d6af3e8f871e0073b4a36732d9e65be77a72e5434c31b94f6af78a6bb/mako-1.4.3-py3-none-any.whl',
             '723296007c870bfd6b3f0c3230dba7198096e5269297ebf5e4eff9e7ffa39d4f', 80164),
    'markupsafe': ('https://files.pythonhosted.org/packages/0d/f2/8f18e0b806eb13c1f8d07d917a720831ead54253a6dec011fbc78098a6f8/'
                   'markupsafe-3.0.4-cp312-cp312-manylinux2014_aarch64.manylinux_2_17_aarch64.manylinux_2_28_aarch64.whl',
                   '6a45c3d514f2436064db00d7fc8778d888f0236ebfed649b53d13a59e69ad51b', 24363),
    'siphash24': ('https://files.pythonhosted.org/packages/91/a2/184cd09869331911040f3049ab6e0c56442eabd60756760bdf77409ecb13/'
                  'siphash24-1.9-cp312-cp312-manylinux2014_aarch64.manylinux_2_17_aarch64.manylinux_2_28_aarch64.whl',
                  'd063badd69d5d4ac41097543a4f625ffc977e17bd4f607cdd5f4d8fb2c9e4e65', 98546),
    'typing_extensions': ('https://files.pythonhosted.org/packages/49/d3/b8441a820a491ddfc024b0b0cf0393375b75ea13866d9c66727e54c2fc80/typing_extensions-4.16.0-py3-none-any.whl',
                          '481caa481374e813c1b176ada14e97f1f67a4539ce9cfeb3f350d78d6370c2e8', 45571)}

SITECONF = '''BOOST_INC_DIR = []
BOOST_LIB_DIR = []
BOOST_COMPILER = 'gcc'
USE_SHIPPED_BOOST = True
BOOST_PYTHON_LIBNAME = []
BOOST_THREAD_LIBNAME = []
CUDA_TRACE = False
CUDA_ROOT = {top!r}
CUDA_ENABLE_GL = False
CUDA_ENABLE_CURAND = True
CUDADRV_LIB_DIR = [{stubs!r}]
CUDADRV_LIBNAME = ['cuda']
CUDART_LIB_DIR = [{lib!r}]
CUDART_LIBNAME = ['cudart']
CURAND_LIB_DIR = [{lib!r}]
CURAND_LIBNAME = ['curand']
CXXFLAGS = []
LDFLAGS = []
'''

IMPORT_CHECK = r'''
import json, sys
sys.path.insert(0, sys.argv[1])
r = {}
import pycuda, pycuda._driver, pycuda.driver as drv, pycuda.curandom, pycuda.compiler, pycuda.gpuarray, pycuda.elementwise
r['version'] = pycuda.VERSION_TEXT
r['driver_file'] = pycuda._driver.__file__
r['curand'] = hasattr(pycuda._driver, 'Curand32') or 'curand' in dir(pycuda.curandom)
try:
    drv.init()
    r['init'] = 'unexpected'
except Exception as e:
    r['init'] = f'{type(e).__name__}: {e}'[:200]
print('JSDK_PYCUDA_IMPORT=' + json.dumps(r, sort_keys=True))
'''


def site_dir(work):
    site = work / 'site'
    shutil.rmtree(site, ignore_errors=True)
    url, h, n = BUILD_SETUPTOOLS
    zipfile.ZipFile(fetch(url, SRC / 'dl' / Path(url).name, h, n)).extractall(site)
    if sha(NUMPY_WHEEL) != NUMPY_SHA:
        raise SystemExit('numpy wheel pin')
    zipfile.ZipFile(NUMPY_WHEEL).extractall(site)
    return site


def runtime_wheels():
    return {k: fetch(u, SRC / 'dl' / Path(u).name, h, n) for k, (u, h, n) in RUNTIME.items()}


def build_one(ed, out):
    work = out / ed
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)
    top, tk = B.assemble_toolkit(ed, work)
    dev = B.install_dev(ed, top)
    site = site_dir(work)
    devroot, qlibs, debs = dev_root(work)
    wbin = wrappers(ed, work, devroot, top)
    tgt = top / 'targets/aarch64-linux/lib'
    if not (tgt / 'stubs/libcuda.so').is_file():
        raise SystemExit(f'{ed}: no toolkit libcuda.so stub')
    arc = fetch(PYCUDA[0], SRC / 'dl' / Path(PYCUDA[0]).name, PYCUDA[1], PYCUDA[2])
    sd = work / 'src'
    sd.mkdir()
    with tarfile.open(arc) as t:
        t.extractall(sd, filter='data')
    srcdir = sd / f'pycuda-{VERSION}'
    (srcdir / 'siteconf.py').write_text(SITECONF.format(top=str(top), stubs=str(tgt / 'stubs'), lib=str(tgt)))
    env = {'PATH': f'{wbin}:{top}/bin:/usr/bin:/bin', 'HOME': str(work / 'home'), 'LANG': 'C.UTF-8',
           'PYTHONDONTWRITEBYTECODE': '1', 'CC': str(wbin / 'cxx'), 'CXX': str(wbin / 'cxx'),
           'LDSHARED': f"{wbin / 'cxx'} -shared", 'LDCXXSHARED': f"{wbin / 'cxx'} -shared",
           'SOURCE_DATE_EPOCH': '1760313600', 'GIT_CEILING_DIRECTORIES': str(work), 'MAX_JOBS': jobs(10)}
    (work / 'home').mkdir()
    (work / 'boot.py').write_text(BOOT)
    ld = BASE_ROOT / 'usr/lib/ld-linux-aarch64.so.1'
    dist = work / 'dist'
    r = run([QEMU, '-L', BASE_ROOT, ld, '--library-path', qlib_path(ed, qlibs), BASE_ROOT / 'usr/bin/python3.12',
             work / 'boot.py', site, QEMU, BASE_ROOT, 'setup.py', 'bdist_wheel', '-d', dist],
            cwd=srcdir, env=env, timeout=4 * 3600)
    (work / 'setup.log').write_text(r['stdout'] + '\n--- stderr\n' + r['stderr'])
    whls = sorted(dist.glob('*.whl')) if dist.exists() else []
    rec = {'edition': ed, 'pycuda': {'url': PYCUDA[0], 'sha256': PYCUDA[1], 'size': PYCUDA[2]},
           'runtime_wheels': {k: {'url': u, 'sha256': h, 'size': n} for k, (u, h, n) in RUNTIME.items()},
           'exit_code': r['exit_code'], 'dev_debs': debs, 'dev_links': dev['dev_links'],
           'toolkit': {k: tk[k] for k in ('redist_manifest', 'nvcc_version')}, 'log': str(work / 'setup.log')}
    if r['exit_code'] or not whls:
        rec['log_tail'] = (r['stdout'] + r['stderr'])[-4000:]
        return rec
    rec['wheel'] = check_wheel(whls[0], ed)
    rec['wheel_path'] = str(whls[0])
    rec['wheel_sha256'] = sha(whls[0])
    isite = work / 'isite'
    shutil.rmtree(isite, ignore_errors=True)
    zipfile.ZipFile(whls[0]).extractall(isite)
    for w in runtime_wheels().values():
        zipfile.ZipFile(w).extractall(isite)
    zipfile.ZipFile(NUMPY_WHEEL).extractall(isite)
    (work / 'import_check.py').write_text(IMPORT_CHECK)
    # libcuda.so.1 for the import: the R36 driver library of the image's graphics bundle.  cuInit then
    # fails cleanly on the host (no nvgpu/nvmap device).  Not a GPU result.
    q = run([QEMU, '-L', BASE_ROOT, ld, '--library-path', qlib_path(ed, qlibs, [GFX_R36]), BASE_ROOT / 'usr/bin/python3.12',
             '-I', work / 'import_check.py', isite], env={'PATH': '/usr/bin:/bin', 'HOME': str(work / 'home')},
            timeout=1800)
    rec['import_libcuda'] = {'dir': str(GFX_R36), 'libcuda.so.1': sha(GFX_R36 / 'libcuda.so.1')}
    line = [x for x in q['stdout'].splitlines() if x.startswith('JSDK_PYCUDA_IMPORT=')]
    rec['import_check'] = json.loads(line[-1].split('=', 1)[1]) if line else {'error': (q['stdout'] + q['stderr'])[-2000:]}
    shutil.rmtree(isite, ignore_errors=True)
    return rec


def ok(rec):
    w = rec.get('wheel')
    if rec.get('exit_code') or not w:
        return False
    objs = w['objects']
    drv = [v for k, v in objs.items() if k.startswith('pycuda/_driver')]
    no_dev = all(not v.get('cubins') and not v.get('ptx') for v in objs.values())
    need = drv[0]['needed'] if drv else []
    ic = rec.get('import_check', {})
    return (no_dev and 'libcuda.so.1' in need and 'libcurand.so.10' in need and not drv[0]['rpath']
            and ic.get('version') == VERSION and 'cuInit failed' in str(ic.get('init', '')))


def main(argv):
    out = Path(argv[0]).resolve() if argv else ART / f'pycuda-{utc()}'
    eds = argv[1:] or ['modern', 'full']
    out.mkdir(parents=True, exist_ok=True)
    res = {'version': VERSION, 'class': 'cross-build on the build host + import under QEMU', 'editions': {}}
    for ed in eds:
        res['editions'][ed] = build_one(ed, out)
        e = res['editions'][ed]
        e['pass'] = ok(e)
        print(ed, 'exit', e['exit_code'], 'pass', e['pass'], flush=True)
        write_json(out / 'pycuda.json', res)
    res['pass'] = all(e['pass'] for e in res['editions'].values())
    write_json(out / 'pycuda.json', res)
    return 0 if res['pass'] else 1
