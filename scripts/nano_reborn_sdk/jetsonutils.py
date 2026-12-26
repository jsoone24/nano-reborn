"""jetson-utils (dusty-nv, MIT) v1 for both editions, one build per edition (cross-build on the build host, import and
pipeline check under QEMU).

- Source: the v1 branch head 6d5471c9, which is the commit jetson-inference pins as its `utils` submodule, so the Full
  jetson-inference build and the stand-alone jetson-utils are the same library.  jetson-utils master (fae4b425) is a
  restructured v2 that jetson-inference does not use.
- CUDA: the edition toolkit front end (Full 11.8 with host g++-11 and the SVE shim, Modern 12.9 with g++-13), sm_53
  SASS only (the upstream 62/72/87 gencodes are removed; no PTX).  NPP nppicc is
  the edition image's Jetson NPP (Full 11.4.0.287, Modern 12.2.1.4 headers; on the board Modern uses NPP 12.3.1.54, modern-npp-123 in sources.py).
- Multimedia (exact-anchor source edits, PATCHES):
  * jetson-utils uses TensorRT's version macros only to tell the JetPack release.  Modern has no TensorRT, so the
    NvInfer.h includes become jnrVersion.h and every test for JetPack 5 or later becomes JNR_L4T_R36_MULTIMEDIA
    (L4T R36 GStreamer element set: nvv4l2decoder, nvvidconv, no OMX).  The installed headers therefore build on Modern.
  * encode: R36 NVENC is not used on T210. gst_select_encoder selects the project's elements jnrh264enc and jnrh265enc
    (MIT, examples/hwenc: the encoder hardware through a separate program) for H.264 and H.265, and the CPU encoders
    vp8enc / vp9enc / jpegenc for the rest. x264enc and x265enc are never selected: they load the GPL libraries x264
    and x265 into a program that is linked to CUDA. nvv4l2*enc / omx*enc / nvjpegenc are never selected either.
  * MJPEG decode: R36 NVJPG is not used on T210, so the V4L2 MJPEG decoder is jpegdec, not nvjpegdec.
  * file decode: Capture pulls every frame in order (PULL_PATCHES); upstream drops frames when the consumer is slow.
  * NVMM zero-copy is off (it needs the R32-only nvbuf_utils); decoded frames leave NVMM through nvvidconv.
- Python bindings for the board's Python 3.12 against the pinned NumPy 1.26.4 wheel headers and libnpymath.
- Install prefix /usr/local (libjetson-utils.so, include/jetson-utils, video-viewer, Python examples) and the module in
  /usr/local/lib/python3.12/dist-packages.  No models, no data downloads.
"""
import re
import shutil
import subprocess
import zipfile
from pathlib import Path

from . import build as B
from . import noblesysroot as NS
from .common import GIT_CHECKS, git_source, jobs, ART, QEMU, SRC, SVE_SHIM, TC, run, sha, utc, write_json
from .opencv import NUMPY_SHA, NUMPY_WHEEL
from .opencv5 import stage_npp
from .pyext import BASE_ROOT

REPO = 'https://github.com/dusty-nv/jetson-utils'
COMMIT = '6d5471c97dad443776d2339569a4d1145f034a9e'
TREE = '8e7a7eb08e0510399c6f9d9bf8095994fb19c3f5'
FILES_SHA256 = '29d337ba9dcf050aabd8e3b8a2b2617dc4046a94ca09bc8e5f4d5e12d097aed9'
SITE = '/usr/local/lib/python3.12/dist-packages'
SYSROOT_REQUEST = ['libc6-dev', 'libgstreamer1.0-dev', 'libgstreamer-plugins-base1.0-dev',
                   'libgstreamer-plugins-bad1.0-dev', 'libgstrtspserver-1.0-dev', 'libjson-glib-dev', 'libsoup2.4-dev',
                   'libglew-dev', 'libglu1-mesa-dev', 'libgl-dev', 'libx11-dev', 'libpython3.12-dev']
