"""Cross-builds of the Nano Reborn SDK on the build host.

"c1" is the folder of the CUDA and cuDNN run-time libraries of an edition (/opt/nvidia/EDITION/c1-ID on the board).  Per
edition, a CUDA toolkit tree is assembled: the x86_64 nvcc front end that earlier build steps unpack (host_stage below, same
version as the edition's aarch64 nvcc) + target include/lib trees unpacked from the same hash-locked linux-aarch64 redist
archives that the SDK uses + the library headers (from the Jetson -dev debs of the c1 run-time versions) + dev links to
NVIDIA's libraries (sha256 checked against manifests/cuda-runtime-libs.lock.json).  Samples
are built with sm_53 SASS only, the edition host compiler (Full: g++-11 + the glibc SVE shim; Modern: g++-13) and the
Noble arm64 -dev headers of the run-time libraries (GL/GLUT/EGL/X11/drm/FreeImage) from the signed Noble index.
"""
import json
import os
import re
import shutil
import tarfile
from pathlib import Path

from . import sources as S
from .common import (ART, EX, GCC11, PR, REF, ROOT, SRC, SVE_SHIM, TC, fetch, load_json, run, sha, utc, write_json)

CUOBJDUMP = REF / 'nvidia-modern-j122/stage-cuda129/tools/cuobjdump'          # x86_64 cuobjdump 12.6.3 (reads sm_53 cubins)
CUOBJDUMP_SHA = 'f0299c666460f826a01444f29f3c5ff889765199fc68069e8756c69d4deb661b'
REDIST = 'https://developer.download.nvidia.com/compute/cuda/redist/'
CUDA_CACHE_DIRS = [(ROOT / 'artifacts/release-images-cache/cuda'),
                   PR / 'downloads', SRC / 'cuda-redist']

EDITIONS = {
    'full': {
        'cuda': '11.8', 'samples': 'v11.8',
        'redist_manifest': ('cuda-redistrib_11.8.0.json', '941a950a4ab3b95311c50df7b3c8bca973e0cdda76fc2f4b456d2d5e4dac0281'),
        'host_stage': REF / 'nvidia-full-bundle/stage-jetson/cuda-11.8',
        'cxx': GCC11 / 'aarch64-linux-gnu-g++-11', 'sve_shim': True,
        'dev': ['full-cublas-dev', 'full-cufft-dev', 'full-curand-dev', 'full-cusolver-dev', 'full-cusparse-dev'],
        'cudnn_headers': ('full-cudnn-dev', 'usr/include/aarch64-linux-gnu', r'^cudnn.*_v8\.h$'),
        'cudnn_samples': ('full-cudnn-samples', 'usr/src/cudnn_samples_v8'),
        'c1_members': 'full', 'c1_id': 'c1-7a3db7f2887e',
        'c1_prefix': '/opt/nvidia/full/c1-7a3db7f2887e',
        'stage_libs': [REF / 'nvidia-full-bundle/stage-jetson/cuda-11.8/targets/aarch64-linux/lib',
                       REF / 'nvidia-full-bundle/stage-jetson/jetson/usr/lib/aarch64-linux-gnu',
                       REF / 'nvidia-full-bundle/stage-jetson/dla'],
    },
    'modern': {
        'cuda': '12.9', 'samples': 'v12.9',
        'redist_manifest': ('cuda-redistrib_12.9.2.json', '236b051e6c7915a31ed9da369ea74ddb5b0fbf77eb1dffc10640e7ce6ed10257'),
        'host_stage': REF / 'nvidia-modern-j122/stage-cuda129/cuda-12.9',
        'cxx': TC / 'usr/bin/aarch64-linux-gnu-g++', 'sve_shim': False,
        'dev': ['modern-cublas-dev', 'modern-cufft-dev', 'modern-curand-dev', 'modern-cusolver-dev', 'modern-cusparse-dev'],
        'cudnn_headers': ('modern-cudnn-headers', 'include', r'^cudnn.*\.h$'),
        'cudnn_samples': ('modern-cudnn-samples', 'usr/src/cudnn_samples_v9'),
        'c1_members': 'modern', 'c1_id': 'c1-6a0df8575d6e',
        'c1_prefix': '/opt/nvidia/modern/c1-6a0df8575d6e',
        'stage_libs': [REF / 'nvidia-modern-j122/stage-cuda129/cuda-12.9/targets/aarch64-linux/lib'],
    },
}
TOOLKIT_COMPONENTS = ['cuda_nvcc', 'cuda_cudart', 'cuda_cccl', 'cuda_nvtx', 'cuda_profiler_api']
# dev links the kit installs into <toolkit>/targets/aarch64-linux/lib (library names; targets from the lock)
DEV_LIBS = ['cublas', 'cublasLt', 'cufft', 'curand', 'cusolver', 'cusparse', 'cudnn']

