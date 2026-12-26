"""FFmpeg 9.0.2 with jetson-ffmpeg's nvmpi hardware decoders on the R36.4.4 Multimedia API, and
hardware encode through the R32 jnr-hwenc process.  One build serves both editions (no CUDA code; the R36 driver
generation is the driver of both images).  Cross-build on the build host, checked under QEMU.

- FFmpeg 9.0.2 release tarball (sha256 + size pinned, GPG signature checked against the FFmpeg release key, fingerprint
  pinned), patched with jetson-ffmpeg v4.0.5's ffmpeg9.0_nvmpi.patch (git commit/tree pinned).  LGPL build: no --enable-gpl,
  no --enable-nonfree, --disable-autodetect.  From Noble it uses zlib, libdrm and the libraries of LIBRARIES, none of them GPL.
  The OpenCV builds link this FFmpeg and not Ubuntu's, which is a GPL build and would conflict with the CUDA build of
  OpenCV (opencv.py, stage_ffmpeg).  LIBRARIES keeps what cv2 could do with Ubuntu's FFmpeg.
- libnvmpi = jetson-nvmpi v4.10.4 (git commit/tree pinned), built DECODE ONLY:
  * R36 NVENC and NVJPG are not used on T210 (both failed in our tests on the Nano): the
    encoder and JPEG sources and NVIDIA's NvVideoEncoder / NvJPEGEncoder / NvJPEGDecoder classes are not compiled;
    jnr_nvmpi_refuse.cpp defines those entry points (FFmpeg's loader resolves all of them) as refusals.
  * nvmpi_query_codec answers NVMPI_CODEC_UNSUPPORTED_BUILD for every encoder and for MJPEG without touching a device.
  * FFmpeg side: --disable-encoder=h264_nvmpi,hevc_nvmpi,mjpeg_nvmpi --disable-decoder=mjpeg_nvmpi,av1_nvmpi (T210 has
    no AV1 decoder).  Two layers, either alone keeps NVENC/NVJPG unreachable.
  * glibc >= 2.34 teardown fix: NVIDIA's R36 NvV4l2ElementPlane.cpp (from the pinned nvidia-l4t-jetson-multimedia-api
    deb) gets the two pthread_join guards that jetson-nvmpi vendors; the result must equal jetson-nvmpi's vendored copy.
  * compiled directly (no CMake): -O2 -mcpu=cortex-a57 instead of upstream's -Ofast -march=native, -Wl,--no-undefined.
  * NVIDIA's proprietary helper source NvBufSurface.cpp is not compiled; nr_nvbufsurf_destroy.cpp defines the one
    function libnvmpi needs from it (docs/provenance/nvmpi-bufsurface.md).
  * jnr_nvmpi_stdout_guard.cpp keeps the message that opening the decoder device prints off stdout.
- Patches (examples/nano_reborn_sdk/src/ffmpeg/patches), each pinned by sha256 and applied with patch -p1 --fuzz=0; an
  offset, fuzz or reject is a failure.  NVMPI_PATCHES go on the jetson-nvmpi copy before the in-script edits (H.264
  GDR_STREAM: decode from a recovery point; decoder close in the documented order with a time limit).  AVCODEC_PATCHES go on the patched FFmpeg tree after the jnrhwenc edits
  (end of stream after a flush, decoder re-create on a flush, Annex-B parameter sets and their pts, a warning for a raw
  stream that starts at a non-IDR picture, a per-session shift for negative pts).
- Encode: the kit's own h264_jnrhwenc / hevc_jnrhwenc encoders (examples/nano_reborn_sdk/src/ffmpeg/jnrhwenc.c) pipe raw
  frames to the image's /usr/local/bin/jnr-hwenc (R32 NVENC in its own process) and parse its elementary stream.
- Layout: /opt/nano-reborn/sdk-kit/ffmpeg/{bin,lib,include}; RUNPATH /opt/nano-reborn/sdk-kit/ffmpeg/lib on FFmpeg, libnvmpi.so.1 there
  with RUNPATH mmapi.R36_RUNPATH (NVIDIA's libv4l2.so.0 wins over Noble's).  FFmpeg dlopens libnvmpi.so.1, glibc uses
  the caller's (libavcodec's) RUNPATH.  The ffmpeg binary is not on PATH (Noble's apt ffmpeg 6.1 stays /usr/bin/ffmpeg);
  /usr/local/bin/ffmpeg-nvmpi and ffprobe-nvmpi links are made by the kit.  The sysroot path that FFmpeg's configure
  writes into the .pc files is cut (pc_target), so they name the image's /usr/lib/aarch64-linux-gnu.
"""
import collections
import math
import re
import shutil
import tarfile
from pathlib import Path

from . import noblesysroot as NS
from . import sources as S
from . import testdata as T
from .common import GIT_CHECKS, git_source, ART, EX, QEMU, SRC, TC, fetch, jobs, load_json, run, sha, utc, write_json
from .mmapi import H5, R36_RUNPATH
from .pyext import BASE_ROOT

PREFIX = '/opt/nano-reborn/sdk-kit/ffmpeg'
SYSROOT_REQUEST = ['libc6-dev', 'zlib1g-dev', 'libdrm-dev', 'libgnutls28-dev', 'libdav1d-dev', 'libvpx-dev', 'libaom-dev',
                   'libtheora-dev', 'libsrt-gnutls-dev']
# https and other TLS input; AV1 decode; VP8 and VP9, AV1 and Theora encode; srt.  Licences: LGPL-2.1-or-later, BSD-2-Clause,
# BSD-3-Clause, BSD-2-Clause, BSD-3-Clause, MPL-2.0.  The images have these Ubuntu packages.
LIBRARIES = ['gnutls', 'libdav1d', 'libvpx', 'libaom', 'libtheora', 'libsrt']
LIBRARY_CODECS = ({'libdav1d'}, {'libvpx', 'libvpx-vp9', 'libaom-av1', 'libtheora'})        # decoders, encoders
LICENCE_LINE = 'GNU Lesser General Public'          # what `ffmpeg -L` prints for a build without GPL parts
FFMPEG = {'url': 'https://ffmpeg.org/releases/ffmpeg-9.0.2.tar.xz', 'file': 'ffmpeg-9.0.2.tar.xz',
          'sha256': '8c3850283eb25fa026482078a04051e0be17347b09ef81a0849bec15a96e002e', 'size': 12040788,
          'sig': 'https://ffmpeg.org/releases/ffmpeg-9.0.2.tar.xz.asc',
          'key': 'https://ffmpeg.org/ffmpeg-devel.asc',
          'key_sha256': '397b3becedcd5a98769967ff1ff8501ddc89f8368b8f766e4701377d7dbaabe5',
          'fingerprint': 'FCF986EA15E6E293A5644F10B4322F04D67658D8', 'version': '9.0.2', 'license': 'LGPL-2.1-or-later',
          'dir': 'ffmpeg-9.0.2'}