# Ubuntu packages needed at run time besides those of the desktop
RUNTIME_REQUEST = ['libgstrtspserver-1.0-0', 'libglew2.2', 'gstreamer1.0-plugins-ugly']
JP5 = 'NV_TENSORRT_MAJOR > 8 || (NV_TENSORRT_MAJOR == 8 && NV_TENSORRT_MINOR >= 4)'
JNR_JP = '''/* Nano Reborn SDK kit: jetson-utils Nano Reborn-generation switch.
 * Upstream tells the GStreamer element set from TensorRT's version macros.  The T210 editions run the L4T R36
 * multimedia stack (nvv4l2decoder, nvvidconv, no OMX) and Modern has no TensorRT, so this header replaces the
 * TensorRT header include. */
#ifndef JNR_VERSION_H
#define JNR_VERSION_H
#define JNR_L4T_R36_MULTIMEDIA 1
#endif
'''
ENC_CPU = ('\ttype = videoOptions::CODEC_CPU;  /* jnr: R36 NVENC / NVJPG are not used on T210; '
           'H.264 and H.265: hardware encode in the separate R32 jnr-hwenc process */\n')
# (file, old, new, expected count)
PATCHES = [
    ('CMakeLists.txt', 'set(CUDA_NVCC_FLAGS ${CUDA_NVCC_FLAGS}; -gencode arch=compute_53,code=sm_53 -gencode arch=compute_62,code=sm_62)',
     'set(CUDA_NVCC_FLAGS ${CUDA_NVCC_FLAGS}; -gencode arch=compute_53,code=sm_53)  # jnr: T210 sm_53 SASS only', 1),
    ('CMakeLists.txt', '\t\t\tset(CUDA_NVCC_FLAGS ${CUDA_NVCC_FLAGS}; -gencode arch=compute_72,code=sm_72)\n', '', 1),
    ('CMakeLists.txt', '\t\t\tset(CUDA_NVCC_FLAGS ${CUDA_NVCC_FLAGS}; -gencode arch=compute_87,code=sm_87)\n', '', 1),
    ('CMakeLists.txt', 'include_directories(/usr/include/gstreamer-1.0 /usr/include/glib-2.0 /usr/include/libxml2 '
     '/usr/include/json-glib-1.0 /usr/include/libsoup-2.4 /usr/lib/${CMAKE_SYSTEM_PROCESSOR}-linux-gnu/gstreamer-1.0/include '
     '/usr/lib/${CMAKE_SYSTEM_PROCESSOR}-linux-gnu/glib-2.0/include/)',
     'include_directories(${CMAKE_SYSROOT}/usr/include/gstreamer-1.0 ${CMAKE_SYSROOT}/usr/include/glib-2.0 '
     '${CMAKE_SYSROOT}/usr/include/libxml2 ${CMAKE_SYSROOT}/usr/include/json-glib-1.0 ${CMAKE_SYSROOT}/usr/include/libsoup-2.4 '
     '${CMAKE_SYSROOT}/usr/lib/${CMAKE_SYSTEM_PROCESSOR}-linux-gnu/gstreamer-1.0/include '
     '${CMAKE_SYSROOT}/usr/lib/${CMAKE_SYSTEM_PROCESSOR}-linux-gnu/glib-2.0/include/)  # jnr: cross sysroot', 1),
    ('CMakeLists.txt', '\tinclude_directories(/usr/src/jetson_multimedia_api/include)\n\tlink_directories(/usr/lib/aarch64-linux-gnu/tegra)\n',
     '\t# jnr: NVMM is off (R32-only nvbuf_utils); no host multimedia paths\n', 1),
    ('python/CMakeLists.txt', 'message("-- trying to build Python bindings',
     'set(PYTHON_BINDING_VERSIONS 3.12)  # jnr: Noble\nmessage("-- trying to build Python bindings', 1),
    ('python/bindings/CMakeLists.txt', 'find_package(NumPy QUIET)',
     'set(NUMPY_FOUND TRUE)  # jnr: the pinned numpy 1.26.4 wheel headers, not the build host interpreter\n'
     'set(NUMPY_VERSION 1.26.4)\nset(NUMPY_INCLUDE_DIR "${JNR_NUMPY_INCLUDE_DIR}")', 1),
    ('python/bindings/CMakeLists.txt', '\tset(PYTHON_BINDING_INSTALL_DIR /usr/lib/python${PYTHON_VERSION_MAJOR}.${PYTHON_VERSION_MINOR}/dist-packages)',
     '\tset(PYTHON_BINDING_INSTALL_DIR /usr/local/lib/python${PYTHON_VERSION_MAJOR}.${PYTHON_VERSION_MINOR}/dist-packages)  # jnr', 1),
    ('camera/gstCamera.cpp', '#include "NvInfer.h"', '#include "jnrVersion.h"', 1),
    ('camera/gstCamera.cpp', '#if NV_TENSORRT_MAJOR > 4', '#if JNR_L4T_R36_MULTIMEDIA  /* jnr: Nano Reborn >= 4.4 CSI flip */', 1),
    ('camera/gstCamera.cpp', JP5, 'JNR_L4T_R36_MULTIMEDIA', 1),
    ('codec/gstBufferManager.cpp', '#include <NvInfer.h>', '#include "jnrVersion.h"', 1),
    ('codec/gstBufferManager.cpp', JP5, 'JNR_L4T_R36_MULTIMEDIA', 2),
    ('codec/gstBufferManager.h', '#include "NvInfer.h"', '#include "jnrVersion.h"', 1),
    ('codec/gstBufferManager.h', JP5, 'JNR_L4T_R36_MULTIMEDIA', 1),
    ('codec/gstUtility.h', '#include "NvInfer.h"', '#include "jnrVersion.h"', 1),
    ('codec/gstUtility.cpp', '#include "NvInfer.h"', '#include "jnrVersion.h"', 1),
    ('codec/gstUtility.cpp', JP5, 'JNR_L4T_R36_MULTIMEDIA', 3),
    ('codec/gstUtility.cpp', '\tif( codec == videoOptions::CODEC_MJPEG )\n\t\t\treturn "nvjpegdec";\n\t\t\n\t\treturn "nvv4l2decoder";',
     '\tif( codec == videoOptions::CODEC_MJPEG )\n\t\t\treturn "jpegdec";  /* jnr: R36 NVJPG is not used on T210 */\n\t\t\n'
     '\t\treturn "nvv4l2decoder";', 1),
    ('codec/gstUtility.cpp', '\tif( type == videoOptions::CODEC_CPU )\n\t{\n\t\tswitch(codec)\n\t\t{\n'
     '\t\t\tcase videoOptions::CODEC_H264:   return "x264enc";\n\t\t\tcase videoOptions::CODEC_H265:   return "x265enc";\n',
     ENC_CPU + '\tif( type == videoOptions::CODEC_CPU )\n\t{\n\t\tswitch(codec)\n\t\t{\n'
     '\t\t\tcase videoOptions::CODEC_H264:   return "jnrh264enc";\n\t\t\tcase videoOptions::CODEC_H265:   return "jnrh265enc";\n', 1),
    # jnrh264enc and jnrh265enc take bits per second; they put SPS and PPS before every IDR frame
    ('codec/gstEncoder.cpp', '\t\t\tss << "bitrate=" << mOptions.bitRate / 1000 << " ";\t// x264enc/x265enc bitrates are in kbits\n'
     '\t\t\tss << "speed-preset=ultrafast tune=zerolatency ";\n',
     '\t\t\tss << "bitrate=" << mOptions.bitRate << " ";\t// jnr: jnrh264enc/jnrh265enc, bits per second\n', 1),
    ('codec/gstEncoder.cpp', 'ss << "key-int-max=30 insert-vui=1 ";', 'ss << "iframeinterval=30 idrinterval=30 ";', 1),
    # flvmux takes H.264 only as "avc", and jnrh264enc gives a byte stream
    ('codec/gstEncoder.cpp', '\t\tss << "flvmux streamable=true ! queue ! rtmpsink location=";',
     '\t\tif( mOptions.codec == videoOptions::CODEC_H264 )\n\t\t\tss << "h264parse ! ";  /* jnr */\n'
     '\t\tss << "flvmux streamable=true ! queue ! rtmpsink location=";', 1),
    # FindCUDA (upstream-patched copy) hardcodes the native /usr/local/cuda/lib64 on aarch64: use the target dir
    ('cuda/FindCUDA.cmake', '    if( EXISTS "/usr/local/cuda/lib64/lib${_names}.so" )\n        set(${_var} "/usr/local/cuda/lib64/lib${_names}.so")',
     '    if( EXISTS "${CUDA_TOOLKIT_TARGET_DIR}/lib/lib${_names}.so" )  # jnr: cross toolkit target dir\n'
     '        set(${_var} "${CUDA_TOOLKIT_TARGET_DIR}/lib/lib${_names}.so")', 1),
    # GCC 13 / libstdc++ 13 no longer pull <cstdint> in through <string>
    ('filesystem.h', '#include <vector>\n', '#include <vector>\n#include <stdint.h>  // jnr: GCC 13\n', 1),
    ('network/IPv4.h', '#include <string>\n', '#include <string>\n#include <stdint.h>  // jnr: GCC 13\n', 1),
    ('network/Networking.h', '#include <string>\n', '#include <string>\n#include <stdint.h>  // jnr: GCC 13\n', 1),
    # PyMODINIT_FUNC (PyObject*) without a return on success: UB that GCC 13 -O3 miscompiles (bogus import_array error)
    ('python/bindings/PyNumpy.cpp', '\timport_array();\n\t//import_ufunc();\t// only needed if using ufunctions\n}',
     '\timport_array();\n\t//import_ufunc();\t// only needed if using ufunctions\n\treturn NULL;  // jnr: result unused; defined return\n}', 1),
    # upstream off-by-one: malloc(strlen) then strcpy (heap overflow; Noble's _FORTIFY_SOURCE=3 aborts videoSource/Output)
    ('commandLine.cpp', '\tchar* new_str = (char*)malloc(str_length);\n', '\tchar* new_str = (char*)malloc(str_length + 1);  // jnr: room for the NUL\n', 1),
]
# Lossless, in-order file decode.  Upstream feeds every appsink sample from the new_sample callback into a 4-slot ring
# that Capture reads with ReadLatestOnce, so a consumer slower than the pipeline loses frames, and the EOS callback makes
# Capture refuse the frames still unread (on the Nano 28 of 30 frames arrived with nvv4l2decoder, 26 of 30 with the CPU
# decoder).  For file:// sources the decoder now pulls: appsink max-buffers=4 drop=false (back-pressure instead of
# overwrite), no new_sample callback, Capture pulls exactly one sample, and EOS is reported only once the appsink queue
# is empty.  Network / camera sources keep upstream's latest-frame policy (sync=false).
PULL_SINK = ('\tss << "appsink name=mysink";\n',
             '\tss << "appsink name=mysink";\n\n'
             '\tmPullMode = (uri.protocol == "file");  /* jnr: lossless in-order file decode (pull, back-pressure) */\n'
             '\tif( mPullMode )\n\t\tss << " max-buffers=4 drop=false";\n')
