# Kernel

Everything in this folder is GPL-2.0-only. Most nvgpu files that the patches change have NVIDIA's MIT notice; it stays
in force for NVIDIA's code in them ([LICENSE.nvgpu](LICENSE.nvgpu)). "Origin and licences" below names the sources.

| Folder | What |
|---|---|
| `patches/` | patches to Linux 7.2.8, to NVIDIA's published nvgpu and nvmap drivers, and to the Tegra board support |
| `patches/public-7.2/` | the versions of single patches that the published images use in place of the numbered ones |
| `patches/fallback-7.2/` | the parts of later camera patches that the fallback kernel `v97` uses |
| `configs/` | configuration fragments |
| `module-updates/policy-4/` | the module options that the images set |
| `dt/` | the changes made to a device tree after the build |
| `dt/jetson-io/` | device tree overlays of the add-on boards that Jetson-IO offers |

`manifests/kernel-jnr116-build-chain.json` lists the steps and patches of the two release kernels in order. The source
archive beside each published image holds the exact patch series and the complete configuration of its kernels.
`scripts/kernel_sources.py` and `scripts/build-release-kernel.sh` build both kernels; [docs/BUILD.md](../docs/BUILD.md)
section 3 describes the steps.

Comments name a patch by its number: `BSP 0035` is `patches/bsp-7.2/0035-*`, and `DT 0020` is
`patches/nvmap-integration-7.2/0020-*`. The nvgpu patches are in `patches/nvgpu-7.2/`, or in `patches/public-7.2/` with
the prefix `nvgpu-`.

## Origin and licences

The patches are changes that the Nano Reborn contributors made in 2026 to the files they name. Many patch files have no
header of their own; this section is the statement for them. No patch removes a copyright or licence notice of somebody
else. Files that a patch adds have an SPDX line.

| Patches | Change | Licence of the changed files |
|---|---|---|
| `bsp-7.2`, `dmabuf-7.2`, `fallback-7.2`, `fuse-7.2`, `identity-7.2`, `modern-cma`, `modern-dma`, `vma-7.2`, `public-7.2` without the prefix `nvgpu-` | Linux 7.2.8 | GPL-2.0-only, or the GPL-2.0-compatible licence in the file |
| `nvmap-7.2` | nvmap of Jetson Linux R32.7.6, Copyright (c) 2009-2022 NVIDIA CORPORATION | GPL-2.0-only |
| `nvmap-integration-7.2` | the same nvmap inside Linux 7.2.8, and Linux device trees | GPL-2.0-only, or the licence in the device tree file |
| `nvgpu-7.2`, `public-7.2/nvgpu-*` | nvgpu of Jetson Linux R32.7.6, Copyright (c) 2011-2023 NVIDIA CORPORATION | MIT (most files) and GPL-2.0-only (mainly `os/linux`) |

Some patches contain or follow code, tables, structures or request numbers of other GPL-2.0 sources. Where the added file
does not repeat the copyright line, this list gives it:

| Patches | Source | Copyright |
|---|---|---|
| `BSP 0008`, `0011`, `0085`, `0116`, `0118`, `0123`, `0128`, `0129`, `0131`, `0134`, `0197`, nvgpu `0032` | user interface of the R32.7.6 host1x driver (`include/uapi/linux/nvhost_ioctl.h`, `drivers/video/tegra/host/`) | (c) 2010-2022 NVIDIA CORPORATION |
| `BSP 0087` | R32.7.6 `tegra-v4l2-camera.h`, `sensor_common.c` | (c) 2017-2020 NVIDIA CORPORATION |
| `BSP 0199` | R32.7.6 `tegra21x_la.c`, `la_priv.h`, `mc-regs-t21x.h` | (c) 2012-2018 NVIDIA CORPORATION |
| `BSP 0206`, `DT 0021`, `dt/jetson-io/` | R32.7.6 device trees of the Jetson Nano (`hardware/nvidia/platform/t210/porg`) | NVIDIA CORPORATION |
| `BSP 0207` | R32.7.6 host1x activity monitor | (c) 2012-2017 NVIDIA CORPORATION |
| `public-7.2/0001` | R32.7.6 Linux 4.9 `arch/arm64/mm/cache.S` | (c) 2001 Deep Blue Solutions Ltd., (c) 2012 ARM Ltd. |
| `public-7.2/nvgpu-0028` | R32.7.6 `tegra210-dvfs.c` | (c) 2014-2019 NVIDIA CORPORATION |
| nvgpu `0040` | R32.7.6 `governor_pod_scaling.c` | (c) 2012-2020 NVIDIA CORPORATION |
| nvgpu `0041`, `0067`, `public-7.2/nvgpu-0042` | R36.4.4 `nvgpu.h`, `nvgpu-ctrl.h`, `nvgpu-as.h` | (c) 2011-2023 NVIDIA CORPORATION |
| `DT 0010` to `0014`, `0023` | R36.4.4 `nvmap.h`, `nvsciipc_ioctl.h` | (c) 2009-2023 NVIDIA CORPORATION |
| `BSP 0195` | Linux commit 9d71a9bfd9cb, "r8169: clear RxOverflow before unmasking interrupts" | the author named in that commit |
| `BSP 0204` | register names and tables of Seeed Studio's `ac108.c` and `ac108.h` | the authors named in the driver |

All of these sources are GPL-2.0. The nvmap patches also move code of the nvmap files into new headers `nvmap-*.h`;
NVIDIA's copyright of nvmap applies to that code.
