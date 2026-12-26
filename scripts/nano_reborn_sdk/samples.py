# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Nano Reborn contributors
"""The sample programs of the SDK: their source trees, and the programs built from them (HOST, no Nano needed).

CUDA samples: the whole trees of NVIDIA's cuda-samples repository (BSD-3-Clause), v11.8 for Full and v12.9 for Modern,
without the samples that only Windows or QNX can build. Differences from the repository:

- Every sample is compiled for the GPU of the Nano (sm_53).
- Modern also gets the samples that v12.9 no longer has, from v11.8 (bandwidthTest from v12.8).
- Files with NVIDIA's older notice "use outside the terms of the EULA is strictly prohibited" are not copied, although
  the repository's licence is BSD-3-Clause. NVIDIA_FILES names them. nano-reborn-sdk takes them on the board from the
  CUDA samples package of JetPack 4.6 (manifests/public-edition/sdk-archives.json).
- matrixMulDynlinkJIT gets this project's own driver loader in place of such files, and new PTX: the PTX of the
  repository is for GPUs before Fermi, and ptxas 11.8 and 12.9 refuse it for sm_53.
- cuSolverSp_LowlevelCholesky gets a header with cusparseDcsrmv(), which the JetPack file calls and CUDA 11 removed.
- The build files use the shared CUDA libraries, which the SDK installs, where NVIDIA's name the static ones.
- LICENSE.third-party is new: it names the files of other authors and has the Boost licence, which the repository lacks.

`nano-reborn-sdk-kit.py samples` builds the CUDA, libNVVM and cuDNN samples with the program that users run on the board,
jnr-samples, and with the compiler versions of the board. It writes:

- OUT/samples.json: the result of each sample
- OUT/EDITION/tree: the sample tree, which make_sdk_payload.py packs. It has ready programs only of samples whose sources
  may all be passed on and that link no static NVIDIA library
- OUT/r32-uapi: three kernel headers of Jetson Linux R32 that its Multimedia API samples need
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

from . import build as B
from . import lock as LOCK
from . import noblesysroot as NS
from . import sources as S
from .common import ART, EX, ROOT, deb_members, load_json, run, sha, utc, write_json

OWN = EX / 'cuda-samples'
THIRD_PARTY = EX / 'LICENSE.cuda-samples-third-party'
ARCHIVES = ROOT / 'manifests/public-edition/sdk-archives.json'
TOOL = EX / 'tools/jnr-samples'
# samples of other systems: Windows (Direct3D) and QNX (screen)
OTHER_SYSTEMS = re.compile(r'D3D|_screen$')
NOT_COPIED = re.compile(r'\.(sln|vcxproj|dll|lib|docx?|pdf)$|(^|/)(\.vscode|\.git[^/]*|\.clang-format|\.pre-commit[^/]*|doc|win32|win64|lib)(/|$)|(^|/)(dynlink|rendercheck)_d3d')
FROM_V118 = ['0_Introduction/c++11_cuda', '0_Introduction/concurrentKernels', '0_Introduction/cppIntegration',
             '0_Introduction/cppOverload', '0_Introduction/simpleSeparateCompilation',
             '0_Introduction/simpleTemplates_nvrtc', '0_Introduction/simpleVoteIntrinsics_nvrtc',
             '4_CUDA_Libraries/batchedLabelMarkersAndLabelCompressionNPP']
# <sample>/<file> with NVIDIA's EULA notice: from the JetPack package on the board, never in the image or the payload
NVIDIA_FILES = ['cuSolverSp_LowlevelCholesky/cuSolverSp_LowlevelCholesky.cpp', 'particles/particleSystem.cpp',
                'fluidsGLES/fluidsGLES.cpp', 'fluidsGLES/fluidsGLES_kernels.h', 'volumeFiltering/volumeFiltering.cpp',
                'smokeParticles/nvMath.h', 'smokeParticles/nvMatrix.h', 'smokeParticles/nvQuaternion.h',
                'smokeParticles/nvVector.h', 'smokeParticles/renderbuffer.cpp', 'smokeParticles/renderbuffer.h']
# the same notice, not needed: replaced by a file of this project, or part of a sample for other hardware
REPLACED = ['matrixMulDynlinkJIT/cuda_drvapi_dynlink.c', 'matrixMulDynlinkJIT/cuda_drvapi_dynlink.h',
            'matrixMulDynlinkJIT/cuda_drvapi_dynlink_cuda.h', 'matrixMulDynlinkJIT/helper_cuda_drvapi.h',
            'matrixMulDynlinkJIT/extras', 'binomialOptions_nvrtc/common_gpu_header.h', 'cudaNvSciNvMedia/sample.cfg']
EULA = re.compile(rb'(?i)strictly[\s*/#]+prohibited')          # the words may stand on two lines of a comment
NOTE = re.compile(r'(^|/)warandpeace\.txt$')          # a novel that contains the words
STATIC = {'cudart_static': 'cudart', 'cublas_static': 'cublas', 'cublasLt_static': 'cublasLt', 'cusparse_static': 'cusparse', 'curand_static': 'curand',
          **{'npp%s_static' % x: 'npp' + x for x in ('isu', 'if', 'c', 'itc', 'idei', 'ial')}}
# PTX that a program hands to the driver must not be newer than the driver: Jetson Linux R36.4 has the driver of CUDA 12.6,
# whose PTX version is 8.5 (PTX ISA documentation, release notes)
DRIVER_PTX = '8.5'
EMBEDDED_PTX = '6.4'


def _one(text, pattern, repl, what, count=1):
    out, n = re.subn(pattern, repl, text, flags=re.M)
    if n != count:
        raise SystemExit(f'samples: {what}: {n} places found, {count} expected')
    return out


def _edit(path, *edits):
    text = path.read_text()
    for pattern, repl, count in edits:
        text = _one(text, pattern, repl, path.name + ' of ' + path.parent.name, count)
    path.write_text(text)


def _copy_sample(src, dst):
    for p in sorted(src.rglob('*')):
        rel = p.relative_to(src).as_posix()
        if p.is_dir() or NOT_COPIED.search(rel):
            continue
        q = dst / rel
        q.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(p, q)
        q.chmod(0o755 if p.stat().st_mode & 0o111 else 0o644)


def _makefile(p):
    """NVIDIA's v11.8 build file, with the shared libraries, and without the refusal of two samples that JetPack 4.6
    supported on the Nano."""
    text = p.read_text()
    for a, b in STATIC.items():
        text = re.sub(r'-l%s\b' % a, '-l' + b, text)
    if p.parent.name in ('simpleMPI', 'simpleCUDA2GL'):
        text = _one(text, r'^ifeq \(\$\(TARGET_ARCH\),aarch64\)\n  \$\(info >>> WARNING - %s is not supported on aarch64.*\n'
                    r'  SAMPLE_ENABLED := 0\nendif\n' % p.parent.name, '', p.parent.name)
    p.write_text(text)


def _cmakelists(p):
    text = p.read_text()
    if '7_libNVVM' not in p.parts:
        text = re.sub(r'^( *)set\(CMAKE_CUDA_ARCHITECTURES [\d ]+\)', r'\1set(CMAKE_CUDA_ARCHITECTURES 53)', text, flags=re.M)
    if p.parent.name == 'simpleCUDA2GL':
        text = _one(text, r'if\(CMAKE_SYSTEM_PROCESSOR STREQUAL "aarch64"\)', 'if(FALSE)', p.parent.name)
    if p.parent.name in ('ptxjit', 'memMapIPCDrv'):
        text = _one(text, r'^(    COMMAND \$\{CMAKE_CUDA_COMPILER\} .* -ptx \$\{CUDA_KERNEL_SOURCE\})$',
                    r'''\1 -arch=compute_53
    # the driver of the board reads PTX up to version %s
    COMMAND sed -i "s/^\\\\.version .*/.version %s/" ${CUDA_PTX_FILE}''' % (DRIVER_PTX, DRIVER_PTX), p.parent.name)
    p.write_text(text)


def ptx_dump(d, ptx, bits):
    """The PTX as the C array that matrixMulDynlinkJIT.cpp includes"""
    name = 'matrixMul_kernel_%d_ptxdump' % bits
    data = ptx.encode() + b'\0'
    head = '/* The PTX of matrixMul_kernel.cu. Made by scripts/nano_reborn_sdk/samples.py of Nano Reborn. */\n'
    (d / (name + '.h')).write_text(head + '#ifndef %s_h\n#define %s_h\n#ifdef __cplusplus\nextern "C" {\n#endif\n'
                                   'extern unsigned char %s[%d];\n#ifdef __cplusplus\n}\n#endif\n#endif\n' % (name, name, name, len(data)))
    rows = '\n'.join('    ' + ' '.join('0x%02x,' % b for b in data[i:i + 16]) for i in range(0, len(data), 16))
    (d / (name + '.c')).write_text(head + '#include "%s.h"\n\nunsigned char %s[%d] = {\n%s\n};\n' % (name, name, len(data), rows))


def dynlink_sample(ed, top, tree, work):
    """matrixMulDynlinkJIT with this project's driver loader and PTX that sm_53 can run"""
    d = tree / 'Samples/0_Introduction/matrixMulDynlinkJIT'
    kernel = (tree / 'Samples/0_Introduction/matrixMulDrv/matrixMul_kernel.cu').read_text()
    for p in sorted((OWN / 'matrixMulDynlinkJIT').iterdir()):
        if p.suffix != '.in':
            shutil.copyfile(p, d / p.name)
    (d / 'matrixMul_kernel.cu').write_text(kernel + '\n' + (OWN / 'matrixMulDynlinkJIT/matrixMul_kernel.cu.in').read_text())
    out = work / 'matrixMul_kernel.ptx'
    r = run([top / 'bin/nvcc', '-target-dir', 'aarch64-linux', '-ccbin', B.EDITIONS[ed]['cxx'], '-ptx', '-arch=compute_50',
             *(['-I', B.SVE_SHIM] if B.EDITIONS[ed]['sve_shim'] else ['-Wno-deprecated-gpu-targets']),
             '-Xcompiler', f'--sysroot={B.TC}', 'matrixMul_kernel.cu', '-o', out], cwd=d, env=B.env_for(ed))
    if r['exit_code']:
        raise SystemExit('matrixMulDynlinkJIT: ' + r['stderr'][-1500:])
    # the kernel uses no PTX instruction newer than version 6.4, so that every driver since CUDA 10.1 takes it
    ptx = _one(out.read_text(), r'^\.version .*$', '.version ' + EMBEDDED_PTX, 'matrixMul_kernel.ptx')
    out.write_text(ptx)
    c = run([top / 'bin/ptxas', '--gpu-name', 'sm_53', out, '-o', work / 'matrixMul_kernel.cubin'], env=B.env_for(ed))
    if c['exit_code']:
        raise SystemExit('matrixMulDynlinkJIT: ptxas: ' + c['stderr'][-1500:])
    ptx_dump(d, ptx, 64)
    ptx_dump(d, ptx, 32)          # the sample compiles both; a 64-bit program uses the first one only


