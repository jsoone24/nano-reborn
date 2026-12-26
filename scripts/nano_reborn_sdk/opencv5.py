"""OpenCV 5.1.0 + opencv_contrib 5.1.0 CUDA modules, one build per edition (cross-build on the build host).

The OpenCV 4.14.0 of opencv.py is the same for both editions and has no CUDA.  OpenCV 5.1.0 (Apache-2.0, released
2026-11-06) is built per edition with:
- CUDA: the edition toolkit front end (Full 11.8 + host g++-11 with the SVE shim, Modern 12.9 + g++-13),
  CUDA_ARCH_BIN=5.3 and CUDA_ARCH_PTX empty (sm_53 code only), static cudart;
- cuBLAS / cuFFT / cuDNN: the dev links to the c1 run-time libraries (build.install_dev), so the libraries it links are
  the edition's own (Full cuBLAS 11.6.6 / cuDNN 8.6.0, Modern cuBLAS 12.2.5 / cuDNN 9.10.2); OPENCV_DNN_CUDA on;
- NPP: the Jetson NPP of the edition (Full 11.4.0.287 at
  /opt/nvidia/full/npp-11.4.0.287/lib, Modern 12.2.1.4 at /opt/nvidia/modern/npp-12.2.1.4/lib, both in the image's
  ld.so.conf), headers from the matching libnpp-dev deb;
- the opencv_contrib CUDA modules (cudev, cudaarithm, cudafilters, cudaimgproc, cudawarping, cudafeatures2d,
  cudaoptflow, cudastereo, cudabgsegm, cudaobjdetect, cudalegacy) and the contrib modules they need (optflow,
  ximgproc, xobjdetect).  cudacodec is not built: it needs the desktop Video Codec SDK (NVCUVID/NVENC), which Jetson
  does not have (Jetson hardware video is the Multimedia API / GStreamer path).
- the same non-CUDA options as 4.14 (GStreamer, GTK3, FFmpeg, V4L, Python 3.12 against numpy 1.26.4).  The FFmpeg is the kit's
  LGPL build, never Ubuntu's GPL build (opencv.stage_ffmpeg).
OpenCV 5 installs include/opencv5, lib/cmake/opencv5, opencv5.pc and libopencv_*.so.501, so the 4.14 run-time
libraries (.so.414, for the VPI 1.2 samples) can stay in the same folder.
The CUDA builds are part of the SDK payload and lie in /opt/nano-reborn/opencv-cuda (CUDA_PREFIX).

main_cpu (nano-reborn-sdk-kit.py opencv5cpu) builds the same sources and options without CUDA and without the contrib CUDA modules.
That build needs no NVIDIA file. The images install it in /usr/local as their default OpenCV.
"""
import re
import shutil
import tarfile
import zipfile
from pathlib import Path

from . import build as B
from . import noblesysroot as NS
from . import sources as S
from .common import ART, SRC, SVE_SHIM, TC, fetch, jobs, run, sha, utc, write_json
from .opencv import (DEV_REQUEST, KIT_FFMPEG, NUMPY_SHA, NUMPY_WHEEL, OPTIONS as OPTIONS4, downloads, ffmpeg_links, ffmpeg_ok,
                     neutral_build_info, pkgconfig_dirs, rpath_link, seed_cache, stage_ffmpeg, video_check)

VERSION = '5.1.0'
OPENCV = ('https://github.com/opencv/opencv/archive/refs/tags/5.1.0.tar.gz', 'opencv-5.1.0.tar.gz',
          '638c1dae7e37e45afea21aa217dc667ad7cf57acc66cdf652c074f1e0e5ad6d2', 83196865)
CONTRIB = ('https://github.com/opencv/opencv_contrib/archive/refs/tags/5.1.0.tar.gz', 'opencv_contrib-5.1.0.tar.gz',
           '6aee68285f0e7b7bf77d3656bc6568820c6f15704860fc0922def357d40ebeff', 72475290,
           'b67a855188a3d683813731010f6d39ac614733a4')
