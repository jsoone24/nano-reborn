# Building Nano Reborn

These are the steps from a fresh checkout to both images. All inputs are in this repository or are downloaded from their
publishers, with a pinned SHA-256 or a signed index. "What is missing" lists the exceptions.
Both images were built from an empty folder with `build-all.py`, in one run without a break.

## The short way

```sh
python3 scripts/build-all.py both      # or: full, modern
```

This runs all steps of sections 1 to 6. It first checks the host packages, the disk space, the memory and the user
namespaces, and names the command for whatever is missing. Before the first NVIDIA download it lists NVIDIA's licences and
asks whether you accept them. For a run without questions, read them first and add `--i-accept-nvidia-licences`.

Steps that do not need each other run at the same time, as far as processors and memory allow. `--jobs N`,
`--memory GB` and `--keep-free GB` set limits. Stop it with Ctrl+C and run the same command again to go on: it skips a
finished step only when the step's command, repository files, results and earlier steps are unchanged. `--plan` shows
what would run and why. Each step has a log and a record with its times in `artifacts/build-all/STEP/`. At the end it
prints the path and SHA-256 of each image and how to write it to a card.

`manifests/build-steps.json` is the list of the steps. The sections below explain them and are the way to run one by hand.

To rebuild only the kernel or the GPL and LGPL programs of a published image, use the source archive published beside
that image instead. It holds the exact kernel tarball, the ordered patch lists, the complete kernel configurations and
the source of each program.

## What is missing

- NVIDIA's packages. You download them yourself under NVIDIA's licences.
- The test batch that runs on a board.
- Old Firefox, Thunderbird and Chromium packages. Their publishers delete them, so you get the current versions.

## Folders

All steps write into the checkout, in folders that git ignores: `artifacts/`, `output/`, `downloads/`, `cache/`,
`third_party/` and `.local/`. Run every command in the root of the checkout.

Some compilers write the path of the checkout into the programs. If you want to pass your images on, put the checkout in
a folder without your name, for example `/srv/nano-reborn/tree`. `make_sdk_payload.py` counts the files with the path of
your home folder. `build-image.py` lists the files that name the checkout or your home folder in `host-paths.tsv`; with
`--release` it stops if there are any.

## 1. Host

- Linux x86-64; at least 16 GB RAM; about 130 GB of free disk for one edition or 175 GB for both, with all sources, caches
  and kernels. `build-all.py` counts in units of 2^30 bytes and asks for 115 to 119 of them for one edition and 163 for
  both. Tested with Ubuntu 24.04 in WSL 2, 12 processor threads and 24 GB RAM: both editions took 7 hours
  36 minutes.
- All host packages of all sections:

  ```sh
  sudo apt update
  sudo apt install bc binutils bzip2 ca-certificates cmake curl e2fsprogs g++ gcc gdisk git gpg gpgv kmod libelf-dev \
      libglib2.0-bin libpython3.12-dev libssl-dev libvulkan-dev libvulkan1 libwayland-bin libwayland-dev \
      libx11-dev libxcb1-dev libxml2-utils m4 make mesa-vulkan-drivers ninja-build openssh-client patch \
      perl pkg-config procps python3 python3-apt python3-packaging python3-setuptools python3-six \
      python3-typing-extensions python3-wheel python3-yaml shellcheck systemd tar xxd xz-utils
  ```

  `manifests/host-system.json` has the same list with the use of each package. The ones under `check_packages` serve
  only the checks at the end of the desktop kit (section 5): `libglib2.0-bin`, `libvulkan-dev`, `libvulkan1`,
  `libwayland-dev`, `libx11-dev`, `libxcb1-dev`, `libxml2-utils`, `mesa-vulkan-drivers`, `shellcheck` and `systemd`.
  Without them the kit is still built, and the checks that need them are reported as "not run".