def notices(tree):
    """Files of the tree with NVIDIA's EULA notice"""
    return sorted(p.relative_to(tree).as_posix() for p in tree.rglob('*')
                  if p.is_file() and not NOTE.search(p.as_posix()) and EULA.search(p.read_bytes()))


def prepare(ed, top, dest, work, v118=None, src=None):
    """The CUDA samples tree of an edition at dest. Returns its record."""
    tag = B.EDITIONS[ed]['samples']
    src = src or S.cuda_samples(tag)[0] / 'tree'
    v118 = v118 or (src if tag == 'v11.8' else S.cuda_samples('v11.8')[0] / 'tree')
    shutil.rmtree(dest, ignore_errors=True)
    work.mkdir(parents=True, exist_ok=True)
    for part in ('Common', 'cmake'):
        if (src / part).is_dir():
            _copy_sample(src / part, dest / part)
    for n in ('LICENSE', 'README.md', 'CHANGELOG.md'):
        if (src / n).is_file():
            shutil.copyfile(src / n, dest / n)
    shutil.copyfile(THIRD_PARTY, dest / 'LICENSE.third-party')
    dirs = {p.parent for f in ('Makefile', 'CMakeLists.txt') for p in (src / 'Samples').rglob(f)}
    leaf = sorted(d for d in dirs if not any(d in o.parents for o in dirs) and not OTHER_SYSTEMS.search(d.name)
                  and '7_libNVVM' not in d.parts)
    if (src / 'Samples/7_libNVVM').is_dir():
        _copy_sample(src / 'Samples/7_libNVVM', dest / 'Samples/7_libNVVM')
    for d in leaf:
        _copy_sample(d, dest / d.relative_to(src))
    if ed == 'modern':
        for s in FROM_V118:
            if (dest / 'Samples' / s).exists():
                raise SystemExit(f'samples: v12.9 has {s}')
            _copy_sample(v118 / 'Samples' / s, dest / 'Samples' / s)
    left = []
    for n in NVIDIA_FILES + REPLACED:
        hits = [p for p in (dest / 'Samples').rglob(Path(n).name) if p.parent.name == Path(n).parent.name]
        for p in hits:
            left.append(p.relative_to(dest).as_posix())
            shutil.rmtree(p) if p.is_dir() else p.unlink()
    for p in (dest / 'Samples').rglob('Makefile'):
        _makefile(p)
    for p in (dest / 'Samples').rglob('CMakeLists.txt'):
        _cmakelists(p)
    if ed == 'modern':
        # NVIDIA's CMakeLists.txt names a folder that does not exist, one level too low
        _edit(dest / 'Samples/8_Platform_Specific/Tegra/EGLSync_CUDAEvent_Interop/CMakeLists.txt',
              (r'^include_directories\(\.\./\.\./\.\./Common\)$', 'include_directories(../../../../Common)', 1))
        # the sample passes the address of a size_t; the function of NPP 12.3.1, which the SDK installs, takes an int *
        _edit(dest / 'Samples/4_CUDA_Libraries/watershedSegmentationNPP/watershedSegmentationNPP.cpp',
              (r'^    size_t aSegmentationScratchBufferSize\[', '    int    aSegmentationScratchBufferSize[', 1))
    for p in (dest / 'Samples').rglob('VulkanBaseApp.cpp'):          # g++ 11 and newer need the header by name
        if '#include <limits>' not in p.read_text():
            _edit(p, (r'\A((?:.|\n)*?)^#include ', r'\1#include <limits>\n#include ', 1))
    dynlink_sample(ed, top, dest, work)
    # NVIDIA's file from JetPack 4.6 calls cusparseDcsrmv(), which CUDA 11 removed: a header of this project offers it
    c = dest / 'Samples/4_CUDA_Libraries/cuSolverSp_LowlevelCholesky'
    shutil.copyfile(OWN / 'cuSolverSp_LowlevelCholesky/cusparse_csrmv.h', c / 'cusparse_csrmv.h')
    if (c / 'CMakeLists.txt').is_file():
        _edit(c / 'CMakeLists.txt', (r'^(    CUDA::cusolver)$', r'\1\n    CUDA::cusparse', 1), (r'\Z', '''
# cusparseDcsrmv() for cuSolverSp_LowlevelCholesky.cpp
set_source_files_properties(cuSolverSp_LowlevelCholesky.cpp PROPERTIES
    COMPILE_OPTIONS "-include;${CMAKE_CURRENT_SOURCE_DIR}/cusparse_csrmv.h")
''', 1))
    else:
        _edit(c / 'Makefile', (r'^(cuSolverSp_LowlevelCholesky\.o: ?cuSolverSp_LowlevelCholesky\.cpp\n\t\$\(EXEC\) \$\(NVCC\))',
                               r'\1 -include cusparse_csrmv.h', 1))
    b = next(p for p in (dest / 'Samples').rglob('binomialOptions_nvrtc') if p.is_dir())
    shutil.copyfile(OWN / 'binomialOptions_nvrtc/common_gpu_header.h', b / 'common_gpu_header.h')
    bad = notices(dest)
    if bad:
        raise SystemExit('samples: files with an NVIDIA EULA notice left: ' + ', '.join(bad))
    names = sorted(p.parent.relative_to(dest).as_posix() for f in ('Makefile', 'CMakeLists.txt') for p in (dest / 'Samples').rglob(f))
    nv = [p for p in left if any(p.endswith('/' + n) for n in NVIDIA_FILES)]
    return {'tag': tag, 'samples': sorted(set(names)), 'from_jetpack': sorted(nv), 'left_out': sorted(set(left) - set(nv)),
            'files': sum(1 for p in dest.rglob('*') if p.is_file()),
            'bytes': sum(p.stat().st_size for p in dest.rglob('*') if p.is_file())}