# CUDA samples built by the kit (sources and libraries as in the upstream Makefile / CMakeLists.txt)
SAMPLES = {
    'deviceQuery': {'dir': 'Samples/1_Utilities/deviceQuery', 'src': ['deviceQuery.cpp'], 'libs': []},
    'bandwidthTest': {'dir': 'Samples/1_Utilities/bandwidthTest', 'src': ['bandwidthTest.cu'], 'libs': []},
    'vectorAdd': {'dir': 'Samples/0_Introduction/vectorAdd', 'src': ['vectorAdd.cu'], 'libs': []},
    'matrixMul': {'dir': 'Samples/0_Introduction/matrixMul', 'src': ['matrixMul.cu'], 'libs': []},
    'simpleCUFFT': {'dir': 'Samples/4_CUDA_Libraries/simpleCUFFT', 'src': ['simpleCUFFT.cu'], 'libs': ['-lcufft']},
    'nbody': {'dir': 'Samples/5_Domain_Specific/nbody', 'src': ['bodysystemcuda.cu', 'nbody.cpp', 'render_particles.cpp'],
              'libs': ['-lGL', '-lGLU', '-lglut'], 'flags': ['-ftz=true']},
    'simpleGL': {'dir': 'Samples/5_Domain_Specific/simpleGL', 'src': ['simpleGL.cu'], 'libs': ['-lGL', '-lGLU', '-lglut']},
    'EGLStream_CUDA_Interop': {'dir': 'Samples/2_Concepts_and_Techniques/EGLStream_CUDA_Interop',
                               'src': ['cuda_consumer.cpp', 'cuda_producer.cpp', 'eglstrm_common.cpp', 'main.cpp'],
                               'libs': ['-lEGL', '-lcuda']},
}
CUDNN_SAMPLES = {
    'mnistCUDNN': {'src': ['fp16_dev.cu', 'fp16_emu.cpp', 'mnistCUDNN.cpp'],
                   'libs': ['-lcublasLt', '-lcudart', '-lcublas', '-lcudnn', '-lfreeimage', '-lstdc++', '-lm']},
    'conv_sample': {'src': ['fp16_dev.cu', 'fp16_emu.cpp', 'conv_sample.cpp'],
                    'libs': ['-lcublasLt', '-lcudart', '-lcublas', '-lcudnn', '-lstdc++', '-lm']},
}
# Noble arm64 debs for the build sysroot (headers and link targets only; never installed by the kit)
SYSROOT_DEBS = ['libgl-dev', 'libgl1', 'libglx-dev', 'libglx0', 'libglvnd0', 'libegl-dev', 'libegl1', 'libgles-dev',
                'libgles2', 'libgles1', 'libopengl-dev', 'libopengl0', 'libglu1-mesa-dev', 'libglu1-mesa', 'libglut-dev',
                'libglut3.12', 'libx11-dev', 'libx11-6', 'x11proto-dev', 'libxext-dev', 'libxext6', 'libfreeimage-dev',
                'libfreeimage3', 'libdrm-dev', 'libdrm2', 'libxau-dev', 'libxdmcp-dev', 'libxcb1-dev', 'libxcb1',
                'libvulkan-dev', 'libvulkan1']


