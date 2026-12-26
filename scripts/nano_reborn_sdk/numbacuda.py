"""numba-cuda 0.30.4 for the Modern edition (CUDA 12.9): put together on the build host, compile and link test under QEMU.

numba-cuda turns a Python kernel into NVVM IR, then libnvvm (CUDA 12.9 nvvm, compute_53) into PTX or LTO-IR.  The
driver gets finished sm_53 code only, so nothing depends on PTX compilation in the driver.  numba-cuda gets it from
nvJitLink, through cuda.core's Linker, link("cubin").  It uses nvJitLink only when the loaded nvJitLink is >= 12.3
(numba.cuda.cudadrv.driver._have_nvjitlink).  Otherwise it falls back to the driver linker, which takes PTX.
The Modern math libraries come with nvJitLink 12.2.140 (Jetson package libnvjitlink-12-2), so this build adds the Jetson
(linux-aarch64 redist) libnvJitLink 12.9.86 at site-packages nvidia/nvjitlink/lib.  That is the directory of the pip
wheel nvidia-nvjitlink-cu12, which cuda.pathfinder searches before the system loader.  The
pip wheel itself is not used, because that is an SBSA build.
libnvvm and libdevice come from the image's /usr/local/cuda (-> cuda-12.9, the Jetson cuda_nvcc 12.9.86 archive),
through CUDA_HOME=/usr/local/cuda, which the image sets for every context (/etc/environment, systemd, profile.d).
NVRTC (C/C++ sources linked into kernels) is the c1 libnvrtc.so.12 (12.9.86).

Known limit: pathfinder returns an nvJitLink that the process has already loaded. If a program loads the library
directory's 12.2 copy first, numba-cuda sees 12.2 and falls back to the driver linker. The record keeps both cases
('clean' and 'preloaded').

Wheels (PyPI, cp312 manylinux aarch64, sha256 pinned): numba 0.68.1 (numpy>=1.22,<2.6: NumPy 1.26.4), llvmlite
0.50.0, numba-cuda 0.30.4, cuda-bindings 12.9.10 (the last 12.x), cuda-core 1.2.2, cuda-pathfinder 1.8.6, packaging.
QEMU runs with QEMU_CPU=cortex-a57, the Nano's CPU; the build host has no GPU.
"""
import json
import re
import shutil
import tarfile
import zipfile
from pathlib import Path

from . import build as B
from .common import ART, QEMU, SRC, fetch, run, sha, utc, write_json
from .cupy import GFX_R36
from .opencv import NUMPY_SHA, NUMPY_WHEEL
from .pyext import BASE_ROOT

PYPI = 'https://files.pythonhosted.org/packages/'
WHEELS = {
    'numba': (PYPI + 'a5/4c/64fb7fe88e040e85a16e2c2924d36c0289529403de11e017e65d707d786c/'
              'numba-0.68.1-cp312-cp312-manylinux_2_27_aarch64.manylinux_2_28_aarch64.whl',
              'fc764aa37deab88718de20151af0f53aa72d1c5cb3b54c6eb648473323f80a5c', 3602382),
    'llvmlite': (PYPI + '7a/c4/e86f30b2b09c310c02ffdd8afd00f7e127d365131d163c926c98fc3ece22/'
                 'llvmlite-0.50.0-cp312-cp312-manylinux_2_27_aarch64.manylinux_2_28_aarch64.whl',
                 '6e8df54380110ea5e9127386e739d2b0829cc6dfa4a24a9195226336c91b06d5', 58344485),
    'numba-cuda': (PYPI + '7c/14/47b329af0047e27e1f0fe2a2f5544f5c6660a01e1a1e0fe8445dddd5747f/'
                   'numba_cuda-0.30.4-cp312-cp312-manylinux_2_24_aarch64.manylinux_2_28_aarch64.whl',
                   'd363e80f0e98d3e6616ced13f226b0e70295085ad97f682c2259eac3ecd1d052', 1902336),
    'cuda-bindings': (PYPI + '7f/b2/8cef7e30e02e7ec3bf157ec192c0522546ed807c262752e884c693813494/'
                      'cuda_bindings-12.9.10-cp312-cp312-manylinux_2_24_aarch64.manylinux_2_28_aarch64.whl',
                      'aa1e07b12ae190a01ba3e0c85253be6ec1bfa13545a88eac5fd45ae4b0c04333', 7063851),
    'cuda-core': (PYPI + '58/f0/437869ea39a6c97468d1141dcee862ccc3e409e8afabd78896e42213c867/'
                  'cuda_core-1.2.2-cp312-cp312-manylinux_2_24_aarch64.manylinux_2_28_aarch64.whl',
                  '29f0b14a513374e47c6bbd7f1185d735a9a8c3573abf8da4e836805c3d6c7d82', 6212012),
    'cuda-pathfinder': (PYPI + '6a/9e/08555797c979322def080814686417ea93f66d38f5c48ebab6867a85a21e/'
                        'cuda_pathfinder-1.8.6-py3-none-any.whl',
                        'bf6b3b06323cf95a11d671818392da5da23ddbbb4dfc4b77ca10622783c25980', 62603),
}
PACKAGING = (PYPI + '63/34/ba1c580383c9eada3711951fef0795c80b829a078d72188184bcab9dd527/packaging-26.3-py3-none-any.whl',
             'd7193f7c8e4e93f444fde0262bf90af30e16fa0ad0ad44cb553c87339b23cd1c', 129956)
