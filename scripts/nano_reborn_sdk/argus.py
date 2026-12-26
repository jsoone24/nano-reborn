"""The Argus camera software of Jetson Linux R32.7.6 in a folder of its own (the "island").

Why an island: the R36 Argus stack targets RTCPU/ISP5 (T194/T234), not the T210 VI2/ISP; the stock Nano camera stack
is R32.7.6 nvidia-l4t-camera, which runs with the other R32.7.6 driver packages.  Those have libraries of the same
names as the R36 ones of the images, from another driver generation.  So, like jnr-hwenc and jnr-jpeg, every Argus
program runs in an R32-only process (jnr-argus-run: env -i, private loader with --inhibit-cache, the libraries of the
island and of the R32 driver bundle /opt/nvidia-gfx-r32, called G3 here, R32 EGL vendor file, an empty EGL
external-platform set, and the LD_AUDIT guard jnr-argus-guard.so that ends the process if any NVIDIA object outside the
island/G3 maps).

Island in the image: /opt/nano-reborn/sdk-kit/argus-r32/
  lib/       the nvidia-l4t-camera libraries, libnvdsbufferpool (multimedia), libgstnvexifmeta (gstreamer),
             libgstnvegl (built from NVIDIA's published source, see BUILT),
             jnr-argus-guard.so (built here), jnr-argus-prgname.so (built here: sets argus_camera's GLib program name)
  sbin/      nvargus-daemon, nvargus_nvraw, nvtunerd (stock)
  bin/       nvgstcapture-1.0 (stock R32), argus_camera (built here from the R32.7.6 MMAPI argus/apps/camera sources)
  gst/       the stock R32 nvtee and nvegltransform plugins; nvarguscamerasrc, nvjpeg and nveglglessink built from
             NVIDIA's published source (BUILT). Ours in nvarguscamerasrc: the error message at the end of the camera
             service (examples/public_camera_source) and the capture data for the EXIF block of photos
             (examples/camera_exif). The camera preview of nvgstcapture-1.0 needs nvtee and nvegltransform
             + links to GStreamer plugins of G3
             + libgstjnrfdsink.so (built here: the frame sink of the bridge's helper, src/argus/jnrfdsink.c)
  gst-noble/ links to an allow-list of Noble GStreamer 1.24 system plugins (no NVIDIA dependency)
  empty/     an empty EGL external-platform directory; libexec/jnr-argus-run
Outside it: /usr/sbin/nvargus-daemon (wrapper) + /usr/lib/systemd/system/nvargus-daemon.service (stock shape, never
enabled by the kit), /usr/local/bin/argus_camera (wrapper), the stock R32 EGL library path
(/usr/lib/aarch64-linux-gnu/tegra-egl/libEGL_nvidia.so.0 -> G3), /var/nvidia/nvcam/*, and the Noble-side bridge plugin
/usr/lib/aarch64-linux-gnu/gstreamer-1.0/libgstjnrargus.so (nvarguscamerasrc for Noble GStreamer 1.24 applications: the
R32 plugin cannot load next to the R36 stack, so the bridge runs it in another process, as jnr-jpeg does).

Everything here runs on the build host.
"""
import json
import os
import re
import shutil
from pathlib import Path

from . import mmapi as M
from . import noblesysroot as NS
from . import sources as S
from .common import EX, PR, TC, deb_extract, jobs, run, sha, write_json