def cuobjdump():
    if sha(CUOBJDUMP) != CUOBJDUMP_SHA:
        raise SystemExit('cuobjdump sha mismatch')
    return CUOBJDUMP


# ---------------- toolkit ----------------
def redist_manifest(ed):
    name, want = EDITIONS[ed]['redist_manifest']
    p = fetch(REDIST + name.replace('cuda-redistrib_', 'redistrib_'), S.IDX / name, want)
    return load_json(p), {'name': name, 'sha256': want}


def redist_archive(m, comp):
    e = m[comp]['linux-aarch64']
    fn = Path(e['relative_path']).name
    for d in CUDA_CACHE_DIRS:
        if (d / fn).is_file() and sha(d / fn) == e['sha256']:
            return d / fn, e
    return fetch(REDIST + e['relative_path'], SRC / 'cuda-redist' / fn, e['sha256'], e['size']), e


def c1_members(ed):
    """basename -> sha256 of the regular files of the edition's c1 lib/ (manifests/cuda-runtime-libs.lock.json)."""
    m = load_json(ROOT / 'manifests/cuda-runtime-libs.lock.json')[EDITIONS[ed]['c1_members']]['members']
    return {Path(x['path']).name: x['sha256'] for x in m if x['type'] == 'file' and '/lib/' in x['path']}, \
           {Path(x['path']).name: x['target'] for x in m if x['type'] == 'symlink' and '/lib/' in x['path']}


def c1_soname_file(ed, soname_or_link):
    files, links = c1_members(ed)
    n = soname_or_link
    seen = 0
    while n in links and seen < 8:
        n = links[n]
        seen += 1
    if n not in files:
        raise SystemExit(f'{ed}: {soname_or_link} not a c1 file')
    return n, files[n]


def dev_link_targets(ed):
    """lib<name>.so -> c1 versioned file (the file the lock's links of that library end in)."""
    files, links = c1_members(ed)
    out = {}
    for lib in DEV_LIBS:
        cands = sorted(f for f in files if re.fullmatch(rf'lib{lib}\.so\.\d[\d.]*', f))
        if len(cands) != 1:
            raise SystemExit(f'{ed}: lib{lib} c1 file ambiguous: {cands}')
        out[f'lib{lib}.so'] = cands[0]
    return out


CICC_WRAPPER = r'''#!/usr/bin/python3 -I
# generated by scripts/nano_reborn_sdk/build.py (deterministic_nvvm): cicc/cudafe++ with a reproducible CUDA module id.
# `nvcc --dryrun` prints the commands nvcc runs: one of the two programs gets --gen_module_id_file, and both get the file
# with --module_id_file_name.  `nvcc --keep` leaves that file (*.module_id).  Two equal builds of a file with
# only anonymous-namespace kernels can give different ids, and so different objects.  Here the file is written first,
# from the source path relative to JSDK_MODID_ROOT (unique per translation unit) and the source bytes, in the form of
# the file that nvcc leaves, and both programs read it; device and host code use the same id.
import hashlib, os, re, sys
REAL = {real!r}
a = sys.argv[1:]
if '--gen_module_id_file' in a and '--module_id_file_name' in a and '--orig_src_path_name' in a:
    src = a[a.index('--orig_src_path_name') + 1]
    name = a[a.index('--orig_src_file_name') + 1] if '--orig_src_file_name' in a else os.path.basename(src)
    root = os.environ.get('JSDK_MODID_ROOT', '')
    rel = os.path.relpath(src, root) if root and os.path.abspath(src).startswith(os.path.abspath(root) + os.sep) else os.path.basename(src)
    stem = re.sub(r'[^A-Za-z0-9_]', '_', os.path.basename(name))
    with open(src, 'rb') as f:
        body = f.read()
    mid = '_%s_%d_%s_%s' % (hashlib.sha256(rel.encode()).hexdigest()[:8], len(stem), stem, hashlib.sha256(body).hexdigest()[:8])
    with open(a[a.index('--module_id_file_name') + 1], 'w') as f:
        f.write(mid)
    a.remove('--gen_module_id_file')
os.execv(REAL, [REAL] + a)
'''


