<!-- SPDX-License-Identifier: MIT -->
<!-- Copyright (c) 2026 Nano Reborn contributors -->
# Nano Reborn SDK kit 2.11.0

This kit adds developer components to the Nano Reborn Full and Modern editions for the original Jetson Nano
(T210/GM20B, Ubuntu 24.04, L4T R36.4.4 driver). The same kit serves both editions, and the edition is read from
`/etc/nano-reborn/edition.json`. This file is installed as `/opt/nano-reborn/sdk-kit/README.md`.

The kit has two parts:
- the **image part**, which is in the image and works without NVIDIA's GPU libraries;
- the **gpu-payload**, which needs those libraries and is installed by `nano-reborn-sdk install`.

NVIDIA's GPU libraries (CUDA, cuDNN, TensorRT, NPP, VPI and the rest) are not in the image. `nano-reborn-sdk install`
does the following:
1. It shows each NVIDIA licence and asks whether you accept it (Enter or y accepts, n skips it). It downloads only what the accepted licences cover.
2. It checks the size and sha256 of every download against the lock.
3. It unpacks this edition's gpu-payload (`/usr/share/nano-reborn/gpu-payload/<edition>.tar`).
4. It writes `/etc/ld.so.conf.d/01-nano-reborn-sdk.conf`.

`nano-reborn-sdk remove` removes everything the install added, including the gpu-payload files and links.

## Image part

| Component | Where |
|---|---|
| OpenCV 5.1.0, CPU build (the default `cv2`, `opencv5.pc`, `opencv_version`) | `/usr/local` |
| OpenCV 4.14 runtime libraries, and its private development tree | `/usr/local/lib`, `/opt/nano-reborn/sdk-kit/opencv414` |
| FFmpeg (libavcodec 63, LGPL build) with the `nvmpi` codecs for the L4T multimedia API | `/opt/nano-reborn/sdk-kit/ffmpeg`, `/usr/local/bin` |
| llama.cpp and whisper.cpp with the CPU backend (the CUDA backend is a loadable module in the gpu-payload) | `/opt/llama.cpp`, `/opt/whisper.cpp`, `/usr/local/bin` |
| Argus camera stack: the R32.7.6 island, the `nvarguscamerasrc` bridge for GStreamer 1.24, and `nvargus-daemon` | `/opt/nano-reborn/sdk-kit/argus-r32`, `/usr/lib/aarch64-linux-gnu/gstreamer-1.0` |
| Hardware JPEG: `nvjpegenc` and `nvjpegdec` through the R32 helper `jnr-jpeg` | `/usr/lib/aarch64-linux-gnu/gstreamer-1.0`, `/opt/nvidia-gfx-r32/libexec` |
| R36 multimedia supplement (GStreamer plugins and libraries) | `/opt/nano-reborn/sdk-kit/r36`, `/etc/ld.so.conf.d/zz-nano-reborn-sdk-kit-r36.conf` |
| Jetson.GPIO 2.1.13 | `/usr/local/lib/python3.12/dist-packages` |
| Container base recipe and CDI generator | `/opt/nano-reborn/sdk-kit/container` |
| GNOME: EGL X11 platform for Xwayland and the `nveglglessink` rebuild | `/opt/nano-reborn/sdk-kit/egl-x11`, `/opt/nano-reborn/sdk-kit/mmg2` |
| Vulkan compute check and helper tools | `/opt/nano-reborn/sdk-kit` |

## gpu-payload (after `nano-reborn-sdk install`)

