"""cuda-gdb 10.2, the debugger of JetPack 4.6, in a folder of its own (the "island") with the R32 driver libraries.

JetPack 4.6 is the last JetPack release for the Nano, so its debugger is the one NVIDIA released for this board.
With the editions' R36.4 driver, cuda-gdb stopped on the Nano with the message CUDBG_ERROR_INVALID_DEVICE.
cuda-gdb 10.2.300 debugs a CUDA 10.2 sm_53 -G program that loads the R32.7.6 libcuda of the image's R32 driver bundle,
called G3 here (/opt/nvidia-gfx-r32/current/lib; DT_RPATH G3 first).

Island on the board: /opt/nano-reborn/sdk-kit/cudagdb10-r32/
  cuda-10.2/{bin,nvvm,extras/Debugger,share/gdb,targets/aarch64-linux/{include,lib}}, include -> targets/.../include,
  lib64 -> targets/.../lib (the deb layout); cuda-gdb, cuda-gdbserver, nvdisasm, cuobjdump, nvcc 10.2 and its tools
  compat/  libncurses.so.5*, libtinfo.so.5* only (Ubuntu jammy-updates; Noble has only the .so.6 generation)
Not on any ld.so.conf.d path.  /opt/nano-reborn/sdk-kit/bin/jsdk-cuda-gdb10 runs cuda-gdb with LD_LIBRARY_PATH=compat and
gives the debugged program LD_LIBRARY_PATH=G3:compat, so every process it starts loads the R32 libcuda.so.1, not the edition R36
one.

nvcc 10.2 host compiler:
  g++-9 (Noble universe 9.5.0) with -D__NV_NO_HOST_COMPILER_CHECK=1.  That alone
     fails in the CUDA 10.2 front end on Noble's glibc 2.39 (<bits/math-vector.h>: identifier "__Float32x4_t" is
     undefined); with the project's math-vector shim (-I cuda-glibc-shim, CUDA translation units get glibc's empty
     SIMD declarations) it compiles.  -ccbin gcc-9 links without libstdc++ (undefined __gxx_personality_v0), so the
     driver is g++-9.
  The programs of APPS are built in this way on the build host: nvcc 10.2 and g++-9 are the arm64 binaries,
  run by explicit qemu-aarch64-static invocations (no binfmt registration; the host is unchanged); as/ld are the host
  cross binutils 2.42 (Noble's version).  On the board jsdk-cudagdb10-build builds them again in the same way with
  g++-9 of Ubuntu, and falls back to the prebuilt binary when g++-9 is absent.
"""
import os
import re
import shutil
from pathlib import Path

from . import build as B
from . import noblesysroot as NS
from . import sources as S
from .common import EX, QEMU, ROOT, SVE_SHIM, TC, deb_extract, run, sha, write_json

ISLAND = '/opt/nano-reborn/sdk-kit/cudagdb10-r32'
CUDA = ISLAND + '/cuda-10.2'
G3_RUN = '/opt/nvidia-gfx-r32/current/lib'
RPATH = f'{G3_RUN}:{CUDA}/lib64'
SRC_DEST = '/opt/nano-reborn/sdk-kit/src/cudagdb10'
SRCDIR = EX / 'src/cudagdb10'
INPUTS = ('cuda-gdb-10-2', 'cuda-nvdisasm-10-2', 'cuda-cuobjdump-10-2', 'cuda-nvcc-10-2', 'cuda-cudart-dev-10-2',
          'cuda-driver-dev-10-2', 'cudart-10-2', 'cuda-memcheck-10-2')
COMPAT = ('libncurses5', 'libtinfo5')
COMPAT_RE = re.compile(r'(^|/)lib(ncurses|tinfo)\.so\.5(\.\d+)*$')
# program -> (source, nvcc flags); -G: device debug (no optimisation), -lineinfo for the profiler workload
APPS = {'jsdk_cudagdb10_dbg': ('jsdk_cudagdb10_dbg.cu', ['-g', '-G']),
        'jsdk_matmul10': ('jsdk_matmul10.cu', ['-O2', '-lineinfo']),
        'jsdk_oob10': ('jsdk_oob10.cu', ['-O2', '-lineinfo'])}   # the out-of-bounds access for cuda-memcheck 10.2
ROUTE = 'route1_gxx9_no_host_compiler_check_math_vector_shim'
NVCC_FLAGS = ['-arch=sm_53', '-D__NV_NO_HOST_COMPILER_CHECK=1']
# two source lines of the debug kernel; dbg_lines() finds their numbers
DBG_STORE = '\to[t] = t * 2;'
DBG_AFTER = '\t__syncthreads();'
GXX_REQUEST = ['g++-9', 'libc6-dev']
ROOT_KEEP = re.compile(r'^(usr/|lib/|lib64/)')
BUILD_EPOCH = '1760313600'