GIT = {
    'jetson-ffmpeg': {'repo': 'https://github.com/gjrtimmer/jetson-ffmpeg', 'tag': 'v4.0.5',
                      'commit': 'c36aadc7d3f2faed8a02eabb3ecb19d3730ea81b', 'tree': 'eb10dc807b2423b1cef09a5e37531f94462e6f6b',
                      'files_sha256': '575cc1261cc0f3d55e6271dc1d85fda215ad195cd24d7aabf537a2ab80dc459e',
                      'license': 'MIT'},
    'jetson-nvmpi': {'repo': 'https://github.com/gjrtimmer/jetson-nvmpi', 'tag': 'v4.10.4',
                     'commit': '82a09457099d96ba0b669dbc5cd3fd73a4680485', 'tree': 'b7a9af33b816ab3db1e2226c6093fcef6ba3180e',
                     'files_sha256': 'caad19aa75e758e4bf3eb14de571a8610668ebc4309b59a0f5998ce10b792031',
                     'license': 'MIT'},
}
FF_PATCH = 'ffmpeg/patches/ffmpeg9.0_nvmpi.patch'
# the project's patches (examples/nano_reborn_sdk/src/ffmpeg/patches), in the order they are applied
NVMPI_PATCHES = [('nvmpi-dec-v16-gdr.patch',
                  'c163d02d4b9df39a586ca8f6f4487bd2c548519f67559b4ff4de67532bbf95ff'),
                 ('nvmpi-close-order.patch',
                  'f05e718a573aa2fff52eaf1554a74476b8b9fb57150a3d4f539966ab53f71c8c')]
AVCODEC_PATCHES = [('ffmpeg-nvmpi-v14-flush-eos.patch',
                    '6dea994fd9c67c616e05954942bd2ddda1135726230d0547b91d5ad6995cc710'),
                   ('ffmpeg-nvmpi-v15-flush-recreate.patch',
                    'cf6da6823895800fc7133d9a6d11e8d9dd67deb85d305bacd7b531556d20170c'),
                   ('ffmpeg-nvmpi-v15b-annexb-ps.patch',
                    '3559ad6bb06544a90b9e829ef7b4c9137595fc3e8dbc5b24c8d1b53a03588e78'),
                   ('ffmpeg-nvmpi-v15c-ps-pts.patch',
                    '52a330d406bc73aa0964a51b95833298a1cd7f6333a86309cdbf58d280ee4979'),
                   ('ffmpeg-nvmpi-v16w-raw-entry-warn.patch',
                    '12ecf9ad39917d6126bdd0e2a6d9467efc5c21222f4ca68aef9f4d4cda9df98c'),
                   ('ffmpeg-nvmpi-v16p-pts-shift.patch',
                    '9442fd1d7d8a232d093904a093da2e36f6f6b6515a8b96fd39e93cbc031b281b')]
NVMPI_VERSION = '4.10.4'
NVMPI_DEC_SRC = ['nvmpi_caps', 'nvmpi_query', 'nvmpi_dec_init', 'nvmpi_dec_api', 'nvmpi_dec_av1', 'nvmpi_dec_capture',
                 'nvmpi_dec_resevent', 'nvmpi_dec_planes', 'nvmpi_dec_pool', 'nvmpi_dec_fd', 'nvmpi_dec_frame',
                 'nvmpi_fd_geometry', 'nvmpi_dec_codec', 'nvmpi_dec_close', 'nvmpi_frame_buffer', 'nvmpi_surface', 'nvmpi_vic']
# upstream sources that are deliberately not compiled (encoder / JPEG)
NVMPI_DROPPED = ['nvmpi_enc_init', 'nvmpi_enc_params', 'nvmpi_enc_av1', 'nvmpi_enc_input', 'nvmpi_enc_input_fd',
                 'nvmpi_enc_api', 'nvmpi_enc_output', 'nvmpi_dec_jpeg', 'nvmpi_dec_jpeg_ctx', 'nvmpi_dec_jpeg_fd',
                 'nvmpi_dec_jpeg_fd_util', 'nvmpi_jpeg_sof', 'nvmpi_enc_jpeg', 'nvmpi_enc_jpeg_buf', 'nvmpi_enc_jpeg_fd']
MMAPI_CLASSES = ['NvBuffer', 'NvElement', 'NvElementProfiler', 'NvLogging', 'NvV4l2Element', 'NvVideoDecoder']
MMAPI_DROPPED = ['NvVideoEncoder', 'NvJpegDecoder', 'NvJpegEncoder', 'NvBufSurface']
# NVIDIA's NvBufSurface.cpp is LicenseRef-NvidiaProprietary.  libnvmpi needs only NvBufSurf::NvDestroy(int) from it
# (scripts/public_edition/nvmpi_interface.py); the project's own nr_nvbufsurf_destroy.cpp defines that function
# (docs/provenance/nvmpi-bufsurface.md).
CLEANROOM = ['nr_nvbufsurf_destroy.cpp']
# R36.4.4 NvV4l2ElementPlane.cpp -> jetson-nvmpi's vendored copy (pthread_join(0) is undefined behaviour; glibc >= 2.34
# faults on it when a plane is torn down without its DQ thread)
PLANE_GUARD = [
    ('    pthread_join(dq_thread, NULL);\n    dq_thread = 0;\n',
     '    if (dq_thread)\n    {\n        pthread_join(dq_thread, NULL);\n        dq_thread = 0;\n    }\n'),
    ('    pthread_mutex_unlock(&plane_lock);\n\n    if (ret == 0)\n',
     '    pthread_mutex_unlock(&plane_lock);\n\n    if (ret == 0 && dq_thread)\n'),
]
GUARD_DECL = ('extern "C" int jnr_stdout_guard_begin(void);   /* jnr_nvmpi_stdout_guard.cpp */\n'
              'extern "C" void jnr_stdout_guard_end(int saved);\n')
