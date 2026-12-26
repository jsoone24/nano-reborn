<!-- SPDX-License-Identifier: MIT -->
<!-- Copyright (c) 2026 Nano Reborn contributors -->
# Sources of the no-device libcudla.so.1

This library is written from the documents below. Of NVIDIA's package
`libcudla-11-4` they include its entry in the public package index. Other parts
of this project use that package unmodified as a link input when they are built.

| Source | What was taken |
| --- | --- |
| cuDLA API Reference Manual v11.4, https://docs.nvidia.com/cuda/archive/11.4.4/pdf/cuDLA_API.pdf | The 16 functions, error values, return list and description of each call, argument rules. Main source. |
| cuDLA API Reference Manual v11.8, https://docs.nvidia.com/cuda/archive/11.8.0/pdf/cuDLA_API.pdf | Cross-check. It lists 15 functions, without `cudlaSetTaskTimeoutInMs`. |
| Current cuDLA reference, https://docs.nvidia.com/cuda/cudla-api/cudla_api/group__CUDLA__API.html and `genindex.html` | Prototype of `cudlaSetTaskTimeoutInMs`. No functions beyond the 16. It adds `cudlaErrorDriverNotFound`, which CUDA 11.4 does not have, so it is not used. |
| CUDA for Tegra 11.4.4, https://docs.nvidia.com/cuda/archive/11.4.4/cuda-for-tegra-appnote/index.html | Table "NvMediaDla to cuDLA": handle creation succeeds only after a successful ping of the DLA. Release notes name cuDLA 1.2.1. |
| `cudla.h` from `libcudla-dev-11-4_11.4.239-1_arm64.deb`, https://repo.download.nvidia.com/jetson/common/pool/main/libc/libcudla/ (package SHA-256 bab8991d1a27064fe973118ff7c08918678414d4979ebc7bfff54d1dc3b29dbb) | Prototypes, enum values, version 1.2.1. Used unmodified to compile the test; not copied here. |
| `cudla.h` from the same package, 11.4.298-1 | Compared with the above: only comments on `cudlaSubmitTask` differ. |
| Package index, https://repo.download.nvidia.com/jetson/common/dists/r35.1/main/binary-arm64/Packages.gz | `libcudla-11-4` provides `libcudla.so.1`. |
| GNU ld manual, https://sourceware.org/binutils/docs/ld/Options.html | `-soname`, `--default-symver`. |
| TensorRT 8.5.2 public headers | `createInferBuilder`, `getInferLibVersion`, `getNbDLACores`, used in `tests/trt_probe.cpp`. |
| `nvidia-l4t-core` and `nvidia-l4t-cuda` 35.4.1, https://repo.download.nvidia.com/jetson/t194/pool/main/n/ | Unmodified base libraries for the TensorRT run on a PC. Not needed by the library. |

## Result of each call

"Listed" means the code is in the published return list of that call.

| Call | Result | Reason |
| --- | --- | --- |
| `cudlaGetVersion` | success, 1002001 | 1000000*major + 1000*minor + patch for 1.2.1 |
| `cudlaDeviceGetCount` | success, 0 | number of DLA devices available |
| `cudlaCreateDevice` | `cudlaErrorCreationFailed` | listed; creation depends on a successful ping. `cudlaErrorUnsupportedOperation` is documented for a dGPU |
| `cudlaDestroyDevice`, `cudlaDeviceGetAttribute`, `cudlaGetLastError`, `cudlaMemRegister`, `cudlaMemUnregister`, `cudlaImportExternalMemory`, `cudlaImportExternalSemaphore`, `cudlaModuleLoadFromMemory`, `cudlaSubmitTask` | `cudlaErrorInvalidDevice` | listed; no handle can be valid |
| `cudlaModuleGetAttributes`, `cudlaModuleUnload` | `cudlaErrorInvalidDevice`; for NULL `cudlaErrorInvalidModule` | the module is not loaded in any device; NULL is no module |
| `cudlaSetTaskTimeoutInMs` | `cudlaErrorInvalidParam` | the documented answer for an invalid handle |
| `cudlaGetNvSciSyncAttributes` | `cudlaErrorUnsupportedOperation` | the documented answer when NvSci is not initialised |

NULL output pointers, a device number above 1 and unknown flags give
`cudlaErrorInvalidParam` in the calls that take no handle.

Own choices, because the documents are silent: the handle is checked before the
other arguments; outputs are not written on an error; NULL as a module gives
`cudlaErrorInvalidModule`.

## Symbol versions

Without symbol versions the loader prints "no version information available
(required by ... libnvinfer.so.8)".
`--default-symver` gives the exported symbols the soname as version, which
avoids the message.

## Tests, and what they do not show

`tests/run_tests.sh` builds the library and calls all 16 functions (50 checks
passed under QEMU). `tests/trt_probe.cpp` starts TensorRT 8.5.2 with the library
on the loader path; without the library the loader stops.

The PC has no NVIDIA GPU, so TensorRT stops at CUDA initialisation (error 801)
and `createInferBuilder` returns null. The run shows that the program loads. It
does not show which cuDLA functions TensorRT calls later, or that the builder
works on a Jetson Nano. Only a test on the board can show that.
