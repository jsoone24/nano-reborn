"""llama.cpp v0.9.0 and whisper.cpp v1.9.5 with the ggml CUDA backend, one build per edition
(cross-build on the build host, start check under QEMU).  Binaries and libraries only: no models, no model downloads at build time.

- CUDA: the edition toolkit front end (Full 11.8 with host g++-11 and the SVE shim, Modern 12.9 with g++-13),
  CMAKE_CUDA_ARCHITECTURES=53-real (sm_53 SASS only, no PTX); cudart and cuBLAS
  are the edition's own run-time libraries (toolkit cudart, dev links to the c1 cuBLAS, see build.py), libcuda from the
  toolkit stub (libcuda.so.1 on the board: the R36 driver).
- Backends are modules that the programs load at start (GGML_BACKEND_DL) from the lib folder of the prefix
  (GGML_BACKEND_DIR). The image has the CPU module; libggml-cuda.so comes with the SDK payload. Without it the programs
  run on the CPU. Two llama.cpp tools need a small patch for this (examples/nano_reborn_sdk/ggml).
- CPU: GGML_NATIVE off, GGML_CPU_ARM_ARCH=armv8-a (Cortex-A57: no dotprod/fp16 arithmetic), OpenMP on.
- Each project bundles its own ggml copy (they differ), so each installs into its own prefix (/opt/llama.cpp,
  /opt/whisper.cpp) with RUNPATH $ORIGIN/../lib; nothing goes to /usr/local/lib.
- No network at build time: llama.cpp's web UI is neither built (npm) nor fetched from the HF bucket
  (LLAMA_BUILD_UI=OFF, LLAMA_USE_PREBUILT_UI=OFF): llama-server serves the API without the embedded UI.  HTTPS model
  download at run time (llama -hf / -mu) is the user's action, through the image's OpenSSL 3.
- whisper.cpp without SDL2 (stream/command/talk-llama need it) and without libcurl.
"""
import re
import shutil
import tarfile
from pathlib import Path

from . import build as B
from . import noblesysroot as NS
from .common import ART, EX, QEMU, SRC, SVE_SHIM, TC, fetch, jobs, run, sha, utc, write_json
from .cupy import GFX_R36
from .pyext import BASE_ROOT

