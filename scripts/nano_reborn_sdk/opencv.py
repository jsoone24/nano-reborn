"""OpenCV 4.14.0 for both editions (cross-build with CMake on the build host; no CUDA module, no NVIDIA library).

Stock JetPack 4.6 shipped OpenCV 4.1.1 built by NVIDIA with GStreamer and GTK and without CUDA.  This file builds
OpenCV 4.14.0 (BSD/Apache-2.0) the same way: GStreamer (NVDEC pipelines with nvv4l2decoder through appsink), GTK3
highgui, FFmpeg/V4L capture (the kit's LGPL FFmpeg, see stage_ffmpeg), the image codecs, and the Python 3.12 binding against the editions' numpy 1.26.4 ABI.
It installs under /usr/local (lib in the default ld.so.conf; cv2 in /usr/local/lib/python3.12/dist-packages, the
editions' site).  Ubuntu's own python3-opencv would add 88 packages / 332 MiB (GDAL, VTK, Qt5, Open MPI); this build
needs no run-time package that the desktop does not have.  opencv5.py builds OpenCV 5 with the CUDA modules.
"""
import os
import re
import shutil
import tarfile
import zipfile
from pathlib import Path

from . import noblesysroot as NS
from .common import ART, ROOT, SRC, TC, fetch, jobs, load_json, run, sha, utc, write_json

OPENCV = ('https://github.com/opencv/opencv/archive/refs/tags/4.14.0.tar.gz',
          'ee8fb9b30eb60850431b4656447080e3737b56e45719c92b67f245950609f86e', '0654a42e19215ef25b1d367d822f3c630447e7c7')
# archives that the OpenCV build takes from the network while cmake runs: name -> (url, sha256, size, cache folder, md5).
# OpenCV itself checks them by MD5 only; it uses the file <source>/.cache/<folder>/<md5>-<name> when there is one.
DOWNLOADS = {'kleidicv-26.03.tar.gz': ('https://gitlab.arm.com/kleidi/kleidicv/-/archive/26.03/kleidicv-26.03.tar.gz',
                                       '1bb4078fd215565f3906c33f76a00e7b843328965230d765afcd0d51141c434f', 567384,
                                       'kleidicv', 'b85a745bfe0e87e67e30be9533eb6b24'),
             'v0.1.2e.zip': ('https://github.com/opencv/ade/archive/v0.1.2e.zip',
                             '3be62c864dcdd8b925e92f6a5b15a7a039819e04a6b3cf088827f08cf2cc07bf', 168179,
                             'ade', '962ce79e0b95591f226431f7b5f152cd')}
NUMPY_WHEEL = SRC / 'edition-wheels/full/numpy-1.26.4-cp312-cp312-manylinux_2_17_aarch64.manylinux2014_aarch64.whl'
NUMPY_SHA = '9fad7dcb1aac3c7f0584a5a8133e3a43eeb2fe127f47e3632d43d677c66c102b'
# the libraries that the kit's FFmpeg needs (ffmpeg.LIBRARIES); the linker looks for them
FFMPEG_NEEDS = ['libgnutls30t64', 'libdav1d7', 'libvpx9', 'libaom3', 'libtheora0', 'libsrt1.5-gnutls', 'libdrm2', 'zlib1g']
# no libav*-dev: the FFmpeg comes from stage_ffmpeg, and without it the build must stop
DEV_REQUEST = [*FFMPEG_NEEDS, 'libc6-dev', 'libgstreamer1.0-dev', 'libgstreamer-plugins-base1.0-dev', 'libgtk-3-dev',
               'libjpeg-turbo8-dev', 'libpng-dev', 'libtiff-dev', 'libwebp-dev', 'libopenjp2-7-dev', 'zlib1g-dev', 'libpython3.12-dev', 'libv4l-dev', 'libgomp1']
