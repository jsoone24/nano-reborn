"""Jetson Multimedia API (MMAPI) samples, cross-built on the build host.

H5 is the R36 driver bundle of the image (/opt/nvidia-gfx-r36), G3 the R32 one (/opt/nvidia-gfx-r32).

R36.4.4 MMAPI (the release of H5): 00_video_decode, 05_jpeg_encode, 06_jpeg_decode, 07_video_convert, built
as upstream's Rules.mk does (all common classes, the same library list), against the H5 library set plus further
R36 multimedia libraries (libnvjpeg and others, from r36_supplement).  Edition-independent: no CUDA
call is made by these samples, so -lcuda/-lcudart drop out with --as-needed (checked: NEEDED has no libcuda/libcudart).

R32.7.6 MMAPI: 01_video_encode only.  The R36 encoder failed in our tests on the Nano (H.264 crashed, H.265 gave wrong
output), so the encoder sample is built against G3, as jnr-hwenc is, with DT_RPATH /opt/nvidia-gfx-r32/current/lib,
only the classes it needs, and a maps-audit object (jsdk_maps_audit.c) that reports every NVIDIA object mapped at exit
and counts the forbidden ones (R36, the edition's CUDA libraries, CUDA toolkit).  Run it like jnr-hwenc: ld.so
--inhibit-cache and a clean environment.
"""
import json
import re
import shutil
import subprocess
from pathlib import Path

from . import sources as S
from .common import EX, PR, REF, TC, deb_extract, gfx_bundle, run, sha, write_json

H5 = gfx_bundle('bundle-h9')
G3 = gfx_bundle('bundle-g5')
R36_SAMPLES = {'video_decode': '00_video_decode', 'jpeg_encode': '05_jpeg_encode', 'jpeg_decode': '06_jpeg_decode',
               'video_convert': '07_video_convert'}
R32_ENCODE_CLASSES = ['NvVideoEncoder', 'NvV4l2Element', 'NvV4l2ElementPlane', 'NvElement', 'NvElementProfiler',
                      'NvBuffer', 'NvLogging', 'NvUtils']
R36_LIBS = ['-lpthread', '-lnvv4l2', '-lEGL', '-lGLESv2', '-lX11', '-lnvbufsurface', '-lnvbufsurftransform', '-lnvjpeg',
            '-lnvosd', '-ldrm', '-lcuda', '-lcudart']
R32_LIBS = ['-lpthread', '-lv4l2', '-lnvbuf_utils']
# hardware JPEG through G3 (R32.7 is the last Jetson Linux release for T210; its
# Multimedia API is the one made for this chip's NVJPG). The samples are run in
# buffer mode (--encode-buffer / --decode-buffer), which does not use their NvVideoConverter (R32 VIC) path; the class
# is still linked because the sample code references it.
R32_JPEG_CLASSES = ['NvJpegEncoder', 'NvJpegDecoder', 'NvVideoConverter', 'NvV4l2Element', 'NvV4l2ElementPlane',
                    'NvElement', 'NvElementProfiler', 'NvBuffer', 'NvLogging', 'NvUtils']
R32_SAMPLES = {  # app -> (sample dir, classes, libraries)
    'video_encode_r32': ('01_video_encode', R32_ENCODE_CLASSES, R32_LIBS),
    'jpeg_encode_r32': ('05_jpeg_encode', R32_JPEG_CLASSES, R32_LIBS + ['-lnvjpeg']),
    'jpeg_decode_r32': ('06_jpeg_decode', R32_JPEG_CLASSES, R32_LIBS + ['-lnvjpeg']),
}
# DT_RUNPATH of the R36 samples: both NVIDIA's bundle and Noble's libv4l-0t64 (in the desktop packages) have a libv4l2.so.0; the
# runpath makes the samples bind NVIDIA's copy whatever order ld.so.cache has.
R36_RUNPATH = '/opt/nvidia-gfx-r36/current/lib:/opt/nano-reborn/sdk-kit/r36/lib'
FORBIDDEN_NEEDED_R36 = re.compile(r'^lib(cuda|cudart)\.so')
# R32 MMAPI was written against the 4.9/4.15 V4L2 uapi; Noble's 6.8 v4l2-controls.h defines the stateless H.264 structs
# that v4l2_nv_extensions.h (R32) defines again.  The R32 build therefore uses the L4T R32.7.6 kernel's own uapi copies
# of these three headers, sanitised as headers_install does (no linux/compiler.h, no __user).
R32_UAPI_SRC = PR / 'third_party/sources/nvidia-kernel-r32.7.6/kernel/kernel-4.9/include/uapi/linux'
R32_UAPI = {'videodev2.h': None, 'v4l2-controls.h': None, 'v4l2-common.h': None}


def r32_uapi(out):
    d = out / 'r32-uapi'
    shutil.rmtree(d, ignore_errors=True)
    (d / 'linux').mkdir(parents=True)
    rec = {}
    for n in R32_UAPI:
        src = (R32_UAPI_SRC / n).read_text()
        txt = re.sub(r'^#include <linux/compiler\.h>\n', '', src, flags=re.M)
        txt = re.sub(r'\b__user\b\s*', '', txt)
        (d / 'linux' / n).write_text(txt)
        rec[n] = {'source_sha256': sha(R32_UAPI_SRC / n), 'sanitised_sha256': sha(d / 'linux' / n)}
    return d, rec