SYSROOT_REQUEST = ['libc6-dev', 'libssl-dev', 'libgomp1']
# checks: start commands; at least one of them prints which backends it loaded. programs: all that the build installs.
# tests/test_ggmlapps.py compares them with the links of the image.
APPS = {
    'llama.cpp': {
        'url': 'https://github.com/ggml-org/llama.cpp/archive/refs/tags/v0.9.0.tar.gz', 'file': 'llama.cpp-v0.9.0.tar.gz',
        'sha256': '5d0f1aaf55fd8629c29a55e81b7cb63b80239f83c33a580963071204896836a8', 'size': 39039875,
        'dir': 'llama.cpp-0.9.0', 'version': '0.9.0', 'prefix': '/opt/llama.cpp', 'license': 'MIT',
        'options': {'LLAMA_BUILD_TESTS': 'OFF', 'LLAMA_TESTS_INSTALL': 'OFF', 'LLAMA_BUILD_EXAMPLES': 'OFF',
                    'LLAMA_BUILD_TOOLS': 'ON', 'LLAMA_BUILD_SERVER': 'ON', 'LLAMA_BUILD_UI': 'OFF',
                    'LLAMA_USE_PREBUILT_UI': 'OFF', 'LLAMA_CONNECT': 'OFF', 'LLAMA_OPENSSL': 'ON',
                    'LLAMA_LLGUIDANCE': 'OFF', 'LLAMA_BUILD_COMMIT': 'v0.9.0', 'LLAMA_BUILD_NUMBER': '0'},
        'patch': 'llama.cpp-0.9.0-tools-with-loaded-backends.patch',
        'programs': 'llama llama-batched-bench llama-bench llama-cli llama-completion llama-cvector-generator '
                    'llama-export-lora llama-fit-params llama-gguf-split llama-imatrix llama-mtmd-cli '
                    'llama-perplexity llama-quantize llama-results llama-server llama-tokenize llama-tts',
        'checks': [['llama-cli', '--version'], ['llama-cli', '-lv', '5', '--list-devices'],
                   ['llama-export-lora', '--help'], ['llama-cvector-generator', '--help']]},
    'whisper.cpp': {
        'url': 'https://github.com/ggml-org/whisper.cpp/archive/refs/tags/v1.9.5.tar.gz', 'file': 'whisper.cpp-v1.9.5.tar.gz',
        'sha256': 'ff1a9053feb509ff9d7729703355541ae9690073a6b1c40eb692c962e0dc1720', 'size': 9626464,
        'dir': 'whisper.cpp-1.9.5', 'version': '1.9.5', 'prefix': '/opt/whisper.cpp', 'license': 'MIT',
        'options': {'WHISPER_BUILD_TESTS': 'OFF', 'WHISPER_BUILD_EXAMPLES': 'ON', 'WHISPER_BUILD_SERVER': 'ON',
                    'WHISPER_SDL2': 'OFF', 'WHISPER_CURL': 'OFF', 'WHISPER_COMMON_FFMPEG': 'OFF'},
        'programs': 'parakeet-cli parakeet-quantize whisper-bench whisper-cli whisper-quantize whisper-server '
                    'whisper-vad-speech-segments',
        'checks': [['whisper-cli', '--help'], ['whisper-bench', '--help']]},
}
COMMON = {'CMAKE_BUILD_TYPE': 'Release', 'BUILD_SHARED_LIBS': 'ON', 'CMAKE_INSTALL_LIBDIR': 'lib',
          'CMAKE_INSTALL_RPATH': '$ORIGIN/../lib', 'CMAKE_SKIP_BUILD_RPATH': 'OFF',
          'GGML_CUDA': 'ON', 'CMAKE_CUDA_ARCHITECTURES': '53-real', 'GGML_NATIVE': 'OFF', 'GGML_CPU_ARM_ARCH': 'armv8-a',
          'GGML_CUDA_NCCL': 'OFF', 'GGML_OPENMP': 'ON', 'GGML_CCACHE': 'OFF', 'GGML_BACKEND_DL': 'ON',
          'GGML_CPU_KLEIDIAI': 'OFF', 'GGML_CUDA_CCCL_VERSION': '',
          # ggml's memory pool on virtual memory reserves 32 GiB of addresses. The driver of the Nano refuses 4 GiB and more, and
          # every program stopped at its first computation on the GPU. With this option ggml takes its older pool.
          'GGML_CUDA_NO_VMM': 'ON'}
# libraries that only the SDK brings; no file but the CUDA module may need them
SDK_LIB = re.compile(r'lib(ggml-cuda|cuda|cudart|cublas|cublasLt)\.so')
# files that must not be in an install (models, test data)
MODEL_RX = re.compile(r'\.(gguf|bin|ggml|onnx|safetensors|pt|pth)$', re.I)

WRAP = '''#!/bin/sh
# generated by scripts/nano_reborn_sdk/ggmlapps.py: the cross compiler against the Noble sysroot
LD_LIBRARY_PATH="{tc}/usr/lib/x86_64-linux-gnu"; export LD_LIBRARY_PATH
case "$*" in -v|--version|-dumpversion|-dumpfullversion|-dumpmachine) exec "{real}" "$@" ;; esac
exec "{real}" --sysroot="{sysroot}" -L"{sysroot}/usr/lib/aarch64-linux-gnu" {extra} "$@"
'''


def compilers(ed):
    if ed == 'full':
        return B.GCC11 / 'aarch64-linux-gnu-gcc-11', B.GCC11 / 'aarch64-linux-gnu-g++-11'
    return TC / 'usr/bin/aarch64-linux-gnu-gcc', TC / 'usr/bin/aarch64-linux-gnu-g++'