def deterministic_nvvm(top):
    """Replace <top>/nvvm (a link to the stage nvvm) by a directory whose bin/cicc pins the CUDA module id, and
    <top>/bin/cudafe++ by the same wrapper (see CICC_WRAPPER); libdevice/include/lib64 stay links to the stage.
    Builds set JSDK_MODID_ROOT to their source root."""
    fe = top / 'bin/cudafe++'
    fe_real = fe.resolve()
    fe.unlink()
    fe.write_text(CICC_WRAPPER.format(real=str(fe_real)))
    fe.chmod(0o755)
    real = (top / 'nvvm').resolve()
    (top / 'nvvm').unlink()
    d = top / 'nvvm'
    (d / 'bin').mkdir(parents=True)
    for n in sorted(real.iterdir()):
        if n.name != 'bin':
            (d / n.name).symlink_to(n)
    w = d / 'bin/cicc'
    w.write_text(CICC_WRAPPER.format(real=str(real / 'bin/cicc')))
    w.chmod(0o755)
    return w


def assemble_toolkit(ed, out):
    """out/toolkit/cuda-<v>: bin (links to the host stage front end), nvvm (link), targets/aarch64-linux/{include,lib}."""
    c = EDITIONS[ed]
    top = out / 'toolkit' / f'cuda-{c["cuda"]}'
    shutil.rmtree(top, ignore_errors=True)
    tgt = top / 'targets/aarch64-linux'
    (top / 'bin').mkdir(parents=True)
    for p in sorted((c['host_stage'] / 'bin').iterdir()):
        if p.name == 'nvcc.profile':
            shutil.copyfile(p, top / 'bin' / p.name)
        else:
            (top / 'bin' / p.name).symlink_to(p.resolve())
    (top / 'nvvm').symlink_to((c['host_stage'] / 'nvvm').resolve())
    m, mrec = redist_manifest(ed)
    rec = {'redist_manifest': mrec, 'archives': [], 'host_front_end': str(c['host_stage']),
           'nvcc_version': run([top / 'bin/nvcc', '--version'])['stdout'].strip().splitlines()[-1]}
    for comp in TOOLKIT_COMPONENTS:
        arc, e = redist_archive(m, comp)
        n = 0
        with tarfile.open(arc) as t:
            for mem in t.getmembers():
                rel = mem.name.split('/', 1)[1] if '/' in mem.name else ''
                if not rel.startswith(('include/', 'lib/')):
                    continue
                dst = tgt / rel
                if mem.isdir():
                    continue
                dst.parent.mkdir(parents=True, exist_ok=True)
                if dst.exists() or dst.is_symlink():
                    raise SystemExit(f'toolkit collision {rel}')
                if mem.issym():
                    dst.symlink_to(mem.linkname)
                elif mem.isfile():
                    dst.write_bytes(t.extractfile(mem).read())
                n += 1
        rec['archives'].append({'component': comp, 'version': m[comp]['version'], 'archive': arc.name,
                                'sha256': e['sha256'], 'members': n})
    # as the edition image: <top>/include and <top>/lib64 point into the target tree
    (top / 'include').symlink_to('targets/aarch64-linux/include')
    (top / 'lib64').symlink_to('targets/aarch64-linux/lib')
    rec['toolkit_include_files'] = sorted(p.relative_to(tgt / 'include').as_posix()
                                          for p in (tgt / 'include').rglob('*') if not p.is_dir())
    return top, rec