PULL_CAPTURE = (
    '\t// wait until a new frame is recieved\n\tconst int result = mBufferManager->Dequeue(output, format, timeout, stream);\n',
    '\t// jnr: file sources pull exactly one decoded sample per Capture; EOS only after the queued samples\n'
    '\tif( mPullMode )\n\t{\n'
    '\t\tconst GstClockTime gstTimeout = (timeout == UINT64_MAX) ? GST_CLOCK_TIME_NONE : (GstClockTime)timeout * GST_MSECOND;\n'
    '\t\tGstSample* pulled = NULL;\n\n'
    '\t\tfor( int pass=0; pass < 2 && !pulled; pass++ )\n\t\t{\n'
    '\t\t\tpulled = gst_app_sink_try_pull_sample(mAppSink, gstTimeout);\n\n'
    '\t\t\tif( pulled != NULL )\n\t\t\t\tbreak;\n\n'
    '\t\t\tcheckMsgBus();\n\n'
    '\t\t\tif( !gst_app_sink_is_eos(mAppSink) )\n\t\t\t{\n'
    '\t\t\t\tLogWarning(LOG_GSTREAMER "gstDecoder::Capture() -- a timeout occurred waiting for the next image buffer\\n");\n'
    '\t\t\t\tRETURN_STATUS(TIMEOUT);\n\t\t\t}\n\n'
    '\t\t\tLogWarning(LOG_GSTREAMER "gstDecoder -- end of stream (EOS)\\n");\n'
    '\t\t\tmEOS = true;\n\t\t\tmStreaming = isLooping();\n\n'
    '\t\t\tif( pass > 0 || !Open() )   // Open() seeks back to the start when looping\n'
    '\t\t\t\tRETURN_STATUS(EOS);\n\t\t}\n\n'
    '\t\tif( !pulled )\n\t\t\tRETURN_STATUS(EOS);\n\n'
    '\t\tmPulledSample = pulled;\n\t\tcheckBuffer();   // converts and enqueues it (and releases it)\n'
    '\t\tcheckMsgBus();\n\t}\n\n'
    '\t// wait until a new frame is recieved\n\tconst int result = mBufferManager->Dequeue(output, format, timeout, stream);\n')