VERSIONS = {'numba': '0.68.1', 'llvmlite': '0.50.0', 'numba-cuda': '0.30.4', 'cuda-bindings': '12.9.10',
            'cuda-core': '1.2.2', 'cuda-pathfinder': '1.8.6'}
NVJITLINK_SITE = 'nvidia/nvjitlink/lib'      # pip wheel layout searched by cuda.pathfinder (descriptor nvJitLink)
NVJITLINK_SONAME = 'libnvJitLink.so.12'

CHECK = r'''
import ctypes, json, os, sys, site
site.addsitedir(sys.argv[1])
# the board's Debian python3.12 lists /usr/local/lib/python3.12/dist-packages in site.getsitepackages(), which
# cuda.pathfinder scans for nvidia/nvjitlink/lib; under QEMU the kit site stands in for that directory
_gsp = site.getsitepackages
site.getsitepackages = lambda *a: [sys.argv[1]] + list(_gsp(*a))
mode, cubin_out = sys.argv[2], sys.argv[3]
# QEMU user mode: an aarch64 child (cuda.pathfinder's canary probe runs [sys.executable, '-m', ...]) is started through
# qemu with the same loader path and the kit site on PYTHONPATH (the board's real site needs neither)
import subprocess
_run = subprocess.run
def _qrun(args, *a, **k):
    if isinstance(args, (list, tuple)) and args and args[0] == sys.executable:
        args = [os.environ['JSDK_QEMU'], '-L', os.environ['JSDK_BASE'], os.environ['JSDK_LD'], '--library-path',
                os.environ['JSDK_LP'], *args]
        k['env'] = dict(k.get('env') or os.environ, PYTHONPATH=sys.argv[1])
    return _run(args, *a, **k)
subprocess.run = _qrun
out = {'mode': mode}
def err(e):
    return ('%s: %s' % (type(e).__name__, e))[:400]
if mode == 'preloaded':
    # a program that has already loaded the library directory's own copy
    ctypes.CDLL('libnvJitLink.so.12')
    out['preloaded'] = 'libnvJitLink.so.12'
import numba, llvmlite
from numba import cuda
from numba.cuda.cudadrv import driver
from cuda import pathfinder
from cuda.bindings import nvjitlink
import cuda.core as cuda_core, cuda.bindings as cuda_bindings
out['versions'] = {'numba': numba.__version__, 'llvmlite': llvmlite.__version__,
                   'cuda_core': cuda_core.__version__, 'cuda_bindings': cuda_bindings.__version__}
try:
    import numba_cuda
    out['versions']['numba_cuda'] = numba_cuda.__version__
except Exception as e:
    out['versions']['numba_cuda_error'] = err(e)
L = pathfinder.load_nvidia_dynamic_lib('nvJitLink')
out['nvjitlink'] = {'abs_path': L.abs_path, 'found_via': L.found_via}
try:
    out['nvjitlink']['version'] = list(nvjitlink.version())
except Exception as e:
    out['nvjitlink']['version_error'] = err(e)
out['have_nvjitlink'] = bool(driver._have_nvjitlink())
from numba.cuda import cuda_paths
p = cuda_paths.get_cuda_paths()
out['nvvm'] = str(p.get('nvvm'))
out['libdevice'] = str(p.get('libdevice'))
def axpy(r, a, x, y):
    i = cuda.grid(1)
    if i < r.size:
        r[i] = a * x[i] + y[i]
sig = 'void(float32[:], float32, float32[:], float32[:])'
try:
    ptx, _ = cuda.compile(axpy, sig, cc=(5, 3), output='ptx', device=False, abi='numba')
    out['ptx_target'] = [l.strip() for l in ptx.splitlines() if l.strip().startswith('.target')]
    out['ptx_entries'] = [l.split()[-1].rstrip('(') for l in ptx.splitlines() if '.entry' in l]
except Exception as e:
    out['ptx_error'] = err(e)
from cuda.core import Linker
out['link'] = {'backend': str(Linker.which_backend())}
# numba-cuda links a kernel with LTO when nvJitLink is usable (decorators.jit: lto = _have_nvjitlink() and not debug);
# the PTX input is the non-LTO route (debug=True or lto=False).  Both must give an sm_53 cubin with the kernel.
for kind in ('ltoir', 'ptx'):
    try:
        code, _ = cuda.compile(axpy, sig, cc=(5, 3), output=kind, device=False, abi='numba')
        lk = driver._Linker(max_registers=0, cc=(5, 3), lto=(kind == 'ltoir'))
        if kind == 'ltoir':
            lk.add_ltoir(code, 'axpy.ltoir')
        else:
            lk.add_ptx(code.encode(), 'axpy.ptx')
        res = lk.complete()
        b = bytes(res.code)
        open(cubin_out + '.' + kind + '.cubin', 'wb').write(b)
        out['link'][kind] = {'arch': lk.arch, 'bytes': len(b), 'info_log': str(lk._info_log)[:400]}
    except Exception as e:
        out['link'][kind] = {'error': err(e)}
try:
    out['device'] = 'unexpected: %s' % cuda.gpus[0].name if len(cuda.gpus) else 'no device'
except Exception as e:
    out['device'] = err(e)
print('JSDK_NUMBA=' + json.dumps(out), flush=True)
'''


