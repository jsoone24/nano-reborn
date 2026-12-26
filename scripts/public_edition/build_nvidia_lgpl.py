#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Nano Reborn contributors
"""Build libraries of the images from the LGPL, MIT and BSD source that NVIDIA publishes, for Ubuntu 24.04 arm64.

  build_nvidia_lgpl.py OUT_DIR [TARGET ...]     default: every target; the image takes them from artifacts/public-edition/nvidia-lgpl

  libgstnvegl               libgstnvegl-1.0.so.0 (egl.c, the same file in R32.7.6 and R36.4.4)
  nveglglessink-r32         libgstnveglglessink.so of the camera programs
  nvjpeg-r32                libgstnvjpeg.so of the camera programs
  libnvv4lconvert-r32       libnvv4lconvert.so of the R32 video bundle
  gstnvvideo4linux2-r36     libgstnvvideo4linux2.so of the R36 bundle
  nv3dsink-r36              libgstnvvideosinks.so, the element nv3dsink
  nvarguscamerasrc-r32      libgstnvarguscamerasrc.so of the camera programs. It ends with an error message when the camera
                            service stops, and puts the capture data for EXIF on each frame

No file under NVIDIA's own licence is compiled, apart from interface headers of NVIDIA system libraries (HEADERS). The
patches are in examples/multimedia_gaps2, examples/camera_exif and examples/public_camera_source. A target applies its
patches in the order of its list. Each target writes OUT_DIR/TARGET/<library> and BUILD.json.

Run before it (docs/BUILD.md, sections 1, 2 and 5): scripts/bootstrap-user-tools.py, scripts/fetch-sources.py,
scripts/prepare-sources.py, scripts/fetch-ubuntu-index.py and scripts/nvidia_gfx_bundle.py fetch. It needs no graphics
bundle, no output of the SDK kit and no CUDA tree. It downloads the rest: the R36.4.4 public sources, some Ubuntu
packages, and the interface headers from packages of NVIDIA's signed Jetson package index (HEADER_FROM). Every input is
checked by SHA-256. The NVIDIA libraries that the linker reads come from the locked driver packages. nvarguscamerasrc-r32
also needs the Argus headers and sample helpers (BSD) of the Jetson Multimedia API R32.7.6, and one library of the board
package nvidia-l4t-camera that scripts/prepare-sources.py unpacks.
"""
import hashlib
import io
import json
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / d) for d in ('scripts', 'scripts/public_edition', 'examples/multimedia_gaps2')]

GAPS = 'examples/multimedia_gaps2/'
OUTER = {'r32': ('downloads/nvidia-r32.7.6-public_sources.tbz2',
                 '8e2d10fb5a582ab9802d4014740a54140bc204fcdcc29794bfa020a856d807c7', 'Linux_for_Tegra/source/public/'),
         'r36': ('downloads/nvidia-r36.4.4-public_sources.tbz2',
                 'cd4fa3bd2bbd73af7bec6cc4e1e2ec179a8933a217c830d346a0a0c48ea90661', 'Linux_for_Tegra/source/')}
# the camera package, with the hash of nano_reborn_sdk/argus.py
CAMERA_DEB = ('third_party/sources/nvidia-bsp-r32.7.6/Linux_for_Tegra/nv_tegra/l4t_deb_packages/'
              'nvidia-l4t-camera_32.7.6-20241104234540_arm64.deb',
              'cba6d67cbfc95765459489290e948b6d86fde65d045b8b58eca9ef01906faf3b')
