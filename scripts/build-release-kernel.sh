#!/bin/bash
# SPDX-License-Identifier: MIT
# Build a release kernel (Image, modules, device trees, nvgpu.ko).
# Usage: scripts/build-release-kernel.sh SOURCES_DIR OUT_DIR [v116.9|v97]
#   SOURCES_DIR  the folder that scripts/kernel_sources.py makes, or the unpacked source archive published beside an image
#   OUT_DIR      a new folder; the result is OUT_DIR/install (boot/ and lib/modules/) and OUT_DIR/nvgpu.ko
# Run bootstrap-user-tools.py, fetch-sources.py and prepare-sources.py first: the unpatched nvgpu and nvidia trees come
# from the public sources those scripts download. The published archive has the same trees without the files under
# NVIDIA's own licence.
set -euo pipefail
root=$(cd "$(dirname "$0")/.." && pwd)
src=$(cd "$1" && pwd); out=$2; ver=${3:-v116.9}; jobs=${JOBS:-$(nproc)}
nvsrc=$root/third_party/sources/nvidia-kernel-r32.7.6/kernel
[ -f "$src/linux/series-$ver" ] || { echo "no kernel $ver in $src" >&2; exit 2; }
[ -d "$nvsrc/nvgpu" ] || { echo "run scripts/fetch-sources.py and scripts/prepare-sources.py first" >&2; exit 2; }
mkdir -p "$(dirname "$out")"; mkdir "$out"; out=$(cd "$out" && pwd)

apply() {   # apply SERIES DIR: every patch of the series in order, no fuzz
  local dir n=0 p
  dir=$(dirname "$1")
  while read -r p; do
    case $p in ''|'#'*) continue ;; esac
    patch -d "$2" -p1 --fuzz=0 --no-backup-if-mismatch -s < "$dir/$p" || { echo "patch failed: $p" >&2; exit 1; }
    n=$((n + 1))
  done < "$1"
  echo "$(basename "$1"): $n patches"
}

echo "== sources"
tar -xf "$src/linux/linux-7.2.8.tar.xz" -C "$out"
k=$out/linux-7.2.8
# nvgpu finds the hardware headers at nvidia/../../hardware
mkdir "$out/kernel"
cp -a "$nvsrc/nvidia" "$out/kernel/nvidia"
cp -a "$nvsrc/../hardware" "$out/hardware"
cp -a "$nvsrc/nvgpu" "$out/nvgpu"
chmod -R u+w "$out/kernel/nvidia" "$out/nvgpu"
# nvgpu patch 0022 changes a private copy of this header
mkdir -p "$out/nvgpu/compat/include/soc/tegra"
cp "$out/kernel/nvidia/include/soc/tegra/tegra_bpmp.h" "$out/nvgpu/compat/include/soc/tegra/"
mkdir -p "$k/drivers/video/tegra"
tar -xf "$src/nvidia-kernel-r32/nvmap-staged.tar.xz" -C "$k/drivers/video/tegra"
apply "$src/linux/series-$ver" "$k"
apply "$src/nvidia-kernel-r32/series-nvmap" "$out/kernel/nvidia/drivers/video/tegra/nvmap"
apply "$src/nvidia-kernel-r32/series-nvgpu-$ver" "$out/nvgpu"

echo "== kernel"
b=$out/build; mkdir "$b"
export KBUILD_BUILD_USER=root KBUILD_BUILD_HOST=nrhost
# The build number and date of the published kernels. The published Image leaves one of its two copies of this text empty, so a
# rebuilt Image is not byte-identical: that text, the build IDs and the initramfs timestamps differ.
case $ver in
  v116.9) export KBUILD_BUILD_VERSION=87 KBUILD_BUILD_TIMESTAMP='Tue Dec 22 17:36:35 KST 2026' ;;
  v97) export KBUILD_BUILD_VERSION=69 KBUILD_BUILD_TIMESTAMP='Tue Dec 22 17:36:35 KST 2026' ;;
esac
# the kernel has no Rust code; RUSTC=false keeps the host's Rust version out of the configuration
mk() { "$root/tools/with-env" make -C "$k" O="$b" ARCH=arm64 RUSTC=false CROSS_COMPILE=aarch64-linux-gnu- srctree.nvidia="$out/kernel/nvidia" "$@"; }
want=$src/linux/config/$ver.config      # the published archive has the complete configuration
if [ -f "$want" ]; then
  cp "$want" "$b/.config"
else
  mk defconfig
  mapfile -t frags < <(grep -v '^#' "$src/linux/fragments-$ver" | sed "s,^,$src/linux/,")
  "$root/tools/with-env" "$k/scripts/kconfig/merge_config.sh" -m -O "$b" "$b/.config" "${frags[@]}" > "$out/config.log"
fi
mk olddefconfig
if [ -f "$want" ]; then
  diff <(grep -E '^(CONFIG_|# CONFIG_)' "$want") <(grep -E '^(CONFIG_|# CONFIG_)' "$b/.config") \
    > "$out/config.diff" || echo "note: the configuration differs, see $out/config.diff"
fi
mk -j"$jobs" Image modules dtbs
mk INSTALL_MOD_PATH="$out/install" INSTALL_MOD_STRIP=1 modules_install
mk INSTALL_DTBS_PATH="$out/install/boot/dtb" dtbs_install
if [ "$ver" = v97 ]; then
  # v97 has no patch 0144, which keeps the JPEG engine away from other programs, so the engine stays off as in the images
  for d in "$out/install/boot/dtb/nvidia/"tegra210-p3450-0000-nvgpu{,-argus}.dtb; do
    "$root/tools/with-env" fdtput -t s "$d" /host1x@50000000/nvjpg@54380000 status disabled
  done
fi
cp "$b/arch/arm64/boot/Image" "$out/install/boot/"

echo "== nvgpu"
map="-ffile-prefix-map=$out/nvgpu=/usr/src/nvgpu -ffile-prefix-map=$out/kernel/nvidia=/usr/src/nvidia"
map="$map -ffile-prefix-map=$k/= -ffile-prefix-map=$b/="
def="-DCONFIG_GK20A_CYCLE_STATS -DCONFIG_TEGRA_GK20A -DCONFIG_TEGRA_GK20A_NVHOST -DCONFIG_NVGPU_GM20B_ONLY"
def="$def -DCONFIG_GK20A_PMU -DCONFIG_GK20A_DEVFREQ"
mk -j"$jobs" M="$out/nvgpu/drivers/gpu/nvgpu" srctree.nvgpu="$out/nvgpu" srctree.nvgpu-next="$out/nvgpu" \
  CONFIG_GK20A=m CONFIG_TEGRA_GK20A=y CONFIG_TEGRA_GK20A_NVHOST=y CONFIG_GK20A_CYCLE_STATS=y \
  CONFIG_NVGPU_GM20B_ONLY=y CONFIG_GK20A_PMU=y CONFIG_GK20A_DEVFREQ=y KCFLAGS="$def $map" modules
rel=$(cat "$b/include/config/kernel.release")
cp "$out/nvgpu/drivers/gpu/nvgpu/nvgpu.ko" "$out/"
echo "kernel $rel ready in $out/install, GPU driver in $out/nvgpu.ko"