QUERY_EDITS = [
    ('#include "NvJpegDecoder.h"\n#include "NvJpegEncoder.h"\n', ''),
    ('static int build_support(nvCodingType type, int is_encoder, nvPixFormat pix)\n{\n',
     'static int build_support(nvCodingType type, int is_encoder, nvPixFormat pix)\n{\n'
     '\t/* Nano Reborn: decode-only build (no R36 NVENC / NVJPG on T210) */\n'
     '\tif (is_encoder || type == NV_VIDEO_CodingMJPEG)\n\t\treturn NVMPI_CODEC_UNSUPPORTED_BUILD;\n'),
    ('static int probe_jpeg(int is_encoder)\n{\n',
     'static int probe_jpeg(int is_encoder)\n{\n\t(void)is_encoder;\n\treturn NVMPI_CODEC_UNSUPPORTED_BUILD;\n#if 0\n'),
    ('\treturn NVMPI_CODEC_SUPPORTED;\n}\n\nextern "C" int nvmpi_query_codec',
     '\treturn NVMPI_CODEC_SUPPORTED;\n#endif\n}\n\nextern "C" int nvmpi_query_codec'),
] + [  # what this device open prints goes to stderr (jnr_nvmpi_stdout_guard.cpp)
    ('#include <mutex>\n', '#include <mutex>\n\n' + GUARD_DECL),
    ('\tfd = v4l2_open(node, O_RDWR);\n',
     '\t{\n\t\tint jnr_g = jnr_stdout_guard_begin();\n\t\tfd = v4l2_open(node, O_RDWR);\n'
     '\t\tjnr_stdout_guard_end(jnr_g);\n\t}\n'),
]
DEC_INIT_EDITS = [  # the same for the decoder's device open
    ('#include "nvmpi_timing.h"\n', '#include "nvmpi_timing.h"\n\n' + GUARD_DECL),
    ('\t\tctx->dec = NvVideoDecoder::createVideoDecoder("dec0");\n',
     '\t\t{\n\t\t\tint jnr_g = jnr_stdout_guard_begin();\n'
     '\t\t\tctx->dec = NvVideoDecoder::createVideoDecoder("dec0");\n\t\t\tjnr_stdout_guard_end(jnr_g);\n\t\t}\n'),
]
# jnrhwenc registration in the patched FFmpeg tree
SHIM_EDITS = {
    'libavcodec/allcodecs.c': [('extern const FFCodec ff_hevc_nvmpi_encoder;\n',
                                'extern const FFCodec ff_hevc_nvmpi_encoder;\nextern const FFCodec ff_h264_jnrhwenc_encoder;\n'
                                'extern const FFCodec ff_hevc_jnrhwenc_encoder;\n')],
    'libavcodec/Makefile': [('OBJS-$(CONFIG_H264_NVMPI_DECODER)',
                             'OBJS-$(CONFIG_H264_JNRHWENC_ENCODER)   += jnrhwenc.o\n'
                             'OBJS-$(CONFIG_HEVC_JNRHWENC_ENCODER)   += jnrhwenc.o\nOBJS-$(CONFIG_H264_NVMPI_DECODER)')],
    'configure': [('h264_nvmpi_decoder_deps="nvmpi"\n',
                   'h264_nvmpi_decoder_deps="nvmpi"\nh264_jnrhwenc_encoder_select="h264_parser"\n'
                   'hevc_jnrhwenc_encoder_select="hevc_parser"\n')],
}
NVMPI_DECODERS = ['h264_nvmpi', 'hevc_nvmpi', 'mpeg2_nvmpi', 'mpeg4_nvmpi', 'vp8_nvmpi', 'vp9_nvmpi']
ABSENT = ['h264_nvmpi', 'hevc_nvmpi', 'mjpeg_nvmpi']        # as encoders
ABSENT_DECODERS = ['mjpeg_nvmpi', 'av1_nvmpi']
JNR_ENCODERS = ['h264_jnrhwenc', 'hevc_jnrhwenc']
# the testdata clip each decoder runs on (on the Nano: frame MD5 against TESTDATA.json)
DECODE_CLIPS = {'h264_nvmpi': 'h264', 'hevc_nvmpi': 'h265', 'mpeg2_nvmpi': 'mpeg2', 'mpeg4_nvmpi': 'mpeg4',
                'vp8_nvmpi': 'vp8', 'vp9_nvmpi': 'vp9'}
FORBIDDEN_SYMBOL = re.compile(r'NvVideoEncoder|NvJPEGEncoder|NvJPEGDecoder|jpeg_|nvmpi_enc_')
FORBIDDEN_NEEDED = re.compile(r'^lib(nvjpeg|jpeg|cuda|cudart|nvidia-encode|nvcuvid|x264|x265|xvidcore|postproc)\.so')
SRC_DIR = EX / 'src/ffmpeg'
PATCH_DIR = SRC_DIR / 'patches'
GUARD_SRC = 'jnr_nvmpi_stdout_guard.cpp'


def tc_env(extra=None):
    e = {'PATH': f'{TC}/usr/bin:/usr/bin:/bin', 'LD_LIBRARY_PATH': str(TC / 'usr/lib/x86_64-linux-gnu'), 'LANG': 'C'}
    e.update(extra or {})
    return e


def edit(text, edits, what):
    for old, new in edits:
        if text.count(old) != 1:
            raise SystemExit(f'{what}: anchor occurs {text.count(old)} times: {old[:60]!r}')
        text = text.replace(old, new)
    return text


def exact_patches(patches, cwd):
    """patch -p1 --fuzz=0 in order; a sha256 other than the pin, a nonzero rc, an offset, fuzz or reject is a failure.
    Returns (ok, records); stops at the first failure."""
    recs = []
    for name, pin in patches:
        pf = PATCH_DIR / name
        got = sha(pf)
        r = run(['patch', '-p1', '--forward', '--batch', '--fuzz=0', '--no-backup-if-mismatch', '-i', pf], cwd=cwd) \
            if got == pin else {'exit_code': None, 'stdout': '', 'stderr': 'sha256 != pin'}
        out = r['stdout'] + r['stderr']
        bad = got != pin or r['exit_code'] != 0 or 'offset' in out.lower() or 'fuzz' in out.lower() or '.rej' in out
        recs.append({'patch': name, 'sha256': got, 'pin': pin, 'bytes': pf.stat().st_size,
                     'hunks': sum(1 for l in pf.read_text().splitlines() if l.startswith('@@ ')), 'rc': r['exit_code'],
                     'exact': not bad, 'tail': out[-1200:] if bad else ''})
        if bad:
            return False, recs
    return True, recs


def git_src(name):
    g = GIT[name]
    d = git_source.checkout(SRC / 'ffmpeg-nvmpi' / f'{name}-{g["commit"]}', g['repo'], g['commit'], g['tree'],
                            g['files_sha256'])
    return d, dict(g, verified=GIT_CHECKS)


def ffmpeg_src(work):
    dl = SRC / 'dl-ffmpeg'
    arc = fetch(FFMPEG['url'], dl / FFMPEG['file'], FFMPEG['sha256'], FFMPEG['size'])
    asc = fetch(FFMPEG['sig'], dl / (FFMPEG['file'] + '.asc'))
    key = fetch(FFMPEG['key'], dl / 'ffmpeg-devel.asc', FFMPEG['key_sha256'])
    home = work / 'gnupg'
    shutil.rmtree(home, ignore_errors=True)
    home.mkdir(mode=0o700)
    g = ['gpg', '--homedir', home, '--batch', '--no-autostart']
    run(g + ['--import', key], check=True)
    v = run(g + ['--status-fd', '1', '--verify', asc, arc])
    m = re.search(r'^\[GNUPG:\] VALIDSIG (\S+)', v['stdout'], re.M)
    if v['exit_code'] or not m or m.group(1) != FFMPEG['fingerprint']:
        raise SystemExit(f'ffmpeg signature: rc={v["exit_code"]} {v["stdout"][-600:]}')
    shutil.rmtree(home, ignore_errors=True)
    sd = work / 'src'
    sd.mkdir(parents=True, exist_ok=True)
    with tarfile.open(arc) as t:
        t.extractall(sd, filter='data')
    return sd / FFMPEG['dir'], {k: FFMPEG[k] for k in ('url', 'sha256', 'size', 'version', 'license', 'fingerprint',
                                                     'key', 'key_sha256')} | {'asc_sha256': sha(asc), 'gpg_validsig': m.group(1)}