def nvjitlink_lib(work):
    """The Jetson (linux-aarch64) libnvJitLink 12.9.86 of the edition's redist manifest: (file, record)."""
    m, mrec = B.redist_manifest('modern')
    arc, e = B.redist_archive(m, 'libnvjitlink')
    d = work / 'nvjitlink'
    shutil.rmtree(d, ignore_errors=True)
    d.mkdir(parents=True)
    with tarfile.open(arc) as t:
        files = [x for x in t.getmembers() if x.isfile() and '/lib/libnvJitLink.so.' in x.name]
        if len(files) != 1:
            raise SystemExit(f'nvJitLink archive: {[x.name for x in files]}')
        f = d / Path(files[0].name).name
        f.write_bytes(t.extractfile(files[0]).read())
    return f, {'component': 'libnvjitlink', 'version': m['libnvjitlink']['version'], 'archive': arc.name,
               'sha256': e['sha256'], 'size': int(e['size']), 'file': f.name, 'file_sha256': sha(f), 'manifest': mrec}


def cuda_home(work):
    """CUDA_HOME for QEMU, laid out as /usr/local/cuda-12.9 on the board: nvvm/ of the
    Jetson cuda_nvcc 12.9.86 archive, include/ -> targets/aarch64-linux/include from the toolkit archives."""
    m, _ = B.redist_manifest('modern')
    top = work / 'cuda-home'
    shutil.rmtree(top, ignore_errors=True)
    rec = {'archives': []}
    for comp in B.TOOLKIT_COMPONENTS:
        arc, e = B.redist_archive(m, comp)
        n = 0
        with tarfile.open(arc) as t:
            for mem in t.getmembers():
                rel = mem.name.split('/', 1)[1] if '/' in mem.name else ''
                if mem.isdir() or not (rel.startswith('include/') or (comp == 'cuda_nvcc' and rel.startswith('nvvm/'))):
                    continue
                dst = top / ('targets/aarch64-linux/' + rel if rel.startswith('include/') else rel)
                dst.parent.mkdir(parents=True, exist_ok=True)
                if dst.exists() or dst.is_symlink():
                    raise SystemExit(f'cuda-home collision {rel}')
                if mem.issym():
                    dst.symlink_to(mem.linkname)
                elif mem.isfile():
                    dst.write_bytes(t.extractfile(mem).read())
                n += 1
        rec['archives'].append({'component': comp, 'archive': arc.name, 'sha256': e['sha256'],
                                'version': m[comp]['version'], 'members': n})
    (top / 'include').symlink_to('targets/aarch64-linux/include')
    return top, rec