def dev_headers(ed):
    """(relpath under the toolkit include dir) -> source path, from the kit's -dev extracts; collisions refused."""
    c = EDITIONS[ed]
    out = {}
    for name in c['dev']:
        x, m = S.jetson_deb(name)
        base = x / 'tree' / f'usr/local/cuda-{m["package"].rsplit("-", 2)[-2]}.{m["package"].rsplit("-", 1)[-1]}/targets/aarch64-linux/include'
        for p in sorted(base.rglob('*')):
            if p.is_file() or p.is_symlink():
                rel = p.relative_to(base).as_posix()
                if rel in out:
                    raise SystemExit(f'{ed}: header {rel} in two -dev debs')
                out[rel] = p
    name, sub, rx = c['cudnn_headers']
    x, m = (S.jetson_deb(name) if name.startswith('full') else S.cudnn_headers())
    base = x / 'tree' / sub
    for p in sorted(base.iterdir()):
        if re.match(rx, p.name):
            # Jetson cudnn8-dev ships cudnn_*_v8.h (alternatives make /usr/include/cudnn*.h); install the plain names
            rel = re.sub(r'_v8\.h$', '.h', p.name) if ed == 'full' else p.name
            if rel in out:
                raise SystemExit(f'{ed}: {rel} duplicated')
            out[rel] = p
    return out


def install_dev(ed, top):
    tgt = top / 'targets/aarch64-linux'
    hdrs = dev_headers(ed)
    tk = set(p.relative_to(tgt / 'include').as_posix() for p in (tgt / 'include').rglob('*') if not p.is_dir())
    coll = sorted(set(hdrs) & tk)
    if coll:
        raise SystemExit(f'{ed}: kit headers collide with the edition toolkit: {coll[:5]}')
    for rel, src in hdrs.items():
        dst = tgt / 'include' / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        if src.is_symlink():
            dst.symlink_to(os.readlink(src))
        else:
            shutil.copyfile(src, dst)
    # dev links -> the downloaded libraries (sha256 checked)
    files, _ = c1_members(ed)
    links = dev_link_targets(ed)
    linkdir = top / 'c1-link'
    linkdir.mkdir(exist_ok=True)
    rec = {}
    for link, f in links.items():
        cand = [d / f for d in EDITIONS[ed]['stage_libs'] if (d / f).is_file()]
        if not cand:
            raise SystemExit(f'{ed}: {f} not found in the stage')
        if sha(cand[0]) != files[f]:
            raise SystemExit(f'{ed}: stage {f} differs from c1')
        (linkdir / f).symlink_to(cand[0].resolve())
        (tgt / 'lib' / link).symlink_to(Path('../../../c1-link') / f)
        rec[link] = {'c1_file': f, 'sha256': files[f], 'card_target': f'{EDITIONS[ed]["c1_prefix"]}/lib/{f}'}
    # every other c1 file and link name of the lock, for the linker's -rpath-link search
    for f in files:
        for d in EDITIONS[ed]['stage_libs']:
            if (d / f).is_file() and not (linkdir / f).exists() and sha(d / f) == files[f]:
                (linkdir / f).symlink_to((d / f).resolve())
                break
    _, c1links = c1_members(ed)
    for l, t in c1links.items():
        if not (linkdir / l).exists() and not (linkdir / l).is_symlink():
            (linkdir / l).symlink_to(t)
    return {'headers': {rel: sha(p) for rel, p in sorted(hdrs.items()) if not p.is_symlink()},
            'header_links': {rel: os.readlink(p) for rel, p in sorted(hdrs.items()) if p.is_symlink()},
            'dev_links': rec}


# ---------------- sysroot ----------------
def sysroot(out):
    sr = out / 'sysroot'
    shutil.rmtree(sr, ignore_errors=True)
    rec = []
    for pkg in SYSROOT_DEBS:
        deb, e = S.noble_deb(pkg)
        from .common import deb_extract
        deb_extract(deb, sr, lambda rel: rel.startswith(('usr/include/', 'usr/lib/aarch64-linux-gnu/')) and
                    not rel.startswith('usr/lib/aarch64-linux-gnu/pkgconfig'))
        rec.append(e)
    return sr, rec


# ---------------- compile ----------------
def env_for(ed):
    path = [str(TC / 'usr/bin'), '/usr/bin', '/bin']
    if ed == 'full':
        path.insert(0, str(GCC11))
    return {'PATH': ':'.join(path), 'LD_LIBRARY_PATH': str(TC / 'usr/lib/x86_64-linux-gnu'), 'LANG': 'C',
            'SOURCE_DATE_EPOCH': '1760313600', 'TMPDIR': os.environ.get('TMPDIR', '/tmp')}