def wrappers(ed, work, sysroot, top, app):
    w = work / 'bin'
    w.mkdir(parents=True, exist_ok=True)
    tgt = top / 'targets/aarch64-linux'
    # link-time only: libcuda.so.1 (the NEEDED of libggml-cuda) resolves to the toolkit stub; c1-link/libcuda.so.1
    # points at the driver, which is not part of the toolkit.  Nothing from this dir is installed.
    stub = work / 'link-stub'
    stub.mkdir(exist_ok=True)
    if not (stub / 'libcuda.so.1').is_symlink():
        (stub / 'libcuda.so.1').symlink_to(tgt / 'lib/stubs/libcuda.so')
    extra = (f'-ffile-prefix-map={work}=/{app}-build -ffile-prefix-map={top}=/usr/local/cuda '
             f'-Wl,-rpath-link,{top}/c1-link -Wl,-rpath-link,{tgt}/lib -Wl,-rpath-link,{stub} -Wl,--build-id=none')
    cc, cxx = compilers(ed)
    for name, real in (('cc', cc), ('cxx', cxx)):
        p = w / name
        p.write_text(WRAP.format(tc=TC, real=real, sysroot=sysroot, extra=extra))
        p.chmod(0o755)
    return w


def toolchain(work, sysroot, top, w):
    p = work / 'aarch64.toolchain.cmake'
    tgt = top / 'targets/aarch64-linux'
    p.write_text(f'''set(CMAKE_SYSTEM_NAME Linux)
set(CMAKE_SYSTEM_PROCESSOR aarch64)
set(CMAKE_SYSROOT "{sysroot}")
set(CMAKE_C_COMPILER "{w}/cc")
set(CMAKE_CXX_COMPILER "{w}/cxx")
set(CMAKE_CUDA_COMPILER "{top}/bin/nvcc")
set(CMAKE_CUDA_HOST_COMPILER "{w}/cxx")
set(CUDAToolkit_ROOT "{top}")
set(CMAKE_FIND_ROOT_PATH "{sysroot}" "{top}" "{tgt}")
set(CMAKE_FIND_ROOT_PATH_MODE_PROGRAM NEVER)
set(CMAKE_FIND_ROOT_PATH_MODE_LIBRARY ONLY)
set(CMAKE_FIND_ROOT_PATH_MODE_INCLUDE ONLY)
set(CMAKE_FIND_ROOT_PATH_MODE_PACKAGE ONLY)
''')
    return p


def cmake_options(app):
    a = APPS[app]
    return dict(COMMON, **a['options'], CMAKE_INSTALL_PREFIX=a['prefix'], GGML_BACKEND_DIR=a['prefix'] + '/lib')


def programs(app):
    """The programs of the app, with their paths in the image."""
    a = APPS[app]
    return sorted('%s/bin/%s' % (a['prefix'], n) for n in a['programs'].split())


def elf_audit(root):
    """Every ELF in the install: NEEDED, RUNPATH, cubins/PTX; build paths must not appear in any of them."""
    res = {}
    for p in sorted(root.rglob('*')):
        if p.is_file() and not p.is_symlink() and p.read_bytes()[:4] == b'\x7fELF':
            i = B.elf_info(p)
            res[p.relative_to(root).as_posix()] = {k: i[k] for k in ('sha256', 'bytes', 'needed', 'rpath', 'cubins', 'ptx')}
    return res


def qemu_checks(a, inst, top, ed, work):
    """Start the check commands under qemu in a root folder with the paths of the image: first as the image has it, without the
    CUDA module, then with the module, the edition libraries and the R36 libcuda.so.1. cuInit fails on the host (no GPU).
    Not a GPU result."""
    root = work / 'root'
    lp = ':'.join(str(x) for x in [top / 'targets/aarch64-linux/lib', *B.EDITIONS[ed]['stage_libs'], GFX_R36])
    out = []
    for sdk in (False, True):
        shutil.rmtree(root, ignore_errors=True)
        root.mkdir()
        (root / 'usr').symlink_to(BASE_ROOT / 'usr')
        (root / 'lib').symlink_to('usr/lib')
        app = root / a['prefix'].lstrip('/')
        shutil.copytree(inst, app, symlinks=True, ignore=None if sdk else shutil.ignore_patterns('libggml-cuda*'))
        env = {'PATH': '/usr/bin:/bin', 'LANG': 'C', **({'LD_LIBRARY_PATH': lp} if sdk else {})}
        for args in a['checks']:
            r = run([QEMU, '-L', root, app / 'bin' / args[0], *args[1:]], cwd=root, env=env, timeout=600)
            text = r['stdout'] + r['stderr']
            out.append({'args': args, 'sdk': sdk, 'exit_code': r['exit_code'], 'output': text[-3000:],
                        'loaded': re.findall(r'loaded (\w+) backend from', text)})
    shutil.rmtree(root)
    return out