- `python3 scripts/bootstrap-user-tools.py` downloads the cross compiler, QEMU, proot and the device-tree compiler
  listed in `manifests/host-tools.lock.json`, from Ubuntu's snapshot service or Launchpad if the archive no longer has
  that version. It checks each SHA-256 and unpacks them into `.local/toolchain` without root. `tools/with-env CMD` runs a
  command with that toolchain on `PATH`.
- `./tools/lab doctor` checks the host. Only its required checks count for the result; missing optional tools are normal.

## 2. Sources

```sh
python3 scripts/fetch-sources.py      # into downloads/, checked against manifests/sources.lock.json
python3 scripts/prepare-sources.py    # unpacks into third_party/sources/
```

This fetches Linux 7.2.8 from kernel.org, Ubuntu Base 24.04.5 arm64, proot, and NVIDIA's Jetson Linux R32.7.6
public sources and driver package from developer.nvidia.com. By downloading NVIDIA's files you accept NVIDIA's
licence for them.

Ubuntu packages are pinned in `manifests/rootfs-packages.lock.json` and `manifests/edition-base-packages.lock.json`; the
builder fetches them from the Ubuntu ports archive and checks every SHA-256.

## 3. Kernel

```sh
python3 scripts/kernel_sources.py artifacts/kernel-sources
for v in v116.9 v97; do scripts/build-release-kernel.sh artifacts/kernel-sources artifacts/release-kernel/$v $v; done
```

`v116.9` (release 7.2.8-jnr116) is the default kernel of the images, `v97` (7.2.8-jnr97) the fallback entry of the start
menu. `manifests/kernel-jnr116-build-chain.json` lists the patches and configuration fragments of both in order, each with
its SHA-256. `v97` is the first part of the `v116.9` list plus a short list of its own (`own_steps`): later camera fixes that
change modules only.

Each kernel has these two device trees in `/boot/nano-reborn/KERNEL/`. The start menu uses `tegra210-p3450-0000-nvgpu-argus.dtb` for
both kernels: it describes the two CSI cameras and turns on the image processor for NVIDIA's camera daemon. The daemon starts
only with this tree. `tegra210-p3450-0000-nvgpu.dtb` has the cameras for V4L2 programs only; to use it, change the `FDT` line
of the entry in `/boot/extlinux/extlinux.conf`.

`v116.9` has a third one, `tegra210-p3450-0000-nvgpu-argus-oc1.dtb`: the first tree plus over-current alarm 1. NVIDIA's
device tree has this alarm only for modules 3448-0000-300, 3448-0002-300, 3448-0003-400 and later. The image starts without
it. On the board, `nano-reborn-oc1-select.service` (`examples/oc1_select/`) reads the part number in the module EEPROM and, for
these modules, changes the `FDT` line of the default entry once, for the next start. It leaves an entry with any other device
tree as it is, and so do the fallback entries: they keep the tree without the alarm. When the next start uses
another tree, because the user had to choose a fallback entry, the service puts the old line back and leaves it. That needs a
serial cable: the U-Boot of R32.7.6 for this board has no display and no USB keyboard, and nothing changes the menu when the
default entry hangs. Without a cable, take `-oc1` out of the `FDT` line on a PC. `/etc/nano-reborn/oc1-select.off` switches the
service off.

- `kernel_sources.py` puts the build input together from this repository and the downloads of section 2: the Linux archive,
  the patches in order, the fragments, and NVIDIA's nvmap of R32.7.6 with our patches. The source archive published beside an
  image has the same layout and can be used in its place.
- `build-release-kernel.sh` applies every patch without fuzz, makes the configuration (arm64 `defconfig`, then the
  fragments, then `olddefconfig`), and builds the kernel, the modules, the device trees and NVIDIA's GPU driver `nvgpu.ko`
  with the cross compiler of section 1. `JOBS` sets the number of parallel jobs.

The image takes `install/` and `nvgpu.ko` of each output, and makes the kernel headers from its `build/` and source folders.
Keep the whole folder, about 8 GB per kernel. All modules come from this build; there are no separate module packages. The
image step copies the options of two modules from `kernel/module-updates/policy-4/spec.json`.