# ---- building them on the PC ----
# the Ubuntu packages that the samples need: the image has the first ones, "jnr-samples deps" names the others
NOBLE = [*LOCK.REQUESTS['CUDA samples, build'], *LOCK.REQUESTS['cuDNN samples'], 'libegl-dev', 'libgles-dev', 'libdrm-dev']
NOBLE_EXTRA = ['libopenmpi-dev', 'llvm-14-dev']
SETS = ('cuda', 'nvvm', 'cudnn')
# Programs that stay with the user to build. The NVIDIA files in them, or the static NVIDIA libraries that they link, are
# not this project's to pass on; simpleMPI needs a package that the image leaves out.
NO_PROGRAM = {'simpleMPI': 'needs OpenMPI', **{Path(n).parent.name: 'has a source file with an NVIDIA EULA notice' for n in NVIDIA_FILES}}
STATIC_LINK = re.compile(r'cudadevrt|culibos|\w_static\b')
WRAPPER = '''#!/bin/sh
# written by scripts/nano_reborn_sdk/samples.py: a cross compiler that finds what the board has in /usr
export LD_LIBRARY_PATH=%(tclib)s PATH=%(path)s
link=1
for a in "$@"; do case "$a" in -c | -E | -S | -M | -MM | -fsyntax-only | -dumpversion | -dumpmachine | --version) link= ;; esac; done
set -- "$@" --sysroot=%(tc)s -ffile-prefix-map=%(out)s=. -idirafter %(noble)s/usr/include -idirafter %(noble)s/usr/include/aarch64-linux-gnu
[ -z "$link" ] && exec %(real)s "$@"
exec %(real)s "$@" -L%(lib)s -Wl,--build-id=none,-rpath-link=%(lib)s,-rpath-link=%(top)s/c1-link,-rpath-link=%(top)s/targets/aarch64-linux/lib,--allow-shlib-undefined
'''
TOOLCHAIN = '''set(CMAKE_SYSTEM_NAME Linux)
set(CMAKE_SYSTEM_PROCESSOR aarch64)
set(CMAKE_C_COMPILER %(cc)s/aarch64-linux-gnu-gcc)
set(CMAKE_CXX_COMPILER %(cc)s/aarch64-linux-gnu-g++)
set(CMAKE_CUDA_COMPILER %(cuda)s/bin/nvcc)
set(CMAKE_CUDA_HOST_COMPILER %(cc)s/aarch64-linux-gnu-g++)
set(CMAKE_AR %(cc)s/ar)
set(CMAKE_LIBRARY_ARCHITECTURE aarch64-linux-gnu)
set(CMAKE_FIND_ROOT_PATH %(noble)s %(cuda)s)
set(CMAKE_FIND_ROOT_PATH_MODE_PROGRAM NEVER)
set(CMAKE_FIND_ROOT_PATH_MODE_INCLUDE ONLY)
set(CMAKE_FIND_ROOT_PATH_MODE_LIBRARY ONLY)
'''