def build_app(ed, out, sysroot, app):
    a = APPS[app]
    work = out / ed / app
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)
    top, tk = B.assemble_toolkit(ed, work)
    B.deterministic_nvvm(top)
    dev = B.install_dev(ed, top)
    w = wrappers(ed, work, sysroot, top, app)
    tc = toolchain(work, sysroot, top, w)
    arc = fetch(a['url'], SRC / 'dl' / a['file'], a['sha256'], a['size'])
    sd = work / 'src'
    sd.mkdir()
    with tarfile.open(arc) as t:
        t.extractall(sd, filter='data')
    src = sd / a['dir']
    if 'patch' in a:
        r = run(['patch', '-p1', '--batch', '--fuzz=0', '-i', EX / 'ggml' / a['patch']], cwd=src)
        if r['exit_code']:
            raise SystemExit('%s does not apply: %s' % (a['patch'], r['stdout']))
    o = cmake_options(app)
    env = {'PATH': '/usr/bin:/bin', 'LD_LIBRARY_PATH': str(TC / 'usr/lib/x86_64-linux-gnu'), 'LANG': 'C',
           'HOME': str(work / 'home'), 'SOURCE_DATE_EPOCH': '1760313600', 'GIT_CEILING_DIRECTORIES': str(sd),
           'NVCC_PREPEND_FLAGS': '-target-dir aarch64-linux' + (f' -I{SVE_SHIM}' if B.EDITIONS[ed]['sve_shim'] else ''),
           'TMPDIR': str(work / 'tmp')}
    (work / 'tmp').mkdir()
    (work / 'home').mkdir()
    bld = work / 'build'
    cfg = run(['cmake', '-S', src, '-B', bld, '-G', 'Ninja', f'-DCMAKE_TOOLCHAIN_FILE={tc}',
               *[f'-D{k}={v}' for k, v in o.items()]], env=env, timeout=1800)
    (work / 'configure.log').write_text(cfg['stdout'] + cfg['stderr'])
    rec = {'edition': ed, 'app': app, 'source': {k: a[k] for k in ('url', 'sha256', 'size', 'version', 'license')},
           'toolkit': {k: tk[k] for k in ('redist_manifest', 'nvcc_version')}, 'dev_links': dev['dev_links'],
           'options': o, 'nvcc_prepend': env['NVCC_PREPEND_FLAGS'], 'configure_rc': cfg['exit_code']}
    m = re.search(r'Using CMAKE_CUDA_ARCHITECTURES=(\S*)', cfg['stdout'])
    rec['cuda_architectures'] = m.group(1) if m else None
    if cfg['exit_code']:
        rec['log_tail'] = (cfg['stdout'] + cfg['stderr'])[-4000:]
        return rec
    b = run(['cmake', '--build', bld, '-j', jobs(10)], env=env, timeout=8 * 3600)
    (work / 'build.log').write_text(b['stdout'][-300000:] + b['stderr'][-100000:])
    rec['build_rc'] = b['exit_code']
    if b['exit_code']:
        rec['log_tail'] = (b['stdout'] + b['stderr'])[-4000:]
        return rec
    dest = work / 'install'
    shutil.rmtree(dest, ignore_errors=True)
    i = run(['cmake', '--install', bld], env=dict(env, DESTDIR=str(dest)), timeout=1800)
    rec['install_rc'] = i['exit_code']
    inst = dest / a['prefix'].lstrip('/')
    other = sorted(p.relative_to(dest).as_posix() for p in dest.rglob('*')
                   if not p.is_dir() and not p.is_relative_to(inst))
    rec['outside_prefix'] = other
    rec['files'] = {p.relative_to(dest).as_posix(): sha(p) for p in sorted(dest.rglob('*')) if p.is_file() and not p.is_symlink()}
    rec['links'] = {p.relative_to(dest).as_posix(): str(p.readlink()) for p in sorted(dest.rglob('*')) if p.is_symlink()}
    rec['bytes'] = sum(p.stat().st_size for p in dest.rglob('*') if p.is_file() and not p.is_symlink())
    rec['models'] = sorted(f for f in rec['files'] if MODEL_RX.search(f))
    rec['elf'] = elf_audit(dest)
    blob = str(work).encode()
    rec['build_path_leaks'] = sorted(f for f in rec['files'] if blob in (dest / f).read_bytes())
    rec['qemu'] = qemu_checks(a, inst, top, ed, work)
    rec['qemu_libcuda'] = {'dir': str(GFX_R36), 'libcuda.so.1': sha(GFX_R36 / 'libcuda.so.1')}
    shutil.rmtree(bld, ignore_errors=True)
    shutil.rmtree(work / 'tmp', ignore_errors=True)
    shutil.rmtree(sd, ignore_errors=True)
    return rec