## 4. Root file system

There is no separate step. `scripts/build-image.py` (section 6) unpacks Ubuntu Base and installs the packages of
`manifests/image-packages.lock.json` (name, version, address, size and SHA-256 of each) with one apt run inside the
new root. It downloads the packages into `cache/image-debs`, about 2.0 GB.

The arm64 programs of the root run under QEMU user emulation in a user namespace, so no step needs root rights.
Requirements:

- Linux 6.7 or newer on the build machine;
- permission to make user namespaces. Ubuntu 24.04 restricts them:
  `sudo sysctl kernel.apparmor_restrict_unprivileged_userns=0`;
- a file system with user extended attributes (ext4, btrfs, xfs). The owner of each file is kept there until the image is
  written.

Section 5 also uses the smaller root of `scripts/rootfs-tool.py` in `output/rootfs/noble-arm64`.

## 5. Bundles and kits

Run the steps in this order from an empty checkout. Both editions need both CUDA trees, because the SDK kit uses tools
of each. Each one reads only what the sections before and the steps above it
made. The licence option means that you have read and accept NVIDIA's licences. Some steps also download NVIDIA files
without that option: the R36.4.4 public sources and packages from NVIDIA's Jetson repository.

```sh
# 1. host tools and the small Ubuntu root (sections 1, 2 and 4)
python3 scripts/bootstrap-user-tools.py
python3 scripts/fetch-sources.py
python3 scripts/prepare-sources.py
scripts/build-proot
python3 scripts/rootfs-tool.py prepare
python3 scripts/rootfs-tool.py packages

# 2. inputs
python3 scripts/fetch-ubuntu-index.py
for layer in glvnd x11 drm wayland gst-core gst-media v4l media-platform media-ipc media-window media-font media-gtk gst-dev; do
    python3 scripts/fetch-runtime-layer.py $layer
done
python3 scripts/nvidia_gfx_bundle.py fetch --i-accept-nvidia-licences
python3 scripts/nvidia-full-toolchain.py gcc11 artifacts/nvidia-full-toolchain
python3 scripts/stage-nvidia-inputs.py fetch full --i-accept-nvidia-licences
python3 scripts/stage-nvidia-inputs.py stage full artifacts/nvidia-full-bundle/stage-jetson
python3 scripts/stage-nvidia-inputs.py fetch modern --i-accept-nvidia-licences
python3 scripts/stage-nvidia-inputs.py stage modern artifacts/nvidia-modern-j122/stage-cuda129

# 3. libraries from NVIDIA's published source
python3 scripts/public_edition/build_gstnvvideo4linux2_r32.py artifacts/public-edition/gstnvvideo4linux2-r32
python3 scripts/public_edition/build_nvidia_lgpl.py artifacts/public-edition/nvidia-lgpl

# 4. graphics and video bundles
python3 scripts/nvidia-gfx-r36-bundle.py build artifacts/public-edition/bundle-h9
python3 scripts/nvidia-full-gfx-r32-bundle.py build artifacts/public-edition/bundle-g5

# 5. SDK kit: samples and camera programs, into artifacts/nano-reborn-sdk/build-TIME
python3 scripts/nano-reborn-sdk-kit.py build

# 6. parts for the desktop and the camera
bash examples/multimedia_gaps2/d05_build_nveglglessink.sh
bash examples/multimedia_gaps2/c05_build_jnr_egl_x11.sh
bash examples/multimedia_gaps2/d03/d03_build.sh
bash examples/hwenc/build.sh
bash examples/graphics_desktop/egl_gbm/build-egl-gbm.sh
python3 scripts/public_edition/prepare_swaps.py
```

What each build reads from earlier steps, besides the cross compiler:

| Build | Reads |
|---|---|
| `build_gstnvvideo4linux2_r32.py` | R32.7.6 public sources and driver package (section 2), runtime layers, the small Ubuntu root |
| `build_nvidia_lgpl.py` | R32.7.6 public sources and driver package (also `nvidia-l4t-camera`, for the linker), the packages of `nvidia_gfx_bundle.py fetch`, the Ubuntu index. No bundle, no SDK kit, no CUDA tree |
| `nvidia-gfx-r36-bundle.py` | the fetched packages, `nvidia-lgpl` |
| `nvidia-full-gfx-r32-bundle.py` | R32.7.6 public sources and driver package, `gstnvvideo4linux2-r32`, `nvidia-lgpl` |
| `nano-reborn-sdk-kit.py build` | both bundles, `nvidia-lgpl`, both CUDA trees, gcc 11, the Ubuntu index, the R32.7.6 driver package and kernel sources |
| `d05_build_nveglglessink.sh` | `nvidia-lgpl`, the fetched packages, the CUDA 12.9 tree, the Ubuntu index |
| `c05_build_jnr_egl_x11.sh`, `build-egl-gbm.sh` | the Ubuntu index |
| `d03_build.sh` | the finished SDK kit build, `bundle-g5`, the Ubuntu index |
| `examples/hwenc/build.sh` | the Jetson Multimedia API package of R36.4.4 (two headers), the Ubuntu index |
| `examples/argwd/build-debs.sh` | the runtime layer `gst-dev` (EGL headers) |
| `prepare_swaps.py` | R32.7.6 public sources, the Ubuntu index |

`bundle-h9` and `bundle-g5` may each hold only one `gfx-*` folder. When you build a bundle again with other contents,
its folder gets another name: remove the old folder first.

Before you repeat a step by hand, remove its old result. These steps stop when it exists: `rootfs-tool.py prepare`,
`nvidia-full-toolchain.py gcc11`, the `stage` commands, `kernel_sources.py`, `build-release-kernel.sh`,
`jetson-desktop-kit.py kit`, `build-pipewire.py`, `nvidia-modern-pytorch-wheel.py` and `source_archive.py build` (or give it
`--replace`). After you stop `prepare-sources.py` or `fetch-runtime-layer.py`, remove the folder it was unpacking: the next
run would take the incomplete folder as finished. `build-all.py` does all this itself.

`manifests/nvidia-gfx-bundles.lock.json` lists each NVIDIA package with its address, size and SHA-256, and each file
taken from it. `fetch` also downloads the two packages under `image_packages` (`nvidia-l4t-gbm` and `nvidia-l4t-wayland`),
which `scripts/build-image.py` reads for the desktop. The files are copied unchanged. `build_nvidia_lgpl.py` builds
the other open-source libraries of the bundles, the SDK kit and the camera programs from NVIDIA's published source. It
takes interface headers from packages of NVIDIA's Jetson repository; `HEADER_FROM` in the script names them. The camera
source plugin `nvarguscamerasrc` is one of these libraries. It has two patches, applied in this order: the one in
`examples/public_camera_source` ends the stream with an error message when the camera service stops, and the one in
`examples/camera_exif` puts the capture data on each frame. When you change the first patch, make the second one again on
top of it: the build allows no fuzz. The header
`gstnvexifmeta.h` is not in NVIDIA's public sources, so the EXIF data of photos comes from this project's own code in
`examples/camera_exif`. Its host tests are in `examples/camera_exif/test`; the ones of the video sinks are in
`examples/multimedia_gaps2/video_sink_test`.

Desktop kit:

```sh
python3 scripts/jetson-desktop-kit.py fetch
python3 scripts/jetson-desktop-kit.py kit artifacts/public-edition/desktop-kit
```

- **Ubuntu packages** are pinned in `manifests/jetson-desktop-packages.lock.json`.
- **Firefox, Thunderbird and Chromium** come from the Mozilla APT repository, the Mozilla Team PPA and the xtradeb PPA.
  These delete old versions, so `fetch` takes the current ones from their signed indexes and keeps those in
  `artifacts/jetson-desktop/`. The kit's `lock.json` records the versions you got.
  Thunderbird is not in the image; its launcher installs it on first use.
