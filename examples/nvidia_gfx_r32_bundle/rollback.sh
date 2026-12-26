#!/bin/sh
# R32 graphics/multimedia bundle rollback. Touches $PREFIX and only the system links listed in SYSTEM_LINKS.
#
#   tools/rollback.sh --previous      switch current back to STATE previous
#   tools/rollback.sh --to <id>       switch to an installed gfx-r32-<id>
#   tools/rollback.sh --remove <id>   delete a non-current gfx-r32-<id>
#   tools/rollback.sh --purge --yes   remove the recorded system links (firmware aliases), then the prefix
# PREFIX defaults to /opt/nvidia-gfx-r32. SYSTEM_LINKS lines are "<link> <target>"; a link is removed only if it
# still points exactly at the recorded target.
set -eu
PREFIX=${PREFIX:-/opt/nvidia-gfx-r32}
state() { sed -n "s/^$1=//p" "$PREFIX/STATE" 2>/dev/null; }

switch_to() {
    id=$1
    [ -d "$PREFIX/$id" ] && [ -f "$PREFIX/$id/BUNDLE.json" ] || { echo "rollback: $id not installed" >&2; exit 66; }
    cur=$(state current)
    ln -sfn "$id" "$PREFIX/.current.new" && mv -T "$PREFIX/.current.new" "$PREFIX/current"
    if [ -n "$cur" ]; then
        ln -sfn "$cur" "$PREFIX/.previous.new" && mv -T "$PREFIX/.previous.new" "$PREFIX/previous"
    fi
    printf 'current=%s\nprevious=%s\n' "$id" "$cur" > "$PREFIX/.STATE.tmp" && mv -T "$PREFIX/.STATE.tmp" "$PREFIX/STATE"
    echo "rollback: current=$id previous=$cur"
}

case "${1:-}" in
    --previous)
        p=$(state previous)
        [ -n "$p" ] || { echo "rollback: no previous bundle recorded" >&2; exit 66; }
        switch_to "$p" ;;
    --to)
        switch_to "${2:?id}" ;;
    --remove)
        id=${2:?id}
        [ "$(state current)" != "$id" ] || { echo "rollback: refusing to remove the current bundle" >&2; exit 65; }
        case "$id" in gfx-r32-*) ;; *) echo "rollback: not a bundle id: $id" >&2; exit 64;; esac
        rm -rf "${PREFIX:?}/$id"
        echo "rollback: removed $id" ;;
    --purge)
        [ "${2:-}" = "--yes" ] || { echo "rollback: --purge needs --yes" >&2; exit 64; }
        case "$PREFIX" in /|/usr|/usr/*|/etc|/etc/*|/lib|/lib/*) echo "rollback: refusing PREFIX=$PREFIX" >&2; exit 64;; esac
        if [ -f "$PREFIX/SYSTEM_LINKS" ]; then
            while read -r l t; do
                [ -n "$l" ] || continue
                if [ -L "$l" ] && [ "$(readlink "$l")" = "$t" ]; then
                    rm -f "$l"; echo "rollback: removed link $l"
                else
                    echo "rollback: leaving $l (no longer the recorded link)"
                fi
            done < "$PREFIX/SYSTEM_LINKS"
        fi
        rm -rf "$PREFIX"
        echo "rollback: purged $PREFIX" ;;
    *)
        sed -n '2,9p' "$0" >&2; exit 64 ;;
esac