MEMBERS = {
    ('r32', 'gstegl_src'): '38cce15701a41e752cedccc9c8c151e72fa05d760159f9ef177fc451fc046915',
    ('r32', 'gstjpeg_src'): 'ed48431b33822f1fceddc7c994f2cfab0df464f8888ce7d80dd76334642ad6b3',
    ('r32', 'v4l2_libs_src'): '56ce818511d8d48299de440319ed25b2380c1a69fa4719714f0a21fb831119b3',
    ('r32', 'gst-nvarguscamera_src'): '711b2c176b94e6a6a120ece9d663cc63ca423e9a83407274e90fadf890fceb2c',
    ('r32', 'gst-nvvideo4linux2_src'): '4a8d5c7e285def3bd15e46940682aef7b33419dd3d8dbd817215f6ff512fece2',
    ('r36', 'gstegl_src'): '9d6008a8d1e875f966bde545b03c57d1ec6e1b6de3dc6f28ccbc6e4192b2e1e6',
    ('r36', 'gst-nvvideo4linux2_src'): '9eb24dcd68bfddf777f3ff2429d812dda409a5b5dea1151e9ff47aefa4b32307',
    ('r36', 'libgstnvvideosinks_src'): '1b615fb32dc06fc075a9a0eeac2e361f64bf7b3c63d20879514988f8c56979eb',
}
# Interface headers under NVIDIA's own licence that a build may read, and the only such files it may read.
# The R32 nvbufsurface.h is in the public sources (gst-nvvideo4linux2_src).
MMAPI, CUDART = 'usr/src/jetson_multimedia_api/include/', 'usr/local/cuda-10.2/targets/aarch64-linux/include/'
HEADER_FROM = {     # name: (name in scripts/nano_reborn_sdk/sources.py JETSON_DEBS, member, SHA-256)
    'nvbufsurface.h': ('mmapi-r36', MMAPI, '9d94af74797e501acca6e192d7d3360dff67ed81ba68df02049b3b0159ba9e99'),
    'nvbufsurftransform.h': ('mmapi-r36', MMAPI, '300f8d8d9a011d9dec307ee840bb1e754ae576e14769bcc80f41987681efea21'),
    'gstnvdsseimeta.h': ('mmapi-r36', MMAPI, '4b384cd931e8df5ddd969b6bd58ffa113cde2b5f110c5ee70fcffa76b187caaa'),
    'nvbuf_utils.h': ('mmapi-r32', MMAPI, 'd18b49f700138a2732181c8e78584fd821967710411f58842868b79e509dd56a'),
    # CUDA 10.2 is the CUDA release of the R32.7.6 driver; the driver functions of these headers are in the R36 driver too
    'cuda.h': ('cuda-cudart-dev-10-2', CUDART, '74c8d9c98865df75adfdd4493377987afef79f938c417a90755ba81cb083d02a'),
    'cudaGL.h': ('cuda-cudart-dev-10-2', CUDART, 'cd6b18d5b89df98567450d6ca3c36fd0a7e19bd24d4bbee609aac4b1eb2775a5')}