def inputs():
    out = {}
    for n in INPUTS:
        x, m = S.jetson_deb(n)
        out[n] = (x / 'tree', m)
    return out


def _merge(src, dst):
    for p in sorted(Path(src).rglob('*')):
        r = p.relative_to(src)
        q = dst / r
        if p.is_dir() and not p.is_symlink():
            q.mkdir(parents=True, exist_ok=True)
            continue
        q.parent.mkdir(parents=True, exist_ok=True)
        if p.is_symlink():
            t = os.readlink(p)
            if q.is_symlink() and os.readlink(q) == t:
                continue
            if q.exists() or q.is_symlink():
                raise SystemExit(f'cudagdb10 island: conflicting member {r}')
            q.symlink_to(t)
        else:
            if q.exists():
                if sha(q) != sha(p):
                    raise SystemExit(f'cudagdb10 island: conflicting member {r}')
                continue
            shutil.copyfile(p, q)
            q.chmod(p.stat().st_mode & 0o777)


def dbg_lines(src=SRCDIR / 'jsdk_cudagdb10_dbg.cu'):
    lines = Path(src).read_text().splitlines()
    return {'kernel': next(i for i, l in enumerate(lines, 1) if l.startswith('__global__ void k(')),
            'store': lines.index(DBG_STORE) + 1, 'after_store': lines.index(DBG_AFTER) + 1}


def stage(out):
    """-> (stage dir laid out as ISLAND, record)."""
    ins = inputs()
    st = Path(out) / 'cudagdb10-island'
    shutil.rmtree(st, ignore_errors=True)
    cu = st / 'cuda-10.2'
    cu.mkdir(parents=True)
    for n, (tree, _m) in ins.items():
        _merge(tree / 'usr/local/cuda-10.2', cu)
    comp = st / 'compat'
    comp.mkdir()
    crec = {}
    for pkg in COMPAT:
        deb, rec = S.jammy_deb(pkg)
        tmp = Path(out) / 'cudagdb10-compat-x' / pkg
        shutil.rmtree(tmp, ignore_errors=True)
        deb_extract(deb, tmp, lambda rel: COMPAT_RE.search(rel) is not None)
        for p in sorted(tmp.rglob('*')):
            if p.is_symlink():
                (comp / p.name).symlink_to(os.readlink(p))
            elif p.is_file():
                shutil.copyfile(p, comp / p.name)
                (comp / p.name).chmod(0o644)
        crec[pkg] = {k: rec[k] for k in ('package', 'version', 'sha256', 'filename')}
    shutil.rmtree(Path(out) / 'cudagdb10-compat-x', ignore_errors=True)
    for p in st.rglob('*'):   # fixed mtimes: nvcc records header mtimes in the device line tables
        os.utime(p, (int(BUILD_EPOCH), int(BUILD_EPOCH)), follow_symlinks=False)
    rec = {'island': ISLAND, 'inputs': {n: {k: m[k] for k in ('package', 'version', 'sha256', 'filename')}
                                        for n, (_t, m) in ins.items()},
           'doc_pins_checked': sorted(n for n in INPUTS if n in S.DOC_PINS), 'compat': crec,
           'compat_files': sorted(p.name for p in comp.iterdir()),
           'files': sum(1 for p in st.rglob('*') if p.is_file() and not p.is_symlink()),
           'bytes': sum(p.stat().st_size for p in st.rglob('*') if p.is_file() and not p.is_symlink())}
    return st, rec


def _sh(p, body):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text('#!/bin/sh\n' + body)
    p.chmod(0o755)


# Fixed build paths: the build runs in a private user+mount+PID namespace (unshare -rmp, no host change; the fixed PIDs keep nvcc's tmpxft names, and so the string-table layout, stable) whose /opt is a
# tmpfs holding the board paths, so compiler-recorded paths (host DWARF, PTX .file, cubin debug info) are the board's
# /opt/nano-reborn/sdk-kit/src/cudagdb10 and CUDA 10.2 island paths and never the build directory; A/B builds in different
# output directories are then byte-identical.
NSB = '/opt/nano-reborn/sdk-kit/.build'
NS_STAGE, NS_ROOT, NS_SH, NS_TMP, NS_OUT = (NSB + x for x in ('/cuda-10.2-stage', '/gxx9-root', '/shadow', '/tmp', '/out'))
SHIM_DEST = SRC_DEST + '/cuda-glibc-shim'
BINDS_CUDA = ('targets', 'nvvm/lib64', 'nvvm/libdevice', 'nvvm/include', 'bin/crt')