def _script(p, text):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    p.chmod(0o755)


def _link(p, target):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.symlink_to(target)


def noble(out):
    """Headers and libraries of the Ubuntu packages, without the C library: the cross compiler brings that"""
    root, rec = NS.build(out / 'noble', NOBLE + NOBLE_EXTRA)
    for pkg in ('libc6-dev', 'linux-libc-dev', 'libcrypt-dev'):
        for name in deb_members(S.noble_deb(pkg)[0]):
            p = root / name.removeprefix('./')
            if not p.is_dir() or p.is_symlink():
                p.unlink(missing_ok=True)
    return root, rec


def _redist(m, comp, dest, want):
    """The members of an archive of the CUDA toolkit below the folders in want"""
    arc, e = B.redist_archive(m, comp)
    with tarfile.open(arc) as t:
        for mem in t:
            rel = mem.name.split('/', 1)[-1]
            if mem.isdir() or not rel.startswith(want) or rel.endswith('_static.a'):
                continue
            p = dest / rel
            if p.exists() or p.is_symlink():
                raise SystemExit(f'samples: {comp}: {rel} is there already')
            if mem.issym():
                _link(p, mem.linkname)
            else:
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(t.extractfile(mem).read())
    return {'component': comp, 'version': m[comp]['version'], 'sha256': e['sha256']}