def guarded_plane(mmapi, nvmpi, work):
    """NVIDIA's R36 NvV4l2ElementPlane.cpp with the pthread_join guards; must equal jetson-nvmpi's vendored copy."""
    orig = mmapi / 'samples/common/classes/NvV4l2ElementPlane.cpp'
    txt = edit(orig.read_text(), PLANE_GUARD, 'NvV4l2ElementPlane.cpp')
    vend = (nvmpi / 'vendor/mmapi/NvV4l2ElementPlane.cpp').read_text().replace('\r\n', '\n')
    d = work / 'mmapi-guard'
    d.mkdir(parents=True, exist_ok=True)
    out = d / 'NvV4l2ElementPlane.cpp'
    out.write_text(txt)
    rec = {'nvidia_r36_sha256': sha(orig), 'guarded_sha256': sha(out), 'equals_jetson_nvmpi_vendored': txt == vend,
           'jetson_nvmpi_vendored_sha256': sha(nvmpi / 'vendor/mmapi/NvV4l2ElementPlane.cpp'), 'edits': len(PLANE_GUARD)}
    if not rec['equals_jetson_nvmpi_vendored']:
        raise SystemExit(f'guarded R36 NvV4l2ElementPlane.cpp != jetson-nvmpi vendored copy: {rec}')
    return out, rec


def link_dir(work):
    d = work / 'r36-link'
    shutil.rmtree(d, ignore_errors=True)
    d.mkdir(parents=True)
    links = {'libnvv4l2.so': H5 / 'lib/libnvv4l2.so', 'libnvbufsurface.so': H5 / 'lib/libnvbufsurface.so.1.0.0',
             'libnvbufsurftransform.so': H5 / 'lib/libnvbufsurftransform.so.1.0.0'}
    rec = {}
    for n, t in links.items():
        (d / n).symlink_to(t.resolve())
        rec[n] = {'target': t.name, 'sha256': sha(t)}
    return d, rec


def build_nvmpi(work, sysroot, mmapi, nvmpi_src, patches=NVMPI_PATCHES):
    src = work / 'nvmpi-src'
    shutil.rmtree(src, ignore_errors=True)
    shutil.copytree(nvmpi_src / 'src', src / 'src')
    shutil.copytree(nvmpi_src / 'include', src / 'include')
    pok, precs = exact_patches(patches, src)       # before the query / dec_init edits
    if not pok:
        return None, {'patches': precs, 'failed': 'nvmpi patch not exact'}
    q = src / 'src/nvmpi_query.cpp'
    q.write_text(edit(q.read_text(), QUERY_EDITS, 'nvmpi_query.cpp'))
    di = src / 'src/nvmpi_dec_init.cpp'
    di.write_text(edit(di.read_text(), DEC_INIT_EDITS, 'nvmpi_dec_init.cpp'))
    plane, prec = guarded_plane(mmapi, nvmpi_src, work)
    ld, lrec = link_dir(work)
    cls = mmapi / 'samples/common/classes'
    srcs = ([src / 'src' / f'{n}.cpp' for n in NVMPI_DEC_SRC] + [cls / f'{n}.cpp' for n in MMAPI_CLASSES] + [plane]
            + [SRC_DIR / 'jnr_nvmpi_refuse.cpp', SRC_DIR / GUARD_SRC] + [SRC_DIR / n for n in CLEANROOM])
    cxx = TC / 'usr/bin/aarch64-linux-gnu-g++'
    flags = [f'--sysroot={sysroot}', '-std=c++11', '-O2', '-mcpu=cortex-a57', '-fPIC', '-Wall', '-Wextra', '-Wno-unused-value',
             '-Wno-missing-field-initializers', '-Wno-unused-parameter', '-DWITH_NVUTILS', '-DNVMPI_HAVE_AV1_ENC=0',
             f'-ffile-prefix-map={work}=/nvmpi-build', f'-ffile-prefix-map={mmapi}=/usr/src/jetson_multimedia_api',
             f'-ffile-prefix-map={SRC_DIR}=/jnr-src']
    inc = [src / 'include', src / 'src', mmapi / 'include']
    sites = guarded_sites(src / 'src')
    if not sites or not all(sites.values()):
        return None, {'stdout_guard_sites': sites, 'failed': 'unguarded decoder device open'}
    objd = work / 'nvmpi-obj'
    objd.mkdir(exist_ok=True)
    objs, logs = [], {}
    for s in srcs:
        o = objd / (s.stem + '.o')
        r = run([cxx, *flags, *[f'-I{i}' for i in inc], '-c', s, '-o', o], env=tc_env(), timeout=900)
        logs[s.name] = {'rc': r['exit_code'], 'warnings': len(re.findall(r'warning:', r['stderr'])),
                        'tail': (r['stdout'] + r['stderr'])[-1500:] if r['exit_code'] else ''}
        if r['exit_code']:
            return None, {'compile': logs, 'failed': s.name}
        objs.append(o)
    lib = work / 'nvmpi-out' / f'libnvmpi.so.{NVMPI_VERSION}'
    lib.parent.mkdir(exist_ok=True)
    r = run([cxx, f'--sysroot={sysroot}', f'-L{sysroot}/usr/lib/aarch64-linux-gnu', '-shared', '-Wl,-soname,libnvmpi.so.1', '-Wl,--no-undefined', '-Wl,--build-id=none',
             f'-Wl,-rpath,{R36_RUNPATH}', '-Wl,--enable-new-dtags', f'-Wl,-rpath-link,{H5 / "lib"}', '-o', lib, *objs,
             f'-L{ld}', '-lnvv4l2', '-lnvbufsurface', '-lnvbufsurftransform', '-lpthread'], env=tc_env(), timeout=900)
    rec = {'patches': precs, 'sources': {s.name: sha(s) for s in srcs}, 'dropped_upstream': NVMPI_DROPPED,
           'dropped_mmapi': MMAPI_DROPPED, 'query_edits': len(QUERY_EDITS), 'patched_query_sha256': sha(q),
           'dec_init_edits': len(DEC_INIT_EDITS), 'patched_dec_init_sha256': sha(di),
           'stdout_guard': {'source': GUARD_SRC, 'sha256': sha(SRC_DIR / GUARD_SRC), 'sites': sites},
           'plane_guard': prec, 'link_inputs': lrec,
           'flags': [str(f) for f in flags if not str(f).startswith('--sysroot')], 'compile': logs,
           'link_rc': r['exit_code'], 'link_tail': (r['stdout'] + r['stderr'])[-2000:]}
    if r['exit_code']:
        return None, rec
    # public header for FFmpeg-independent users of the decoder API
    return lib, rec


BANNER = b'Opening in BLOCKING MODE \n'   # what opening the R36 decoder device prints (26 bytes)
GUARD_TEST_SRC = 'jnr_stdout_guard_test.cpp'