def nvcc_cmd(ed, top, sr, srcs, outbin, inc, libs, extra=(), workdir=None):
    c = EDITIONS[ed]
    cmd = [top / 'bin/nvcc', '-target-dir', 'aarch64-linux', '-ccbin', c['cxx'], '-m64', '--threads', '0',
           '-gencode', 'arch=compute_53,code=sm_53', '-O2']
    if c['sve_shim']:
        cmd += ['-I', SVE_SHIM]
    cmd += [f'-I{i}' for i in inc] + ['-I', sr / 'usr/include', *extra]
    broot = Path(top).parents[2]      # the build output root (A/B builds differ only here)
    cmd += ['-Xcompiler', f'--sysroot={TC},-ffile-prefix-map={broot}=/nano-reborn-sdk-build,-ffile-prefix-map={top}=/usr/local/cuda,'
                          f'-ffile-prefix-map={workdir}=.']
    cmd += ['-o', outbin, *srcs]
    cmd += ['-Xlinker', f'--sysroot={TC}', '-Xlinker', '--allow-shlib-undefined', '-Xlinker', '--build-id=none',
            '-L', top / 'targets/aarch64-linux/lib', '-L', top / 'targets/aarch64-linux/lib/stubs',
            '-L', sr / 'usr/lib/aarch64-linux-gnu', '-Xlinker', f'-rpath-link={top / "c1-link"}', *libs]
    r = run(cmd, cwd=workdir, env=env_for(ed), timeout=1800)
    if r['exit_code'] == 0 and Path(outbin).is_file():
        NORM[str(outbin)] = normalise(outbin)
    return r


NORM = {}
TMPXFT = re.compile(rb'tmpxft_[0-9a-f]{8}_[0-9a-f]{8}([-_])')


def normalise(p):
    """nvcc names its intermediate C++ file tmpxft_<pid hex>_<n>-..., and that name survives in .strtab (the static
    initialiser symbol _GLOBAL__sub_I_tmpxft_...).  Replace the process-unique part with zeros (same length, local
    symbol name only) so two builds are byte-identical."""
    b = Path(p).read_bytes()
    nb, n = TMPXFT.subn(lambda m: b'tmpxft_00000000_00000000' + m.group(1), b)
    if n:
        Path(p).write_bytes(nb)
    return n


def elf_info(p):
    d = run([TC / 'usr/bin/aarch64-linux-gnu-readelf', '-d', '-W', p], env={'LD_LIBRARY_PATH': str(TC / 'usr/lib/x86_64-linux-gnu')})
    needed = re.findall(r'\(NEEDED\)\s+Shared library: \[(.+?)\]', d['stdout'])
    rp = re.findall(r'\((RPATH|RUNPATH)\)\s+Library r\w*path: \[(.+?)\]', d['stdout'])
    cu = run([cuobjdump(), '--list-elf', p])
    px = run([cuobjdump(), '--list-ptx', p])
    return {'sha256': sha(p), 'bytes': p.stat().st_size, 'needed': needed, 'rpath': rp, 'tmpxft_normalised': NORM.get(str(p), 0),
            'cubins': sorted(set(re.findall(r'sm_\d+', cu['stdout']))), 'ptx': sorted(set(re.findall(r'sm_\d+', px['stdout'])))}


def build_samples(ed, top, sr, out):
    c = EDITIONS[ed]
    x, m = S.cuda_samples(c['samples'])
    src = out / ed / 'cuda-samples-src'
    shutil.rmtree(src, ignore_errors=True)
    shutil.copytree(x / 'tree', src, symlinks=True)
    bindir = out / ed / 'cuda-samples-bin'
    bindir.mkdir(parents=True, exist_ok=True)
    res = {}
    for name, s in SAMPLES.items():
        d = src / s['dir']
        r = nvcc_cmd(ed, top, sr, s['src'], bindir / name, [src / 'Common'], s['libs'], s.get('flags', []), workdir=d)
        ok = r['exit_code'] == 0 and (bindir / name).is_file()
        res[name] = {'exit_code': r['exit_code'], 'log_tail': (r['stdout'] + r['stderr'])[-1500:]}
        if ok:
            res[name].update(elf_info(bindir / name))
    return res