ISLAND = '/opt/nano-reborn/sdk-kit/argus-r32'
G3_RUN = '/opt/nvidia-gfx-r32/current'
TEGRA_EGL = '/usr/lib/aarch64-linux-gnu/tegra-egl/libEGL_nvidia.so.0'
BRIDGE = '/usr/lib/aarch64-linux-gnu/gstreamer-1.0/libgstjnrargus.so'
NOBLE_GST_DIR = '/usr/lib/aarch64-linux-gnu/gstreamer-1.0'
SRCDIR = EX / 'src/argus'
EXIF = PR / 'examples/camera_exif'       # jnr_exif.h and jnr_capture_meta.h
R32DEBS = PR / 'third_party/sources/nvidia-bsp-r32.7.6/Linux_for_Tegra/nv_tegra/l4t_deb_packages'
VER = '32.7.6-20241104234540'
DEBS = {   # the cached R32.7.6 BSP debs (same files as the G3 bundle's inputs), sha256-pinned
    'nvidia-l4t-camera': 'cba6d67cbfc95765459489290e948b6d86fde65d045b8b58eca9ef01906faf3b',
    'nvidia-l4t-gstreamer': '9608bace9efa0a3cb29c19500a917ff3f0f0fce5451dee3fc9f6bc01d47b41d2',
    'nvidia-l4t-multimedia': 'e85b22ac1988e7e8926258efd7a54b16fa4fcdbb15810b73dc817570524f0d7b',
}
TEG = 'usr/lib/aarch64-linux-gnu/tegra/'
CAMERA_LIBS = ['libnvapputil.so', 'libnvargus.so', 'libnvargus_socketclient.so', 'libnvargus_socketserver.so',
               'libnvcam_imageencoder.so', 'libnvcameratools.so', 'libnvcamerautils.so', 'libnvcamlog.so', 'libnvcamv4l2.so',
               'libnveglstream_camconsumer.so', 'libnvodm_imager.so', 'libnvscf.so', 'libv4l2_nvargus.so']
# island path -> (deb, member, mode)
MEMBERS = {f'lib/{n}': ('nvidia-l4t-camera', TEG + n, 0o644) for n in CAMERA_LIBS}
MEMBERS.update({
    'lib/libnvdsbufferpool.so.1.0.0': ('nvidia-l4t-multimedia', TEG + 'libnvdsbufferpool.so.1.0.0', 0o644),
    'lib/libgstnvexifmeta.so': ('nvidia-l4t-gstreamer', 'usr/lib/aarch64-linux-gnu/libgstnvexifmeta.so', 0o644),
    'sbin/nvargus-daemon': ('nvidia-l4t-camera', 'usr/sbin/nvargus-daemon', 0o755),
    'sbin/nvargus_nvraw': ('nvidia-l4t-camera', 'usr/sbin/nvargus_nvraw', 0o755),
    'sbin/nvtunerd': ('nvidia-l4t-camera', 'usr/sbin/nvtunerd', 0o755),
    'bin/nvgstcapture-1.0': ('nvidia-l4t-gstreamer', 'usr/bin/nvgstcapture-1.0', 0o755),
    # without these two, nvgstcapture-1.0 --camsrc=1 ended on the Nano with "Element nvegltransform creation failed"
    # (with --svs=xvimagesink: "capture nvtee creation failed")
    'gst/libgstnvtee.so': ('nvidia-l4t-gstreamer', 'usr/lib/aarch64-linux-gnu/gstreamer-1.0/libgstnvtee.so', 0o644),
    'gst/libgstnvegltransform.so': ('nvidia-l4t-gstreamer', 'usr/lib/aarch64-linux-gnu/gstreamer-1.0/libgstnvegltransform.so', 0o644),
    'share/doc/LICENSE.libnvargus': ('nvidia-l4t-camera', 'usr/share/doc/nvidia-tegra/LICENSE.libnvargus', 0o644),
    'share/doc/LICENSE.libnvcam_imageencoder': ('nvidia-l4t-camera', 'usr/share/doc/nvidia-tegra/LICENSE.libnvcam_imageencoder', 0o644),
    'share/doc/nvidia-l4t-camera.copyright': ('nvidia-l4t-camera', 'usr/share/doc/nvidia-l4t-camera/copyright', 0o644),
    'share/doc/nvgstcapture-1.0_README.txt': ('nvidia-l4t-gstreamer', 'usr/lib/aarch64-linux-gnu/gstreamer-1.0/nvgstcapture-1.0_README.txt', 0o644),
})
# Built by scripts/public_edition/build_nvidia_lgpl.py from the source NVIDIA publishes: island path -> target of it
LGPL_SCRIPT = 'scripts/public_edition/build_nvidia_lgpl.py'
LGPL_DIR = PR / 'artifacts/public-edition/nvidia-lgpl'
BUILT = {'lib/libgstnvegl-1.0.so.0': 'libgstnvegl', 'gst/libgstnvjpeg.so': 'nvjpeg-r32',
         'gst/libgstnveglglessink.so': 'nveglglessink-r32', 'gst/libgstnvarguscamerasrc.so': 'nvarguscamerasrc-r32'}