def guard_selftest(work):
    """Run the stdout guard on the build host (x86-64 g++) against a fake device open; see jnr_stdout_guard_test.cpp"""
    import subprocess
    d = Path(work) / 'stdout-guard-test'
    shutil.rmtree(d, ignore_errors=True)
    d.mkdir(parents=True)
    exe = d / 'guard-test'
    c = subprocess.run(['g++', '-O2', '-Wall', '-Wextra', '-Werror', '-pthread', '-o', exe, SRC_DIR / GUARD_TEST_SRC,
                        SRC_DIR / GUARD_SRC], capture_output=True, text=True, timeout=300)
    rec = {'class': 'build host', 'compile_rc': c.returncode, 'compile_tail': (c.stdout + c.stderr)[-1500:],
           'sources': {n: sha(SRC_DIR / n) for n in (GUARD_SRC, GUARD_TEST_SRC)}, 'cases': {}}
    if c.returncode:
        rec['ok'] = False
        return rec

    def go(mode, stdout):
        r = subprocess.run([exe, mode], stdout=stdout, stderr=subprocess.PIPE, timeout=60)
        return r.returncode, r.stdout, r.stderr

    want = b'PRE|DUP|T2|POST|'
    rc, out, err = go('guarded', subprocess.PIPE)
    rec['cases']['pipe'] = {'rc': rc, 'stdout': out.decode(errors='replace'), 'banner_on_stderr': BANNER in err,
                            'flags': err.decode(errors='replace').split()[-2:],
                            'ok': rc == 0 and out == want and BANNER in err and b'FD1_RESTORED=1 ERRNO_KEPT=1' in err}
    f = d / 'file-out'
    with open(f, 'wb') as fh:
        rc, _, err = go('guarded', fh)
    out = f.read_bytes()
    rec['cases']['file'] = {'rc': rc, 'stdout': out.decode(errors='replace'),
                            'ok': rc == 0 and out == want and BANNER in err and b'FD1_RESTORED=1 ERRNO_KEPT=1' in err}
    rc, out, err = go('unguarded', subprocess.PIPE)
    rec['cases']['control_unguarded'] = {'rc': rc, 'stdout': out.decode(errors='replace'),
                                         'ok': rc == 0 and BANNER in out and BANNER not in err}
    rc, out, err = go('closed', subprocess.PIPE)
    rec['cases']['fd1_closed'] = {'rc': rc, 'ok': rc == 0 and out == b'' and b'OCCUPIED=1 CLOSED_AGAIN=1' in err}
    rc, out, err = go('nested', subprocess.PIPE)
    rec['cases']['nested'] = {'rc': rc, 'ok': rc == 0 and out == b'NESTED|' and BANNER in err and b'FD1_RESTORED=1' in err}
    rec['ok'] = all(v['ok'] for v in rec['cases'].values())
    shutil.rmtree(d, ignore_errors=True)
    return rec


def guarded_sites(src_dir):
    """every decoder device open in the compiled libnvmpi sources sits inside a guard (checked on the patched copy)"""
    sites = re.compile(r'\bv4l2_open\s*\(|createVideoDecoder\s*\(|createVideoEncoder\s*\(|v4l2_fd_open\s*\(')
    res = {}
    for n in NVMPI_DEC_SRC:
        lines = (Path(src_dir) / f'{n}.cpp').read_text().splitlines()
        for i, l in enumerate(lines):
            if sites.search(l) and not l.lstrip().startswith(('*', '/*', '//')):
                res[f'{n}.cpp:{i + 1}'] = (i > 0 and 'jnr_stdout_guard_begin()' in lines[i - 1]
                                           and i + 1 < len(lines) and 'jnr_stdout_guard_end(jnr_g)' in lines[i + 1])
    return res


def wrappers(work, sysroot):
    w = work / 'bin'
    w.mkdir(parents=True, exist_ok=True)
    extra = f'-ffile-prefix-map={work}=/ffmpeg-build -Wl,--build-id=none'
    # on PATH under build-independent names: FFmpeg records its configure line in every library
    # (av*_configuration()), so no build path may appear in it
    for name, real in (('jnr-aarch64-cc', 'aarch64-linux-gnu-gcc'), ('jnr-aarch64-cxx', 'aarch64-linux-gnu-g++')):
        p = w / name
        p.write_text('#!/bin/sh\n# generated by scripts/nano_reborn_sdk/ffmpeg.py: the cross compiler against the Noble sysroot\n'
                     f'LD_LIBRARY_PATH="{TC}/usr/lib/x86_64-linux-gnu"; export LD_LIBRARY_PATH\n'
                     f'exec "{TC}/usr/bin/{real}" --sysroot="{sysroot}" -L"{sysroot}/usr/lib/aarch64-linux-gnu" {extra} "$@"\n')
        p.chmod(0o755)
    return w


def configure_args(w, sysroot):
    return [f'--prefix={PREFIX}', '--enable-cross-compile', '--arch=aarch64', '--cpu=cortex-a57', '--target-os=linux',
            '--cross-prefix=aarch64-linux-gnu-', '--cc=jnr-aarch64-cc', '--cxx=jnr-aarch64-cxx', '--pkg-config=pkg-config',
            '--enable-shared', '--disable-static', '--disable-doc', '--disable-debug', '--disable-autodetect',
            '--enable-pthreads', '--enable-zlib', '--enable-libdrm', *[f'--enable-{n}' for n in LIBRARIES], '--enable-nvmpi',
            '--disable-encoder=h264_nvmpi,hevc_nvmpi,mjpeg_nvmpi', '--disable-decoder=mjpeg_nvmpi,av1_nvmpi',
            '--extra-version=jnr1', f'--extra-ldflags=-Wl,-rpath,{PREFIX}/lib -Wl,--enable-new-dtags']


def readelf(p):
    e = tc_env()
    d = run([TC / 'usr/bin/aarch64-linux-gnu-readelf', '-d', '-W', p], env=e)['stdout']
    syms = run([TC / 'usr/bin/aarch64-linux-gnu-nm', '-D', '--defined-only', p], env=e)['stdout']
    und = run([TC / 'usr/bin/aarch64-linux-gnu-nm', '-D', '--undefined-only', p], env=e)['stdout']
    return {'sha256': sha(p), 'bytes': p.stat().st_size,
            'needed': re.findall(r'\(NEEDED\)\s+Shared library: \[(.+?)\]', d),
            'rpath': re.findall(r'\((RPATH|RUNPATH)\)\s+Library r\w*path: \[(.+?)\]', d),
            'soname': (re.findall(r'\(SONAME\)\s+Library soname: \[(.+?)\]', d) or [None])[0],
            'defined': sorted(set(l.split()[-1] for l in syms.splitlines() if l.strip())),
            'undefined': sorted(set(l.split()[-1] for l in und.splitlines() if l.strip()))}


def elf_audit(dest):
    res = {}
    for p in sorted(dest.rglob('*')):
        if p.is_file() and not p.is_symlink() and p.read_bytes()[:4] == b'\x7fELF':
            i = readelf(p)
            res[p.relative_to(dest).as_posix()] = {k: i[k] for k in ('sha256', 'bytes', 'needed', 'rpath', 'soname')} | {
                'forbidden_defined': [s for s in i['defined'] if FORBIDDEN_SYMBOL.search(s) and 'nvmpi' in p.name
                                      and not s.startswith(('nvmpi_create_jpeg', 'nvmpi_jpeg_', 'nvmpi_create_encoder',
                                                            'nvmpi_encoder_'))],
                'forbidden_undefined': [s for s in i['undefined'] if FORBIDDEN_SYMBOL.search(s)],
                'nvmpi_exports': [s for s in i['defined'] if s.startswith('nvmpi_')] if 'nvmpi' in p.name else None}
    return res


