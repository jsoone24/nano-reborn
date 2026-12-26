#!/bin/sh
# SPDX-License-Identifier: MIT
# /usr/sbin/nvargus-daemon: the stock daemon name; runs the R32.7.6 island daemon in its R32-only
# environment (jnr-argus-run: env -i, libraries of the island and the R32 graphics bundle only, LD_AUDIT guard).
exec /opt/nano-reborn/sdk-kit/argus-r32/libexec/jnr-argus-run nvargus-daemon "$@"