def wheels():
    return {k: fetch(u, SRC / 'dl' / Path(u).name, h, n) for k, (u, h, n) in WHEELS.items()}


def cubin_arch(path):
    """(e_machine, sm) of a CUDA ELF: EM_CUDA = 190; e_flags bits 0-7 (pre-sm_90 ABI) hold the SM number."""
    b = Path(path).read_bytes()
    if b[:4] != b'\x7fELF':
        return None, None
    em = int.from_bytes(b[18:20], 'little')
    flags = int.from_bytes(b[48:52], 'little')
    return em, flags & 0xff


def cubin_audit(f):
    """EM_CUDA ELF for sm_53 (e_flags and cuobjdump -lelf), no PTX (cuobjdump -lptx), kernel code sections (readelf)."""
    em, sm = cubin_arch(f)
    lelf = run([B.CUOBJDUMP, '-lelf', f])['stdout']
    lptx = run([B.CUOBJDUMP, '-lptx', f])
    secs = run(['readelf', '-SW', f])['stdout']
    text = {}
    for l in secs.splitlines():
        m = re.search(r'\]\s+(\.text\.\S+)\s+\S+\s+[0-9a-f]+\s+[0-9a-f]+\s+([0-9a-f]+)', l)
        if m:
            text[m.group(1)] = int(m.group(2), 16)
    return {'sha256': sha(f), 'bytes': f.stat().st_size, 'e_machine': em, 'sm': sm,
            'cuobjdump_elf_sm': sorted(set(re.findall(r'\.(sm_\d+)\.cubin', lelf))),
            'ptx': 'No PTX file found' not in (lptx['stdout'] + lptx['stderr']), 'text_sections': text}


def cubin_ok(c):
    return (c.get('e_machine') == 190 and c.get('sm') == 53 and c.get('cuobjdump_elf_sm') == ['sm_53'] and not c.get('ptx')
            and any('axpy' in k and v > 0 for k, v in c.get('text_sections', {}).items()))