def env():
    return {'PATH': f'{TC}/usr/bin:/usr/bin:/bin', 'LD_LIBRARY_PATH': str(TC / 'usr/lib/x86_64-linux-gnu'), 'LANG': 'C'}


def bundle_ok(d):
    """Check the bundle's archive against the build record beside it."""
    built = json.loads((d.parent / 'build.json').read_text())
    if built['id'] != d.name or sha(d.parent / built['tarball']) != built['tarball_sha256']:
        raise SystemExit(f'{d}: differs from build.json')
    return {'dir': str(d), 'tar_sha256': built['tarball_sha256']}


def r36_supplement(out):
    """Extract the R36 multimedia/gstreamer debs once; return dir with usr/lib/aarch64-linux-gnu/nvidia etc."""
    x = out / 'r36-debs'
    if not (x / '.done').exists() or not (x / 'nvidia-l4t-nvsci').exists():
        shutil.rmtree(x, ignore_errors=True)
        for pkg in ('nvidia-l4t-multimedia', 'nvidia-l4t-multimedia-utils', 'nvidia-l4t-gstreamer', 'nvidia-l4t-3d-core',
                    'nvidia-l4t-core', 'nvidia-l4t-nvsci'):
            deb, h = S.r36_deb(pkg)
            deb_extract(deb, x / pkg)
        (x / '.done').write_text('ok\n')
    return x


def link_dir_r36(out, sr, sup, cuda_lib):
    d = out / 'r36-link'
    shutil.rmtree(d, ignore_errors=True)
    d.mkdir(parents=True)
    nv = sup / 'nvidia-l4t-multimedia/usr/lib/aarch64-linux-gnu/nvidia'
    links = {'libnvv4l2.so': H5 / 'lib/libnvv4l2.so', 'libnvbufsurface.so': H5 / 'lib/libnvbufsurface.so.1.0.0',
             'libnvbufsurftransform.so': H5 / 'lib/libnvbufsurftransform.so.1.0.0', 'libnvjpeg.so': nv / 'libnvjpeg.so',
             'libnvosd.so': nv / 'libnvosd.so', 'libcuda.so': H5 / 'lib/libcuda.so.1.1',
             'libcudart.so': cuda_lib / 'libcudart.so'}
    for n, t in links.items():
        (d / n).symlink_to(t.resolve())
    return d


def link_dir_r32(out):
    d = out / 'r32-link'
    shutil.rmtree(d, ignore_errors=True)
    d.mkdir(parents=True)
    for n, t in {'libv4l2.so': 'libv4l2.so.0', 'libnvbuf_utils.so': 'libnvbuf_utils.so.1.0.0', 'libnvjpeg.so': 'libnvjpeg.so'}.items():
        (d / n).symlink_to((G3 / 'lib' / t).resolve())
    return d


def compile_objs(srcs, inc, objdir, cxx_flags):
    objdir.mkdir(parents=True, exist_ok=True)
    objs, logs = [], []
    for s in srcs:
        o = objdir / (s.stem + '.o')
        r = run([TC / 'usr/bin/aarch64-linux-gnu-g++', f'--sysroot={TC}', *cxx_flags, *[f'-I{i}' for i in inc], '-c', s,
                 '-o', o], env=env(), timeout=900)
        logs.append((s.name, r['exit_code'], (r['stdout'] + r['stderr'])[-800:]))
        if r['exit_code']:
            return None, logs
        objs.append(o)
    return objs, logs


def build_r32(app, top32, sdir, classes, libs, inc32, out, bindir, audit, ra, ld32):
    """One R32.7.6 MMAPI sample against G3 only: DT_RPATH /opt/nvidia-gfx-r32/current/lib, the maps audit linked in."""
    srcs = sorted((top32 / 'samples' / sdir).glob('*.cpp')) + [top32 / f'samples/common/classes/{c}.cpp' for c in classes]
    objs, log = compile_objs(srcs, inc32, out / f'obj-r32-{app}', ['-std=c++11', '-ffile-prefix-map=%s=.' % top32])
    if objs is None or ra['exit_code']:
        return {'exit_code': 1, 'log': log, 'audit': ra['stderr'][-800:]}
    r = run([TC / 'usr/bin/aarch64-linux-gnu-g++', f'--sysroot={TC}', '-o', bindir / app, *objs, audit,
             '-Wl,--as-needed', '-Wl,--build-id=none', '-Wl,--allow-shlib-undefined', '-Wl,--disable-new-dtags',
             '-Wl,-rpath,/opt/nvidia-gfx-r32/current/lib', f'-L{ld32}', *libs], env=env(), timeout=900)
    e = {'exit_code': r['exit_code'], 'log_tail': (r['stdout'] + r['stderr'])[-1200:], 'generation': 'r32.7.6',
         'sample_dir': sdir, 'classes': classes}
    if r['exit_code'] == 0:
        e.update(readelf(bindir / app), sha256=sha(bindir / app), bytes=(bindir / app).stat().st_size)
        # every NEEDED NVIDIA library must exist in G3 (resolved through DT_RPATH, never through ld.so.cache)
        e['needed_not_in_g3'] = [n for n in e['needed'] if n.startswith('libnv') and not (G3 / 'lib' / n).exists()]
    return e