HEADERS = set(HEADER_FROM)
EGL = 'gstegl_src/gst-egl/'
SINKS = 'gst-plugins-nv-video-sinks/'
EXIF = 'examples/camera_exif/'
CAMERA = 'examples/public_camera_source/'
JPEG = 'gstjpeg_src/gst-jpeg/gst-jpeg-1.0/'
# gstv4l2{bufferpool,object,videodec}.c have the SPDX line LGPL-2.0-only and the text of the GPL, version 2
R36_V4L2 = 'LGPL-2.0-or-later; some files LGPL-2.0-only, three of them also with the GPL-2.0-only text (file headers)'
GST = ['libgstvideo-1.0.so.0', 'libgstbase-1.0.so.0', 'libgstreamer-1.0.so.0', 'libgobject-2.0.so.0', 'libglib-2.0.so.0']
TARGETS = {
    'libgstnvegl': {
        'release': 'r36', 'member': 'gstegl_src', 'output': 'libgstnvegl-1.0.so.0', 'soname': 'libgstnvegl-1.0.so.0',
        'licence': 'LGPL-2.0-only (file headers)', 'sources': [EGL + 'gst-libs/gst/egl/egl.c'],
        'include': [EGL + 'pre-gen-source_64', EGL + 'gst-libs'], 'defines': ['HAVE_CONFIG_H'], 'libs': ['libEGL.so.1'] + GST},
    'nveglglessink-r32': {
        'release': 'r32', 'member': 'gstegl_src', 'output': 'libgstnveglglessink.so', 'licence': 'MIT (file headers)',
        'patches': [('gstegl_src', GAPS + 'gst-egl-r32-frame-time-no-cudart.patch')],
        'sources': [EGL + 'ext/eglgles/' + n for n in ('gstegladaptation.c', 'gstegladaptation_egl.c', 'gsteglglessink.c',
                                                       'video_platform_wrapper.c')],
        'include': [EGL + 'pre-gen-source_64', EGL + 'gst-libs', EGL + 'gst-libs/gst/egl', EGL + 'ext/eglgles'],
        'project_headers': [GAPS + 'jnr_frame_time.h'],
        'defines': ['HAVE_CONFIG_H', 'G_THREADS_MANDATORY', 'G_DISABLE_DEPRECATED', 'USE_EGL_TEGRA', 'USE_EGL_WAYLAND'],
        'headers': ['cuda.h', 'cudaGL.h'], 'r32_nvbufsurface': True, 'needs': ['libgstnvegl'],
        'vendor': ['lib/libnvbufsurface.so.1.0.0', 'lib/libcuda.so.1.1'],
        'libs': ['libGLESv2.so.2', 'libEGL.so.1', 'libX11.so.6', 'libwayland-client.so.0', 'libwayland-egl.so.1'] + GST},
    'nvjpeg-r32': {
        'release': 'r32', 'member': 'gstjpeg_src', 'output': 'libgstnvjpeg.so', 'licence': 'LGPL-2.0-or-later (file headers)',
        'patches': [('.', EXIF + 'gst-jpeg-r32-exif.patch')],
        'project_headers': [EXIF + 'jnr_exif.h', EXIF + 'jnr_capture_meta.h'],
        'sources': [JPEG + 'ext/jpeg/' + n for n in ('gstjpeg.c', 'gstjpegenc.c', 'gstjpegdec.c')],
        'include': [JPEG + '.nvtegra/pre-gen-source_64', JPEG + 'gst-libs', 'gstjpeg_src/nv_headers'],
        'defines': ['HAVE_CONFIG_H', 'USE_TARGET_TEGRA'], 'vendor': ['lib/libnvjpeg.so'], 'libs': GST},
    'libnvv4lconvert-r32': {
        'release': 'r32', 'member': 'v4l2_libs_src', 'output': 'libnvv4lconvert.so', 'soname': 'libv4lconvert.so.0',
        'licence': 'LGPL-2.1-only; mr97310a.c LGPL-2.0-only; tinyjpeg.c BSD-3-Clause; jidctflt.c IJG (file headers)',
        # the list of libv4lconvert/Makefile.am, without the part for HAVE_JPEG, which include/config.h does not set
        'sources': ['libv4lconvert/%s.c' % n for n in (
            'libv4lconvert tinyjpeg sn9c10x sn9c20x pac207 mr97310a flip crop jidctflt spca561-decompress rgbyuv sn9c2028-decomp '
            'spca501 sq905c bayer hm12 stv0680 cpia1 se401 jpgl jpeg jl2005bcd control/libv4lcontrol processing/libv4lprocessing '
            'processing/whitebalance processing/autogain processing/gamma helper').split()],
        'include': ['libv4lconvert', 'include', 'libv4lconvert/control', 'libv4lconvert/processing'], 'libs': []},
    'gstnvvideo4linux2-r36': {
        'release': 'r36', 'member': 'gst-nvvideo4linux2_src', 'output': 'libgstnvvideo4linux2.so',
        'licence': R36_V4L2, 'patches': [('.', GAPS + 'gst-nvvideo4linux2-r36-no-wsl.patch'),
                                         ('.', GAPS + 'gst-nvvideo4linux2-r36-no-encoders.patch')],
        'sources': ['gst-v4l2/*.c'], 'without': ['gst-v4l2/wsl_utils.c'], 'include': ['gst-v4l2', '.'],
        'defines': ['EXPLICITLY_ADDED=1', 'GETTEXT_PACKAGE=1', 'HAVE_LIBV4L2=1', 'USE_V4L2_TARGET_NV=1'],
        'headers': ['nvbufsurface.h', 'nvbufsurftransform.h', 'gstnvdsseimeta.h'],
        'vendor': ['lib/libnvbufsurface.so.1.0.0', 'lib/libnvbufsurftransform.so.1.0.0', 'lib/libgstnvdsseimeta.so.1.0.0',
                   'lib/libgstnvcustomhelper.so.1.0.0', 'lib/libnvv4l2.so'],
        'libs': ['libgstallocators-1.0.so.0', 'libgmodule-2.0.so.0'] + GST},
    # The file list, the include directories and the defines of its Makefile. common/x11/window_x11.c and .h are under
    # NVIDIA's own licence: jnr_x11_window.c takes their place.
    'nv3dsink-r36': {
        'release': 'r36', 'member': 'libgstnvvideosinks_src', 'output': 'libgstnvvideosinks.so',
        'licence': 'LGPL-2.1-only (file headers)', 'patches': [('.', GAPS + 'gst-nv3dsink-r36-render-thread.patch')],
        'sources': [SINKS + n for n in (
            'common/context.c', 'common/display.c', 'common/egl/context_egl.c', 'common/renderer.c',
            'common/renderer/renderer_gl.c', 'common/window.c', 'common/x11/display_x11.c',
            'gstnvvideosinks.c', 'nv3dsink/gstnv3dsink.c')],
        'without': [SINKS + 'common/x11/window_x11.' + n for n in 'ch'],
        'project_headers': [GAPS + 'jnr_x11_window.h'], 'project_sources': [GAPS + 'jnr_x11_window.c'],
        'include': [SINKS + n for n in ('.', 'common', 'common/egl', 'common/renderer', 'common/x11')],
        'defines': ['NV_VIDEO_SINKS_HAS_' + n for n in ('EGL', 'GL', 'NV3DSINK', 'X11')],
        'headers': ['nvbufsurface.h', 'cuda.h', 'cudaGL.h'],
        'vendor': ['lib/libnvbufsurface.so.1.0.0', 'lib/libcuda.so.1.1'],
        'libs': ['libGLESv2.so.2', 'libEGL.so.1', 'libX11.so.6'] + GST},
    'nvarguscamerasrc-r32': {       # the libraries are those of NVIDIA's Makefile; the second patch is made on top of the first
        'release': 'r32', 'member': 'gst-nvarguscamera_src', 'output': 'libgstnvarguscamerasrc.so',
        'licence': 'BSD-3-Clause (file headers); the headers of examples/camera_exif: MIT',
        'patches': [('.', CAMERA + '0001-nvarguscamerasrc-end-with-an-error-when-the-service-stops.patch'),
                    ('.', EXIF + 'gst-nvarguscamera-r32-capture-data.patch')],
        'without': ['gst-nvarguscamera/nvbuf_utils.h', 'gst-nvarguscamera/nvbufsurface.h'],
        'sources': ['gst-nvarguscamera/gstnvarguscamera%s.cpp' % n for n in ('src', '_utils', '_service')],
        'include': ['gst-nvarguscamera'], 'argus': True,
        'project_headers': [EXIF + 'jnr_exif.h', EXIF + 'jnr_capture_meta.h'],
        'headers': ['nvbuf_utils.h'], 'r32_nvbufsurface': True,
        'vendor': ['lib/libnvbuf_utils.so.1.0.0', 'lib/libnvdsbufferpool.so.1.0.0'],
        'camera_vendor': ['usr/lib/aarch64-linux-gnu/tegra/libnvargus_socketclient.so'],
        'libs': ['libgstallocators-1.0.so.0'] + GST},
}
CFLAGS = ['-std=gnu11', '-O2', '-g0', '-fPIC', '-pthread', '-Werror=implicit-function-declaration', '-Werror=return-type']
CXXFLAGS = ['-std=gnu++14'] + [f for f in CFLAGS if f not in ('-std=gnu11', '-Werror=implicit-function-declaration')]
LDFLAGS = ['-shared', '-Wl,--no-undefined', '-Wl,--allow-shlib-undefined', '-Wl,--as-needed', '-Wl,-z,relro',
           '-Wl,--build-id=sha1', '-Wl,--hash-style=gnu']