# the bridge helper's frame sink, built here and installed in the island plugin directory (jnr-argus-run's
# GST_PLUGIN_SYSTEM_PATH_1_0 $I/gst)
JNRFDSINK_REL = 'gst/libgstjnrfdsink.so'
JNRFDSINK_NEEDED_OK = {'libgstbase-1.0.so.0', 'libgstreamer-1.0.so.0', 'libgobject-2.0.so.0', 'libglib-2.0.so.0', 'libc.so.6',
                       'ld-linux-aarch64.so.1'}
# outside the island, stock locations (the daemon's camera work directory)
NVCAM = {f'/var/nvidia/nvcam/{d}/README.txt': ('nvidia-l4t-camera', f'var/nvidia/nvcam/{d}/README.txt')
         for d in ('apps', 'input', 'output', 'settings')}
NVCAM['/var/nvidia/nvcam/input/model_frontal.xml'] = ('nvidia-l4t-camera', 'var/nvidia/nvcam/input/model_frontal.xml')
G3_GST = ['libgstnvvidconv.so', 'libgstnvvideo4linux2.so', 'libgstrawparse.so', 'libgstvideoparsersbad.so', 'libgstvideotestsrc.so']
# Noble GStreamer 1.24 plugins visible in the island (package): no NVIDIA dependency, nothing the G3 set already has
NOBLE_GST = {'libgstcoreelements.so': 'libgstreamer1.0-0', 'libgstapp.so': 'gstreamer1.0-plugins-base',
             'libgstvideoconvertscale.so': 'gstreamer1.0-plugins-base', 'libgsttypefindfunctions.so': 'gstreamer1.0-plugins-base',
             'libgstvideorate.so': 'gstreamer1.0-plugins-base', 'libgstjpeg.so': 'gstreamer1.0-plugins-good',
             'libgstpng.so': 'gstreamer1.0-plugins-good', 'libgstmultifile.so': 'gstreamer1.0-plugins-good',
             'libgstisomp4.so': 'gstreamer1.0-plugins-good', 'libgstmatroska.so': 'gstreamer1.0-plugins-good',
             'libgstautodetect.so': 'gstreamer1.0-plugins-good', 'libgstximagesink.so': 'gstreamer1.0-x',
             'libgstxvimagesink.so': 'gstreamer1.0-x'}
# argus_camera / bridge build sysroot (Noble arm64, signed index): GTK3 (argus sample utils), expat, libjpeg, GStreamer
SYSROOT_REQUEST = ['libc6-dev', 'libgstreamer1.0-dev', 'libgstreamer-plugins-base1.0-dev', 'libgtk-3-dev', 'libexpat1-dev',
                   'libjpeg-turbo8-dev', 'libx11-dev', 'libegl-dev', 'libgles-dev']
G3_LINK = str(M.G3 / 'lib')   # link-time only (-rpath-link)
SRC_MAP = '/usr/src/jetson_multimedia_api/argus'   # -ffile-prefix-map target of the MMAPI sources
BUILD_EPOCH = '1760313600'


def deb(pkg):
    p = R32DEBS / f'{pkg}_{VER}_arm64.deb'
    h = sha(p)
    if h != DEBS[pkg]:
        raise SystemExit(f'argus: {p}: sha256 {h} != pinned {DEBS[pkg]}')
    return p


