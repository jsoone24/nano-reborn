#!/bin/sh
# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Nano Reborn contributors
#
# l4t_version.sh: which Jetson Linux (L4T) release the NVIDIA driver files of this system come from.
#
#   l4t_version.sh           print the values
#   . l4t_version.sh         set them as variables in a shell script
#
# The names are the ones that build scripts for Jetson use:
#   L4T_VERSION         36.4.4     L4T_RELEASE          36      L4T_REVISION         4.4
#   L4T_REVISION_MAJOR  4          L4T_REVISION_MINOR   4       L4T_VERSION_STRING   the text it was read from
# and one more, L4T_VERSION_SOURCE: the file or package it was read from.
#
# It reads the first of these that exists:
#   1. /etc/nv_tegra_release, which NVIDIA's own system has
#   2. the version of the package nvidia-l4t-core
#   3. /opt/nvidia-gfx-r36/current/BUNDLE.json, which names the release of the main driver files of a Nano Reborn image. CUDA
#      uses that driver. Parts of the same image, such as the camera programs, come from another release, R32.7.6, and the
#      kernel is mainline Linux: L4T_VERSION does not describe them.
#
# Exit status (or status of "."): 0, or 1 when none of them is there. L4T_ROOT=DIR reads the files below DIR (for tests).

L4T_VERSION='' L4T_VERSION_STRING='' L4T_VERSION_SOURCE=''
if [ -r "${L4T_ROOT:-}/etc/nv_tegra_release" ]; then
	# "# R32 (release), REVISION: 7.6, GCID: ..."
	L4T_VERSION_SOURCE=/etc/nv_tegra_release
	L4T_VERSION_STRING=$(head -n 1 "${L4T_ROOT:-}/etc/nv_tegra_release")
	L4T_VERSION=$(printf '%s\n' "$L4T_VERSION_STRING" | sed -n 's/^# R\([0-9][0-9]*\) (release), REVISION: \([0-9][0-9.]*\).*/\1.\2/p')
fi
if [ -z "$L4T_VERSION" ]; then
	# "36.4.4-20250616085344"
	L4T_VERSION_STRING=$(dpkg-query --admindir="${L4T_ROOT:-}/var/lib/dpkg" --showformat='${db:Status-Status} ${Version}' \
		--show nvidia-l4t-core 2> /dev/null | sed -n 's/^installed //p') || true
	L4T_VERSION=$(printf '%s\n' "$L4T_VERSION_STRING" | sed -n 's/^\([0-9][0-9]*\.[0-9][0-9.]*\)\(-.*\)\{0,1\}$/\1/p')
	L4T_VERSION_SOURCE='package nvidia-l4t-core'
fi
if [ -z "$L4T_VERSION" ] && [ -r "${L4T_ROOT:-}/opt/nvidia-gfx-r36/current/BUNDLE.json" ]; then
	# "generation": "L4T R36.4.4 (...)"
	L4T_VERSION_SOURCE=/opt/nvidia-gfx-r36/current/BUNDLE.json
	L4T_VERSION_STRING=$(sed -n 's/^.*"generation": "\(L4T R[^"]*\)".*$/\1/p' "${L4T_ROOT:-}$L4T_VERSION_SOURCE" | head -n 1)
	L4T_VERSION=$(printf '%s\n' "$L4T_VERSION_STRING" | sed -n 's/^L4T R\([0-9][0-9]*\.[0-9][0-9.]*\).*/\1/p')
fi
L4T_RELEASE=${L4T_VERSION%%.*}
L4T_REVISION=${L4T_VERSION#*.}
L4T_REVISION_MAJOR=${L4T_REVISION%%.*}
case $L4T_REVISION in
*.*) L4T_REVISION_MINOR=${L4T_REVISION#*.} ;;
*) L4T_REVISION_MINOR=0 ;;
esac
if [ -z "$L4T_VERSION" ]; then
	L4T_VERSION_STRING='' L4T_VERSION_SOURCE='' L4T_REVISION_MINOR=''
fi
export L4T_VERSION L4T_RELEASE L4T_REVISION L4T_REVISION_MAJOR L4T_REVISION_MINOR L4T_VERSION_STRING L4T_VERSION_SOURCE

case ${0##*/} in
l4t_version.sh) # run as a program
	if [ -z "$L4T_VERSION" ]; then
		echo "l4t_version.sh: no Jetson Linux release found (no /etc/nv_tegra_release, no package nvidia-l4t-core, no driver bundle)" >&2
		exit 1
	fi
	for l4t_name in L4T_VERSION L4T_RELEASE L4T_REVISION L4T_REVISION_MAJOR L4T_REVISION_MINOR L4T_VERSION_STRING L4T_VERSION_SOURCE; do
		eval "printf '%s=%s\n' \"\$l4t_name\" \"\$$l4t_name\""
	done
	;;
esac
[ -n "$L4T_VERSION" ]