KIT_FFMPEG = '/opt/nano-reborn/sdk-kit/ffmpeg'      # ffmpeg.PREFIX
OPTIONS = {
    'CMAKE_BUILD_TYPE': 'Release', 'CMAKE_INSTALL_PREFIX': '/usr/local', 'BUILD_SHARED_LIBS': 'ON',
    'BUILD_TESTS': 'OFF', 'BUILD_PERF_TESTS': 'OFF', 'BUILD_EXAMPLES': 'OFF', 'BUILD_DOCS': 'OFF', 'BUILD_JAVA': 'OFF',
    'BUILD_opencv_python2': 'OFF', 'BUILD_opencv_python3': 'ON', 'OPENCV_GENERATE_PKGCONFIG': 'ON',
    'WITH_GSTREAMER': 'ON', 'WITH_GTK': 'ON', 'WITH_GTK_2_X': 'OFF', 'WITH_FFMPEG': 'ON', 'WITH_V4L': 'ON',
    'OPENCV_FFMPEG_ENABLE_LIBAVDEVICE': 'OFF',
    'WITH_CUDA': 'OFF', 'WITH_OPENCL': 'OFF', 'WITH_IPP': 'OFF', 'WITH_TBB': 'OFF', 'WITH_OPENMP': 'ON', 'WITH_EIGEN': 'OFF',
    'WITH_QT': 'OFF', 'WITH_VTK': 'OFF', 'WITH_PROTOBUF': 'ON', 'BUILD_PROTOBUF': 'ON', 'WITH_1394': 'OFF',
    'WITH_JPEG': 'ON', 'BUILD_JPEG': 'OFF', 'WITH_PNG': 'ON', 'BUILD_PNG': 'OFF', 'WITH_TIFF': 'ON', 'BUILD_TIFF': 'OFF',
    'WITH_WEBP': 'ON', 'BUILD_WEBP': 'OFF', 'WITH_OPENJPEG': 'ON', 'BUILD_OPENJPEG': 'OFF', 'BUILD_ZLIB': 'OFF',
    'WITH_JASPER': 'OFF', 'WITH_OPENEXR': 'OFF', 'WITH_AVIF': 'OFF', 'WITH_GDAL': 'OFF', 'WITH_GDCM': 'OFF',
    'ENABLE_NEON': 'ON', 'CPU_BASELINE': 'NEON', 'CPU_DISPATCH': '', 'OPENCV_ENABLE_NONFREE': 'OFF',
    'OPENCV_PYTHON3_INSTALL_PATH': 'lib/python3.12/dist-packages', 'PYTHON3_VERSION_STRING': '3.12.3',
    'ENABLE_PRECOMPILED_HEADERS': 'OFF', 'CMAKE_SKIP_RPATH': 'ON',
}

# FFmpeg 9 has no AVCodec.pix_fmts and no AVCodec.supported_framerates. OpenCV 5.1 asks avcodec_get_supported_config() instead,
# OpenCV 4.14.0 does not yet. Both lists end with the same terminator as before.
FFMPEG9 = {
    'cap_ffmpeg_hw.hpp': [
        ('            if (av_codec_is_encoder(c) && hw_native_fmt != AV_PIX_FMT_NONE && c->pix_fmts) {',
         '            const AVPixelFormat *pix_fmts = NULL;\n'
         '            if (av_codec_is_encoder(c) && hw_native_fmt != AV_PIX_FMT_NONE &&\n'
         '                avcodec_get_supported_config(NULL, c, AV_CODEC_CONFIG_PIX_FORMAT, 0, (const void **)&pix_fmts, NULL) >= 0 && pix_fmts) {'),
        ('for (int i = 0; c->pix_fmts[i] != AV_PIX_FMT_NONE; i++) {', 'for (int i = 0; pix_fmts[i] != AV_PIX_FMT_NONE; i++) {'),
        ('if (c->pix_fmts[i] == hw_native_fmt) {', 'if (pix_fmts[i] == hw_native_fmt) {')],
    'cap_ffmpeg_impl.hpp': [
        ('    if(codec && codec->supported_framerates){\n        const AVRational *p= codec->supported_framerates;',
         '    const AVRational *framerates = NULL;\n'
         '    if(codec && avcodec_get_supported_config(NULL, codec, AV_CODEC_CONFIG_FRAME_RATE, 0, (const void **)&framerates, NULL) >= 0 && framerates){\n'
         '        const AVRational *p= framerates;')],
}