| Component | Where |
|---|---|
| OpenCV 5.1.0, CUDA build (sm_53) | `/opt/nano-reborn/opencv-cuda` |
| CuPy, PyCUDA, ONNX Runtime (GPU), Numba CUDA (Modern) | `/usr/local/lib/python3.12/dist-packages` |
| torchvision and torchaudio built for the edition PyTorch | `/usr/local/lib/python3.12/dist-packages` |
| jetson-inference with jetson-utils (Full), jetson-utils (Modern) | `/usr/local` |
| `libggml-cuda.so` for llama.cpp and whisper.cpp | `/opt/llama.cpp/lib`, `/opt/whisper.cpp/lib` |
| CUDA samples (NVIDIA cuda-samples v11.8 and v12.9): sources, and ready programs in `bin/aarch64/linux/release` | `/usr/local/cuda-11.8/samples` (Full), `/usr/local/cuda-12.9/samples` (Modern) |
| `jnr-samples`, which builds and runs the samples (see below) | `/usr/local/bin` |
| cuda-gdb 10.2 and cuda-memcheck 10.2 wrappers | `/opt/nano-reborn/sdk-kit/bin` |
| nvGRAPH 10.2 and the NVML 10.2 header with its example. The Nano's driver has no NVML library, so NVML programs only build | `/opt/nano-reborn/sdk-kit/cudagdb10-r32/cuda-10.2` |
| VisionWorks 1.6 (without the separate SFM and Tracking modules), its samples and the tools `jsdk-visionworks-run` and `jsdk-visionworks-samples` | `/opt/nano-reborn/sdk-kit/visionworks-r32`, `/usr/include/NVX`, `/usr/include/VX`, `/usr/share/visionworks` |

## Sample programs

`jnr-samples` knows every sample that `nano-reborn-sdk install` put on the board:

```sh
jnr-samples list                        # every sample; for some, why the Nano cannot run it
jnr-samples run matrixMul               # start a sample; many CUDA samples are ready to run
jnr-samples build                       # copy all sources to ~/nano-samples and build them: several hours
jnr-samples build cudnn vpi1/07-fft     # only one set, and one sample
jnr-samples deps                        # Ubuntu packages that the camera samples and two CUDA samples need besides those of the image
```

| Set | Samples of | Sources |
|---|---|---|
| `cuda` | CUDA 11.8 (Full), 12.9 (Modern) | `/usr/local/cuda/samples` |
| `cuda-10.2` | JetPack 4.6: three samples that newer CUDA versions cannot build | `/opt/nano-reborn/sdk-kit/cuda-10.2-samples` |
| `nvvm` | libNVVM | `/usr/local/cuda/nvvm/libnvvm-samples` (Full), `/usr/local/cuda/samples/Samples/7_libNVVM` (Modern) |
| `cudnn` | cuDNN | `/usr/src/cudnn_samples_v8` (Full), `/usr/src/cudnn_samples_v9` (Modern) |
| `vpi1`, `vpi2` | VPI 1.2.3 and 2.4.8 | `/opt/nano-reborn/sdk-kit/vpi1-r32/samples`, `/opt/nvidia/vpi2/samples` |
| `mmapi`, `argus` | Jetson Multimedia API of JetPack 4.6: decoder, encoder, JPEG, camera | `/usr/src/jetson_multimedia_api_r32` |
| `mmapi-r36` | Jetson Multimedia API of Jetson Linux 36.4.4: decoder and display | `/usr/src/jetson_multimedia_api` |

A sample that needs hardware that the Nano lacks is not built, and `jnr-samples` says what it needs. The sets `mmapi`,
`argus` and `cuda-10.2` use the driver of JetPack 4.6. `jnr-samples run` starts them with `jnr-r32-run`, which gives a
program that driver and nothing else.

Some sample files differ from NVIDIA's. Architectures that the Nano lacks are taken out of the build files, and
`matrixMulDynlinkJIT` has the project's own driver loader and GPU code for the Nano.

## CPU and CUDA builds of OpenCV and ggml

- **OpenCV:** `import cv2` loads the CPU build in `/usr/local`. Installing the gpu-payload adds the link
  `/usr/local/lib/python3.12/dist-packages/00-nano-reborn-opencv-cuda.pth`. It puts the CUDA build first, so
  `import cv2` then loads `/opt/nano-reborn/opencv-cuda`. `nano-reborn-sdk remove` deletes the link, and `cv2` is the
  CPU build again.
