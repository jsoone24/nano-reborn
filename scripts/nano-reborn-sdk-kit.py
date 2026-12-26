#!/usr/bin/env python3
"""Build the components of the Nano Reborn SDK for the Full and Modern images. ED is full or modern.

  nano-reborn-sdk-kit.py sources [OUT.json]   fetch + verify every locked input (signed indexes, pinned archives)
  nano-reborn-sdk-kit.py build [OUT_DIR]      cross-build the CUDA/cuDNN samples, test programs, MMAPI samples, VPI 1, cuda-gdb and Argus parts
  nano-reborn-sdk-kit.py samples [OUT_DIR] [ED...]  every CUDA and cuDNN sample, built with jnr-samples; the ready CUDA programs
  nano-reborn-sdk-kit.py testdata [OUT_DIR]   video and JPEG test files and their software-decoded references (host ffmpeg)
  nano-reborn-sdk-kit.py pyext OUT [ED:PKG...]  torchvision/torchaudio wheels for the PyTorch of each edition (setup.py under QEMU)
  nano-reborn-sdk-kit.py opencv [OUT]           OpenCV 4.14.0 (GStreamer, GTK3, Python 3.12) cross-build
  nano-reborn-sdk-kit.py opencv5 [OUT]                 OpenCV 5.1.0 + contrib with CUDA (sm_53), one per edition
  nano-reborn-sdk-kit.py opencv5cpu [OUT]              OpenCV 5.1.0 without CUDA, the default OpenCV of both images
  nano-reborn-sdk-kit.py cupy [OUT] [ED...]            CuPy 13.6.0 source build (sm_53 SASS), one per edition
  nano-reborn-sdk-kit.py pycuda [OUT] [ED...]          PyCUDA 2025.1.3 source build, one per edition
  nano-reborn-sdk-kit.py ggmlapps [OUT] [ED...] [APP...] llama.cpp 0.9.0 / whisper.cpp 1.9.5 CUDA (53-real), no models
  nano-reborn-sdk-kit.py ort [OUT] [ED...]             ONNX Runtime CUDA EP (+ TensorRT EP on Full), py3.12 wheel
  nano-reborn-sdk-kit.py numba [OUT]                   numba-cuda 0.30.4 (Modern), nvJitLink 12.9 sm_53 cubin link under QEMU
  nano-reborn-sdk-kit.py ffmpeg [OUT]                  FFmpeg 9.0.2 + nvmpi R36 decode (decode-only libnvmpi), jnrhwenc encode
  nano-reborn-sdk-kit.py jetson-utils [OUT] [ED..]     jetson-utils v1 per edition (sm_53, CPU encode, no TensorRT dependency)
  nano-reborn-sdk-kit.py jetson-inference [OUT]       jetson-inference + its jetson-utils, Full only (TensorRT 8.5.2), no models
  nano-reborn-sdk-kit.py vpi2 [OUT]                    VPI 2.4.8: our no-PVA library, test programs, Python modules vpi and vpi2
  nano-reborn-sdk-kit.py cppext [OUT]                  build a small C++/CUDA PyTorch extension for both editions under QEMU
  nano-reborn-sdk-kit.py lock [OUT.json]      check that both images have every Ubuntu package the components need

Everything here runs on the build host (QEMU user mode for the arm64 checks).
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from nano_reborn_sdk import common  # noqa: E402


def main(argv):
    if len(argv) < 2:
        print(__doc__)
        return 64
    cmd, rest = argv[1], argv[2:]
    if cmd == 'sources':
        from nano_reborn_sdk import sources
        out = Path(rest[0]) if rest else common.ART / 'sources.json'
        rec = sources.fetch_all()
        common.write_json(out, rec)
        print(out, len(rec['inputs']), 'inputs verified')
        return 0
    if cmd == 'build':
        from nano_reborn_sdk import build
        return build.main(rest)
    if cmd == 'samples':
        from nano_reborn_sdk import samples
        return samples.main(rest)
    if cmd == 'testdata':
        from nano_reborn_sdk import testdata
        return testdata.main(rest)
    if cmd == 'pyext':
        from nano_reborn_sdk import pyext
        return pyext.main(rest)
    if cmd == 'opencv':
        from nano_reborn_sdk import opencv
        return opencv.main(rest)
    if cmd == 'vpi2':
        from nano_reborn_sdk import vpi2
        return vpi2.main(rest)
    if cmd == 'cppext':
        from nano_reborn_sdk import cppext
        return cppext.main(rest)
    if cmd == 'pycuda':
        from nano_reborn_sdk import pycuda
        return pycuda.main(rest)
    if cmd == 'ggmlapps':
        from nano_reborn_sdk import ggmlapps
        return ggmlapps.main(rest)
    if cmd == 'ort':
        from nano_reborn_sdk import ort
        return ort.main(rest)
    if cmd == 'ffmpeg':
        from nano_reborn_sdk import ffmpeg
        return ffmpeg.main(rest)
    if cmd == 'jetson-utils':
        from nano_reborn_sdk import jetsonutils
        return jetsonutils.main(rest)
    if cmd == 'jetson-inference':
        from nano_reborn_sdk import jetsoninference
        return jetsoninference.main(rest)
    if cmd == 'numba':
        from nano_reborn_sdk import numbacuda
        return numbacuda.main(rest)
    if cmd == 'cupy':
        from nano_reborn_sdk import cupy
        return cupy.main(rest)
    if cmd == 'opencv5':
        from nano_reborn_sdk import opencv5
        return opencv5.main(rest)
    if cmd == 'opencv5cpu':
        from nano_reborn_sdk import opencv5
        return opencv5.main_cpu(rest)
    if cmd == 'lock':
        from nano_reborn_sdk import lock
        return lock.main(rest)
    print(__doc__)
    return 64


if __name__ == '__main__':
    sys.exit(main(sys.argv))