PULL_PATCHES = [
    ('codec/gstDecoder.h', '\tbool        mEOS;\n',
     '\tbool        mEOS;\n\tbool        mPullMode;               /* jnr: file source, appsink pulled by Capture */\n'
     '\tstruct _GstSample* mPulledSample;    /* jnr: the sample Capture pulled, consumed by checkBuffer */\n', 1),
    ('codec/gstDecoder.cpp', '\tmEOS        = false;\n\tmLoopCount  = 1;\n',
     '\tmEOS        = false;\n\tmPullMode   = false;\n\tmPulledSample = NULL;\n\tmLoopCount  = 1;\n', 1),
    ('codec/gstDecoder.cpp', PULL_SINK[0], PULL_SINK[1], 1),
    ('codec/gstDecoder.cpp', '\tcb.new_sample  = onBuffer;\n',
     '\tcb.new_sample  = mPullMode ? NULL : onBuffer;  /* jnr: file sources are pulled by Capture */\n', 1),
    ('codec/gstDecoder.cpp', '\tdec->mEOS = true;\t\n',
     '\tif( dec->mPullMode )   /* jnr: Capture reports EOS once the queued samples are consumed */\n\t\treturn;\n\n'
     '\tdec->mEOS = true;\t\n', 1),
    ('codec/gstDecoder.cpp', '\tGstSample* gstSample = gst_app_sink_pull_sample(mAppSink);\n',
     '\tGstSample* gstSample = mPulledSample ? mPulledSample : gst_app_sink_pull_sample(mAppSink);  /* jnr */\n'
     '\tmPulledSample = NULL;\n', 1),
    ('codec/gstDecoder.cpp', PULL_CAPTURE[0], PULL_CAPTURE[1], 1),
]
PATCHES += PULL_PATCHES
# no TensorRT reference may remain in the edited tree (Modern has none)
TRT_RX = re.compile(r'NvInfer|NV_TENSORRT')
FORBIDDEN_NEEDED = re.compile(r'^lib(nvinfer|nvonnxparser|nvbuf_utils|nvjpeg|nvidia-encode|nvcuvid)')
CHECK_PY = r'''
import json, sys, jetson_utils as ju
r = {'module': ju.__file__, 'has': {n: hasattr(ju, n) for n in ('cudaImage', 'cudaAllocMapped', 'videoSource', 'videoOutput',
                                                                  'cudaFont', 'glDisplay', 'cudaConvertColor')}}
try:
    ju.videoOutput(sys.argv[1], argv=['--log-level=verbose'])
    r['output'] = 'created'
except Exception as e:
    r['output'] = '%s: %s' % (type(e).__name__, e)
print('JNR_JU=' + json.dumps(r), flush=True)
'''