def extract(work):
    """pkg -> extracted tree (only the members the island uses)."""
    want = {}
    for _dest, (pkg, mem, *_r) in list(MEMBERS.items()) + list(NVCAM.items()):
        want.setdefault(pkg, set()).add(mem)
    out = {}
    for pkg, mems in sorted(want.items()):
        x = Path(work) / 'debs' / pkg
        shutil.rmtree(x, ignore_errors=True)
        deb_extract(deb(pkg), x, lambda rel, m=mems: rel in m)
        miss = sorted(m for m in mems if not (x / m).is_file())
        if miss:
            raise SystemExit(f'argus: {pkg} lacks {miss}')
        out[pkg] = x
    return out


def readelf(p):
    d = run([TC / 'usr/bin/aarch64-linux-gnu-readelf', '-d', '-W', p], env={'LD_LIBRARY_PATH': str(TC / 'usr/lib/x86_64-linux-gnu')})
    return {'needed': re.findall(r'\(NEEDED\)\s+Shared library: \[(.+?)\]', d['stdout']),
            'rpath': re.findall(r'\((RPATH|RUNPATH)\)\s+Library r(?:un)?path: \[(.+?)\]', d['stdout']),
            'soname': re.findall(r'\(SONAME\)\s+Library soname: \[(.+?)\]', d['stdout'])}


def add_built(st, lgpl):
    """Copy the BUILT libraries into the island; each must match the BUILD.json beside it."""
    rec = {}
    for rel, target in sorted(BUILT.items()):
        src = Path(lgpl) / target / Path(rel).name
        if not src.is_file():
            raise SystemExit(f'argus: {src} is missing: run {LGPL_SCRIPT} {lgpl}')
        want = json.loads((src.parent / 'BUILD.json').read_text())['output']['sha256']
        p = Path(st) / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, p)
        p.chmod(0o644)
        rec[rel] = {'built': f'{LGPL_SCRIPT} {target}', 'sha256': sha(p)}
        if rec[rel]['sha256'] != want:
            raise SystemExit(f'argus: {src} does not match its BUILD.json')
    return rec


def stage(work, x):
    """The island tree (files; G3/Noble plugin links are install-map link rows, see links())."""
    st = Path(work) / 'island'
    shutil.rmtree(st, ignore_errors=True)
    rec = {}
    for rel, (pkg, mem, mode) in sorted(MEMBERS.items()):
        p = st / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(x[pkg] / mem, p)
        p.chmod(mode)
        rec[rel] = {'deb': pkg, 'member': mem, 'sha256': sha(p)}
    (st / 'empty').mkdir()
    (st / 'empty/README').write_text('Empty EGL external-platform directory of the R32 Argus island (jnr-argus-run): no R36\n'
                                     'egl-wayland/egl-gbm platform library may load into an R32 process.\n')
    (st / 'libexec').mkdir()
    shutil.copyfile(EX / 'tools/jnr-argus-run', st / 'libexec/jnr-argus-run')
    (st / 'libexec/jnr-argus-run').chmod(0o755)
    return st, rec


def links():
    """install path -> link target (the G3 and Noble plugin views and the absolute R32 EGL path)."""
    out = {f'{ISLAND}/gst/{n}': f'{G3_RUN}/gst/{n}' for n in G3_GST}
    out.update({f'{ISLAND}/gst-noble/{n}': f'{NOBLE_GST_DIR}/{n}' for n in NOBLE_GST})
    out[TEGRA_EGL] = f'{G3_RUN}/lib/libEGL_nvidia.so.0'
    return out


def sysroot(work):
    return NS.build(Path(work) / 'sysroot', SYSROOT_REQUEST)


def _env(sr):
    return {'PATH': f'{TC}/usr/bin:/usr/bin:/bin', 'LD_LIBRARY_PATH': str(TC / 'usr/lib/x86_64-linux-gnu'), 'LANG': 'C',
            'SOURCE_DATE_EPOCH': BUILD_EPOCH, 'PKG_CONFIG_SYSROOT_DIR': str(sr), 'PKG_CONFIG_PATH': '',
            'PKG_CONFIG_LIBDIR': f'{sr}/usr/lib/aarch64-linux-gnu/pkgconfig:{sr}/usr/share/pkgconfig'}