def toolkit(ed, out):
    """The CUDA toolkit as nano-reborn-sdk installs it, with the compiler programs of the PC"""
    top, rec = B.assemble_toolkit(ed, out)
    B.install_dev(ed, top)
    B.deterministic_nvvm(top)
    tgt, m = top / 'targets/aarch64-linux', B.redist_manifest(ed)[0]
    used = [_redist(m, c, tgt, ('include/', 'lib/')) for c in ['cuda_nvrtc'] + ['libnvjitlink'] * (ed == 'modern')]
    used.append(_redist(m, 'cuda_nvcc', out, ('nvvm/include/', 'nvvm/lib64/', 'nvvm/libnvvm-samples/')))
    npp, npp_dev = {'full': ('full-npp', 'full-npp-dev'), 'modern': ('modern-npp-123', 'modern-npp-123-dev')}[ed]
    for name in (npp, npp_dev, ed + '-cufft-static'):
        for p in sorted((S.jetson_deb(name)[0] / 'tree').rglob('targets/aarch64-linux/*/**/*')):
            rel = p.relative_to(next(q for q in p.parents if q.name == 'aarch64-linux'))
            if not p.is_dir() and not (tgt / rel).is_symlink():
                _link(tgt / rel, p)
    for p in sorted((tgt / 'lib').glob('libnpp*.so.*')):       # the installer makes the same links for the linker
        if re.fullmatch(r'libnpp\w+\.so\.\d+', p.name):
            _link(p.with_suffix(''), p.name)
    return top, {'nvcc': rec['nvcc_version'], 'archives': rec['archives'] + used}