def git_src(out):
    d = git_source.checkout(SRC / 'jetson-apps' / f'jetson-utils-{COMMIT}', REPO, COMMIT, TREE, FILES_SHA256)
    work = out / 'src/jetson-utils'
    shutil.rmtree(work, ignore_errors=True)
    shutil.copytree(d, work, ignore=shutil.ignore_patterns('.git'), symlinks=True)
    return work, {'repo': REPO, 'branch': 'v1', 'commit': COMMIT, 'tree': TREE, 'license': 'MIT',
                  'files_sha256': FILES_SHA256, 'verified': GIT_CHECKS}


def patch(src):
    rec = []
    for f, old, new, n in PATCHES:
        p = src / f
        t = p.read_text()
        if t.count(old) != n:
            raise SystemExit(f'jetson-utils patch {f}: anchor found {t.count(old)}x, expected {n}: {old[:80]!r}')
        before = sha(p)
        p.write_text(t.replace(old, new))
        rec.append({'file': f, 'count': n, 'before_sha256': before, 'after_sha256': sha(p)})
    (src / 'codec/jnrVersion.h').write_text(JNR_JP)
    left = [f'{p.relative_to(src)}:{i}' for p in sorted(src.rglob('*')) if p.is_file() and p.suffix in ('.h', '.hpp', '.cpp', '.cu', '.cuh', '.inl')
            for i, l in enumerate(p.read_text(errors='replace').splitlines(), 1) if TRT_RX.search(l)]
    if left:
        raise SystemExit(f'jetson-utils: TensorRT references left: {left[:10]}')
    return rec


def library_names(dest):
    """The installed CMake files name the CUDA and NPP libraries by their place in the build toolkit. On the board the
    linker finds them by name."""
    for p in dest.rglob('*Config-release.cmake'):
        p.write_text(re.sub(r'(?<=["; ])/[^;" ]*/lib([\w.+-]+?)\.so(?=[;" ])', r'\1', p.read_text()))


