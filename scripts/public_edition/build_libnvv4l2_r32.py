#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Build the R32.7.6 libnvv4l2 (LGPL-2.1-only) from NVIDIA's public source, with another plugin directory.

  build_libnvv4l2_r32.py OUT --libv4lconvert PATH

Input: Linux_for_Tegra/source/public/v4l2_libs_src.tbz2 inside downloads/nvidia-r32.7.6-public_sources.tbz2
(both pinned by sha256). Only the LGPL sources are used: libv4l2/{libv4l2,log,v4l2convert,v4l2-plugin}.c and
include/. NVIDIA's own Makefile carries a proprietary header; it is neither used nor shipped. The one source change
is the patch patches/libnvv4l2-r32-plugin-dir.patch (include/config.h: LIBV4L2_PLUGIN_DIR). The compile follows
that Makefile's file list, SONAME and libraries (-lv4lconvert -ldl).

OUT receives:
  libnvv4l2.so                        the library
  source/                             corresponding source: the LGPL files as unpacked, the patch, this script
  BUILD.json                          inputs, flags, toolchain, hashes
"""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PUBLIC_SOURCES = ROOT / 'downloads/nvidia-r32.7.6-public_sources.tbz2'
PUBLIC_SOURCES_SHA = None  # not used: the SHA-256 is read from LOCK
LOCK = ROOT / 'manifests/public-edition/libnvv4l2-r32.lock.json'
MEMBER = 'Linux_for_Tegra/source/public/v4l2_libs_src.tbz2'
PATCH = ROOT / 'scripts/public_edition/patches/libnvv4l2-r32-plugin-dir.patch'
SRCS = ['libv4l2.c', 'log.c', 'v4l2convert.c', 'v4l2-plugin.c']
# The 12 public functions (the API of libv4l2; NVIDIA's libv4l2.export lists the same names). Everything else stays
# local: v4l2convert.c defines open/close/ioctl/... for LD_PRELOAD use, which must not be
# exported from a library that other programs link.
EXPORTS = ['v4l2_close', 'v4l2_dup', 'v4l2_fd_open', 'v4l2_get_control', 'v4l2_ioctl', 'v4l2_log_file', 'v4l2_mmap',
           'v4l2_munmap', 'v4l2_open', 'v4l2_read', 'v4l2_set_control', 'v4l2_write']
PLUGIN_DIR = '/opt/nvidia-gfx-r32/current/v4lnv'


def sha(p):
    h = hashlib.sha256()
    with open(p, 'rb') as f:
        for b in iter(lambda: f.read(1 << 20), b''):
            h.update(b)
    return h.hexdigest()


def run(argv, cwd=None):
    r = subprocess.run([str(a) for a in argv], cwd=cwd, capture_output=True, text=True)
    if r.returncode:
        raise SystemExit(f'{argv[1] if str(argv[0]).endswith("with-env") else argv[0]}: exit {r.returncode}\n{r.stdout}{r.stderr}')
    return r


def build(out, libv4lconvert):
    lock = json.loads(LOCK.read_text())
    out = Path(out).resolve()
    shutil.rmtree(out, ignore_errors=True)
    work = out / 'work'
    work.mkdir(parents=True)
    if sha(PUBLIC_SOURCES) != lock['public_sources_sha256']:
        raise SystemExit('public_sources sha mismatch')
    with tarfile.open(PUBLIC_SOURCES) as t:
        inner = t.extractfile(MEMBER).read()
    if hashlib.sha256(inner).hexdigest() != lock['v4l2_libs_src_sha256']:
        raise SystemExit('v4l2_libs_src.tbz2 sha mismatch')
    (work / 'v4l2_libs_src.tbz2').write_bytes(inner)
    src = work / 'src'
    with tarfile.open(work / 'v4l2_libs_src.tbz2') as t:
        t.extractall(src, filter='data')
    # the Makefile is not part of the corresponding source we use or ship
    run(['patch', '-p1', '--no-backup-if-mismatch', '-i', PATCH], cwd=src)
    cfg = (src / 'include/config.h').read_text()
    if f'#define LIBV4L2_PLUGIN_DIR "{PLUGIN_DIR}"' not in cfg:
        raise SystemExit('patch did not set the plugin dir')
    ldir = work / 'ldlib'
    ldir.mkdir()
    shutil.copyfile(libv4lconvert, ldir / 'libv4lconvert.so')
    cc = [ROOT / 'tools/with-env', 'aarch64-linux-gnu-gcc', '--sysroot=' + str(ROOT / '.local/toolchain')]
    # VIDIOC_RESERVED (_IO('V', 1)) left linux/videodev2.h after the R32 kernel; log.c only names it in its table.
    cflags = ['-fPIC', '-O2', '-g0', f'-ffile-prefix-map={src}=.', "-DVIDIOC_RESERVED=_IO('V',1)",
              '-I', src / 'libv4l2', '-I', src / 'include']
    objs = []
    deps = set()
    for s in SRCS:
        o = work / (s[:-2] + '.o')
        d = work / (s[:-2] + '.d')
        run(cc + ['-c', src / 'libv4l2' / s] + cflags + ['-MD', '-MF', d, '-o', o])
        objs.append(o)
        for tok in d.read_text().replace('\\\n', ' ').split()[1:]:
            q = Path(tok).resolve()
            if q.is_relative_to(src.resolve()):
                deps.add(str(q.relative_to(src.resolve())))
    vs = work / 'libnvv4l2.map'
    vs.write_text('{\n global:\n' + ''.join(f'  {n};\n' for n in EXPORTS) + ' local:\n  *;\n};\n')
    so = out / 'libnvv4l2.so'
    ldflags = ['-shared', '-Wl,-soname,libv4l2.so.0', '-Wl,--build-id=sha1', '-Wl,--hash-style=gnu',
               '-Wl,--version-script=' + str(vs), '-L', ldir]
    run(cc + ldflags + ['-o', so] + objs + ['-lv4lconvert', '-ldl'])
    strings = so.read_bytes()
    if (PLUGIN_DIR + '/*.so').encode() not in strings or b'/usr/lib/aarch64-linux-gnu/libv4l/plugins/nv' in strings:
        raise SystemExit('built library has the wrong plugin pattern')
    exported = sorted(l.split()[-1] for l in run(['nm', '-D', '--defined-only', so]).stdout.splitlines() if l.split())
    if exported != sorted(EXPORTS):
        raise SystemExit(f'exports differ: {exported}')
    for rel in deps:
        if b'NVIDIA CORPORATION' in (src / rel).read_bytes():
            raise SystemExit(f'{rel}: NVIDIA-marked file in the compile inputs')
    srcout = out / 'source'
    for rel in sorted(deps):
        p = src / rel
        if not p.exists():
            continue
        (srcout / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(p, srcout / rel)
    (srcout / 'patches').mkdir()
    shutil.copyfile(PATCH, srcout / 'patches' / PATCH.name)
    shutil.copyfile(Path(__file__), srcout / Path(__file__).name)
    shutil.copyfile(vs, srcout / vs.name)
    (srcout / 'README').write_text(
        'libnvv4l2 (R32.7.6), LGPL-2.1-only, from NVIDIA\'s public source v4l2_libs_src.tbz2 '
        f'(sha256 {lock["v4l2_libs_src_sha256"]}).\nChange: patches/{PATCH.name} sets the plugin directory to {PLUGIN_DIR}.\n'
        f'Build: {Path(__file__).name} (aarch64-linux-gnu-gcc, flags in BUILD.json).\n')
    rec = {'output': {'file': 'libnvv4l2.so', 'sha256': sha(so), 'size': so.stat().st_size, 'soname': 'libv4l2.so.0',
                      'plugin_pattern': PLUGIN_DIR + '/*.so', 'exports': EXPORTS},
           'source_files': sorted(deps),
           'inputs': {'public_sources': PUBLIC_SOURCES.name, 'public_sources_sha256': lock['public_sources_sha256'],
                      'member': MEMBER, 'member_sha256': lock['v4l2_libs_src_sha256'],
                      'patch': {'file': str(PATCH.relative_to(ROOT)), 'sha256': sha(PATCH)},
                      'link_against': {'libv4lconvert': str(libv4lconvert), 'sha256': sha(libv4lconvert)}},
           'toolchain': run(cc + ['--version']).stdout.splitlines()[0],
           'cflags': [str(c).replace(str(src), '<src>') for c in cflags], 'ldflags': [str(c).replace(str(ldir), '<ldlib>') for c in ldflags],
           'licence': 'LGPL-2.1-only (file headers); corresponding source in source/',
           'script_sha256': sha(Path(__file__))}
    (out / 'BUILD.json').write_text(json.dumps(rec, indent=1, sort_keys=True) + '\n')
    shutil.rmtree(work)
    print(json.dumps(rec['output'], indent=1))
    return rec


if __name__ == '__main__':
    a = sys.argv[1:]
    if len(a) == 3 and a[1] == '--libv4lconvert':
        build(a[0], Path(a[2]).resolve())
    else:
        print(__doc__, file=sys.stderr)
        sys.exit(64)