def _strip(p):
    run([TC / 'usr/bin/aarch64-linux-gnu-strip', '--strip-unneeded', p], env={'LD_LIBRARY_PATH': str(TC / 'usr/lib/x86_64-linux-gnu')},
        check=True)


def build_c(work, sr):
    """The Noble-side bridge plugin, its helper's frame sink and the island LD_AUDIT guard (cross gcc 13, Noble sysroot)."""
    env = _env(sr)
    o = Path(work) / 'c'
    shutil.rmtree(o, ignore_errors=True)
    o.mkdir(parents=True)
    pc = run(['pkg-config', '--cflags', '--libs', 'gstreamer-1.0', 'gstreamer-base-1.0', 'gstreamer-video-1.0'], env=env, check=True)
    gcc = [TC / 'usr/bin/aarch64-linux-gnu-gcc', f'--sysroot={sr}', '-O2', '-Wall', '-Wextra', '-Wno-unused-parameter', '-Werror',
           '-fPIC', '-shared', f'-ffile-prefix-map={SRCDIR}=/usr/src/nano-reborn-sdk/argus',
           f'-I{EXIF}', f'-ffile-prefix-map={EXIF}=/usr/src/nano-reborn-sdk/camera_exif', f'-ffile-prefix-map={sr}=/',
           f'-L{sr}/usr/lib/aarch64-linux-gnu', '-Wl,--build-id=sha1']
    rec = {}
    b = run([*gcc, SRCDIR / 'gstjnrargus.c', '-o', o / 'libgstjnrargus.so', *pc['stdout'].split(), '-Wl,--no-undefined',
             '-Wl,-soname,libgstjnrargus.so'], env=env)
    rec['libgstjnrargus.so'] = {'exit_code': b['exit_code'], 'log_tail': (b['stdout'] + b['stderr'])[-1500:]}
    # the helper's frame sink needs GStreamer core and base only
    pcs = run(['pkg-config', '--cflags', '--libs', 'gstreamer-1.0', 'gstreamer-base-1.0'], env=env, check=True)['stdout'].split()
    f = run([*gcc, SRCDIR / 'jnrfdsink.c', '-o', o / 'libgstjnrfdsink.so', *pcs, '-Wl,--no-undefined',
             '-Wl,-soname,libgstjnrfdsink.so'], env=env)
    rec['libgstjnrfdsink.so'] = {'exit_code': f['exit_code'], 'log_tail': (f['stdout'] + f['stderr'])[-1500:]}
    g = run([*gcc, SRCDIR / 'jnr-argus-guard.c', '-o', o / 'jnr-argus-guard.so', '-Wl,-soname,jnr-argus-guard.so'], env=env)
    rec['jnr-argus-guard.so'] = {'exit_code': g['exit_code'], 'log_tail': (g['stdout'] + g['stderr'])[-1500:]}
    # argus_camera's GLib program name (loader --preload; links GLib so it initialises after it) and a small program that
    # tests it on the build host (not installed)
    gl = run(['pkg-config', '--cflags', '--libs', 'glib-2.0'], env=env, check=True)['stdout'].split()
    n = run([*gcc, SRCDIR / 'jnr-argus-prgname.c', '-o', o / 'jnr-argus-prgname.so', *gl, '-Wl,--no-undefined',
             '-Wl,-soname,jnr-argus-prgname.so'], env=env)
    rec['jnr-argus-prgname.so'] = {'exit_code': n['exit_code'], 'log_tail': (n['stdout'] + n['stderr'])[-1500:]}
    pb = run([*[a for a in gcc if a not in ('-fPIC', '-shared')], SRCDIR / 'prgname_probe.c', '-o', o / 'prgname_probe', *gl],
             env=env)
    rec['prgname_probe'] = {'exit_code': pb['exit_code'], 'log_tail': (pb['stdout'] + pb['stderr'])[-1500:]}
    for n, r in rec.items():
        if r['exit_code'] == 0:
            _strip(o / n)
            r.update(sha256=sha(o / n), path=str(o / n), **readelf(o / n))
    return rec