def cross(ed, out, top, sr):
    """Compiler wrappers. Returns the folder that stands for /usr/local/cuda, and the one with the compilers."""
    env, real = B.env_for(ed), str(B.EDITIONS[ed]['cxx'])
    cuda, cc = out / 'cross/cuda', out / 'cross/cc'
    v = {'tclib': env['LD_LIBRARY_PATH'], 'path': env['PATH'], 'tc': B.TC, 'out': out, 'noble': sr, 'top': top,
         'lib': sr / 'usr/lib/aarch64-linux-gnu', 'cc': cc, 'cuda': cuda}
    for n in ('g++', 'gcc'):
        _script(cc / ('aarch64-linux-gnu-' + n), WRAPPER % dict(v, real=re.sub(r'g\+\+', n.replace('+', r'+'), real)))
    _script(cc / 'ar', '#!/bin/sh\nLD_LIBRARY_PATH=%s exec %s/usr/bin/aarch64-linux-gnu-ar "$@"\n' % (v['tclib'], B.TC))
    for p in sorted((top / 'bin').iterdir()):
        if p.name != 'nvcc':
            _link(cuda / 'bin' / p.name, p)
    # -lineinfo, and assert() in a source file with a full path, write the folders of this computer into the GPU code
    _script(cuda / 'bin/nvcc', '#!/bin/sh\nfor a; do\n\tshift\n\tcase "$a" in\n\t-lineinfo) continue ;;\n'
            '\t%s/*.cu) a=$(realpath --relative-to=. "$a") ;;\n\tesac\n\tset -- "$@" "$a"\ndone\n'
            'export LD_LIBRARY_PATH=%s\nexec %s/bin/nvcc -target-dir aarch64-linux %s"$@"\n' % (
        out, v['tclib'], top, '-I %s ' % B.SVE_SHIM if B.EDITIONS[ed]['sve_shim'] else ''))
    for n in ('include', 'lib64', 'targets', 'nvvm'):
        _link(cuda / n, top / n)
    _link(cuda / 'lib', top / 'targets/aarch64-linux/lib')
    (out / 'cross/toolchain.cmake').write_text(TOOLCHAIN % v)
    return cuda, cc