def main(argv):
    out = Path(argv[0]).resolve() if argv else ART / f'numba-{utc()}'
    out.mkdir(parents=True, exist_ok=True)
    work = out / 'modern'
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir()
    wh = wheels()
    pk = PACKAGING
    wh['packaging'] = fetch(pk[0], SRC / 'dl' / Path(pk[0]).name, pk[1], pk[2])
    if sha(NUMPY_WHEEL) != NUMPY_SHA:
        raise SystemExit('numpy wheel pin')
    site = work / 'site'
    for w in [*wh.values(), NUMPY_WHEEL]:
        zipfile.ZipFile(w).extractall(site)
    nvj, nrec = nvjitlink_lib(work)
    d = site / NVJITLINK_SITE
    d.mkdir(parents=True)
    shutil.copyfile(nvj, d / NVJITLINK_SONAME)
    home, hrec = cuda_home(work)
    (work / 'check.py').write_text(CHECK)
    ld = BASE_ROOT / 'usr/lib/ld-linux-aarch64.so.1'
    lp = ':'.join(str(p) for p in [GFX_R36, *B.EDITIONS['modern']['stage_libs'], BASE_ROOT / 'usr/lib/aarch64-linux-gnu'])
    rec = {'version': VERSIONS, 'class': 'put together on the build host + compile/link under QEMU (cortex-a57), no GPU', 'edition': 'modern',
           'wheels': {k: {'url': u, 'sha256': h, 'size': n} for k, (u, h, n) in WHEELS.items()},
           'packaging': {'url': pk[0], 'sha256': pk[1], 'size': pk[2]},
           'nvjitlink': dict(nrec, site_dest=f'{NVJITLINK_SITE}/{NVJITLINK_SONAME}'), 'cuda_home_nvvm': hrec,
           'libcuda': {'dir': str(GFX_R36), 'sha256': sha(GFX_R36 / 'libcuda.so.1')}, 'runs': {}}
    for mode in ('clean', 'preloaded'):
        cub = work / f'axpy-{mode}.cubin'
        q = run([QEMU, '-L', BASE_ROOT, ld, '--library-path', lp, BASE_ROOT / 'usr/bin/python3.12', '-I',
                 work / 'check.py', site, mode, cub],
                env={'PATH': '/usr/bin:/bin', 'HOME': str(work), 'LANG': 'C.UTF-8', 'QEMU_CPU': 'cortex-a57',
                     'CUDA_HOME': str(home), 'PYTHONDONTWRITEBYTECODE': '1', 'JSDK_QEMU': str(QEMU),
                     'JSDK_BASE': str(BASE_ROOT), 'JSDK_LD': str(ld), 'JSDK_LP': lp}, timeout=3600)
        (work / f'check-{mode}.log').write_text(q['stdout'] + '\n--- stderr\n' + q['stderr'])
        line = [x for x in q['stdout'].splitlines() if x.startswith('JSDK_NUMBA=')]
        r = json.loads(line[-1].split('=', 1)[1]) if line else {'error': (q['stdout'] + q['stderr'])[-3000:]}
        r['exit_code'] = q['exit_code']
        r['cubins'] = {}
        for kind in ('ltoir', 'ptx'):
            f = Path(f'{cub}.{kind}.cubin')
            if f.is_file():
                r['cubins'][kind] = cubin_audit(f)
        rec['runs'][mode] = r
    c = rec['runs']['clean']
    site_nvj = str(site / NVJITLINK_SITE / NVJITLINK_SONAME)
    rec['checks'] = {
        'nvjitlink_from_site_12_9': c.get('nvjitlink', {}).get('abs_path') == site_nvj
                                    and c['nvjitlink'].get('version') == [12, 9] and c.get('have_nvjitlink') is True,
        'nvvm_from_cuda_home': str(home) in c.get('nvvm', '') and str(home) in c.get('libdevice', ''),
        'ptx_target_sm53_kernel': c.get('ptx_target') == ['.target sm_53'] and len(c.get('ptx_entries') or []) == 1,
        'linker_backend_nvjitlink': c.get('link', {}).get('backend', '').lower() == 'nvjitlink',
        'lto_cubin_sm53': cubin_ok(c.get('cubins', {}).get('ltoir', {})),
        'ptx_cubin_sm53': cubin_ok(c.get('cubins', {}).get('ptx', {})),
        'device_fails_in_driver': 'unexpected' not in str(c.get('device')) and 'not found' not in str(c.get('device')).lower(),
    }
    p = rec['runs']['preloaded']
    rec['preloaded_limit'] = {'nvjitlink': p.get('nvjitlink'), 'have_nvjitlink': p.get('have_nvjitlink'),
                              'link': p.get('link'), 'cubins': p.get('cubins')}
    rec['pass'] = all(rec['checks'].values())
    rec['site'] = str(site)
    write_json(out / 'numba.json', rec)
    print('numba-cuda pass', rec['pass'], json.dumps(rec['checks']), flush=True)
    return 0 if rec['pass'] else 1
