# Third-party material

## In this repository

| Path | Origin | Licence |
|---|---|---|
| everything not listed below and without another `SPDX-License-Identifier` line | this project | MIT |
| `kernel/` | this project: patches against Linux 7.2.8 and against NVIDIA's public GPL kernel sources (nvgpu, nvmap, Tegra BSP), configuration fragments, device-tree changes, module options; origins in `kernel/README.md` | GPL-2.0-only; NVIDIA's MIT notice stays in force for its code in nvgpu files |
| `kernel/LICENSE.nvgpu` | licence notice copied from the nvgpu source files in the R32.7.6 public sources | MIT |
| `bsp/patches/media/`, `examples/multimedia_gaps2/gst-*.patch` | this project: patches against NVIDIA's GStreamer plugin sources from the R32.7.6 and R36.4.4 public sources | the licence of the patched file (LGPL; MIT for the `nveglglessink` files) |
| `examples/multimedia_gaps2/LICENSE.nveglglessink` | copy of `LICENSE.libgstnveglglessink` in the R36.4.4 public sources (`gstegl_src`) | MIT |
| `kernel/dt/jetson-io/` | adapted from NVIDIA's add-on board overlays in the R32.7.6 public kernel sources; NVIDIA's copyright line is in each file | GPL-2.0-only |
| `examples/nvhost_translate_harness.c` (kernel test program) | this project | GPL-2.0-only |
| `rootfs/patches/pipewire/` | this project: patch against PipeWire (MIT) | MIT |
| `tests/qemu-models/*.patch` | this project: patch against `hw/usb/hcd-xhci.c` of QEMU 8.2.2 (LGPL-2.1-or-later) | LGPL-2.1-or-later |
| `examples/public_camera_app/` | this project: patch against NVIDIA's nvgstcapture source from the R32.7.6 public sources (MIT) | MIT |
| `examples/public_camera_source/`, `examples/camera_exif/gst-nvarguscamera-r32-capture-data.patch` | this project: patches against NVIDIA's nvarguscamerasrc source from the R32.7.6 public sources, and test programs | BSD-3-Clause |
| `examples/camera_exif/gst-jpeg-r32-exif.patch` | this project: patch against NVIDIA's nvjpeg plugin source from the R32.7.6 public sources | LGPL-2.0-or-later |
| `examples/nano_reborn_sdk/src/ffmpeg/patches/` | this project: patches against jetson-ffmpeg and jetson-nvmpi (MIT) | MIT |
| `examples/nano_reborn_sdk/src/ffmpeg/jnrhwenc.c` | this project: encoder that is compiled into FFmpeg | LGPL-2.1-or-later |
| `examples/graphics_desktop/egl_gbm/0001-choose-config-attrib-count.patch` | this project: patch against egl-gbm 1.1.0 with a fix of egl-gbm 1.1.1 (MIT) | MIT |
| `examples/graphics_desktop/gbm_cursor/include/` | two unchanged headers of Mesa 25.2.8 | MIT, notices in the files |
| `examples/nano_reborn_sdk/vpi2/*.patch` | this project: patch against NVIDIA's VPI Python bindings (`vpi3-python-src` 3.0.10) | BSD-3-Clause, text in `examples/nano_reborn_sdk/vpi2/LICENSES/` |
| `scripts/public_edition/patches/libnvv4l2-r32-plugin-dir.patch` | this project: patch against libv4l2 in the R32.7.6 public sources (LGPL-2.1-only) | LGPL-2.1-only |
| `examples/jetson_desktop/jetson-io/` | this project: patch against NVIDIA's Jetson-IO (MIT) | MIT |
| `examples/jetson_desktop/graphics_demos/` | this project: patch against the MIT-licensed sources of NVIDIA's graphics demos; also `Makefile.l4tsdkdefs`, which is MIT. The makefiles of the single demos are under NVIDIA's own licence and no part of them is here | MIT |
| `examples/oem_config/` | adapted from NVIDIA `nvidia-l4t-oem-config` 32.7.6 (BSD-3-Clause, GPL-2.0-only) and Ubuntu `oem-config` 24.04 (GPL-2.0-or-later); see `examples/oem_config/NOTICE` | as the originals |
| `examples/graphics_desktop/gnome/edition/greeter-org.gnome.Shell.desktop` | the file of Ubuntu's `gnome-shell` 46.0 package with another `Exec` line and a comment | GPL-2.0-or-later |
| `examples/nano_reborn_sdk/src/argus/nvargus-daemon.service` | follows the unit file of NVIDIA `nvidia-l4t-camera` 32.7.6, Copyright (c) 2016-2018 NVIDIA CORPORATION & AFFILIATES | BSD-3-Clause, text in `examples/oem_config/NOTICE`; the changes: MIT |
| `examples/nano_reborn_sdk/ggml/*.patch` | this project: patch against llama.cpp 0.9.0 | MIT, as llama.cpp |
| `examples/nano_reborn_sdk/LICENSE.cuda-samples-third-party` | this project: list of files by others in the CUDA samples, with the Boost Software License 1.0 | the licence text itself |
| `examples/nano_reborn_sdk/LICENSE.multimedia-api`, `examples/nvidia_gfx_r32_bundle/LICENSE.libv4lconvert-parts` | licence notices copied from the source files that the image's programs are built from | the notices themselves |
| `LICENSES/onnxruntime-parts.txt` | licence notices copied from cudnn-frontend, protobuf (utf8_range) and ONNX, for the ONNX Runtime builds | the notices themselves |
| `examples/nano_reborn_sdk/LICENSE.cuda-helper-math` | the notice of `Common/helper_math.h` of NVIDIA cuda-samples v11.8, for `cudaMath.h` of jetson-utils | BSD-3-Clause |
| `manifests/` | this project: lock files naming upstream files by URL, version, size and SHA-256 (no file content) | MIT |
| `examples/public_edition/artwork/` | this project: logo, wallpaper, indicator icon. They replace the Ubuntu logos in the images | MIT |
| `docs/images/desktop.png` | this project: screenshot of the desktop. It shows icons of Ubuntu's Yaru theme (Copyright 2018 Sam Hewitt) and the logos of Firefox, Chromium and LibreOffice | the icons: CC-BY-SA-4.0, https://creativecommons.org/licenses/by-sa/4.0/; the logos are trademarks of their owners; the rest: MIT |