def toolchain(work, sysroot, top):
    p = work / 'aarch64.toolchain.cmake'
    tgt = top / 'targets/aarch64-linux'
    ld = (f'-L{sysroot}/usr/lib/aarch64-linux-gnu -L{sysroot}/lib/aarch64-linux-gnu -Wl,--build-id=none '
          f'-Wl,-rpath-link,{sysroot}/usr/lib/aarch64-linux-gnu -Wl,-rpath-link,{top}/c1-link -Wl,-rpath-link,{tgt}/lib')
    pm = f'-ffile-prefix-map={work.parent}=/jetson-utils-build'     # the sources lie beside the build folder
    p.write_text(f'''set(CMAKE_SYSTEM_NAME Linux)
set(CMAKE_SYSTEM_PROCESSOR aarch64)
set(CMAKE_SYSROOT "{sysroot}")
set(CMAKE_C_COMPILER "{TC}/usr/bin/aarch64-linux-gnu-gcc")
set(CMAKE_CXX_COMPILER "{TC}/usr/bin/aarch64-linux-gnu-g++")
set(CMAKE_C_FLAGS_INIT "{pm}")
set(CMAKE_CXX_FLAGS_INIT "{pm}")
set(CMAKE_FIND_ROOT_PATH "{sysroot}" "{top}" "{tgt}")
set(CMAKE_FIND_ROOT_PATH_MODE_PROGRAM NEVER)
set(CMAKE_FIND_ROOT_PATH_MODE_LIBRARY ONLY)
set(CMAKE_FIND_ROOT_PATH_MODE_INCLUDE ONLY)
set(CMAKE_FIND_ROOT_PATH_MODE_PACKAGE ONLY)
set(CMAKE_SHARED_LINKER_FLAGS_INIT "{ld}")
set(CMAKE_EXE_LINKER_FLAGS_INIT "{ld}")
set(CMAKE_MODULE_LINKER_FLAGS_INIT "{ld}")
''')
    return p


def numpy_dev(out):
    if sha(NUMPY_WHEEL) != NUMPY_SHA:
        raise SystemExit('numpy wheel pin')
    d = out / 'numpy'
    shutil.rmtree(d, ignore_errors=True)
    zipfile.ZipFile(NUMPY_WHEEL).extractall(d)   # headers + libnpymath for the build, the package for the QEMU import
    return d / 'numpy/core/include'


def readelf(p):
    d = subprocess.run(['readelf', '-dW', str(p)], capture_output=True, text=True).stdout
    return {'needed': re.findall(r'\(NEEDED\)\s+Shared library: \[(.+?)\]', d),
            'rpath': re.findall(r'\((RPATH|RUNPATH)\)\s+Library r(?:un)?path: \[(.+?)\]', d)}


def audit(dest, work):
    cob = B.cuobjdump()
    res = {}
    for p in sorted(dest.rglob('*')):
        if not p.is_file() or p.is_symlink() or p.read_bytes()[:4] != b'\x7fELF':
            continue
        e = run([cob, '--list-elf', p])
        x = run([cob, '--list-ptx', p])
        r = readelf(p)
        r.update(sha256=sha(p), bytes=p.stat().st_size, archs=sorted(set(re.findall(r'sm_(\d+)', e['stdout']))),
                 cubins=len(re.findall(r'sm_\d+', e['stdout'])), ptx=len(re.findall(r'(?:compute|sm)_\d+', x['stdout'])),
                 forbidden_needed=[n for n in r['needed'] if FORBIDDEN_NEEDED.match(n)])
        res[p.relative_to(dest).as_posix()] = r
    here = str(work.parent).encode()                 # sources, toolkit and build lie below this folder
    leaks = [p.relative_to(dest).as_posix() for p in sorted(dest.rglob('*'))
             if p.is_file() and not p.is_symlink() and here in p.read_bytes()]
    return res, leaks