def ffmpeg9(top):
    """Changes the OpenCV 4 source under top so that it compiles with FFmpeg 9.  -> names of the changed files"""
    for name, edits in FFMPEG9.items():
        p = Path(top) / 'modules/videoio/src' / name
        text = p.read_text()
        for old, new in edits:
            if text.count(old) != 1:
                raise SystemExit(f'OpenCV build: {name} is not the source that the FFmpeg 9 change was written for')
            text = text.replace(old, new)
        p.write_text(text)
    return sorted(FFMPEG9)


def stage_ffmpeg(sysroot):
    """Copies the kit's FFmpeg (ffmpeg.py, the last build in name order) to its place in the sysroot.  -> record

    Ubuntu's libavcodec is built with --enable-gpl (its copyright file: "licensed under GPL v2+").  OpenCV with CUDA would
    join GPL code and NVIDIA's libraries in one program, and the GPL asks for the source of all of it from whoever passes it
    on.  The kit's FFmpeg is an LGPL build.  All OpenCV builds use it, so that they read and write the same files."""
    found = [p for p in sorted(ART.glob('ffmpeg-*/ffmpeg/install' + KIT_FFMPEG)) if (p / 'lib/libavcodec.so').exists()]
    if not found:
        raise SystemExit('OpenCV build: no FFmpeg; run python3 scripts/nano-reborn-sdk-kit.py ffmpeg first')
    rec = load_json(found[-1].parents[len(Path(KIT_FFMPEG).parts)] / 'ffmpeg.json')
    args = rec['configure']['args']
    if not rec.get('pass') or '--enable-gpl' in args or '--enable-nonfree' in args or '--enable-gnutls' not in args:
        raise SystemExit(f'OpenCV build: {found[-1]} is not a passed LGPL build of the present ffmpeg.py')
    to = Path(sysroot) / KIT_FFMPEG.lstrip('/')
    shutil.rmtree(to, ignore_errors=True)
    for sub in ('include', 'lib'):
        shutil.copytree(found[-1] / sub, to / sub, symlinks=True)
    return {'build': found[-1].relative_to(ART).parts[0], 'version': rec['ffmpeg']['version'],
            'libraries': {p.name: sha(p) for p in sorted((to / 'lib').glob('lib*.so.*.*'))}}


def pkgconfig_dirs(sysroot):
    return ':'.join(f'{sysroot}{d}' for d in (KIT_FFMPEG + '/lib/pkgconfig', '/usr/lib/aarch64-linux-gnu/pkgconfig', '/usr/share/pkgconfig'))


def rpath_link(sysroot):
    """Where the linker finds the libraries that FFmpeg itself needs. Without it OpenCV's FFmpeg test program does not link."""
    return f'-Wl,-rpath-link,{sysroot}{KIT_FFMPEG}/lib -Wl,-rpath-link,{sysroot}/usr/lib/aarch64-linux-gnu'


def video_check(text):
    """OpenCV turns FFmpeg off without an error when its test program fails. Stop then, before the long build."""
    if not re.search(r'^--\s+FFMPEG:\s+YES', text, re.M):
        raise SystemExit('OpenCV build: configured without FFmpeg, see configure.log')


def needed(lib):
    d = run(['readelf', '-dW', lib], env={'PATH': '/usr/bin:/bin', 'LANG': 'C'}, check=True)['stdout']
    return re.findall(r'\(NEEDED\)\s+Shared library: \[(.+?)\]', d)


def ffmpeg_links(libdir, sysroot):
    """{FFmpeg library: True when it is the kit's} for the libraries that libopencv_videoio needs"""
    kit = Path(sysroot) / KIT_FFMPEG.lstrip('/') / 'lib'
    lib = next(p for p in sorted(Path(libdir).glob('libopencv_videoio.so.*')) if not p.is_symlink())
    return {n: (kit / n).exists() for n in needed(lib) if re.match(r'lib(av|sw|postproc)', n)}