CUDA_MODULES = ['cudev', 'cudaarithm', 'cudafilters', 'cudaimgproc', 'cudawarping', 'cudafeatures2d', 'cudaoptflow',
                'cudastereo', 'cudabgsegm', 'cudaobjdetect', 'cudalegacy']
CONTRIB_DEPS = ['optflow', 'ximgproc', 'xobjdetect']
NPP = {'full': ('full-npp', 'full-npp-dev', '11.4', '/opt/nvidia/full/npp-11.4.0.287/lib'),
       'modern': ('modern-npp', 'modern-npp-dev', '12.2', '/opt/nvidia/modern/npp-12.2.1.4/lib')}
SOVERSION = '501'
# The CUDA build has the same library names as the CPU build in /usr/local, so it has its own folder. The first RUNPATH
# entry makes its libraries find each other there, the second one finds the kit's FFmpeg.
CUDA_PREFIX = '/opt/nano-reborn/opencv-cuda'
CUDA_RUNPATH = f'{CUDA_PREFIX}/lib:{KIT_FFMPEG}/lib'


def options(ed):
    o = dict(OPTIONS4)
    o.update({'CMAKE_INSTALL_PREFIX': CUDA_PREFIX, 'WITH_CUDA': 'ON', 'OPENCV_CUDA_FORCE_BUILTIN_CMAKE_MODULE': 'ON', 'CUDA_ARCH_BIN': '5.3', 'CUDA_ARCH_PTX': '',
              'CUDA_FAST_MATH': 'OFF', 'WITH_CUBLAS': 'ON', 'WITH_CUFFT': 'ON', 'WITH_CUDNN': 'ON', 'OPENCV_DNN_CUDA': 'ON',
              'WITH_NVCUVID': 'OFF', 'WITH_NVCUVENC': 'OFF', 'BUILD_opencv_cudacodec': 'OFF', 'CUDA_USE_STATIC_CUDA_RUNTIME': 'ON',
              'BUILD_opencv_world': 'OFF', 'OPENCV_FORCE_3RDPARTY_BUILD': 'OFF', 'BUILD_opencv_java': 'OFF', 'BUILD_opencv_js': 'OFF'})
    return o


def cpu_options():
    o = {k: v for k, v in options(None).items() if not k.startswith(('CUDA_', 'WITH_CU', 'WITH_NVCU', 'OPENCV_CUDA'))}
    o.update({'CMAKE_INSTALL_PREFIX': '/usr/local', 'WITH_CUDA': 'OFF', 'OPENCV_DNN_CUDA': 'OFF'})
    return o


def toolchain(work, sysroot, top=None):
    p = work / 'aarch64.toolchain.cmake'
    ld = (f'-L{sysroot}/usr/lib/aarch64-linux-gnu -L{sysroot}/lib/aarch64-linux-gnu -Wl,--build-id=none '
          f'{rpath_link(sysroot)}')
    find = f'"{sysroot}"'
    if top:
        tgt = top / 'targets/aarch64-linux'
        ld += f' -Wl,-rpath-link,{top}/c1-link -Wl,-rpath-link,{tgt}/lib -Wl,--enable-new-dtags,-rpath,{CUDA_RUNPATH}'
        find += f' "{top}" "{tgt}"'
    else:
        ld += f' -Wl,--enable-new-dtags,-rpath,{KIT_FFMPEG}/lib'
    p.write_text(f'''set(CMAKE_SYSTEM_NAME Linux)
set(CMAKE_SYSTEM_PROCESSOR aarch64)
set(CMAKE_SYSROOT "{sysroot}")
set(CMAKE_C_COMPILER "{TC}/usr/bin/aarch64-linux-gnu-gcc")
set(CMAKE_CXX_COMPILER "{TC}/usr/bin/aarch64-linux-gnu-g++")
set(CMAKE_C_FLAGS_INIT "-ffile-prefix-map={work.parent}=/opencv-build")
set(CMAKE_CXX_FLAGS_INIT "-ffile-prefix-map={work.parent}=/opencv-build")
set(CMAKE_FIND_ROOT_PATH {find})
set(CMAKE_FIND_ROOT_PATH_MODE_PROGRAM NEVER)
set(CMAKE_FIND_ROOT_PATH_MODE_LIBRARY ONLY)
set(CMAKE_FIND_ROOT_PATH_MODE_INCLUDE ONLY)
set(CMAKE_FIND_ROOT_PATH_MODE_PACKAGE ONLY)
set(CMAKE_SHARED_LINKER_FLAGS_INIT "{ld}")
set(CMAKE_EXE_LINKER_FLAGS_INIT "{ld}")
set(CMAKE_MODULE_LINKER_FLAGS_INIT "{ld}")
''')
    return p