def readelf(p):
    d = run([TC / 'usr/bin/aarch64-linux-gnu-readelf', '-d', '-W', p], env=env())['stdout']
    return {'needed': re.findall(r'\(NEEDED\)\s+Shared library: \[(.+?)\]', d),
            'rpath': re.findall(r'\(RPATH\)\s+Library rpath: \[(.+?)\]', d),
            'runpath': re.findall(r'\(RUNPATH\)\s+Library runpath: \[(.+?)\]', d)}


def build(out, sr, cuda_lib=None):
    out = Path(out) / 'mmapi'
    out.mkdir(parents=True, exist_ok=True)
    rec = {'h5': bundle_ok(H5), 'g3': bundle_ok(G3), 'samples': {}}
    sup = r36_supplement(out)
    if cuda_lib is None:
        cuda_lib = Path(out).parent / 'modern/toolkit/cuda-12.9/targets/aarch64-linux/lib'
    x36, m36 = S.jetson_deb('mmapi-r36')
    top36 = out / 'src-r36'
    shutil.rmtree(top36, ignore_errors=True)
    shutil.copytree(x36 / 'tree/usr/src/jetson_multimedia_api', top36, symlinks=True)
    inc36 = [top36 / 'include', top36 / 'include/libjpeg-8b', sr / 'usr/include', sr / 'usr/include/libdrm']
    flags = ['-std=c++11', '-ffile-prefix-map=%s=.' % top36]
    classes = sorted((top36 / 'samples/common/classes').glob('*.cpp'))
    cobjs, clog = compile_objs(classes, inc36, out / 'obj-r36/classes', flags)
    rec['r36_classes'] = {'count': len(classes), 'ok': cobjs is not None,
                          'failures': [l for l in clog if l[1]]}
    ld36 = link_dir_r36(out, sr, sup, cuda_lib)
    bindir = out / 'bin'
    bindir.mkdir(exist_ok=True)
    for app, sd in R36_SAMPLES.items():
        srcs = sorted((top36 / 'samples' / sd).glob('*.cpp'))
        objs, log = compile_objs(srcs, inc36, out / 'obj-r36' / sd, flags) if cobjs else (None, [])
        if objs is None:
            rec['samples'][app] = {'exit_code': 1, 'log': log}
            continue
        r = run([TC / 'usr/bin/aarch64-linux-gnu-g++', f'--sysroot={TC}', '-o', bindir / app, *objs, *cobjs,
                 '-Wl,--as-needed', '-Wl,--build-id=none', '-Wl,--allow-shlib-undefined', f'-Wl,-rpath,{R36_RUNPATH}', f'-L{ld36}',
                 f'-L{sr}/usr/lib/aarch64-linux-gnu', *R36_LIBS], env=env(), timeout=900)
        e = {'exit_code': r['exit_code'], 'log_tail': (r['stdout'] + r['stderr'])[-1200:], 'generation': 'r36.4.4',
             'sample_dir': sd}
        if r['exit_code'] == 0:
            e.update(readelf(bindir / app), sha256=sha(bindir / app), bytes=(bindir / app).stat().st_size)
            e['forbidden_needed'] = [n for n in e['needed'] if FORBIDDEN_NEEDED_R36.match(n)]
        rec['samples'][app] = e
    # R32 encoder sample
    x32, m32 = S.jetson_deb('mmapi-r32')
    top32 = out / 'src-r32'
    shutil.rmtree(top32, ignore_errors=True)
    shutil.copytree(x32 / 'tree/usr/src/jetson_multimedia_api', top32, symlinks=True)
    uapi, rec['r32_uapi'] = r32_uapi(out)
    inc32 = [uapi, top32 / 'include', top32 / 'include/libjpeg-8b', sr / 'usr/include']
    audit = out / 'obj-r32/jsdk_maps_audit.o'
    audit.parent.mkdir(parents=True, exist_ok=True)
    ra = run([TC / 'usr/bin/aarch64-linux-gnu-gcc', f'--sysroot={TC}', '-O2', '-Wall', '-Wextra', '-Werror', '-c',
              EX / 'src/jsdk_maps_audit.c', '-o', audit, f'-ffile-prefix-map={EX}=.'], env=env())
    ld32 = link_dir_r32(out)
    for app, (sdir, classes, libs) in R32_SAMPLES.items():
        rec['samples'][app] = build_r32(app, top32, sdir, classes, libs, inc32, out, bindir, audit, ra, ld32)
    rec['inputs'] = {'mmapi_r36': {k: m36[k] for k in ('package', 'version', 'sha256')},
                     'mmapi_r32': {k: m32[k] for k in ('package', 'version', 'sha256')}}
    write_json(out / 'mmapi.json', rec)
    return rec
