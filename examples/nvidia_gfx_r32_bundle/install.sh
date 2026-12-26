#!/bin/sh
# R32.7.6 graphics/multimedia bundle installer for the Jetson Nano.
#
#   tools/install.sh        (run from the extracted gfx-r32-<id> directory; PREFIX is /opt/nvidia-gfx-r32)
#
# Writes under $PREFIX: gfx-r32-<id>/ (verified copy), current/previous symlinks, bin/jnr-r32-gfx, STATE,
# SYSTEM_LINKS.
#
# The bundle's lib/libnvv4l2.so is built from NVIDIA's published LGPL-2.1-only source (v4l2_libs_src.tbz2 of L4T R32.7.6;
# scripts/public_edition/build_libnvv4l2_r32.py). One source line is changed, the plugin directory in include/config.h:
# it is /opt/nvidia-gfx-r32/current/v4lnv, so no V4L plugin link is written outside the prefix and the plugins in
# /usr/lib/aarch64-linux-gnu/libv4l/plugins/nv are not loaded. That path is compiled in, so the prefix must be
# /opt/nvidia-gfx-r32; GFX_ALLOW_PREFIX=1 (test harness only) accepts another PREFIX.
#
# Outside $PREFIX it writes only the kernel firmware aliases listed in MANIFEST firmware_aliases, as relative
# symlinks $FW_ROOT/usr/lib/firmware/<alias> -> <target> (e.g. nvidia/tegra210/nvdec.bin ->
# ../../tegra21x/nvhost_nvdec020_ns.fw), which upstream tegra-drm VIC/NVDEC and the NVENC client of kernel patch bsp-7.2/0011
# request.
#   - the target must exist with the listed sha256, otherwise the install stops;
#   - an existing alias is kept if its content has that sha256, otherwise the install stops;
#   - created links are recorded in SYSTEM_LINKS and removed again by rollback.sh --purge.
# FW_LINKS=0 skips the aliases (when the image provides them). It never writes ld.so.conf.d, LD_PRELOAD,
# /etc/environment or the glvnd vendor dirs.
#
# PYTHON (default /usr/bin/python3) runs the verifier; PY_WRAP, FW_ROOT and GFX_ALLOW_PREFIX are test hooks.
set -eu
here=$(cd "$(dirname "$0")/.." && pwd -P)
PREFIX=${PREFIX:-/opt/nvidia-gfx-r32}
PYTHON=${PYTHON:-/usr/bin/python3}
PY_WRAP=${PY_WRAP:-}
FW_ROOT=${FW_ROOT:-}
FW_LINKS=${FW_LINKS:-1}
ID=$(sed -n 's/.*"id": *"\(gfx-r32-[0-9a-f]\{12\}\)".*/\1/p' "$here/BUNDLE.json" | head -n1)
[ -n "$ID" ] || { echo "install: cannot read bundle id" >&2; exit 65; }
[ "$(basename "$here")" = "$ID" ] || { echo "install: directory name is not $ID" >&2; exit 65; }
[ "$PREFIX" = /opt/nvidia-gfx-r32 ] || [ "${GFX_ALLOW_PREFIX:-0}" = 1 ] || {
    echo "install: PREFIX must be /opt/nvidia-gfx-r32 (the V4L plugin directory is compiled into lib/libnvv4l2.so)" >&2; exit 64; }

$PY_WRAP "$PYTHON" "$here/tools/verify_bundle.py" "$here"

fwdir="$FW_ROOT/usr/lib/firmware"
aliases=$($PY_WRAP "$PYTHON" "$here/tools/verify_bundle.py" --fw-aliases "$here")
if [ "$FW_LINKS" = 1 ]; then
    echo "$aliases" | while read -r al tg h; do
        [ -n "$al" ] || continue
        [ -f "$fwdir/$tg" ] || { echo "install: firmware $fwdir/$tg missing" >&2; exit 65; }
        [ "$(sha256sum < "$fwdir/$tg" | cut -d' ' -f1)" = "$h" ] || { echo "install: $fwdir/$tg has other bytes" >&2; exit 65; }
        if [ -e "$fwdir/$al" ] || [ -L "$fwdir/$al" ]; then
            [ "$(sha256sum < "$fwdir/$al" 2>/dev/null | cut -d' ' -f1)" = "$h" ] || {
                echo "install: $fwdir/$al exists with other bytes" >&2; exit 65; }
        fi
    done
fi

mkdir -p "$PREFIX/bin"
if [ ! -e "$PREFIX/$ID" ]; then
    rm -rf "$PREFIX/.$ID.tmp"
    cp -a "$here" "$PREFIX/.$ID.tmp"
    $PY_WRAP "$PYTHON" "$here/tools/verify_bundle.py" "$PREFIX/.$ID.tmp"
    mv -T "$PREFIX/.$ID.tmp" "$PREFIX/$ID"
fi

prev=""
[ -L "$PREFIX/current" ] && prev=$(basename "$(readlink "$PREFIX/current")")
ln -sfn "$ID" "$PREFIX/.current.new" && mv -T "$PREFIX/.current.new" "$PREFIX/current"
if [ -n "$prev" ] && [ "$prev" != "$ID" ]; then
    ln -sfn "$prev" "$PREFIX/.previous.new" && mv -T "$PREFIX/.previous.new" "$PREFIX/previous"
fi
ln -sfn ../current/bin/jnr-r32-gfx "$PREFIX/bin/.jnr-r32-gfx.new" && mv -T "$PREFIX/bin/.jnr-r32-gfx.new" "$PREFIX/bin/jnr-r32-gfx"

touch "$PREFIX/SYSTEM_LINKS"
if [ "$FW_LINKS" = 1 ]; then
    echo "$aliases" | while read -r al tg h; do
        [ -n "$al" ] || continue
        if [ ! -e "$fwdir/$al" ] && [ ! -L "$fwdir/$al" ]; then
            mkdir -p "$(dirname "$fwdir/$al")"
            up=$(dirname "$al" | sed 's|[^/][^/]*|..|g')
            ln -s "$up/$tg" "$fwdir/$al"
            rec="$fwdir/$al $up/$tg"
            grep -qxF "$rec" "$PREFIX/SYSTEM_LINKS" || echo "$rec" >> "$PREFIX/SYSTEM_LINKS"
        fi
    done
fi
printf 'current=%s\nprevious=%s\n' "$ID" "$prev" > "$PREFIX/.STATE.tmp" && mv -T "$PREFIX/.STATE.tmp" "$PREFIX/STATE"
echo "install: current=$ID previous=${prev:-none} prefix=$PREFIX firmware_aliases=$([ "$FW_LINKS" = 1 ] && echo on || echo skipped)"