def stage_npp(ed, top):
    """NPP headers + libraries (with lib*.so dev links) into the toolkit target tree.  -> record."""
    rt, dev, ver, card = NPP[ed]
    tgt = top / 'targets/aarch64-linux'
    rec = {'card_dir': card}
    for name, sub in ((dev, 'include'), (rt, 'lib')):
        x, m = S.jetson_deb(name)
        base = x / 'tree' / f'usr/local/cuda-{ver}/targets/aarch64-linux' / sub
        rec[name] = (m['package'], m['version'], m['sha256'])
        for p in sorted(base.iterdir()):
            q = tgt / sub / p.name
            if q.exists() or q.is_symlink():
                raise SystemExit(f'{ed}: NPP {sub}/{p.name} collides with the toolkit')
            if p.is_symlink():
                q.symlink_to(p.readlink())
            else:
                q.symlink_to(p)
            if sub == 'lib' and p.is_symlink() and re.fullmatch(r'libnpp\w+\.so\.\d+', p.name):
                (tgt / 'lib' / p.name.rsplit('.', 1)[0]).symlink_to(p.name)
    rec['libs'] = sorted(p.name for p in (tgt / 'lib').glob('libnpp*'))
    return rec


def common_options(sysroot, contrib, npdir, modules):
    return {'OPENCV_EXTRA_MODULES_PATH': ';'.join(str(contrib / 'modules' / m) for m in modules),
            'PYTHON3_EXECUTABLE': '/usr/bin/python3', 'PYTHON3_INCLUDE_PATH': f'{sysroot}/usr/include/python3.12',
            'PYTHON3_LIBRARIES': f'{sysroot}/usr/lib/aarch64-linux-gnu/libpython3.12.so',
            'PYTHON3_NUMPY_INCLUDE_DIRS': f'{npdir}/numpy/core/include',
            'PYTHON3_CVPY_SUFFIX': '.cpython-312-aarch64-linux-gnu.so'}


def build_env(sysroot, work):
    (work / 'tmp').mkdir()
    return {'PATH': '/usr/bin:/bin', 'LD_LIBRARY_PATH': str(TC / 'usr/lib/x86_64-linux-gnu'), 'LANG': 'C',
            'PKG_CONFIG_SYSROOT_DIR': str(sysroot), 'SOURCE_DATE_EPOCH': '1760313600',
            'PKG_CONFIG_LIBDIR': pkgconfig_dirs(sysroot),
            'PKG_CONFIG_PATH': '', 'TMPDIR': str(work / 'tmp')}