def toolchain(work, st):
    """The arm64 g++-9 root and a shadow CUDA dir whose tools are host scripts that run the arm64 tools under qemu.

    nvcc itself runs under qemu; it finds its tools through _HERE_ (its own path), so the shadow (mounted at the board's
    CUDA path) holds a copy of the nvcc binary and nvcc.profile, and x86 scripts for cicc/ptxas/cudafe++/fatbinary/
    nvlink/bin2c; nvcc's children are started by the kernel natively (no binfmt), so those scripts run as host
    programs.  All scripts name the fixed namespace paths (NSB)."""
    work = Path(work)
    root, pkgs = NS.build(work / 'root', GXX_REQUEST, keep=ROOT_KEEP)
    sh = work / 'shadow'
    shutil.rmtree(sh, ignore_errors=True)
    cu = st / 'cuda-10.2'
    q = f'{QEMU} -L {NS_ROOT}'
    tcl = f'export LD_LIBRARY_PATH={TC}/usr/lib/x86_64-linux-gnu\n'
    _sh(sh / 'qwrap', '# gcc -wrapper: arm64 ELF under qemu-user, anything else natively\np=$1\n'
        'case "$(head -c 20 "$p" | od -An -tx1 | tr -d \' \\n\')" in\n'
        f'  7f454c46020101*b700*) exec {q} "$@" ;;\nesac\nexec "$@"\n')
    _sh(sh / 'gccb/as', tcl + f'exec {TC}/usr/bin/aarch64-linux-gnu-as "$@"\n')
    _sh(sh / 'gccb/ld', '# collect2\'s linker: host cross ld (binutils 2.42, as Noble) on the arm64 root; no LTO plugin\n' + tcl +
        'n=$#; skip=0\nwhile [ $n -gt 0 ]; do\n  x=$1; shift; n=$((n - 1))\n'
        '  if [ $skip = 1 ]; then skip=0; continue; fi\n  case "$x" in\n'
        '    -plugin) skip=1; continue ;;\n    -plugin-opt=*) continue ;;\n'
        f'    -L{NS_ROOT}*) ;;\n    -L/*) [ -d "${{x#-L}}" ] || x="-L{NS_ROOT}${{x#-L}}" ;;\n  esac\n'
        '  set -- "$@" "$x"\ndone\n'
        f'exec {TC}/usr/bin/aarch64-linux-gnu-ld --sysroot={NS_ROOT} "$@"\n')
    _sh(sh / 'g++-9', f'exec {q} {NS_ROOT}/usr/bin/g++-9 -wrapper {NS_SH}/qwrap -B{NS_SH}/gccb/ "$@"\n')
    sc = sh / 'cuda'
    (sc / 'bin').mkdir(parents=True)
    shutil.copyfile(cu / 'bin/nvcc', sc / 'bin/nvcc')
    (sc / 'bin/nvcc').chmod(0o755)
    shutil.copyfile(cu / 'bin/nvcc.profile', sc / 'bin/nvcc.profile')
    for t in ('ptxas', 'cudafe++', 'fatbinary', 'nvlink', 'bin2c'):
        _sh(sc / 'bin' / t, f'exec {q} {NS_STAGE}/bin/{t} "$@"\n')
    (sc / 'nvvm/bin').mkdir(parents=True)
    _sh(sc / 'nvvm/bin/cicc', f'exec {q} {NS_STAGE}/nvvm/bin/cicc "$@"\n')
    for d in BINDS_CUDA:
        (sc / d).mkdir(parents=True, exist_ok=True)   # mount points for the stage's trees
    (sc / 'include').symlink_to('targets/aarch64-linux/include')
    (sc / 'lib64').symlink_to('targets/aarch64-linux/lib')
    mounts = [('tmpfs', '/opt')]
    mounts += [(st / 'cuda-10.2', NS_STAGE), (root, NS_ROOT), (sh, NS_SH), (sc, CUDA)]
    mounts += [(cu / d, f'{CUDA}/{d}') for d in BINDS_CUDA]
    ns = {'root': root, 'sh': sh, 'st': st, 'mounts': mounts}
    gv = _ns_run(ns, work, [sh / 'g++-9', '--version'], timeout=120)
    return ns, {'gxx_root_packages': pkgs, 'gxx_version': gv['stdout'].splitlines()[0] if gv['stdout'] else gv['stderr'][-300:],
                'namespace_paths': {'stage': NS_STAGE, 'gxx_root': NS_ROOT, 'shadow': NS_SH, 'cuda': CUDA, 'src': SRC_DEST}}