def qemu_check(ed, dest, sysroot, top, npinc):
    """BASE_ROOT python3.12 imports the edition module and builds a videoOutput pipeline (no GPU: the launch string is
    logged before any device use)."""
    pfx = BASE_ROOT
    ld = pfx / 'usr/lib/ld-linux-aarch64.so.1'
    tgt = top / 'targets/aarch64-linux'
    lp = [dest / 'usr/local/lib', sysroot / 'usr/lib/aarch64-linux-gnu', tgt / 'lib', top / 'c1-link',
          pfx / 'usr/lib/aarch64-linux-gnu']
    out = {}
    for name in ('o.mp4', 'o.mkv'):
        tmp = dest.parent / 'qemu-tmp'
        tmp.mkdir(exist_ok=True)
        q = run([QEMU, '-L', pfx, ld, '--library-path', ':'.join(map(str, lp)), pfx / 'usr/bin/python3.12', '-c', CHECK_PY,
                 str(tmp / name)],
                env={'PATH': '/usr/bin:/bin', 'LANG': 'C', 'QEMU_CPU': 'cortex-a57', 'PYTHONPATH': f"{dest / SITE.lstrip('/')}:{npinc.parents[2]}",
                     'PYTHONDONTWRITEBYTECODE': '1', 'GST_REGISTRY': str(tmp / 'registry.bin'), 'GST_PLUGIN_SYSTEM_PATH': '', 'HOME': str(tmp)}, timeout=900)
        txt = q['stdout'] + q['stderr']
        m = re.search(r'JNR_JU=(\{.*\})$', q['stdout'], re.M)
        launch = re.findall(r'pipeline launch string:\s*(.*)', txt)
        out[name] = {'rc': q['exit_code'], 'result': m and __import__('json').loads(m.group(1)), 'launch': launch,
                     'tail': txt[-1500:]}
    return out


def qemu_ok(q):
    for name, v in q.items():
        r = v['result'] or {}
        s = ' '.join(v['launch'])
        if not (r and all(r['has'].values()) and v['launch'] and 'jnrh264enc' in s
                and not re.search(r'x26[45]enc|nvv4l2\w*enc|omx\w*enc|nvjpegenc', s)):
            return False
    return True


def build_edition(ed, out, sysroot, src, npinc):
    work = out / ed
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)
    top, tk = B.assemble_toolkit(ed, work)
    dev = B.install_dev(ed, top)
    npp = stage_npp(ed, top)
    tc = toolchain(work, sysroot, top)
    tgt = top / 'targets/aarch64-linux'
    c = B.EDITIONS[ed]
    nvflags = [f'-Xcompiler=--sysroot={sysroot}', f'-Xcompiler=-ffile-prefix-map={out}=/jetson-utils-build']
    if c['sve_shim']:
        nvflags += [f'-I{SVE_SHIM}']
    o = {'CMAKE_BUILD_TYPE': 'Release', 'CMAKE_INSTALL_PREFIX': '/usr/local', 'CUDA_TOOLKIT_ROOT_DIR': top,
         'CUDA_TOOLKIT_TARGET_DIR': tgt, 'CUDA_HOST_COMPILER': c['cxx'], 'CUDA_NVCC_FLAGS': ';'.join(nvflags),
         'CUDA_PROPAGATE_HOST_FLAGS': 'OFF', 'ENABLE_NVMM': 'OFF', 'JNR_NUMPY_INCLUDE_DIR': npinc,
         'PYTHON_EXECUTABLE': '/usr/bin/python3', 'PYTHON_INCLUDE_DIR': f'{sysroot}/usr/include/python3.12',
         'PYTHON_LIBRARY': f'{sysroot}/usr/lib/aarch64-linux-gnu/libpython3.12.so',
         'LSB_RELEASE_EXEC': '/bin/false', 'CMAKE_POLICY_VERSION_MINIMUM': '3.5'}
    env = {'PATH': '/usr/bin:/bin', 'LD_LIBRARY_PATH': str(TC / 'usr/lib/x86_64-linux-gnu'), 'LANG': 'C',
           'PKG_CONFIG_SYSROOT_DIR': str(sysroot), 'SOURCE_DATE_EPOCH': '1760313600',
           'PKG_CONFIG_LIBDIR': f'{sysroot}/usr/lib/aarch64-linux-gnu/pkgconfig:{sysroot}/usr/share/pkgconfig',
           'PKG_CONFIG_PATH': '', 'NVCC_PREPEND_FLAGS': '-target-dir aarch64-linux',
           'CUDA_TOOLKIT_ROOT': str(top),  # the bundled FindCUDA takes the cross toolkit root from the environment
           'TMPDIR': str(work / 'tmp')}
    (work / 'tmp').mkdir()
    bld = work / 'build'
    cfg = run(['cmake', '-S', src, '-B', bld, '-G', 'Ninja', f'-DCMAKE_TOOLCHAIN_FILE={tc}',
               *[f'-D{k}={v}' for k, v in o.items()]], env=env, timeout=1800)
    (work / 'configure.log').write_text(cfg['stdout'] + cfg['stderr'])
    rec = {'edition': ed, 'toolkit': {k: tk[k] for k in ('redist_manifest', 'nvcc_version')}, 'npp': npp,
           'dev_links': dev['dev_links'], 'options': {k: str(v) for k, v in o.items()}, 'configure_rc': cfg['exit_code'],
           'python_found': 'found Python version:  3.12' in cfg['stdout'] + cfg['stderr'], 'nvmm': 'ENABLE_NVMM=OFF' in cfg['stdout'] + cfg['stderr']}
    if cfg['exit_code']:
        rec['log_tail'] = (cfg['stdout'] + cfg['stderr'])[-4000:]
        return rec
    b = run(['cmake', '--build', bld, '-j', jobs(6)], env=env, timeout=4 * 3600)
    (work / 'build.log').write_text(b['stdout'][-300000:] + b['stderr'][-100000:])
    rec['build_rc'] = b['exit_code']
    if b['exit_code']:
        rec['log_tail'] = (b['stdout'] + b['stderr'])[-4000:]
        return rec
    dest = work / 'install'
    shutil.rmtree(dest, ignore_errors=True)
    i = run(['cmake', '--install', bld], env=dict(env, DESTDIR=str(dest)), timeout=1800)
    rec['install_rc'] = i['exit_code']
    library_names(dest)
    rec['files'] = {p.relative_to(dest).as_posix(): sha(p) for p in sorted(dest.rglob('*')) if p.is_file() and not p.is_symlink()}
    rec['outside_prefix'] = [k for k in rec['files'] if not k.startswith('usr/local/')]
    rec['bytes'] = sum(p.stat().st_size for p in dest.rglob('*') if p.is_file() and not p.is_symlink())
    rec['elf'], rec['build_path_leaks'] = audit(dest, work)
    rec['installed_headers_trt_free'] = not [k for k in rec['files'] if k.startswith('usr/local/include/')
                                             and TRT_RX.search((dest / k).read_text(errors='replace'))]
    rec['qemu'] = qemu_check(ed, dest, sysroot, top, npinc)
    shutil.rmtree(bld, ignore_errors=True)
    shutil.rmtree(work / 'tmp', ignore_errors=True)
    return rec