def build_edition(ed, out, sysroot, src, contrib, npdir):
    work = out / ed
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)
    top, tk = B.assemble_toolkit(ed, work)
    dev = B.install_dev(ed, top)
    npp = stage_npp(ed, top)
    tc = toolchain(work, sysroot, top)
    tgt = top / 'targets/aarch64-linux'
    c = B.EDITIONS[ed]
    nvflags = [f'-Xcompiler=--sysroot={sysroot}', f'-Xcompiler=-ffile-prefix-map={out}=/opencv-build']
    if c['sve_shim']:
        nvflags += [f'-I{SVE_SHIM}']
    o = options(ed)
    o.update({'CUDA_TOOLKIT_ROOT_DIR': top, 'CUDA_TOOLKIT_TARGET_DIR': tgt, 'CUDA_HOST_COMPILER': c['cxx'],
              'CUDA_NVCC_FLAGS': ';'.join(nvflags), 'CUDNN_INCLUDE_DIR': tgt / 'include', 'CUDNN_LIBRARY': tgt / 'lib/libcudnn.so',
              **common_options(sysroot, contrib, npdir, CUDA_MODULES + CONTRIB_DEPS)})
    env = dict(build_env(sysroot, work), NVCC_PREPEND_FLAGS='-target-dir aarch64-linux')
    bld = work / 'build'
    cfg = run(['cmake', '-S', src, '-B', bld, '-G', 'Ninja', f'-DCMAKE_TOOLCHAIN_FILE={tc}',
               *[f'-D{k}={v}' for k, v in o.items()]], env=env, timeout=1800)
    (work / 'configure.log').write_text(cfg['stdout'] + cfg['stderr'])
    rec = {'edition': ed, 'toolkit': {k: tk[k] for k in ('redist_manifest', 'nvcc_version')}, 'npp': npp,
           'dev_links': dev['dev_links'], 'options': {k: str(v) for k, v in o.items()}, 'configure_rc': cfg['exit_code']}
    if cfg['exit_code']:
        rec['log_tail'] = (cfg['stdout'] + cfg['stderr'])[-4000:]
        return rec
    video_check(cfg['stdout'])
    rec['downloads'] = downloads(src, DOWNLOADS)
    neutral_build_info(bld, out)
    rec.update(summary(cfg['stdout']))
    rec = compile_install(rec, work, bld, env, work / 'install')
    if rec.get('install_rc') == 0:
        rec['ffmpeg_links'] = ffmpeg_links(work / 'install' / CUDA_PREFIX.lstrip('/') / 'lib', sysroot)
        optical_flow_licence(src, work / 'install')
    return rec


def compile_install(rec, work, bld, env, dest):
    b = run(['cmake', '--build', bld, '-j', jobs(10)], env=env, timeout=8 * 3600)
    (work / 'build.log').write_text(b['stdout'][-300000:] + b['stderr'][-100000:])
    rec['build_rc'] = b['exit_code']
    if b['exit_code']:
        rec['log_tail'] = (b['stdout'] + b['stderr'])[-4000:]
        return rec
    shutil.rmtree(dest, ignore_errors=True)
    i = run(['cmake', '--install', bld], env=dict(env, DESTDIR=str(dest)), timeout=1800)
    rec['install_rc'] = i['exit_code']
    for pc in dest.rglob('opencv5.pc'):
        # the CUDA module writes its host library folders as "-L-L<folder> -llib64", which no linker can use
        pc.write_text(re.sub(r' -L-L\S+ -llib(64)?(?=\s)', '', pc.read_text()))
    rec['files'] = {p.relative_to(dest).as_posix(): sha(p) for p in sorted(dest.rglob('*')) if p.is_file() and not p.is_symlink()}
    rec['bytes'] = sum(p.stat().st_size for p in dest.rglob('*') if p.is_file() and not p.is_symlink())
    rec['sass'] = sass_audit(dest / CUDA_PREFIX.lstrip('/') / 'lib') if 'edition' in rec else {}
    # the build tree is large (objects); keep only the logs and the install
    shutil.rmtree(bld, ignore_errors=True)
    shutil.rmtree(work / 'tmp', ignore_errors=True)
    return rec


def summary(text):
    """The configure summary sections (blocks end at a bare '--' line)."""
    rec = {}
    for key, rx in (('cuda', r'NVIDIA CUDA:(.*?)\n--\s*\n'), ('cudnn', r'cuDNN:(.*?)\n--\s*\n'),
                    ('video_io', r'Video I/O:(.*?)\n--\s*\n'), ('modules', r'OpenCV modules:(.*?)\n--\s*\n')):
        m = re.search(rx, text, re.S)
        rec[key] = re.sub(r'\n--\s*', '\n', m.group(1)).strip() if m else None
    return rec