TOP_CMAKE = '''# Nano Reborn: argus_camera only (the stock argus/CMakeLists.txt also builds the CUDA samples)
cmake_minimum_required(VERSION 3.16)
project(jnr_argus_camera C CXX)
set(CMAKE_MODULE_PATH "${CMAKE_SOURCE_DIR}/cmake" ${CMAKE_MODULE_PATH})
# some stock sub-projects (ui/gallery, ...) rely on Argus/Argus.h being on a system path; give it to all of them
find_package(Argus REQUIRED)
include_directories(${ARGUS_INCLUDE_DIR})
add_subdirectory(samples/utils)
add_subdirectory(apps/camera)
'''


def build_camera(work, sr, st):
    """argus_camera from the R32.7.6 MMAPI argus/apps/camera + samples/utils sources (no CUDA, no NVMMAPI: the stock
    CMake options when neither is found), linked against the island's libnvargus_socketclient (multiprocess, as stock)."""
    x, meta = S.jetson_deb('mmapi-r32-argus')
    src0 = x / 'tree/usr/src/jetson_multimedia_api/argus'
    w = Path(work) / 'camera'
    shutil.rmtree(w, ignore_errors=True)
    src = w / 'src'
    shutil.copytree(src0, src, symlinks=True)
    (src / 'CMakeLists.txt').write_text(TOP_CMAKE)
    for p in src.rglob('*'):
        os.utime(p, (int(BUILD_EPOCH), int(BUILD_EPOCH)), follow_symlinks=False)
    ld = w / 'linklib'
    ld.mkdir()
    for n in ('libnvargus.so', 'libnvargus_socketclient.so'):
        (ld / n).symlink_to(st / 'lib' / n)
    pm = f'-ffile-prefix-map={src}={SRC_MAP} -ffile-prefix-map={w}/build=/usr/src/jetson_multimedia_api/argus/build -ffile-prefix-map={sr}=/'
    libs = (f'-L{sr}/usr/lib/aarch64-linux-gnu -L{sr}/lib/aarch64-linux-gnu -Wl,--build-id=sha1 -Wl,-rpath-link,{st}/lib '
            f'-Wl,-rpath-link,{G3_LINK}')
    tc = w / 'aarch64.toolchain.cmake'
    tc.write_text(f'''set(CMAKE_SYSTEM_NAME Linux)
set(CMAKE_SYSTEM_PROCESSOR aarch64)
set(CMAKE_LIBRARY_ARCHITECTURE aarch64-linux-gnu)
set(CMAKE_SYSROOT "{sr}")
set(CMAKE_C_COMPILER "{TC}/usr/bin/aarch64-linux-gnu-gcc")
set(CMAKE_CXX_COMPILER "{TC}/usr/bin/aarch64-linux-gnu-g++")
set(CMAKE_C_FLAGS_INIT "{pm}")
set(CMAKE_CXX_FLAGS_INIT "{pm}")
set(CMAKE_FIND_ROOT_PATH "{sr}")
set(CMAKE_FIND_ROOT_PATH_MODE_PROGRAM NEVER)
set(CMAKE_FIND_ROOT_PATH_MODE_LIBRARY ONLY)
set(CMAKE_FIND_ROOT_PATH_MODE_INCLUDE ONLY)
set(CMAKE_FIND_ROOT_PATH_MODE_PACKAGE ONLY)
set(CMAKE_EXE_LINKER_FLAGS_INIT "{libs}")
set(CMAKE_SHARED_LINKER_FLAGS_INIT "{libs}")
''')
    # the R32 libraries' own NEEDED (libnvrm, libnvos, ...) resolve at link time against G3 (-rpath-link only: the board
    # resolves them through jnr-argus-run's LD_LIBRARY_PATH; argus_camera itself carries no RPATH)
    opts = {'CMAKE_BUILD_TYPE': 'Release', 'CMAKE_TOOLCHAIN_FILE': tc, 'CMAKE_SKIP_RPATH': 'ON', 'CMAKE_POLICY_VERSION_MINIMUM': '3.5',
            'CMAKE_DISABLE_FIND_PACKAGE_CUDA': 'ON', 'CMAKE_DISABLE_FIND_PACKAGE_NVMMAPI': 'ON',
            'ARGUS_INCLUDE_DIR': src / 'include', 'ARGUS_LIBRARY': ld / 'libnvargus.so',
            'ARGUS_LIBRARY_MULTIPROCESS': ld / 'libnvargus_socketclient.so',
            'EGL_INCLUDE_DIR': f'{sr}/usr/include', 'EGL_LIBRARY': f'{sr}/usr/lib/aarch64-linux-gnu/libEGL.so',
            'OPENGLES_INCLUDE_DIR': f'{sr}/usr/include', 'OPENGLES_LIBRARY': f'{sr}/usr/lib/aarch64-linux-gnu/libGLESv2.so'}
    env = _env(sr)
    bld = w / 'build'
    cfg = run(['cmake', '-S', src, '-B', bld, '-G', 'Ninja', *[f'-D{k}={v}' for k, v in opts.items()]], env=env, timeout=600)
    rec = {'source': {k: meta.get(k) for k in ('package', 'version', 'sha256', 'filename')}, 'configure_rc': cfg['exit_code'],
           'options': {k: str(v).replace(str(w), '<work>').replace(str(sr), '<sysroot>') for k, v in opts.items()}}
    if cfg['exit_code']:
        rec['exit_code'] = cfg['exit_code']
        rec['log_tail'] = (cfg['stdout'] + cfg['stderr'])[-3000:]
        return rec
    b = run(['cmake', '--build', bld, '--target', 'argus_camera', '-j', jobs(8)], env=env, timeout=3600)
    rec['exit_code'] = b['exit_code']
    rec['log_tail'] = (b['stdout'] + b['stderr'])[-3000:]
    exe = bld / 'apps/camera/ui/camera/argus_camera'
    if b['exit_code'] == 0 and exe.is_file():
        out = w / 'argus_camera'
        shutil.copyfile(exe, out)
        out.chmod(0o755)
        _strip(out)
        data = out.read_bytes()
        rec.update(sha256=sha(out), bytes=len(data), path=str(out), **readelf(out),
                   build_paths_left=sorted({s for s in (str(w), str(sr), str(PR)) if s.encode() in data}))
    return rec