def board(ed, out, tree, sr, cuda, cc):
    """A folder with the samples where the board has them, and the file that tells jnr-samples about this PC"""
    st, v = out / 'board', B.EDITIONS[ed]['cuda']
    for n in ('include', 'lib', 'share'):
        _link(st / 'usr' / n, sr / 'usr' / n)
    # the tree, and the files of the JetPack package where the rules of the installer put them
    top = st / f'usr/local/cuda-{v}/samples'
    shutil.copytree(tree, top, copy_function=os.link, symlinks=True)
    deb = S.jetson_deb('cuda-samples-10-2')[0] / 'tree'
    row = next(a for a in load_json(ARCHIVES)['archives'] if a['name'].startswith('cuda-samples-10-2 '))
    placed = [(src, st / dest.lstrip('/')) for src, dest in row['place'][ed] if dest.startswith(f'/usr/local/cuda-{v}/samples/')]
    if len(placed) != len(NVIDIA_FILES) or any(p.exists() for _, p in placed):
        raise SystemExit(f'samples: {ARCHIVES.name} does not place the files that the tree lacks')
    for src, p in placed:
        shutil.copyfile(deb / src, p)
    _link(st / f'usr/local/cuda-{v}/nvvm', out / 'nvvm')
    name, sub = B.EDITIONS[ed]['cudnn_samples']
    x = (S.cuda_repo_deb if ed == 'modern' else S.jetson_deb)(name)[0]
    _link(st / sub, x / 'tree' / sub)
    _link(st / 'opt/nano-reborn/sdk-kit/src/lower_ptx_version.c', EX / 'src/lower_ptx_version.c')
    mpi = sr / 'usr/lib/aarch64-linux-gnu/openmpi'
    cmake = ['-DCMAKE_TOOLCHAIN_FILE=%s/cross/toolchain.cmake' % out, '-DCMAKE_SKIP_RPATH=ON', '-DMPI_mpi_LIBRARY=%s/lib/libmpi.so' % mpi,
             '-DMPI_mpi_cxx_LIBRARY=%s/lib/libmpi_cxx.so' % mpi]
    for lang, libs in (('C', 'mpi'), ('CXX', 'mpi_cxx;mpi')):
        cmake += ['-DMPI_%s_LIB_NAMES=%s' % (lang, libs), '-DMPI_%s_HEADER_DIR=%s/include' % (lang, mpi), '-DMPI_%s_COMPILE_OPTIONS=' % lang]
    write_json(out / 'places.json', {'edition': ed, 'root': str(st), 'cuda': str(cuda), 'gxx': str(cc / 'aarch64-linux-gnu-g++'),
                                     'path': '/usr/bin:/bin', 'nvvm': str(out / 'nvvm'), 'cmake': cmake,
                                     'make': ['CUDA_SEARCH_PATH=%s/lib/stubs' % cuda]})
    return out / 'places.json'


def pack(ed, out, tree, results):
    """The programs that the image may carry, stripped, and programs.json, which jnr-samples reads"""
    dest = tree / 'bin/aarch64/linux/release'
    shutil.rmtree(dest, ignore_errors=True)
    dest.mkdir(parents=True)
    env, rec, why = B.env_for(ed), {}, {}
    for label, r in sorted(results.items()):
        s, name = label.split('/', 1)
        if s != 'cuda' or r['state'] != 'built':
            continue
        d = next(p for p in (tree / 'Samples').rglob(name) if p.is_dir())
        files = [d / n for n in ('Makefile', 'CMakeLists.txt') if (d / n).is_file()]
        # kernels that start kernels (cdp...) need the static library cudadevrt, which CMake links without being asked
        if name in NO_PROGRAM or name.startswith('cdp') or any(STATIC_LINK.search(f.read_text()) for f in files):
            why[name] = NO_PROGRAM.get(name, 'links a static NVIDIA library')
            continue
        src = next(Path(p) for p in r['programs'] if Path(p).name == name)
        run([B.TC / 'usr/bin/aarch64-linux-gnu-strip', '--strip-unneeded', '-o', dest / name, src], env=env, check=True)
        (dest / name).chmod(0o755)
        data = sorted(p for p in src.parent.iterdir() if p.suffix in ('.fatbin', '.ptx', '.cubin') and not (d / p.name).exists())
        for p in data:
            (dest / (name + '.files')).mkdir(exist_ok=True)
            shutil.copyfile(p, dest / (name + '.files') / p.name)
        blob = b''.join(p.read_bytes() for p in [dest / name] + [dest / (name + '.files') / p.name for p in data])
        for word in (str(out), str(Path.home())):
            if word.encode() in blob:
                raise SystemExit(f'samples: {name} holds the path {word} of this computer')
        rec[name] = {'program': name, 'files': [name + '.files/' + p.name for p in data], 'sha256': sha(dest / name)}
    write_json(dest / 'programs.json', rec)
    return rec, why