def ok(rec):
    """pass: installed, the programs are those of APPS, which the image links, device code only sm_53 SASS (no PTX) and
    present in libggml-cuda, no other file needs an SDK library, RUNPATH only $ORIGIN/../lib, no files outside
    the prefix, no models, no build paths, and under qemu the tools start and load
    the CPU module without the SDK, and the CUDA module with it."""
    if rec.get('install_rc') != 0 or rec['outside_prefix'] or rec['models'] or rec['build_path_leaks']:
        return False
    if sorted('/' + f for f in rec['files'] if '/bin/' in f) != programs(rec['app']):
        return False
    cu = [k for k in rec['elf'] if re.search(r'lib/libggml-cuda\.so', k)]
    if not cu or rec['elf'][cu[0]]['cubins'] != ['sm_53']:
        return False
    for k, v in rec['elf'].items():
        if v['ptx'] or any(c != 'sm_53' for c in v['cubins']):
            return False
        if any(rp[1] != '$ORIGIN/../lib' for rp in v['rpath']):
            return False
        if k not in cu and any(SDK_LIB.match(n) for n in v['needed']):
            return False
    loaded = {sdk: {n for q in rec['qemu'] if q['sdk'] == sdk for n in q['loaded']} for sdk in (False, True)}
    return all(q['exit_code'] == 0 for q in rec['qemu']) and loaded == {False: {'CPU'}, True: {'CPU', 'CUDA'}}


def main(argv):
    out = Path(argv[0]).resolve() if argv else ART / f'ggmlapps-{utc()}'
    eds = [x for x in argv[1:] if x in B.EDITIONS] or ['modern', 'full']
    apps = [x for x in argv[1:] if x in APPS] or list(APPS)
    out.mkdir(parents=True, exist_ok=True)
    sysroot, pkgs = NS.build(out / 'sysroot', SYSROOT_REQUEST)
    rec = {'class': 'cross-build on the build host + start under QEMU (R36 libcuda, no GPU)', 'sysroot_packages': pkgs, 'builds': {}}
    for ed in eds:
        for app in apps:
            r = build_app(ed, out, sysroot, app)
            r['pass'] = ok(r) if r.get('install_rc') == 0 else False
            rec['builds'][f'{ed}/{app}'] = r
            print(ed, app, 'configure', r['configure_rc'], 'build', r.get('build_rc'), 'install', r.get('install_rc'),
                  'pass', r['pass'], flush=True)
            write_json(out / 'ggmlapps.json', rec)
    rec['pass'] = all(r['pass'] for r in rec['builds'].values())
    write_json(out / 'ggmlapps.json', rec)
    return 0 if rec['pass'] else 1