FAKE = '''#!/bin/sh
# stand-in for /usr/local/bin/jnr-hwenc on the build host (ffmpeg.py): same command line and stream contract, libx264/libx265
echo "$@" >> "{log}"
codec= w= h= fps= fmt= br=4000000 gop=30
while [ $# -gt 0 ]; do
  case "$1" in
    --codec) codec=$2;; --width) w=$2;; --height) h=$2;; --fps) fps=$2;; --format) fmt=$2;;
    --bitrate) br=$2;; --iframeinterval) gop=$2;; *) echo "jnr-hwenc(fake): bad argument $1" >&2; exit 64;;
  esac
  shift 2
done
[ "{mode}" = refuse ] && {{ echo "jnr-hwenc(fake): refused" >&2; exit 65; }}
case "$fmt" in i420) pf=yuv420p;; nv12) pf=nv12;; *) exit 64;; esac
LD_LIBRARY_PATH="{ldp}"; export LD_LIBRARY_PATH
case "$codec" in
  h264) exec "{ff}" -hide_banner -loglevel error -nostdin -f rawvideo -pix_fmt $pf -s ${{w}}x${{h}} -r $fps -i - \\
          -c:v libx264 -bf 0 -g $gop -b:v $br -x264-params repeat-headers=1:threads=1 -f h264 - ;;
  h265) exec "{ff}" -hide_banner -loglevel error -nostdin -f rawvideo -pix_fmt $pf -s ${{w}}x${{h}} -r $fps -i - \\
          -c:v libx265 -g $gop -b:v $br -x265-params repeat-headers=1:bframes=0:pools=none:frame-threads=1:log-level=error -f hevc - ;;
esac
exit 64
'''


def psnr(a, b):
    """PSNR (dB) of two equal-size 8-bit buffers, frame order as stored (no timestamp matching)"""
    if len(a) != len(b) or not a:
        return None
    m = sum(n * (x - y) ** 2 for (x, y), n in collections.Counter(zip(a, b)).items()) / len(a)
    return 99.0 if m == 0 else round(10 * math.log10(255.0 ** 2 / m), 3)


def qemu_ff(inst, sysroot, args, cwd, timeout=600):
    lp = ':'.join(str(x) for x in [inst / 'lib', H5 / 'lib', sysroot / 'usr/lib/aarch64-linux-gnu',
                                   BASE_ROOT / 'usr/lib/aarch64-linux-gnu'])
    r = run([QEMU, '-L', BASE_ROOT, BASE_ROOT / 'usr/lib/ld-linux-aarch64.so.1', '--library-path', lp,
             inst / 'bin/ffmpeg', '-hide_banner', '-nostdin', *args], cwd=cwd,
            env={'PATH': '/usr/bin:/bin', 'LANG': 'C', 'QEMU_CPU': 'cortex-a57'}, timeout=timeout)
    return r


def names(listing):
    return set(m.group(1) for m in re.finditer(r'^ [A-Z.]{6} (\S+)', listing, re.M))


def qemu_checks(inst, sysroot, work):
    q = work / 'qemu'
    shutil.rmtree(q, ignore_errors=True)
    q.mkdir()
    res = {}
    dec = qemu_ff(inst, sysroot, ['-decoders'], q)
    enc = qemu_ff(inst, sysroot, ['-encoders'], q)
    d, e = names(dec['stdout']), names(enc['stdout'])
    res['lists'] = {'decoders_rc': dec['exit_code'], 'encoders_rc': enc['exit_code'],
                    'nvmpi_decoders': sorted(x for x in d if x.endswith('_nvmpi')),
                    'nvmpi_encoders': sorted(x for x in e if x.endswith('_nvmpi')),
                    'jnrhwenc_encoders': sorted(x for x in e if x.endswith('_jnrhwenc')),
                    'ok': dec['exit_code'] == 0 and enc['exit_code'] == 0 and set(NVMPI_DECODERS) <= d
                    and not (set(ABSENT_DECODERS) & d) and not [x for x in e if x.endswith('_nvmpi')]
                    and set(JNR_ENCODERS) <= e and LIBRARY_CODECS[0] <= d and LIBRARY_CODECS[1] <= e}
    lic = qemu_ff(inst, sysroot, ['-L'], q)
    res['licence'] = {'rc': lic['exit_code'], 'text': lic['stdout'][-900:],
                      'ok': lic['exit_code'] == 0 and LICENCE_LINE in ' '.join(lic['stdout'].split())}
    ver = qemu_ff(inst, sysroot, ['-version'], q)
    res['version'] = {'rc': ver['exit_code'], 'first': (ver['stdout'].splitlines() or [''])[0],
                      'configuration': (re.findall(r'^configuration: (.*)$', ver['stdout'], re.M) or [''])[0]}
    # test vectors (host ffmpeg 6.1.1, testsrc2), raw input for the encoders
    hff, henv, hver = T.ffmpeg()
    td = q / 'testdata'
    T.main([td])
    # nvmpi decode on the host: libnvmpi.so.1 must load and the decoder must reach the (absent) device
    res['decode'] = {}
    for dname, clip in DECODE_CLIPS.items():
        fn = T.CLIPS[clip][0]
        r = qemu_ff(inst, sysroot, ['-loglevel', 'verbose', '-c:v', dname, '-i', td / fn, '-frames:v', '2', '-f', 'null', '-'], q)
        txt = r['stdout'] + r['stderr']
        res['decode'][dname] = {'rc': r['exit_code'], 'tail': txt[-1500:],
                                'libnvmpi_loaded': 'Failed to load libnvmpi' not in txt and 'cannot open shared object' not in txt
                                and 'undefined symbol' not in txt}
    # encode through the fake jnr-hwenc
    log = q / 'fake-args.log'
    ldp = henv['LD_LIBRARY_PATH']
    fakes = {}
    for mode in ('encode', 'refuse'):
        p = q / f'fake-jnr-hwenc-{mode}'
        p.write_text(FAKE.format(log=log, mode=mode, ldp=ldp, ff=hff))
        p.chmod(0o755)
        fakes[mode] = p
    raw = td / 'source-352x288.i420'
    nv12 = q / 'source-352x288.nv12'
    run([hff, '-hide_banner', '-loglevel', 'error', '-y', '-f', 'rawvideo', '-pix_fmt', 'yuv420p', '-s', '352x288', '-i', raw,
         '-f', 'rawvideo', '-pix_fmt', 'nv12', nv12], env=henv, check=True)
    cases = {  # name -> (encoder, input pix_fmt, input file, output, fake)
        'h264_es': ('h264_jnrhwenc', 'yuv420p', raw, 'out-h264.h264', 'encode'),
        'h264_mp4': ('h264_jnrhwenc', 'yuv420p', raw, 'out-h264.mp4', 'encode'),
        'h264_nv12_mkv': ('h264_jnrhwenc', 'nv12', nv12, 'out-h264-nv12.mkv', 'encode'),
        'hevc_es': ('hevc_jnrhwenc', 'yuv420p', raw, 'out-hevc.hevc', 'encode'),
        'hevc_mp4': ('hevc_jnrhwenc', 'yuv420p', raw, 'out-hevc.mp4', 'encode'),
        'refused': ('h264_jnrhwenc', 'yuv420p', raw, 'out-refused.h264', 'refuse'),
    }
    res['encode'] = {}
    for name, (enc_, pf, inp, outn, mode) in cases.items():
        log.write_text('')
        r = qemu_ff(inst, sysroot, ['-y', '-f', 'rawvideo', '-pix_fmt', pf, '-s', '352x288', '-r', '30', '-i', inp,
                                    '-c:v', enc_, '-jnr_hwenc', fakes[mode], '-g', '15', '-b:v', '2000000', q / outn], q)
        e = {'rc': r['exit_code'], 'tail': (r['stdout'] + r['stderr'])[-1500:], 'fake_args': log.read_text().strip()}
        if mode == 'refuse':
            e['ok'] = r['exit_code'] != 0 and 'exited with status 65' in e['tail']
        else:
            pr = run([hff.parent / 'ffprobe', '-v', 'error', '-count_frames', '-count_packets', '-select_streams', 'v:0',
                      '-show_entries', 'stream=codec_name,width,height,nb_read_frames,nb_read_packets,extradata_size',
                      '-show_data_hash', 'sha256', '-of', 'default=nw=1', q / outn], env=henv) if (q / outn).exists() else None
            e['probe'] = pr['stdout'] if pr else None
            kv = dict(l.split('=', 1) for l in (pr['stdout'] if pr else '').splitlines() if '=' in l)
            e['frames'] = int(kv.get('nb_read_frames', 0) or 0)
            want_codec = 'h264' if enc_.startswith('h264') else 'hevc'
            dec = q / (outn + '.i420')
            run([hff, '-hide_banner', '-loglevel', 'error', '-nostdin', '-y', '-i', q / outn, '-f', 'rawvideo',
                 '-pix_fmt', 'yuv420p', dec], env=henv)
            e['psnr_avg'] = psnr(dec.read_bytes(), raw.read_bytes()) if dec.exists() else None
            dec.unlink(missing_ok=True)
            e['ok'] = (r['exit_code'] == 0 and kv.get('codec_name') == want_codec and e['frames'] == T.FRAMES
                       and kv.get('width') == '352' and (not outn.endswith(('.mp4', '.mkv')) or int(kv.get('extradata_size', 0) or 0) > 0)
                       and e['psnr_avg'] is not None and e['psnr_avg'] > 30
                       and f'--format {"nv12" if pf == "nv12" else "i420"}' in e['fake_args'])
        res['encode'][name] = e
    res['host_ffmpeg'] = hver
    res['testdata'] = {'clips': {k: v['sha256'] for k, v in load_json(td / 'TESTDATA.json')['clips'].items()}}
    shutil.rmtree(td, ignore_errors=True)
    for p in q.glob('*.i420'):
        p.unlink()
    nv12.unlink(missing_ok=True)
    return res