def ffmpeg_ok(links):
    return any(n.startswith('libavcodec.') for n in links) and all(links.values())


def toolchain(out, sysroot):
    p = out / 'aarch64.toolchain.cmake'
    link = rpath_link(sysroot)
    ff = f'{link} -Wl,--enable-new-dtags,-rpath,{KIT_FFMPEG}/lib'
    p.write_text(f'''set(CMAKE_SYSTEM_NAME Linux)
set(CMAKE_SYSTEM_PROCESSOR aarch64)
set(CMAKE_SYSROOT "{sysroot}")
set(CMAKE_C_COMPILER "{TC}/usr/bin/aarch64-linux-gnu-gcc")
set(CMAKE_CXX_COMPILER "{TC}/usr/bin/aarch64-linux-gnu-g++")
set(CMAKE_C_FLAGS_INIT "-ffile-prefix-map={out}=/opencv-build")
set(CMAKE_CXX_FLAGS_INIT "-ffile-prefix-map={out}=/opencv-build")
set(CMAKE_FIND_ROOT_PATH "{sysroot}")
set(CMAKE_FIND_ROOT_PATH_MODE_PROGRAM NEVER)
set(CMAKE_FIND_ROOT_PATH_MODE_LIBRARY ONLY)
set(CMAKE_FIND_ROOT_PATH_MODE_INCLUDE ONLY)
set(CMAKE_FIND_ROOT_PATH_MODE_PACKAGE ONLY)
# the sysroot's own libc/libm linker scripts first (the cross gcc's private ones name absolute host paths)
set(CMAKE_SHARED_LINKER_FLAGS_INIT "-L{sysroot}/usr/lib/aarch64-linux-gnu -L{sysroot}/lib/aarch64-linux-gnu -Wl,--build-id=none {ff}")
set(CMAKE_EXE_LINKER_FLAGS_INIT "-L{sysroot}/usr/lib/aarch64-linux-gnu -L{sysroot}/lib/aarch64-linux-gnu -Wl,--build-id=none {link}")
set(CMAKE_MODULE_LINKER_FLAGS_INIT "-L{sysroot}/usr/lib/aarch64-linux-gnu -L{sysroot}/lib/aarch64-linux-gnu -Wl,--build-id=none")
''')
    return p


def seed_cache(srcdir, pins):
    """Puts the pinned archives into the cache folder of the OpenCV source tree before cmake looks for them."""
    for name, (url, digest, size, folder, md5) in pins.items():
        to = Path(srcdir) / '.cache' / folder / f'{md5}-{name}'
        to.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(fetch(url, SRC / 'dl' / f'opencv-{folder}-{name}', digest, size), to)


def downloads(srcdir, pins):
    """The cache folder against the pins, read after cmake and before the build. Any other file stops the build."""
    got = {}
    for p in sorted((Path(srcdir) / '.cache').rglob('*')):
        if p.is_file() and p.name != '.gitignore':
            name = p.name.split('-', 1)[1]
            want = pins.get(name)
            if not want or (sha(p), p.stat().st_size) != want[1:3]:
                raise SystemExit(f'OpenCV build: {p} is not a pinned download')
            got[name] = {'url': want[0], 'sha256': want[1], 'size': want[2]}
    return got


def neutral_build_info(bld, out):
    """Takes the host folders out of two files that cmake has written by now: the text that cv::getBuildInformation()
    returns, and the build folder that the data file search compares the current folder with."""
    for name in ('modules/core/version_string.inc', 'opencv_data_config.hpp'):
        p = Path(bld) / name
        text = p.read_text().replace(f'{out}/', '/opencv-build/').replace(f'{out}=', '/opencv-build=')
        p.write_text(text.replace(f'{ROOT}/', '/nano-reborn/'))