- **C and C++ programs:** they choose a build with `PKG_CONFIG_PATH` or `OpenCV_DIR`:
  - `/usr/local/lib/pkgconfig` and `/usr/local/lib/cmake/opencv5` for the CPU build;
  - `/opt/nano-reborn/opencv-cuda/lib/pkgconfig` and `/opt/nano-reborn/opencv-cuda/lib/cmake/opencv5` for the CUDA
    build.
- **llama.cpp and whisper.cpp:** they load their backends at run time. Without `libggml-cuda.so` they run on the CPU.
  With it, they use the GPU.

## Licences

- The CUDA OpenCV build contains headers of the NVIDIA Optical Flow SDK (BSD-3-Clause). The licence is in
  `/opt/nano-reborn/opencv-cuda/share/licenses/opencv5/NVIDIAOpticalFlowSDK-BSD-3-Clause.txt`.
- The FFmpeg build is LGPL. Its licences are in `/opt/nano-reborn/sdk-kit/ffmpeg/share/doc/nano-reborn-sdk-kit-ffmpeg`.
- All OpenCV builds read and write video files with this FFmpeg, not with Ubuntu's. Ubuntu's FFmpeg is a GPL build. The
  GPL asks for the source of the whole program, and NVIDIA's CUDA libraries have none to give. `cv2.VideoWriter` therefore writes H.264
  and H.265 with the hardware encoder (`h264_jnrhwenc`, `hevc_jnrhwenc`), not with x264 and x265. If you pass on a program
  of your own that uses CUDA, do not link it to `libavcodec60`, x264 or x265.

## Video sinks

`nveglglessink` and `nv3dsink` are built from NVIDIA's published source.

- `nveglglessink profile=1` prints the number of frames, the mean time between them and the jitter when the pipeline
  ends.
- `nv3dsink` draws in an X11 window only. In the GNOME session it uses Xwayland, which the NVIDIA driver reaches through
  `jnr-egl-x11`. Start it like this:

  ```sh
  EGL_PLATFORM=x11 __EGL_EXTERNAL_PLATFORM_CONFIG_DIRS=/opt/nano-reborn/sdk-kit/egl-x11/json \
    gst-launch-1.0 videotestsrc ! nvvidconv ! 'video/x-raw(memory:NVMM),format=NV12' ! nv3dsink
  ```

  For a buffer in CUDA memory it makes a CUDA context of its own.

## Not in this kit

- Nsight Systems: no `nsys` launcher.
- An NPP loader configuration of its own: `01-nano-reborn-sdk.conf` lists the library directories.
- VPI 3. VPI 2.4.8 (C, C++ and the Python modules `vpi` and `vpi2`) and VPI 1.2.3 (C and C++: `jsdk-vpi1-run PROGRAM`) are
  installed. Link your own VPI 2.4.8 programs with `-Wl,--allow-shlib-undefined`
  (CMake: `-DCMAKE_EXE_LINKER_FLAGS=-Wl,--allow-shlib-undefined`). `jsdk-vpi1-demo stereo` and `jsdk-vpi1-demo remap`
  show it on the desktop: depth from a stereo video, and a video through a changing lens. NVIDIA's own two demo programs are
  left out: they need the graphics driver of JetPack 4.6 on the desktop.
- Ready programs of the cuDNN, Multimedia API and VPI samples, and of the CUDA samples that contain files with an NVIDIA
  licence notice: `jnr-samples build` makes them on the board.

## Containers

`jsdk-cdi-gen` writes the CDI specification `/etc/cdi/nano-reborn.json`. It runs after `nano-reborn-sdk install` and at every start. Containers started with
`--device nvidia.com/gpu=all` get these environment variables:
- `NANO_REBORN_EDITION`: the edition;
- `NANO_REBORN_LIBRARY_DIRS`: the library directories.

`Dockerfile.base` is the recipe for the `nano-reborn-<edition>-base` image. The image records its packages in
`/etc/nano-reborn-base-packages.txt`.