def build(out, lgpl=LGPL_DIR):
    out = Path(out)
    work = out / 'argus-build'
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)
    x = extract(work)
    st, members = stage(work, x)
    members.update(add_built(st, lgpl))
    sr, pkgs = sysroot(work)
    c = build_c(work, sr)
    cam = build_camera(work, sr, st)
    for n in ('jnr-argus-guard.so', 'jnr-argus-prgname.so'):
        if c[n].get('path'):
            shutil.copyfile(c[n]['path'], st / 'lib' / n)
    if c['libgstjnrfdsink.so'].get('path'):
        shutil.copyfile(c['libgstjnrfdsink.so']['path'], st / JNRFDSINK_REL)
        (st / JNRFDSINK_REL).chmod(0o644)
        members[JNRFDSINK_REL] = {'built': 'examples/nano_reborn_sdk/src/argus/jnrfdsink.c', 'sha256': sha(st / JNRFDSINK_REL)}
    if cam.get('path'):
        shutil.copyfile(cam['path'], st / 'bin/argus_camera')
        (st / 'bin/argus_camera').chmod(0o755)
    nvcam = {}
    for dest, (pkg, mem) in sorted(NVCAM.items()):
        nvcam[dest] = {'deb': pkg, 'member': mem, 'path': str(x[pkg] / mem), 'sha256': sha(x[pkg] / mem)}
    rec = {'class': 'cross-build on the build host', 'island': ISLAND, 'stage': str(st), 'debs': {k: {'file': deb(k).name, 'sha256': v}
                                                                                              for k, v in DEBS.items()},
           'members': members, 'nvcam': nvcam, 'links': links(), 'noble_gst': NOBLE_GST, 'g3_gst': G3_GST,
           'sysroot_packages': pkgs, 'bridge': c['libgstjnrargus.so'], 'jnrfdsink': c['libgstjnrfdsink.so'],
           'guard': c['jnr-argus-guard.so'],
           'prgname': c['jnr-argus-prgname.so'], 'prgname_probe': c['prgname_probe'], 'argus_camera': cam}
    # the sysroot (~0.5 GB) and the build trees are inputs only: keep the stage and the built objects
    shutil.rmtree(work / 'sysroot', ignore_errors=True)
    shutil.rmtree(work / 'camera/src', ignore_errors=True)
    shutil.rmtree(work / 'camera/build', ignore_errors=True)
    write_json(out / 'argus.json', rec)
    return rec