def build(ed, out, sr, only=()):
    top, tk = toolkit(ed, out)
    tree = out / 'tree'
    res = {'toolkit': tk, 'tree': prepare(ed, top, tree, out / 'work')}
    cuda, cc = cross(ed, out, top, sr)
    places = board(ed, out, tree, sr, cuda, cc)
    names = list(only) or list(SETS)
    if ed == 'full' and not only:              # the v11.8 Makefile of simpleMPI refuses every cross build
        t = subprocess.run([sys.executable, '-I', TOOL, 'list', 'cuda'], env={'JNR_SAMPLES_PLACES': str(places)}, check=True,
                           capture_output=True, text=True).stdout
        names = ['cuda/' + n for n in re.findall(r'^  (\S+)', t, re.M) if n != 'simpleMPI'] + ['nvvm', 'cudnn']
    env = dict(os.environ, JNR_SAMPLES_PLACES=str(places), JSDK_MODID_ROOT=str(out / 'samples'),
               SOURCE_DATE_EPOCH=B.env_for(ed)['SOURCE_DATE_EPOCH'])
    p = subprocess.run([sys.executable, '-I', TOOL, 'build', *names, '--dir', out / 'samples', '--jobs', os.environ.get('JOBS', '3')], env=env)
    results = json.loads((out / 'samples/results.json').read_text())
    res['samples'] = {k: {x: r[x] for x in ('state', 'why') if x in r} for k, r in sorted(results.items())}
    if ed == 'full' and not only:
        res['samples']['cuda/simpleMPI'] = {'state': 'not built here', 'why': 'its Makefile builds only on the computer that runs it'}
    res['programs'], res['programs_not_packed'] = pack(ed, out, tree, results)
    return res, p.returncode


def main(argv):
    """samples [OUT_DIR] [full|modern ...], or samples OUT_DIR [full|modern ...] --only SAMPLE ..."""
    only = argv[argv.index('--only') + 1:] if '--only' in argv else []
    argv = argv[:argv.index('--only')] if '--only' in argv else argv
    eds = [a for a in argv if a in B.EDITIONS] or list(B.EDITIONS)
    if only and not set(argv) - set(B.EDITIONS):          # make_sdk_payload.py would take a few programs for all
        raise SystemExit('samples: --only makes a test build; name a folder outside artifacts for it')
    out = Path(next((a for a in argv if a not in B.EDITIONS), ART / f'samples-{utc()}')).resolve()
    out.mkdir(parents=True, exist_ok=True)
    from .mmapi import r32_uapi
    sr, debs = noble(out)
    res, bad = {'class': 'HOST cross-build (no Nano)', 'noble': debs, 'r32_uapi': r32_uapi(out)[1], 'editions': {}}, []
    for ed in eds:
        res['editions'][ed], rc = build(ed, out / ed, sr, only)
        failed = [k for k, r in res['editions'][ed]['samples'].items() if r['state'] == 'failed']
        bad += ['%s:%s' % (ed, k) for k in failed] or ['%s: jnr-samples ended with %d' % (ed, rc)] * bool(rc)
        for d in ('samples', 'work'):          # gigabytes that nothing reads afterwards
            if not failed and not os.environ.get('JSDK_KEEP'):
                shutil.rmtree(out / ed / d, ignore_errors=True)
    write_json(out / 'samples.json', res)
    print(out / 'samples.json', 'FAIL ' + ' '.join(bad) if bad else 'all built')
    return 1 if bad else 0