def main(argv):
    out = Path(argv[0]).resolve() if argv else ART / f'opencv-{utc()}'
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
    url, h, commit = OPENCV
    arc = fetch(url, SRC / 'dl' / 'opencv-4.14.0.tar.gz', h)
    src = out / 'src'
    shutil.rmtree(src, ignore_errors=True)
    src.mkdir()
    with tarfile.open(arc) as t:
        t.extractall(src, filter='data')
    top = src / 'opencv-4.14.0'
    changed = ffmpeg9(top)
    seed_cache(top, DOWNLOADS)
    tc = toolchain(out, sysroot)
    bld = out / 'build'
    shutil.rmtree(bld, ignore_errors=True)
    opts = dict(OPTIONS)
    opts.update({'PYTHON3_EXECUTABLE': '/usr/bin/python3', 'PYTHON3_INCLUDE_PATH': f'{sysroot}/usr/include/python3.12',
                 'PYTHON3_LIBRARIES': f'{sysroot}/usr/lib/aarch64-linux-gnu/libpython3.12.so',
                 'PYTHON3_NUMPY_INCLUDE_DIRS': f'{npdir}/numpy/core/include',
                 'PYTHON3_CVPY_SUFFIX': '.cpython-312-aarch64-linux-gnu.so'})
    env = {'PATH': '/usr/bin:/bin', 'LD_LIBRARY_PATH': str(TC / 'usr/lib/x86_64-linux-gnu'), 'LANG': 'C',
           'PKG_CONFIG_SYSROOT_DIR': str(sysroot), 'SOURCE_DATE_EPOCH': '1760313600',
           'PKG_CONFIG_LIBDIR': pkgconfig_dirs(sysroot),
           'PKG_CONFIG_PATH': ''}
    cfg = run(['cmake', '-S', top, '-B', bld, '-G', 'Ninja', f'-DCMAKE_TOOLCHAIN_FILE={tc}', *[f'-D{k}={v}' for k, v in opts.items()]],
              env=env, timeout=1800)
    (out / 'configure.log').write_text(cfg['stdout'] + cfg['stderr'])
    rec = {'class': 'cross-build on the build host', 'opencv': {'url': url, 'sha256': h, 'commit': commit, 'changed': changed}, 'sysroot_packages': pkgs, 'ffmpeg': ff,
           'numpy_wheel_sha256': NUMPY_SHA, 'options': opts, 'configure_rc': cfg['exit_code']}
    if cfg['exit_code']:
        write_json(out / 'opencv.json', rec)
        print('configure failed', out / 'configure.log')
        return 1
    video_check(cfg['stdout'])
    rec['downloads'] = downloads(top, DOWNLOADS)
    neutral_build_info(bld, out)
    m = re.search(r'Video I/O:(.*?)\n\n', cfg['stdout'], re.S)
    rec['video_io'] = m.group(1).strip() if m else None
    b = run(['cmake', '--build', bld, '-j', jobs(10)], env=env, timeout=4 * 3600)
    (out / 'build.log').write_text(b['stdout'][-200000:] + b['stderr'][-50000:])
    rec['build_rc'] = b['exit_code']
    if b['exit_code'] == 0:
        dest = out / 'install'
        shutil.rmtree(dest, ignore_errors=True)
        i = run(['cmake', '--install', bld], env=dict(env, DESTDIR=str(dest)), timeout=1800)
        rec['install_rc'] = i['exit_code']
        rec['files'] = {p.relative_to(dest).as_posix(): sha(p) for p in sorted(dest.rglob('*')) if p.is_file() and not p.is_symlink()}
        rec['ffmpeg_links'] = ffmpeg_links(dest / 'usr/local/lib', sysroot)
    rec['pass'] = b['exit_code'] == 0 and ffmpeg_ok(rec['ffmpeg_links'])
    write_json(out / 'opencv.json', rec)
    print(out / 'opencv.json', 'configure', cfg['exit_code'], 'build', b['exit_code'], 'pass', rec['pass'])
    return 0 if rec['pass'] else 1