- **Signing keys** are downloaded from the publishers and checked against the fingerprints in `TP_FPR` in
  `scripts/jetson-desktop-kit.py`.
- **Power modes** are written by `scripts/nvpmodel_conf.py` from NVIDIA's public developer guide and the kernel sources.
  No NVIDIA configuration file is read.

PipeWire (Ubuntu's source package with one patch) and the camera watchdog:

```sh
python3 scripts/build-pipewire.py
bash examples/argwd/build-debs.sh
```

`build-pipewire.py` compiles inside an emulated arm64 Ubuntu root. It took 1 h 24 min with eight jobs beside other steps.

### Open-source components

`scripts/nano-reborn-sdk-kit.py` builds them one by one. Each command makes a folder `artifacts/nano-reborn-sdk/NAME-TIME`,
and later steps take the last one in name order. Remove the folder of a build that failed, or it may be taken.
`NR_JOBS` sets the number of parallel jobs. Run them after the steps above, in this
order:

```sh
python3 scripts/fetch-python-wheels.py
tools/with-env bash examples/public_libcudla/build.sh artifacts/public-libcudla
KIT=scripts/nano-reborn-sdk-kit.py
python3 $KIT sources            # pinned archives and source checkouts
python3 $KIT ffmpeg             # in the image; all OpenCV builds link it, so it comes first
python3 $KIT opencv             # OpenCV 4, in the image
python3 $KIT opencv5cpu         # OpenCV 5 without CUDA, in the image
python3 $KIT ggmlapps           # llama.cpp and whisper.cpp: in the image; their CUDA parts go into the SDK payload
python3 $KIT opencv5            # the rest goes into the SDK payload: OpenCV 5 with CUDA
python3 $KIT cupy
python3 $KIT pycuda
python3 $KIT numba              # Modern
python3 $KIT ort                # ONNX Runtime
python3 $KIT jetson-utils       # Modern; Full takes it from jetson-inference
python3 $KIT jetson-inference   # Full
```

### PyTorch

Both builds run on x86-64 with a cross compiler and make code for the Nano's GPU (sm_53) only. PyTorch's source is not
changed. `ccache` is used when it is installed. The base root file system of section 4 supplies the arm64 Python
library.

Sources, and the cuBLAS files for the CUDA trees of step 2 above:

```sh
python3 scripts/fetch-python-wheels.py
for v in 2.7.1 2.14.1; do python3 scripts/nvidia-pytorch-inputs.py source $v; done
for e in full modern; do python3 scripts/nvidia-pytorch-inputs.py stage $e --i-accept-nvidia-licences; done
```

`manifests/nvidia-pytorch-inputs.lock.json` pins the source commits, a SHA-256 over all source files and the cuBLAS
archives. The `stage` step of `nvidia-pytorch-inputs.py` adds the cuBLAS headers of the CUDA release: PyTorch chooses
cuBLAS features by the CUDA version, and the headers of the older Jetson cuBLAS lack some of the names. PyTorch is
linked to, and runs with, the Jetson cuBLAS libraries.

Full edition, PyTorch 2.7.1 with CUDA 11.8 (the number after the log name is the count of parallel jobs):

```sh
SRC=third_party/sources/pytorch-2.7.1 OUT=artifacts/nvidia-full-pytorch
python3 scripts/nvidia-full-pytorch-kineto.py native $SRC
python3 scripts/nvidia-full-pytorch-kineto.py configure $SRC $OUT/build
python3 scripts/nvidia-full-pytorch-kineto.py build $OUT/build $OUT/build-log 8
python3 scripts/nvidia-full-pytorch-kineto.py wheel $SRC $OUT/build $OUT/wheel
python3 scripts/nvidia-pytorch-inputs.py wheelhouse full $OUT/wheel/torch-2.7.1-cp312-cp312-linux_aarch64.whl
```

Modern edition, PyTorch 2.14.1 with CUDA 12.9:

```sh
SRC=third_party/sources/pytorch-2.14.1 OUT=artifacts/nvidia-modern-pytorch
python3 scripts/nvidia-modern-pytorch-configure.py native $SRC
python3 scripts/nvidia-modern-pytorch-configure.py configure $SRC $OUT/build
python3 scripts/nvidia-modern-pytorch-build.py $OUT/build $OUT/build-log 8
python3 scripts/nvidia-modern-pytorch-wheel.py $SRC $OUT/build $OUT/wheel
python3 scripts/nvidia-pytorch-inputs.py wheelhouse modern $OUT/wheel/torch-2.14.1-cp312-cp312-linux_aarch64.whl
```

The build step stops itself when memory or disk space runs low; run the same command again to go on. `MAX_JOBS` limits
the jobs of the `native` step. The `wheelhouse` step puts the wheel where the torchvision and torchaudio build
looks for it. When both wheels are there:

```sh
python3 scripts/nano-reborn-sdk-kit.py pyext      # torchvision and torchaudio for both editions
python3 scripts/nano-reborn-sdk-kit.py cppext     # a test: compiles a small PyTorch extension
```

### SDK payload and lock

CUDA, cuDNN, TensorRT and VPI are not in the image. `nano-reborn-sdk install` downloads them on the board after the user
accepts NVIDIA's terms. The image carries the list of these downloads (the lock) and a tar with our builds that need them.

```sh
python3 scripts/nvidia-full-trt-oss-jetson.py artifacts/public-edition/tensorrt-python    # TensorRT's Python module, Full
python3 scripts/nano-reborn-sdk-kit.py vpi2                # VPI 2.4.8: our library without PVA, Python modules
python3 scripts/nano-reborn-sdk-kit.py samples             # every CUDA and cuDNN sample; the ready CUDA programs
python3 scripts/public_edition/make_sdk_licences.py save artifacts/public-edition/licence-texts
python3 scripts/public_edition/make_sdk_lock.py fetch      # 6.4 GB of NVIDIA archives; takes those that are there already
python3 scripts/public_edition/make_sdk_payload.py full
python3 scripts/public_edition/make_sdk_payload.py modern
python3 scripts/public_edition/source_archive.py build artifacts/public-edition/sources
```

The `samples` command makes the sample trees of both editions and builds every sample with `jnr-samples`, the program that
users run on the board. `samples.json` has the result of each one. With one job (`JOBS`) it took about 10 minutes for Full
and 20 minutes for Modern, and
`samples OUT_DIR --only NAME...` builds a few samples as a test. Only programs whose sources may be passed on go into the payload.

`manifests/public-edition/sdk-archives.json` lists the NVIDIA archives with address, size, SHA-256 and the place of their
files. `make_sdk_payload.py` stops and names the command of each missing input. The source archive also reads the kernel
configurations of section 3. `python3 scripts/nano-reborn-sdk-kit.py lock` checks that both images have every Ubuntu
package that the components need.

The bundles, the CUDA trees and the caches contain NVIDIA files. Keep them for your own use. The image step below stops
when it finds an NVIDIA file that may not be passed on.

## 6. Image

    python3 scripts/build-image.py EDITION OUT_DIR

EDITION is `full` or `modern`. OUT_DIR must be empty and needs about 25 GB. The kernels are taken from
`artifacts/release-kernel/v116.9` and `artifacts/release-kernel/v97`; `--kernels DIR` names another folder.
A build takes hours, because the package scripts run under emulation: about two on a busy desktop computer.

`manifests/image-parts.json` is the list of everything that goes into an image. Each part has its input paths, its
image paths and the command that builds it. The tool

1. checks that every part is there. It stops and names the build command of each missing part. It also refuses parts
   with NVIDIA files that the allowlist (step 4) does not name. From the records of `build-all.py` it lists the steps whose
   scripts have changed since they ran; this is only a note. Without these records it cannot tell. `build-all.py` itself runs
   such steps again first;
2. installs the packages, then adds the other parts in the order of the list. It stops when a component in the image or in
   its SDK payload has no licence text;
3. rebuilds the shared caches, starts the programs that the parts name under `start` (for example `ffmpeg-nvmpi -version`)
   and stops if one of them does not start, and removes what must be unique on each board (SSH host keys, machine id,
   certificates);
4. compares the SHA-256 of every file with the members of the NVIDIA packages it was built from. An NVIDIA file outside
   `manifests/public-edition/vendor-allowlist.json` stops the build. So does a file that a part lists under `vendor` and that
   is not byte for byte NVIDIA's. This covers all files of both driver bundles; the ones that are not NVIDIA's (Ubuntu
   libraries, project builds and scripts) are listed by name under `not_vendor`. An entry of either list without a file stops
   the build too;
5. writes the ext4 file system and the GPT disk image with fixed identifiers and times.

OUT_DIR then holds `nano-reborn-EDITION.img`, the file system as the folder `root`, `origin.tsv` (path, SHA-256 and source
of every file) and `build.json`.

`/etc/nano-reborn/edition.json` holds a build id: a hash of the repository files and of all files that the parts supply.

`--check` does only step 1. `--allow-missing PART` leaves one part out on purpose and may be repeated;
such an image is for tests only, and its `/etc/nano-reborn/edition.json` names what was left out. `--root-only` stops
before step 5. To remove OUT_DIR use `unshare --user --map-root-user rm -rf OUT_DIR`.

## 7. Checks and release files

    python3 scripts/compare-image.py OUT_DIR/root REFERENCE --list 20

compares a root with another tree, for example an unpacked published image, and counts the same, different, missing and
extra files of each group. `--map` takes a table with the group, mode and owner of each reference path. File
capabilities are compared too, so unpack the reference with its extended attributes.

`scripts/public_edition/source_archive.py` builds the source archive that is published beside each image. It takes the
kernel configurations from the output folders of section 3. It has to exist before section 6, because the image takes
`SOURCES.json` from it.

The images also hold unchanged Ubuntu programs from about 1250 source packages, many under the GPL or LGPL. Their source
has to be offered in the same place as the images. Ubuntu's archive is not enough: it deletes replaced versions. Each
image lists its source packages in `/usr/share/doc/nano-reborn/UBUNTU-SOURCES.tsv`. For a release, with FULL and MODERN as
the output folders of section 6, built with `build-all.py --release` or `build-image.py --release`:

    python3 scripts/public_edition/ubuntu_source_packages.py fetch output/ubuntu-sources \
        {FULL,MODERN}/root/usr/share/doc/nano-reborn/UBUNTU-SOURCES.tsv
    python3 scripts/public_edition/ubuntu_source_packages.py pack output/ubuntu-sources output/release
    tar --sort=name --owner=0 --group=0 --numeric-owner --mtime=@0 -C artifacts/public-edition -cJf output/release/nano-reborn-sources-BUILD.tar.xz sources

`fetch` downloads about 8 GB. Publish all files of `output/release` on the same page as the images, add them to the page's
`SHA256SUMS`, and keep them there at least as long as the images. The texts in the images name these file names.

Mozilla allows copies of Firefox only unchanged and in the most recent version. Build the desktop kit again right before
a release, and compare its `lock.json` with Mozilla's current version.

## 8. Flashing

Write the image to a 32 GB or larger microSD card with Raspberry Pi Imager ("Use custom", no OS customisation) or
balenaEtcher. Check the SHA-256 first; `build.json` has it. On a Linux command line, `lsblk` before and after you insert
the card shows its name. Take the whole device, not a partition. A wrong name destroys the data on that disk:

    sudo umount /dev/sdX*
    sudo dd if=OUT_DIR/nano-reborn-EDITION.img of=/dev/sdX bs=4M conv=fsync status=progress

The images never touch the board's QSPI bootloader.