def host_home():
    """the build host's home directory prefix (bytes, trailing slash); never written into a record"""
    return (str(Path.home()).rstrip('/') + '/').encode()


def pc_target(data, sysroot):
    """The installed form of an FFmpeg .pc file.  The sysroot prefix is cut from every -L / -I argument, so
    -L<sysroot>/usr/lib/aarch64-linux-gnu becomes -L/usr/lib/aarch64-linux-gnu, the image's directory.  Nothing else
    changes, so the result does not depend on where the sysroot was.  A sysroot path left anywhere else is an error."""
    s = str(sysroot).rstrip('/').encode()
    if not s.startswith(b'/') or len(s) < 2:
        raise ValueError('sysroot must be an absolute path')
    out = data
    for flag in (b'-L', b'-I'):
        out = out.replace(flag + s + b'/', flag + b'/')
    if s in out:
        raise ValueError('sysroot path outside a -L/-I argument')
    return out


def build(out):
    work = out / 'ffmpeg'
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)
    sysroot, pkgs = NS.build(out / 'sysroot', SYSROOT_REQUEST)
    rec = {'class': 'cross-build on the build host + QEMU (no device)', 'prefix': PREFIX, 'sysroot_packages': pkgs}
    x36, m36 = S.jetson_deb('mmapi-r36')
    mmapi = x36 / 'tree/usr/src/jetson_multimedia_api'
    rec['mmapi'] = {k: m36.get(k) for k in ('package', 'version', 'sha256', 'url')}
    jf, rec['jetson_ffmpeg'] = git_src('jetson-ffmpeg')
    jn, rec['jetson_nvmpi'] = git_src('jetson-nvmpi')
    rec['stdout_guard_selftest'] = guard_selftest(work)
    lib, rec['libnvmpi'] = build_nvmpi(work, sysroot, mmapi, jn)
    if lib is None:
        return rec
    src, rec['ffmpeg'] = ffmpeg_src(work)
    p = run(['patch', '-p1', '--forward', '--batch', '-i', jf / FF_PATCH], cwd=src)
    rec['nvmpi_patch'] = {'file': FF_PATCH, 'sha256': sha(jf / FF_PATCH), 'rc': p['exit_code'],
                          'fuzz_or_offset': bool(re.search(r'fuzz|offset', p['stdout'], re.I))}
    if p['exit_code']:
        rec['nvmpi_patch']['tail'] = p['stdout'][-2000:]
        return rec
    shutil.copy(SRC_DIR / 'jnrhwenc.c', src / 'libavcodec/jnrhwenc.c')
    for f, eds in SHIM_EDITS.items():
        (src / f).write_text(edit((src / f).read_text(), eds, f))
    rec['jnrhwenc'] = {'source_sha256': sha(SRC_DIR / 'jnrhwenc.c'), 'registration_edits': {f: len(e) for f, e in SHIM_EDITS.items()}}
    dec = src / 'libavcodec/nvmpi_dec.c'
    before = sha(dec)
    aok, arecs = exact_patches(AVCODEC_PATCHES, src)    # after the jnrhwenc edits
    rec['avcodec_patches'] = {'patches': arecs, 'ok': aok, 'nvmpi_dec_c_sha256_before': before, 'nvmpi_dec_c_sha256': sha(dec)}
    if not aok:
        return rec
    w = wrappers(work, sysroot)
    pc = f'{sysroot}/usr/lib/aarch64-linux-gnu/pkgconfig:{sysroot}/usr/share/pkgconfig'
    env = tc_env({'PATH': f'{w}:{TC}/usr/bin:/usr/bin:/bin', 'PKG_CONFIG_LIBDIR': pc, 'PKG_CONFIG_SYSROOT_DIR': str(sysroot), 'PKG_CONFIG_PATH': '',
                  'SOURCE_DATE_EPOCH': '1760313600', 'TMPDIR': str(work / 'tmp'), 'HOME': str(work / 'home')})
    (work / 'tmp').mkdir()
    (work / 'home').mkdir()
    bld = work / 'build'
    bld.mkdir()
    args = configure_args(w, sysroot)
    cfg = run([src / 'configure', *args], cwd=bld, env=env, timeout=1800)
    (work / 'configure.log').write_text(cfg['stdout'] + cfg['stderr'])
    rec['configure'] = {'args': [a.replace(str(work), '<work>').replace(str(TC), '<tc>') for a in args], 'rc': cfg['exit_code']}
    if cfg['exit_code']:
        rec['configure']['tail'] = (cfg['stdout'] + cfg['stderr'])[-3000:] + (bld / 'ffbuild/config.log').read_text()[-3000:] \
            if (bld / 'ffbuild/config.log').exists() else ''
        return rec
    b = run(['make', '-j' + jobs(10), 'V=0'], cwd=bld, env=env, timeout=4 * 3600)
    (work / 'build.log').write_text(b['stdout'][-200000:] + b['stderr'][-200000:])
    rec['build_rc'] = b['exit_code']
    rec['build_warnings_jnrhwenc'] = [l for l in b['stderr'].splitlines() if 'jnrhwenc.c' in l][:40]
    if b['exit_code']:
        rec['build_tail'] = b['stderr'][-4000:]
        return rec
    dest = work / 'install'
    i = run(['make', 'install', f'DESTDIR={dest}'], cwd=bld, env=env, timeout=1800)
    rec['install_rc'] = i['exit_code']
    if i['exit_code']:
        rec['install_tail'] = i['stderr'][-3000:]
        return rec
    inst = dest / PREFIX.lstrip('/')
    shutil.rmtree(inst / 'share', ignore_errors=True)         # ffprobe.xsd / examples: not needed on the image
    shutil.copy(lib, inst / 'lib' / lib.name)
    (inst / 'lib/libnvmpi.so.1').symlink_to(lib.name)
    (inst / 'include').mkdir(exist_ok=True)
    shutil.copy(jn / 'include/nvmpi.h', inst / 'include/nvmpi.h')
    lic = inst / 'share/doc/nano-reborn-sdk-kit-ffmpeg'
    lic.mkdir(parents=True)
    for n, f in (('FFmpeg-COPYING.LGPLv2.1', src / 'COPYING.LGPLv2.1'), ('FFmpeg-LICENSE.md', src / 'LICENSE.md'),
                 ('jetson-ffmpeg-LICENSE', jf / 'LICENSE'), ('jetson-nvmpi-LICENSE', jn / 'LICENSE')):
        shutil.copy(f, lic / n)
    rec['pc_sysroot_cut'] = []
    for p in sorted((inst / 'lib/pkgconfig').glob('*.pc')):
        data = p.read_bytes()
        new = pc_target(data, sysroot)
        if new != data:
            p.write_bytes(new)
            rec['pc_sysroot_cut'].append(p.name)
    rec['outside_prefix'] = sorted(p.relative_to(dest).as_posix() for p in dest.rglob('*')
                                   if not p.is_dir() and not p.is_relative_to(inst))
    rec['files'] = {p.relative_to(dest).as_posix(): sha(p) for p in sorted(dest.rglob('*')) if p.is_file() and not p.is_symlink()}
    rec['links'] = {p.relative_to(dest).as_posix(): str(p.readlink()) for p in sorted(dest.rglob('*')) if p.is_symlink()}
    rec['bytes'] = sum(p.stat().st_size for p in dest.rglob('*') if p.is_file() and not p.is_symlink())
    rec['elf'] = elf_audit(dest)
    blobs = [str(work).encode(), str(SRC).encode(), str(TC).encode(), str(sysroot).encode(), host_home()]
    rec['build_path_leaks'] = sorted(f for f in rec['files'] if any(b_ in (dest / f).read_bytes() for b_ in blobs))
    rec['qemu'] = qemu_checks(inst, sysroot, work)
    for d in (bld, work / 'tmp', work / 'src', work / 'nvmpi-obj', work / 'nvmpi-src'):
        shutil.rmtree(d, ignore_errors=True)
    return rec