def sha(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def run(argv):
    r = subprocess.run([str(a) for a in argv], capture_output=True, text=True)
    if r.returncode:
        raise SystemExit('exit %d: %s\n%s%s' % (r.returncode, ' '.join(map(str, argv))[-300:], r.stdout[-3000:], r.stderr[-6000:]))
    return r.stdout


def members(release, names):
    """{name: bytes} of the source members of one public_sources archive, checked by SHA-256."""
    import inputs
    rel, want, prefix = OUTER[release]
    p = ROOT / rel if release == 'r32' else inputs.public_sources()
    if not p.is_file():
        raise SystemExit('%s is missing: see docs/BUILD.md section 2' % rel)
    with open(p, 'rb') as f:
        if hashlib.file_digest(f, 'sha256').hexdigest() != want:
            raise SystemExit(rel + ': SHA-256 differs')
    paths, out = {prefix + n + '.tbz2': n for n in names}, {}
    with tarfile.open(p, 'r|bz2') as t:
        for m in t:
            if m.name in paths:
                n = paths[m.name]
                out[n] = t.extractfile(m).read()
                if hashlib.sha256(out[n]).hexdigest() != MEMBERS[release, n]:
                    raise SystemExit(m.name + ': SHA-256 differs')
            if len(out) == len(paths):
                break
    if len(out) != len(paths):
        raise SystemExit('%s: not all of %s found' % (rel, sorted(paths)))
    return out


def unpack(data, dest):
    with tarfile.open(fileobj=io.BytesIO(data)) as t:
        t.extractall(dest, filter='data')


def header(name):
    """Text of an interface header from the NVIDIA package that has it."""
    from nano_reborn_sdk import sources
    package, folder, want = HEADER_FROM[name]
    data = (sources.jetson_deb(package)[0] / 'tree' / folder / name).read_bytes()
    if hashlib.sha256(data).hexdigest() != want:
        raise SystemExit('%s of %s: SHA-256 differs' % (name, package))
    return data


def argus_headers():
    """The public Argus headers (BSD) of the R32.7.6 Multimedia API package: its argus directory."""
    from nano_reborn_sdk import sources
    return sources.jetson_deb('mmapi-r32-argus')[0] / 'tree/usr/src/jetson_multimedia_api/argus'


def camera_file(name):
    """A file of the package nvidia-l4t-camera of the R32.7.6 board support package."""
    import nvidia_gfx_bundle as bundle
    rel, want = CAMERA_DEB
    if not (ROOT / rel).is_file():
        raise SystemExit('%s is missing: see docs/BUILD.md section 2' % rel)
    if sha(ROOT / rel) != want:
        raise SystemExit(rel + ': SHA-256 differs')
    return bundle.deb_members(ROOT / rel, {name})[name]['data']


class Inputs:
    """What the targets share, found once."""

    def __init__(self, names):
        import inputs
        self.sysroot = inputs.sysroot()
        need = {}
        for n in names:
            need.setdefault(TARGETS[n]['release'], set()).add(TARGETS[n]['member'])
            if TARGETS[n].get('r32_nvbufsurface'):
                need.setdefault('r32', set()).add('gst-nvvideo4linux2_src')      # nvbufsurface.h
        self.members = {(r, n): d for r, ns in need.items() for n, d in members(r, ns).items()}
        self.headers = {h: header(h) for h in sorted({h for n in names for h in TARGETS[n].get('headers', [])})}


def build(name, out, shared):
    import nvidia_gfx_bundle as bundle
    from source_archive import licence_hit
    t = TARGETS[name]
    out.mkdir(parents=True, exist_ok=True)
    tc, sysroot = ROOT / '.local/toolchain', shared.sysroot
    with tempfile.TemporaryDirectory(prefix='nvidia-lgpl-') as tmp:
        tmp = Path(tmp)
        src, inc, lib = tmp / 'src', tmp / 'include', tmp / 'lib'
        inc.mkdir()
        lib.mkdir()
        unpack(shared.members[t['release'], t['member']], src)
        for d, p in t.get('patches', []):
            run(['patch', '--batch', '--fuzz=0', '-s', '-p1', '-d', src / d, '-i', ROOT / p])
        for gone in t.get('without', []):
            (src / gone).unlink()
        flags = ['-I%s' % (src / i) for i in t['include']] + ['-D' + d for d in t.get('defines', [])]
        maps = ['-ffile-prefix-map=%s=/usr/src/%s' % (src, name), '-ffile-prefix-map=%s=/usr/include/nvidia' % inc,
                '-ffile-prefix-map=%s=' % sysroot]
        # interface headers of NVIDIA system libraries: only the named ones are visible to the compiler
        if t.get('r32_nvbufsurface'):
            unpack(shared.members['r32', 'gst-nvvideo4linux2_src'], tmp / 'v4l2')
            (inc / 'nvbufsurface.h').write_bytes((tmp / 'v4l2/nvbufsurface.h').read_bytes())
        for n in t.get('headers', []):
            (inc / n).write_bytes(shared.headers[n])
        if 'HAVE_LIBV4L2=1' in t.get('defines', []):
            row = next(e for e in json.loads((ROOT / 'manifests/runtime-gst-dev.lock.json').read_text())['packages']
                       if e['package'] == 'libv4l-dev')
            run(['dpkg-deb', '-x', bundle.noble_deb(row), tmp / 'v4l-dev'])
            (inc / 'libv4l2.h').write_bytes((tmp / 'v4l-dev/usr/include/libv4l2.h').read_bytes())
        libdir = sysroot / 'usr/lib/aarch64-linux-gnu'
        flags += ['-I%s' % inc] + ['-I%s' % (sysroot / 'usr' / i) for i in (
            'include/gstreamer-1.0', 'include/glib-2.0', 'lib/aarch64-linux-gnu/glib-2.0/include', 'include/orc-0.4')]
        own = tmp / 'project'
        own.mkdir()
        for p in t.get('project_headers', []) + t.get('project_sources', []):
            (own / Path(p).name).write_bytes((ROOT / p).read_bytes())
        flags.append('-I%s' % own)
        maps.append('-ffile-prefix-map=%s=/usr/src/nano-reborn' % own)
        argus = argus_headers() if t.get('argus') else None
        if argus:
            flags += ['-I%s' % (argus / d) for d in ('include', 'samples/utils')]
            maps.append('-ffile-prefix-map=%s=/usr/src/jetson_multimedia_api/argus' % argus)
        cc = [ROOT / 'tools/with-env', 'aarch64-linux-gnu-gcc', '--sysroot=%s' % sysroot]
        cxx = [ROOT / 'tools/with-env', 'aarch64-linux-gnu-g++', '--sysroot=%s' % sysroot]
        files = sorted({p for s in t['sources'] for p in src.glob(s)})
        if len(files) < len(t['sources']):
            raise SystemExit('%s: a source file is missing' % name)
        files += [own / Path(p).name for p in t.get('project_sources', [])]
        objs, read = [], set()
        for i, c in enumerate(files):
            o, d = tmp / ('%d.o' % i), tmp / ('%d.d' % i)
            run((cxx + CXXFLAGS if c.suffix == '.cpp' else cc + CFLAGS) + flags + maps + ['-MD', '-MF', d, '-c', c, '-o', o])
            objs.append(o)
            read |= {Path(x).resolve() for x in d.read_text().replace('\\\n', ' ').split(': ', 1)[1].split()}
        used = []
        for p in sorted(read):
            if any(p.is_relative_to(d.resolve()) for d in (src, inc, argus) if d):
                if licence_hit(p.read_bytes()) and p.name not in HEADERS:
                    raise SystemExit('%s: %s is under NVIDIA\'s own licence' % (name, p.name))
                if p.is_relative_to(src.resolve()):
                    used.append(p.relative_to(src.resolve()).as_posix())
        link = [lib / Path(n).name for n in t.get('vendor', [])]
        for n, data in (bundle.vendor_files(t['release'], set(t['vendor'])) if t.get('vendor') else {}).items():
            (lib / Path(n).name).write_bytes(data)
        for n in t.get('camera_vendor', []):
            link.append(lib / Path(n).name)
            link[-1].write_bytes(camera_file(n))
        link += [out.parent / n / TARGETS[n]['output'] for n in t.get('needs', [])]
        link += [libdir / n for n in t['libs']]
        so = out / t['output']
        ld = cxx if any(c.suffix == '.cpp' for c in files) else cc
        run(ld + LDFLAGS + ['-Wl,-soname,%s' % t.get('soname', t['output']), '-o', so] + objs
            + ['-L%s' % libdir, '-Wl,-rpath-link,%s' % libdir] + link + ['-lm', '-lrt', '-ldl', '-pthread'])
        run([ROOT / 'tools/with-env', 'aarch64-linux-gnu-strip', '--strip-unneeded', so])
        if str(tmp).encode() in so.read_bytes() or str(ROOT).encode() in so.read_bytes():
            raise SystemExit('%s names the build directory' % t['output'])
        version = run(cc + ['--version']).splitlines()[0]
    ours = [p for _, p in t.get('patches', [])] + t.get('project_headers', []) + t.get('project_sources', [])
    rec = {'output': {'file': so.name, 'sha256': sha(so), 'size': so.stat().st_size}, 'licence': t['licence'],
           'inputs': {'archive': Path(OUTER[t['release']][0]).name, 'archive_sha256': OUTER[t['release']][1],
                      'member': OUTER[t['release']][2] + t['member'] + '.tbz2',
                      'member_sha256': MEMBERS[t['release'], t['member']], 'project_files': {p: sha(ROOT / p) for p in ours},
                      'nvidia_headers': {n: {'package': HEADER_FROM[n][0], 'sha256': HEADER_FROM[n][2]} for n in t.get('headers', [])}},
           'source_files': used, 'toolchain': version,
           'cflags': CXXFLAGS if ld is cxx else CFLAGS, 'defines': t.get('defines', []), 'ldflags': LDFLAGS}
    (out / 'BUILD.json').write_text(json.dumps(rec, indent=1, sort_keys=True) + '\n')
    print(name, json.dumps(rec['output']), flush=True)


def main(argv):
    if len(argv) < 2 or argv[1].startswith('-') or set(argv[2:]) - set(TARGETS):
        print(__doc__, file=sys.stderr)
        return 64
    want = set(argv[2:] or TARGETS)
    want |= {n for w in want for n in TARGETS[w].get('needs', [])}
    names = [n for n in TARGETS if n in want]        # TARGETS lists a needed library before its user
    shared = Inputs(names)
    for n in names:
        build(n, Path(argv[1]).resolve() / n, shared)
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
