# Nano Reborn

[Build](docs/BUILD.md) · [Compare editions](#editions) · [Known limits](#known-limits) · [한국어](README.ko.md)

Nano Reborn runs Ubuntu 24.04 on the original 4 GB Jetson Nano Developer Kit (T210).
NVIDIA's last release series for this board, Jetson Linux R32, used Linux 4.9 and Ubuntu 18.04.
We ported the GPU, video, camera and board drivers to Linux 7.2.8.

We flashed the Full and Modern images of this version to microSD cards and tested both on a Jetson Nano B01.
See [what was tested](#what-was-tested) for details.

![PyTorch running on the Nano's GPU in the Modern edition](docs/images/desktop.png)

> Nano Reborn is an independent community project. It is not affiliated with, endorsed by or sponsored by NVIDIA or
> Canonical. NVIDIA, Jetson, JetPack, CUDA, Tegra, TensorRT and Ubuntu are trademarks of their respective owners.
> These names identify compatible hardware and software.
> The images are a modified system, not Ubuntu as Canonical publishes it.

## Editions

Choose **Full** if you need TensorRT. Choose **Modern** for CUDA 12.9 and PyTorch 2.14.1.
Both editions boot from a microSD card. You install the NVIDIA SDK separately after first boot.

| | Full | Modern |
|---|---|---|
| Separate SDK download | 3.8 GB | 3.4 GB |
| CUDA | 11.8 | 12.9 |
| cuDNN | 8.6.0 | 9.10.2 |
| TensorRT | 8.5.2 | Not included |
| PyTorch | 2.7.1 | 2.14.1 |
| Image size (`.img`) | 18.1 GB | 17.6 GB |

Both editions use the R36.4.4 user-space GPU driver with the ported `nvgpu` kernel driver.
They support GNOME, hardware video decoding, the R32 encoder, CSI cameras through Argus,
VPI, OpenCV, the container runtime and power modes. Board interfaces include HDMI,
DisplayPort, USB 3, Ethernet, Bluetooth, USB Wi-Fi and the 40-pin header.

## Write the card

You need a microSD card of **32 GB or more**, a 5 V, 4 A barrel-jack power supply
and a heatsink. We recommend a fan. The images leave the QSPI bootloader unchanged.

Download an image from the [releases](https://github.com/jsoone24/nano-reborn/releases), or [build one](#build-the-images). Each image is split into two parts.
Download both parts and `SHA256SUMS`, then check and join them. On Linux, for Full:

```sh
sha256sum -c SHA256SUMS --ignore-missing
cat nano-reborn-full-*.img.xz.part* > nano-reborn-full.img.xz
```

On Windows, in Command Prompt:

```bat
copy /b nano-reborn-full-6fd8d732318d.img.xz.part00+nano-reborn-full-6fd8d732318d.img.xz.part01 nano-reborn-full.img.xz
```

For Modern, use the Modern file names. **Writing the image erases the card.** Check the selected drive before you start.

Write the `.img.xz` or `.img` file with balenaEtcher or Raspberry Pi Imager.
Insert the card into the Nano, connect a display, keyboard and network, then follow the setup prompts.

## Install the NVIDIA software

The desktop, video and camera functions work before SDK installation. The images include
a [limited set of driver and firmware files](manifests/public-edition/vendor-allowlist.json)
from Jetson Linux packages, unchanged and accompanied by NVIDIA's licence.
GPU Python modules such as `torch` display installation instructions until the SDK is ready.

After first boot, connect to the network and let the system clock synchronize.
The SDK takes about 7.2 GB of disk space, and the installer needs about 8.2 GB free while it works. On the Nano, check the
space required and start the installer.

```sh
nano-reborn-sdk status
sudo nano-reborn-sdk install
```

The installer displays each applicable NVIDIA licence for you to review and accept.
The agreement is between you and NVIDIA. Nano Reborn does not accept the terms on your
behalf or redistribute the SDK packages. NVIDIA no longer publishes the TensorRT 8.5.2 agreement, so for TensorRT
the installer shows the notice inside the packages, after the download and before it installs anything.

The installer checks free space, downloads the files from NVIDIA and verifies their sizes
and SHA-256 hashes. It installs most libraries under `/opt/nano-reborn/sdk/`. NVIDIA libraries and
programs remain unchanged. The [edit list](manifests/public-edition/kit211-installer-edits.json)
identifies the sample and build files that receive text changes.

- Run `nano-reborn-sdk verify` to check the installed files.
- For an offline installation, run `sudo nano-reborn-sdk install --from DIR` with the downloaded files in `DIR`.
- Run `sudo nano-reborn-sdk remove` to remove the files installed by this tool.

## Known limits

### Video and display

- Hardware encoding uses the R32 encoder. The R36 encoder failed in our tests on the Nano and is not in the image.
  The elements `nvv4l2h264enc` and `nvv4l2h265enc` start the R32 encoder. They copy every frame, so they need more
  CPU time than NVIDIA's own.
- `jnr-hwenc` reads raw frames from stdin and writes H.264 or H.265 to stdout.
  With the bundled `/opt/nano-reborn/sdk-kit/ffmpeg/bin/ffmpeg`, use
  `-c:v h264_jnrhwenc` or `-c:v hevc_jnrhwenc`.
- The encoder refuses very small frames: H.264 failed at 32x32 and H.265 at 80x80 and below. H.264 can also hang on
  frames smaller than 320x240 that contain only random noise.
- HDMI supports 4K at 60 Hz. While the display is on, this mode holds the memory clock
  at 1600 MHz and draws about 0.6 W more power.
- Protected video (VPR) is unsupported.

### Cameras

Only one process at a time can open a CSI camera. The fallback kernel (`v97`), the
second boot menu entry, is for recovery. It starts CSI cameras, but it lacks some of the error recovery of the
default kernel, and its JPEG engine is off.

### GPU and board tools

- `import vpi` loads VPI 2.4.8 with CPU and CUDA support. It needs NVIDIA's cuPVA 2.3.0, whose licence allows test and
  development, not production systems. VPI 1.2.3 is there for C and C++ programs; start them with `jsdk-vpi1-run`.
  VPI 3 is not included.
- NVIDIA's samples come with the SDK; `jnr-samples list` shows them. VisionWorks 1.6 comes without its SFM and
  Tracking modules. A few NVIDIA samples do not run on this board, among them
  `simpleVulkan`, `matrixMul_nvrtc` and the VisionWorks sample `nvx_sample_opencv_npp_interop`.
- On Modern, NVIDIA's cuFFT 11 fails with `CUFFT_INTERNAL_ERROR` for some sizes on this GPU, also through PyTorch and
  CuPy. In our tests 2D transforms of 1024x1024 worked, and 1080x1920 and 2048x2048 failed.
- CUPTI tracing and the Nsight tools are unavailable. Enabling CUDA activity in `torch.profiler` causes it to fail.
- `nvpmodel`, `jetson_clocks` and `tegrastats` are Nano Reborn's own programs. Some options and the output differ from
  NVIDIA's; `-h` lists the options. `jetson-io` is NVIDIA's MIT-licensed tool with our changes. They are not NVIDIA products.

### Networking and first login

- The onboard RTL8168h Ethernet controller sometimes stops receiving data. The cause is unknown.
  A monitoring service resets the link up to three times per hour.
- The board has no battery-backed clock. The time may be incorrect until the system connects to the network.
- Package lists refresh for about three minutes after first login. Software Updater may open.
  New SSH connections can fail for a few minutes while OpenSSH updates.
- Clicking the Mail icon installs Thunderbird from the Mozilla Team PPA on Launchpad on first use.

### What was tested

| Test scope | Coverage |
|---|---|
| This version on B01, both editions | First-boot setup, SDK installation (removal on Modern only), GPU libraries, a CSI camera, hardware video, NVIDIA's samples, VisionWorks, HDMI desktop, Ethernet and restart |
| Earlier builds only | Power modes, USB connection to a PC, the fallback kernel, suspend, sustained load, storage, DisplayPort and Bluetooth pairing |
| Untested | A02 board and fan control |

## Build the images

This repository contains kernel patches, configuration files, build scripts, the SDK installer,
board tools and tests. It contains no images and no NVIDIA binaries.

You need an x86-64 Linux host with at least 16 GB of RAM and about 175 GB of free disk space for both editions. We tested
with Ubuntu 24.04 in WSL 2 and 24 GB of RAM. Run:

```sh
python3 scripts/build-all.py both      # or: full, modern
```

It downloads the sources and packages from their publishers, checks them and builds the images. Before the first NVIDIA
download it lists NVIDIA's licences and asks whether you accept them.

We built both editions from an empty folder in one run without a break. It took 7 hours 36 minutes on a PC with 12 processor
threads. Your image may have a different SHA-256 from ours, because the compilers do not write every file the same way each time.
The [build guide](docs/BUILD.md) explains each step and [what is missing](docs/BUILD.md#what-is-missing).

If you pass an image on, publish its source archives beside it: `nano-reborn-sources-*` for what the project builds and
`nano-reborn-ubuntu-sources-*` for the unchanged Ubuntu packages and Chromium. The
[build guide](docs/BUILD.md#7-checks-and-release-files) shows how to make them.

On a [configured build host](docs/BUILD.md#1-host), run the unit tests from the repository root.

```sh
python3 -m unittest discover -s tests
```

## Video codecs

The images can decode and encode H.264 and H.265. Patents may cover these formats in some countries.
No patent licence comes with the images. If you use them commercially, check whether you need one.

## Licence

- Project code, tools, tests and documentation: MIT ([LICENSE](LICENSE)), unless the SPDX line of a file names another licence.
- Kernel patches, kernel configuration and device-tree changes under `kernel/`: [GPL-2.0-only](LICENSES/GPL-2.0-only.txt).
- Patches to other projects follow the licence of the patched file. See [NOTICE](NOTICE) and [THIRD_PARTY.md](THIRD_PARTY.md).

Copyright (c) 2026 Nano Reborn contributors.