def ok(r):
    elf = r.get('elf') or {}
    lib = elf.get('usr/local/lib/libjetson-utils.so', {})
    py = [k for k in elf if k.endswith('jetson_utils_python.so')]
    return (r.get('install_rc') == 0 and r['python_found'] and r['nvmm'] and not r['outside_prefix']
            and not r['build_path_leaks'] and r['installed_headers_trt_free'] and lib.get('archs') == ['53'] and len(py) == 1
            and all(v['archs'] in ([], ['53']) and not v['ptx'] and not v['forbidden_needed'] for v in elf.values())
            and qemu_ok(r['qemu']))


def main(argv):
    out = Path(argv[0]).resolve() if argv else ART / f'jetson-utils-{utc()}'
    eds = [x for x in argv[1:] if x in B.EDITIONS] or ['full', 'modern']
    out.mkdir(parents=True, exist_ok=True)
    sysroot, pkgs = NS.build(out / 'sysroot', SYSROOT_REQUEST)
    src, prov = git_src(out)
    patches = patch(src)
    npinc = numpy_dev(out)
    rec = {'class': 'cross-build on the build host + import under QEMU (no GPU)', 'source': prov, 'patches': patches,
           'jnr_header_sha256': __import__('hashlib').sha256(JNR_JP.encode()).hexdigest(), 'sysroot_packages': pkgs,
           'runtime_request': RUNTIME_REQUEST, 'numpy_wheel_sha256': NUMPY_SHA, 'editions': {}}
    for ed in eds:
        r = build_edition(ed, out, sysroot, src, npinc)
        r['pass'] = ok(r) if r.get('install_rc') == 0 else False
        rec['editions'][ed] = r
        print(ed, 'configure', r['configure_rc'], 'build', r.get('build_rc'), 'install', r.get('install_rc'), 'pass',
              r['pass'], flush=True)
        write_json(out / 'jetson-utils.json', rec)
    rec['pass'] = all(r['pass'] for r in rec['editions'].values())
    write_json(out / 'jetson-utils.json', rec)
    return 0 if rec['pass'] else 1