def build_cudnn(ed, top, sr, out):
    c = EDITIONS[ed]
    name, sub = c['cudnn_samples']
    x, m = S.cuda_repo_deb(name) if ed == 'modern' else S.jetson_deb(name)
    src = out / ed / 'cudnn-samples-src'
    shutil.rmtree(src, ignore_errors=True)
    shutil.copytree(x / 'tree' / sub, src, symlinks=True)
    bindir = out / ed / 'cudnn-samples-bin'
    bindir.mkdir(parents=True, exist_ok=True)
    res = {}
    for nm, s in CUDNN_SAMPLES.items():
        d = src / nm
        r = nvcc_cmd(ed, top, sr, s['src'], bindir / nm, [d], s['libs'], ['-std=c++11'], workdir=d)
        res[nm] = {'exit_code': r['exit_code'], 'log_tail': (r['stdout'] + r['stderr'])[-1500:]}
        if r['exit_code'] == 0:
            res[nm].update(elf_info(bindir / nm))
    return res


def build_interop(ed, top, sr, out):
    bindir = out / ed / 'bin'
    bindir.mkdir(parents=True, exist_ok=True)
    work = out / ed / 'interop-src'
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)
    shutil.copyfile(EX / 'src/jsdk_gl_interop.cu', work / 'jsdk_gl_interop.cu')
    r = nvcc_cmd(ed, top, sr, ['jsdk_gl_interop.cu'], bindir / 'jsdk_gl_interop', [], ['-lEGL', '-lGLESv2'], [], workdir=work)
    rec = {'exit_code': r['exit_code'], 'log_tail': (r['stdout'] + r['stderr'])[-1500:]}
    if r['exit_code'] == 0:
        rec.update(elf_info(bindir / 'jsdk_gl_interop'))
    return rec


def build_vkcompute(out, sr):
    """jsdk_vkcompute, the Vulkan compute test program, cross-built against the Noble Vulkan loader headers/link target of the
    build sysroot (libvulkan-dev 1.3.275, never installed)."""
    bindir = out / 'common/bin'
    bindir.mkdir(parents=True, exist_ok=True)
    exe = bindir / 'jsdk_vkcompute'
    r = run([TC / 'usr/bin/aarch64-linux-gnu-gcc', f'--sysroot={TC}', '-O2', '-Wall', '-Wextra', '-Werror',
             '-Wno-missing-field-initializers', '-std=gnu11',
             f'-ffile-prefix-map={EX}=.', f'-I{sr}/usr/include', '-o', exe, EX / 'src/jsdk_vkcompute.c',
             f'-L{sr}/usr/lib/aarch64-linux-gnu', '-lvulkan', '-Wl,--build-id=none'], env=env_for('modern'))
    rec = {'exit_code': r['exit_code'], 'log_tail': (r['stdout'] + r['stderr'])[-1500:],
           'source_sha256': sha(EX / 'src/jsdk_vkcompute.c'),
           'origin': {'commit': 'board tests d56282b', 'path': 'examples/diag/vkcompute/vkcompute.c',
                      'sha256': 'c9e3ea9a0c713fb6816c3294580252d51c746be1536ec5dba2fd67501ce29351'}}
    if r['exit_code'] == 0:
        rec.update(elf_info(exe))
        rec['path'] = str(exe)
    return rec


CUPTI_SONAME = {'full': 'libcupti.so.11.8', 'modern': 'libcupti.so.12'}
CUPTI_FILE = {'full': 'libcupti.so.2022.3.0', 'modern': 'libcupti.so.2025.2.1'}   # in the stage_libs folders of the edition


def cupti_file(ed):
    for d in EDITIONS[ed]['stage_libs']:
        if (Path(d) / CUPTI_FILE[ed]).is_file():
            return Path(d) / CUPTI_FILE[ed]
    raise SystemExit(f'no {CUPTI_FILE[ed]} in the {ed} stage')


