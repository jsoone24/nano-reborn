#!/bin/sh
# SPDX-License-Identifier: MIT
# /usr/local/bin/argus_camera: the R32.7.6 MMAPI Argus camera app (built by the kit from the stock
# argus/apps/camera sources), run in the R32 camera island environment; needs a running nvargus-daemon and an X11
# display (GNOME: Xwayland, DISPLAY is passed through).
exec /opt/nano-reborn/sdk-kit/argus-r32/libexec/jnr-argus-run argus_camera "$@"