def _ns_run(ns, work, cmd, binds=(), cwd='/', env=None, timeout=3600):
    """cmd in a private user+mount namespace: tmpfs /opt with the fixed card/build paths bound in."""
    body = 'set -e\n'
    for src, dst in list(ns['mounts']) + list(binds):
        if src == 'tmpfs':
            body += f'mount -t tmpfs none {dst}\n'
            continue
        body += f'mkdir -p {dst}\nmount --bind {src} {dst}\n'
    body += f'mkdir -p {NS_TMP}\ncd {cwd}\nexec "$@"\n'
    script = Path(work) / 'ns-run.sh'
    script.write_text(body)
    return run(['unshare', '-rmp', '--fork', '--mount-proc', 'sh', script, *cmd], env=env or {'PATH': '/usr/bin:/bin', 'LANG': 'C'}, timeout=timeout)


def build_app(name, ns, work):
    srcname, flags = APPS[name]
    wd = Path(work) / 'src'
    shutil.rmtree(wd, ignore_errors=True)
    shutil.copytree(SVE_SHIM, wd / 'cuda-glibc-shim')
    shutil.copyfile(SRCDIR / srcname, wd / srcname)
    for p in wd.rglob('*'):   # fixed mtimes: the PTX .file directive records the source mtime
        os.utime(p, (int(BUILD_EPOCH), int(BUILD_EPOCH)), follow_symlinks=False)
    od = Path(work) / 'bin'
    od.mkdir(parents=True, exist_ok=True)
    exe = od / name
    if exe.exists():
        exe.unlink()
    pm = f'-ffile-prefix-map={NS_TMP}=/tmp,-ffile-prefix-map={NS_ROOT}='
    cmd = [QEMU, '-L', NS_ROOT, f'{CUDA}/bin/nvcc', *flags, *NVCC_FLAGS, '-ccbin', f'{NS_SH}/g++-9', '-I', SHIM_DEST,
           '-Xcompiler', pm, '-Xlinker', '--disable-new-dtags', '-Xlinker', f'-rpath,{RPATH}', '-Xlinker', '--build-id=none',
           srcname, '-o', f'{NS_OUT}/{name}']
    env = {'PATH': '/usr/bin:/bin', 'LANG': 'C', 'TMPDIR': NS_TMP, 'SOURCE_DATE_EPOCH': BUILD_EPOCH}
    r = _ns_run(ns, work, cmd, binds=[(wd, SRC_DEST), (od, NS_OUT)], cwd=SRC_DEST, env=env)
    rec = {'exit_code': r['exit_code'], 'route': ROUTE, 'flags': flags + NVCC_FLAGS, 'source': srcname,
           'source_sha256': sha(SRCDIR / srcname), 'log_tail': (r['stdout'] + r['stderr'])[-1500:]}
    if r['exit_code'] == 0 and exe.is_file():
        rec['tmpxft_normalised'] = B.normalise(exe)
        info = B.elf_info(exe)
        rec.update({k: info[k] for k in ('sha256', 'bytes', 'needed', 'cubins', 'ptx')}, rpath=[list(x) for x in info['rpath']])
        data = exe.read_bytes()
        rec['build_paths_left'] = sorted({s for s in (str(work), str(ns['root']), str(ns['sh']), str(ns['st']), str(ROOT),
                                                      NSB) if s.encode() in data})
        rec['path'] = str(exe)
    return rec


def build(out):
    out = Path(out)
    st, rec = stage(out)
    work = out / 'cudagdb10-build'
    shutil.rmtree(work, ignore_errors=True)
    ns, trec = toolchain(work, st)
    rec['toolchain'] = trec
    rec['apps'] = {n: build_app(n, ns, work) for n in APPS}
    rec['dbg_lines'] = dbg_lines()
    rec['route'] = ROUTE
    rec['stage'] = str(st)
    # the compiler root and shadow are build inputs only (about 300 MB): drop them, keep the binaries
    shutil.rmtree(work / 'root', ignore_errors=True)
    shutil.rmtree(work / 'shadow', ignore_errors=True)
    shutil.rmtree(work / 'src', ignore_errors=True)
    write_json(out / 'cudagdb10.json', {k: v for k, v in rec.items()})
    return rec


def ok(rec):
    """Names of the parts that are not as expected; build.py stops on any."""
    bad = []
    for n, a in rec['apps'].items():
        if a['exit_code'] or a.get('rpath') != [['RPATH', RPATH]] or a.get('cubins') != ['sm_53'] or a.get('build_paths_left'):
            bad.append(n)
        elif [x for x in a['needed'] if x.startswith(('libcuda', 'libcudart', 'libnv'))]:
            bad.append(n + ':nvidia_needed')
    if not {'libncurses.so.5', 'libtinfo.so.5'} <= set(rec['compat_files']):
        bad.append('compat')
    return bad
