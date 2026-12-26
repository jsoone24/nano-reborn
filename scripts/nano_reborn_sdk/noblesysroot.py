"""A Noble arm64 build sysroot from the signed index: the Depends closure of a package request, extracted (headers,
libraries, pkg-config files only).  Used for cross builds with the compilers in .local/toolchain.

Alternatives take the first member that the index has; virtual packages resolve through Provides.  Every deb is
verified against the signed Noble index (sources.noble_deb).  Nothing here is installed anywhere.
"""
import os
import re
import shutil
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import sources as S
from .common import deb_extract, write_json

KEEP = re.compile(r'^(usr/include/|usr/lib/aarch64-linux-gnu/|usr/lib/ld-linux|lib/ld-linux|lib/aarch64-linux-gnu/|usr/share/pkgconfig/|usr/lib/pkgconfig/'
                  r'|usr/lib/python3/dist-packages/numpy/core/include/)')
SKIP = re.compile(r'^(perl|perl-base|perl-modules.*|debconf|dpkg|install-info|python3(\.\d+)?(-minimal)?|libpython3.*-stdlib|'
                  r'ucf|sensible-utils|adduser|base-files|coreutils|dbus|systemd|udev|lsb-base|gcc-\d+-base|readline-common|'
                  r'tzdata|init-system-helpers|mime-support|media-types|x11-common|fontconfig-config|fonts-.*|'
                  r'adwaita-icon-theme|hicolor-icon-theme|gtk-update-icon-cache|.*-data|.*-common|.*-bin|.*-doc)$')


def _index():
    S.noble_entry('libc6')          # loads the index
    idx = S._NOBLE
    prov = {}
    for name, entries in idx.items():
        for f in entries:
            for p in (f.get('Provides') or '').split(','):
                p = p.strip().split(' ')[0]
                if p:
                    prov.setdefault(p, name)
    return idx, prov


def closure(request):
    idx, prov = _index()
    want, todo = {}, list(request)
    while todo:
        name = todo.pop()
        name = name.split(':')[0]
        if name in want:
            continue
        if name not in idx:
            if name in prov:
                todo.append(prov[name])
            continue
        if SKIP.match(name) and name not in request:
            continue
        f = S.noble_entry(name)
        want[name] = f['Version']
        for field in ('Pre-Depends', 'Depends'):
            for dep in (f.get(field) or '').split(','):
                alts = [a.strip().split(' ')[0].split(':')[0] for a in dep.split('|') if a.strip()]
                pick = next((a for a in alts if a in idx), None) or next((prov[a] for a in alts if a in prov), None)
                if pick:
                    todo.append(pick)
    return want


def build(root, request, keep=None):
    """keep: regex over data paths (default KEEP: headers, libraries, pkg-config).  cudagdb10.py passes a wider
    one for a runnable arm64 compiler root (usr/bin, usr/libexec) under qemu-user."""
    keep = keep or KEEP
    root = Path(root)
    shutil.rmtree(root, ignore_errors=True)
    want = closure(request)
    with ThreadPoolExecutor(6) as pool:           # download first, several at a time
        list(pool.map(lambda nv: S.noble_deb(*nv), sorted(want.items())))
    rec = []
    for name, ver in sorted(want.items()):
        deb, e = S.noble_deb(name, ver)
        deb_extract(deb, root, lambda rel: keep.match(rel) is not None)
        rec.append(f'{name}={ver}')
    # merged /usr, as on the image: /lib -> usr/lib (linker scripts name /lib/aarch64-linux-gnu/...)
    lib = root / 'lib'
    if lib.is_dir() and not lib.is_symlink():
        for p in sorted(lib.rglob('*'), reverse=True):
            t = root / 'usr' / p.relative_to(root)
            if p.is_dir() and not p.is_symlink():
                continue
            t.parent.mkdir(parents=True, exist_ok=True)
            if not (t.exists() or t.is_symlink()):
                os.replace(p, t)
        shutil.rmtree(lib)
    if not lib.exists():
        lib.symlink_to('usr/lib')
    # absolute symlinks inside the sysroot (e.g. libfoo.so -> /lib/aarch64-linux-gnu/libfoo.so.1) must stay inside it
    for p in root.rglob('*'):
        if p.is_symlink():
            t = str(p.readlink())
            if t.startswith('/'):
                p.unlink()
                p.symlink_to(Path(root, t.lstrip('/')))
    write_json(root / 'SYSROOT.json', {'request': request, 'packages': rec})
    return root, rec