def ok(rec):
    bad = []
    for n in ('bridge', 'guard', 'prgname', 'prgname_probe', 'argus_camera'):
        if rec[n].get('exit_code') or not rec[n].get('sha256'):
            bad.append(n)
    cam = rec['argus_camera']
    if cam.get('build_paths_left') or cam.get('rpath') or 'libnvargus_socketclient.so' not in cam.get('needed', []):
        bad.append('argus_camera:link')
    br = rec['bridge']
    if [n for n in br.get('needed', []) if n.startswith(('libnv', 'libcuda', 'libEGL'))]:
        bad.append('bridge:nvidia_needed')
    if set(rec['guard'].get('needed', [])) - {'libc.so.6', 'ld-linux-aarch64.so.1'}:
        bad.append('guard:needed')
    if set(rec['prgname'].get('needed', [])) != {'libglib-2.0.so.0', 'libc.so.6'}:
        bad.append('prgname:needed')
    bad += jnrfdsink_ok(rec.get('jnrfdsink', {}), rec['bridge'])
    return bad


def jnrfdsink_ok(f, bridge=None):
    """The frame sink built, NEEDED only GStreamer core/base, GLib and libc, no RPATH, its SONAME; the bridge (when given)
    names jnrfdsink, not fdsink, as the helper's sink and passes gst-launch --no-fault."""
    if f.get('exit_code') or not f.get('sha256'):
        return ['jnrfdsink']
    bad = []
    if set(f.get('needed', [])) - JNRFDSINK_NEEDED_OK or not f.get('needed'):
        bad.append('jnrfdsink:needed')
    if f.get('rpath') or f.get('soname') != ['libgstjnrfdsink.so']:
        bad.append('jnrfdsink:link')
    if bridge is not None and bridge.get('path'):
        data = Path(bridge['path']).read_bytes()
        if not bridge_sink_ok(data):
            bad.append('bridge:frame_sink')
        if not bridge_no_fault_ok(data):
            bad.append('bridge:no_fault')
    return bad


def _bridge_strings(data):
    """printable strings of our own bridge plugin"""
    return set(re.findall(rb'[\x20-\x7e]{4,}', data))


def bridge_sink_ok(data):
    """the built bridge carries the jnrfdsink helper argument and its island plugin path, and no bare "fdsink" string"""
    strs = _bridge_strings(data)
    return b'jnrfdsink' in strs and f'{ISLAND}/{JNRFDSINK_REL}'.encode() in data and b'fdsink' not in strs


def bridge_no_fault_ok(data):
    """the built bridge passes gst-launch --no-fault to the helper (a crashed helper dies at once instead of spinning in
    gst-launch's fault handler with the frame pipe open)"""
    return b'--no-fault' in _bridge_strings(data)


def main(argv):
    out = Path(argv[0]).resolve()
    rec = build(out)
    bad = ok(rec)
    print(out / 'argus.json', 'FAIL ' + ' '.join(bad) if bad else 'built', rec['argus_camera'].get('sha256'))
    return 1 if bad else 0