# see DOWNLOADS in opencv.py
DOWNLOADS = {'kleidicv-26.09.tar.gz': ('https://gitlab.arm.com/kleidi/kleidicv/-/archive/26.09/kleidicv-26.09.tar.gz',
                                       '9b18ee6c4ce17ea936c4c4aaea2638e8cd6b072a10eb801011a7aa93e14f877d', 656294,
                                       'kleidicv', '77bb081492b2aa68033d7a848987252b'),
             'edb50da3cf849840d680249aa6dbef248ebce2ca.zip': (
                 'https://github.com/NVIDIA/NVIDIAOpticalFlowSDK/archive/edb50da3cf849840d680249aa6dbef248ebce2ca.zip',
                 'e300c02e4900741700b2b857965d2589f803390849e1e2022732e02f4ae9be44', 11026,
                 'nvidia_optical_flow', 'a73cd48b18dcc0cc8933b30796074191')}
CPU_DOWNLOADS = {k: v for k, v in DOWNLOADS.items() if v[3] == 'kleidicv'}


def optical_flow_licence(srcdir, dest):
    """The CUDA optical flow module is compiled with two BSD-licensed headers; their licence is only in the headers."""
    arc = next((Path(srcdir) / '.cache/nvidia_optical_flow').glob('*.zip'))
    with zipfile.ZipFile(arc) as z:
        head = z.read(next(n for n in z.namelist() if n.endswith('/nvOpticalFlowCommon.h'))).decode()
    text = re.match(r'/\*\n(.*?)\*/', head, re.S)[1]
    text = re.sub(r'^\* ?', '', text, flags=re.M)
    if 'Redistribution and use' not in text:
        raise SystemExit('nvOpticalFlowCommon.h: no licence at the top')
    out = Path(dest) / CUDA_PREFIX.lstrip('/') / 'share/licenses/opencv5/NVIDIAOpticalFlowSDK-BSD-3-Clause.txt'
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text('NVIDIA Optical Flow SDK headers (github.com/NVIDIA/NVIDIAOpticalFlowSDK, commit edb50da3), compiled into\n'
                   'libopencv_cudaoptflow:\n\n' + text)


def sass_audit(libdir):
    """Every OpenCV library with device code: cuobjdump --list-elf / --list-ptx; sm_53 only, no PTX."""
    cob = B.cuobjdump()
    res = {}
    for p in sorted(libdir.glob(f'libopencv_*.so.{VERSION}')):
        e = run([cob, '--list-elf', p])
        x = run([cob, '--list-ptx', p])
        elfs = re.findall(r'sm_(\d+)', e['stdout'])
        ptx = re.findall(r'(?:compute|sm)_(\d+)', x['stdout'])
        if elfs or ptx:
            res[p.name] = {'cubins': len(elfs), 'archs': sorted(set(elfs)), 'ptx': len(ptx)}
    return res


def prepare(out):
    """Sysroot with the kit's FFmpeg, NumPy headers and both source trees under out.
    -> (sysroot, packages, FFmpeg record, NumPy directory, source directory)"""
    out.mkdir(parents=True, exist_ok=True)
    sysroot, pkgs = NS.build(out / 'sysroot', DEV_REQUEST)
    ff = stage_ffmpeg(sysroot)
    if sha(NUMPY_WHEEL) != NUMPY_SHA:
        raise SystemExit('numpy wheel pin')
    npdir = out / 'numpy'
    shutil.rmtree(npdir, ignore_errors=True)
    with zipfile.ZipFile(NUMPY_WHEEL) as z:
        for m in z.namelist():
            if m.startswith('numpy/core/include/'):
                z.extract(m, npdir)
    srcd = out / 'src'
    shutil.rmtree(srcd, ignore_errors=True)
    srcd.mkdir()
    for url, name, h, size, *_ in (OPENCV, CONTRIB):
        arc = fetch(url, SRC / 'dl' / name, h, size)
        with tarfile.open(arc) as t:
            t.extractall(srcd, filter='data')
    return sysroot, pkgs, ff, npdir, srcd