def ok(rec):
    """pass: installed inside the prefix, no build paths; libnvmpi.so.1 has the R36 RUNPATH, no forbidden NEEDED or
    encoder/JPEG code, its refusal exports present; FFmpeg objects RUNPATH only the prefix lib and never NEED libnvmpi
    (dlopen), NVIDIA's encoder/JPEG/CUDA libraries or a GPL codec library, and the program reports the LGPL; QEMU: the decoder/encoder lists are exactly as configured, every
    nvmpi decoder loads libnvmpi and fails only at the device, both jnrhwenc encoders produce 30 decodable frames (ES and
    containers with extradata) through the fake jnr-hwenc, and a refusing jnr-hwenc fails the encode; the stdout
    guard self-test passes; every NVMPI_PATCHES / AVCODEC_PATCHES entry applied exactly, in order, with its pinned
    sha256."""
    if rec.get('install_rc') != 0 or rec['outside_prefix'] or rec['build_path_leaks']:
        return False
    nvp = (rec.get('libnvmpi') or {}).get('patches') or []
    avp = (rec.get('avcodec_patches') or {}).get('patches') or []
    if [(p['patch'], p['sha256']) for p in nvp if p['exact']] != NVMPI_PATCHES \
            or [(p['patch'], p['sha256']) for p in avp if p['exact']] != AVCODEC_PATCHES:
        return False
    if not (rec.get('stdout_guard_selftest') or {}).get('ok'):
        return False
    nv = rec['elf'].get(f'{PREFIX.lstrip("/")}/lib/libnvmpi.so.{NVMPI_VERSION}')
    if not nv or nv['rpath'] != [('RUNPATH', R36_RUNPATH)] or nv['soname'] != 'libnvmpi.so.1' or nv['forbidden_defined'] \
            or nv['forbidden_undefined'] or 'nvmpi_create_encoder' not in nv['nvmpi_exports'] \
            or 'nvmpi_create_decoder' not in nv['nvmpi_exports']:
        return False
    for k, v in rec['elf'].items():
        if any(FORBIDDEN_NEEDED.match(n) for n in v['needed']):
            return False
        if 'libnvmpi' in k:
            continue
        if 'libnvmpi.so.1' in v['needed'] or v['rpath'] != [('RUNPATH', f'{PREFIX}/lib')] or v['forbidden_undefined']:
            return False
    q = rec['qemu']
    return (q['lists']['ok'] and q['licence']['ok'] and all(d['libnvmpi_loaded'] and d['rc'] != 0 for d in q['decode'].values())
            and all(e['ok'] for e in q['encode'].values()))


def main(argv):
    out = Path(argv[0]).resolve() if argv else ART / f'ffmpeg-{utc()}'
    out.mkdir(parents=True, exist_ok=True)
    rec = build(out)
    rec['pass'] = ok(rec) if rec.get('install_rc') == 0 else False
    write_json(out / 'ffmpeg.json', rec)
    print('ffmpeg configure', (rec.get('configure') or {}).get('rc'), 'build', rec.get('build_rc'), 'install',
          rec.get('install_rc'), 'pass', rec['pass'], flush=True)
    return 0 if rec['pass'] else 1