No binary, firmware, library, document or logo of NVIDIA is in this repository. Upstream patch
authors keep their names and addresses in the patches that carry them.

## Video codecs in the images

H.264 and H.265 may be covered by patents in some countries. No patent licence comes with the images.

## What the build downloads

The build and the installer `nano-reborn-sdk` fetch these from their publishers and check each file's SHA-256:

| What | Publisher | Licence (the text shipped with the file applies) |
|---|---|---|
| `linux-7.2.8.tar.xz` | kernel.org | GPL-2.0-only with the syscall note |
| Jetson Linux R32.7.6 public sources | NVIDIA | GPL-2.0 kernel sources, MIT (most of nvgpu) and other open licences, per file |
| Jetson Linux R32.7.6 driver package, Jetson Linux R36.4.4 packages | NVIDIA | NVIDIA Jetson Linux licence |
| CUDA samples v11.8 and v12.9, `github.com/NVIDIA/cuda-samples`: sources and the programs built from them | NVIDIA | BSD-3-Clause; the text is `LICENSE` in the samples folder. `LICENSE.third-party` beside it names the files of others, such as Boost headers (BSL-1.0) and `linmath.h` (Apache-2.0) |
| CUDA, cuDNN, TensorRT, VPI, cuPVA, VisionWorks, and the sample programs in their packages | NVIDIA | CUDA EULA, cuDNN SLA, TensorRT licence notice, VPI SLA, cuPVA SLA, VisionWorks SLA; the installer shows each one and asks you to accept it |
| Ubuntu Base 24.04 and Ubuntu packages | Ubuntu archive | per package, `/usr/share/doc/<package>/copyright` |
| Firefox (Mozilla APT repository, unmodified, MPL-2.0; source: archive.mozilla.org), Chromium (xtradeb PPA), Thunderbird (Mozilla Team PPA; in the desktop kit only, not in the image) | the named repositories | per package |
| FFmpeg 9.0.2 | ffmpeg.org | LGPL-2.1-or-later (built without its GPL parts); the OpenCV builds link this one |
| PipeWire 1.0.5, source package | Ubuntu (Launchpad) | MIT; parts LGPL-2.1-or-later and GPL-2.0 |
| proot 5.4.1 (build tool, not in the image) | upstream project | GPL-2.0-or-later |
| jetson-ffmpeg, jetson-nvmpi, jetson-utils, jetson-inference, trt_pose, Jetson.GPIO, ONNX Runtime, CuPy, PyCUDA, Numba, pybind11 | upstream projects | MIT; PyCUDA also has Apache-2.0 parts from Thrust and a module from CPython (PSF licence); Numba BSD-2-Clause; pybind11 BSD-3-Clause |
| Python bindings of VPI (`vpi3-python-src` 3.0.10), built with this project's patch for VPI 2.4.8 | NVIDIA | BSD-3-Clause |
| PyTorch, torchvision, torchaudio, TensorRT open-source parts, OpenCV, llama.cpp, whisper.cpp, egl-gbm | upstream projects | BSD-3-Clause, BSD-2-Clause, Apache-2.0, MIT |
| Python wheels (NumPy, SymPy and others; list in `manifests/python-wheels.lock.json`) | PyPI | BSD, MIT, Apache-2.0 and others, per wheel; the NumPy wheel holds libgfortran of GCC (GPL-3.0-or-later with the GCC Runtime Library Exception; source: `gcc-libraries-8.3.1-2.1.1.el7.src.rpm`, vault.centos.org) |

Third-party repository keys are not stored here. The desktop kit build downloads them from their publishers and checks
each one against the fingerprint pinned in `scripts/jetson-desktop-kit.py`.