def main_cpu(argv):
    out = Path(argv[0]).resolve() if argv else ART / f'opencv5cpu-{utc()}'
    sysroot, pkgs, ff, npdir, srcd = prepare(out)
    seed_cache(srcd / 'opencv-5.1.0', CPU_DOWNLOADS)
    work = out / 'work'
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir()
    o = dict(cpu_options(), **common_options(sysroot, srcd / 'opencv_contrib-5.1.0', npdir, CONTRIB_DEPS))
    env = build_env(sysroot, work)
    cfg = run(['cmake', '-S', srcd / 'opencv-5.1.0', '-B', work / 'build', '-G', 'Ninja',
               f'-DCMAKE_TOOLCHAIN_FILE={toolchain(work, sysroot)}', *[f'-D{k}={v}' for k, v in o.items()]], env=env, timeout=1800)
    (work / 'configure.log').write_text(cfg['stdout'] + cfg['stderr'])
    rec = {'class': 'cross-build on the build host', 'opencv': {'url': OPENCV[0], 'sha256': OPENCV[2], 'size': OPENCV[3]},
           'contrib': {'url': CONTRIB[0], 'sha256': CONTRIB[2], 'size': CONTRIB[3], 'commit': CONTRIB[4]},
           'contrib_deps': CONTRIB_DEPS, 'sysroot_packages': pkgs, 'ffmpeg': ff, 'numpy_wheel_sha256': NUMPY_SHA,
           'options': {k: str(v) for k, v in o.items()}, 'configure_rc': cfg['exit_code']}
    if cfg['exit_code']:
        rec['log_tail'] = (cfg['stdout'] + cfg['stderr'])[-4000:]
    else:
        video_check(cfg['stdout'])
        rec['downloads'] = downloads(srcd / 'opencv-5.1.0', CPU_DOWNLOADS)
        neutral_build_info(work / 'build', out)
        rec.update(summary(cfg['stdout']))
        compile_install(rec, work, work / 'build', env, out / 'install')
        if rec.get('install_rc') == 0:
            rec['ffmpeg_links'] = ffmpeg_links(out / 'install/usr/local/lib', sysroot)
    rec['pass'] = rec.get('install_rc') == 0 and not rec['cuda'] and ffmpeg_ok(rec['ffmpeg_links'])
    write_json(out / 'opencv5cpu.json', rec)
    print('configure', rec['configure_rc'], 'build', rec.get('build_rc'), 'install', rec.get('install_rc'), flush=True)
    return 0 if rec['pass'] else 1


def main(argv):
    out = Path(argv[0]).resolve() if argv else ART / f'opencv5-{utc()}'
    eds = argv[1:] or ['modern', 'full']
    sysroot, pkgs, ff, npdir, srcd = prepare(out)
    seed_cache(srcd / 'opencv-5.1.0', DOWNLOADS)
    rec = {'class': 'cross-build on the build host', 'opencv': {'url': OPENCV[0], 'sha256': OPENCV[2], 'size': OPENCV[3]},
           'contrib': {'url': CONTRIB[0], 'sha256': CONTRIB[2], 'size': CONTRIB[3], 'commit': CONTRIB[4]},
           'cuda_modules': CUDA_MODULES, 'contrib_deps': CONTRIB_DEPS, 'sysroot_packages': pkgs, 'ffmpeg': ff,
           'numpy_wheel_sha256': NUMPY_SHA, 'editions': {}}
    for ed in eds:
        rec['editions'][ed] = build_edition(ed, out, sysroot, srcd / 'opencv-5.1.0', srcd / 'opencv_contrib-5.1.0', npdir)
        e = rec['editions'][ed]
        print(ed, 'configure', e['configure_rc'], 'build', e.get('build_rc'), 'install', e.get('install_rc'), flush=True)
        write_json(out / 'opencv5.json', rec)
    ok = all(
        e.get('install_rc') == 0 and ffmpeg_ok(e['ffmpeg_links']) and e['sass'] and all(v['archs'] == ['53'] and not v['ptx'] for v in e['sass'].values())
             for e in rec['editions'].values())
    rec['pass'] = ok
    write_json(out / 'opencv5.json', rec)
    return 0 if ok else 1