def build_cupti_probe(ed, top, sr, out):
    """The CUPTI activity probe, linked with the edition's CUPTI."""
    bindir = out / ed / 'bin'
    bindir.mkdir(parents=True, exist_ok=True)
    work = out / ed / 'cupti-src'
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)
    shutil.copyfile(EX / 'src/jsdk_cupti_probe.cu', work / 'jsdk_cupti_probe.cu')
    r = nvcc_cmd(ed, top, sr, ['jsdk_cupti_probe.cu'], bindir / 'jsdk_cupti_probe', [],
                 ['-Xlinker', cupti_file(ed)], [], workdir=work)
    rec = {'exit_code': r['exit_code'], 'log_tail': (r['stdout'] + r['stderr'])[-1500:], 'cupti_soname': CUPTI_SONAME[ed]}
    if r['exit_code'] == 0:
        rec.update(elf_info(bindir / 'jsdk_cupti_probe'))
    return rec


def build_edition(ed, out, sr):
    top, tk = assemble_toolkit(ed, out / ed)
    dev = install_dev(ed, top)
    rec = {'toolkit': tk, 'dev': dev, 'samples': build_samples(ed, top, sr, out),
           'cudnn_samples': build_cudnn(ed, top, sr, out), 'interop': build_interop(ed, top, sr, out),
           'cupti_probe': build_cupti_probe(ed, top, sr, out)}
    return rec


def main(argv):
    out = Path(argv[0]).resolve() if argv else ART / f'build-{utc()}'
    out.mkdir(parents=True, exist_ok=True)
    sr, srec = sysroot(out)
    res = {'class': 'cross-build on the build host', 'out': str(out), 'sysroot_debs': srec, 'editions': {}}
    for ed in EDITIONS:
        res['editions'][ed] = build_edition(ed, out, sr)
    from . import mmapi
    res['mmapi'] = mmapi.build(out, sr)
    # VPI 1.2.3 of R32 in a folder of its own: libraries, headers, samples and the check program
    from . import vpi1
    res['vpi1'] = vpi1.build(out)
    # cuda-gdb 10.2 of R32 in a folder of its own and its CUDA 10.2 sm_53 programs
    from . import cudagdb10 as CG
    res['cudagdb10'] = CG.build(out)
    # the R32.7.6 Argus camera software in a folder of its own: stock files, bridge plugin, LD_AUDIT guard, argus_camera
    from . import argus as AR
    res['argus'] = AR.build(out)
    # Vulkan compute test program
    res['vkcompute'] = build_vkcompute(out, sr)
    write_json(out / 'build.json', res)
    bad = [f'{ed}:{k}:{n}' for ed, e in res['editions'].items() for k in ('samples', 'cudnn_samples')
           for n, v in e[k].items() if v['exit_code']]
    bad += [f'{ed}:interop' for ed, e in res['editions'].items() if e['interop']['exit_code']]
    bad += [f'{ed}:cupti_probe' for ed, e in res['editions'].items()
            if e['cupti_probe']['exit_code'] or CUPTI_SONAME[ed] not in e['cupti_probe'].get('needed', [])]
    bad += [f'mmapi:{n}' for n, v in res['mmapi']['samples'].items() if v['exit_code']]
    if any(res['vpi1'][k]['exit_code'] for k in ('check', 'algos', 'demo')):
        bad.append('vpi1')
    bad += ['cudagdb10:' + x for x in CG.ok(res['cudagdb10'])]
    bad += ['argus:' + x for x in AR.ok(res['argus'])]
    vk = res['vkcompute']
    if (vk['exit_code'] or 'libvulkan.so.1' not in vk.get('needed', [])
            or set(vk['needed']) - {'libvulkan.so.1', 'libc.so.6', 'ld-linux-aarch64.so.1'}):
        bad.append('vkcompute')
    print(out / 'build.json', 'FAIL ' + ' '.join(bad) if bad else 'all built')
    return 1 if bad else 0
