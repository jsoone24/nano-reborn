"""ONNX Runtime with the CUDA execution provider (EP; both editions) and the TensorRT execution provider (Full), Python 3.12
wheel, cross-build on the build host, import check under QEMU.  No models in the build or the wheel.

- Full: ONNX Runtime 1.20.1 (the last release line whose TensorRT EP keeps the TensorRT 8.5 code paths: the
  provider source has explicit NV_TENSORRT_MAJOR == 8 && NV_TENSORRT_MINOR == 5 branches) built against the Jetson
  TensorRT 8.5.2 / cuDNN 8.6.0 / CUDA 11.8 of the Full edition.  The ONNX parser is TensorRT's own libnvonnxparser
  8.5.2 (onnxruntime_USE_TENSORRT_BUILTIN_PARSER=ON); the onnx-tensorrt OSS parser pinned by 1.20.1 targets
  TensorRT 10 and is not built.
- Modern: ONNX Runtime 1.31.1 with the CUDA EP, CUDA 12.9 + cuDNN 9.10.2, no TensorRT.
- CMAKE_CUDA_ARCHITECTURES=53-real: sm_53 SASS only, no PTX.  Flash and
  memory-efficient attention are off (sm_80 / sm_50+ CUTLASS kernels that ORT itself disables below sm_53/sm_80).
- Host protoc: the linux-x86_64 release that each version's cmake/deps.txt pins (its sha1 and a sha256 pinned here are
  checked).  The other dependencies are the archives of manifests/onnxruntime-dependencies.lock.json (sha256), which
  ORT's own FetchContent takes from a local mirror folder.
- The wheel is made by ORT's setup.py with the host Python 3.12 (same minor as the board) and --plat-name
  linux_aarch64; every ELF in it is audited (sm_53 only, no PTX, no build paths).
"""
import hashlib
import json
import os
import re
import shutil
import tarfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

from . import build as B
from . import noblesysroot as NS
from .common import GIT_CHECKS, ROOT, git_source, load_json, ART, QEMU, SRC, SVE_SHIM, TC, fetch, jobs, run, sha, utc, write_json
from .cupy import GFX_R36
from .ggmlapps import elf_audit, toolchain, wrappers
from .pyext import BASE_ROOT

SYSROOT_REQUEST = ['libc6-dev', 'libpython3.12-dev', 'zlib1g-dev']
STAGE_JETSON = (ROOT / 'artifacts/nvidia-full-bundle/stage-jetson/jetson')
TRT_HEADERS = ['NvInfer.h', 'NvInferImpl.h', 'NvInferLegacyDims.h', 'NvInferRuntime.h', 'NvInferRuntimeCommon.h',
               'NvInferRuntimePlugin.h', 'NvInferVersion.h', 'NvInferPlugin.h', 'NvInferPluginUtils.h', 'NvOnnxConfig.h',
               'NvOnnxParser.h', 'NvInferConsistency.h', 'NvInferConsistencyImpl.h', 'NvInferSafeRuntime.h']
TRT_LIBS = {'nvinfer': 'libnvinfer.so.8', 'nvinfer_plugin': 'libnvinfer_plugin.so.8', 'nvonnxparser': 'libnvonnxparser.so.8'}
CUDNN8_LIBS = ['cudnn', 'cudnn_adv_infer', 'cudnn_adv_train', 'cudnn_cnn_infer', 'cudnn_cnn_train', 'cudnn_ops_infer',
               'cudnn_ops_train']
# per edition: cuDNN libraries and major, the NVRTC link name (cudnn_frontend links CUDA::nvrtc) and its builtins library;
# the names are the link names of manifests/cuda-runtime-libs.lock.json
LINK = {'full': {'cudnn': CUDNN8_LIBS, 'cudnn_major': 8, 'nvrtc': 'libnvrtc.so.11.2', 'builtins': 'libnvrtc-builtins.so.11.8',
                 # further files of the TensorRT and DLA packages, for the import check of the TensorRT EP
                 'extra_files': ['libnvinfer_builder_resource.so.8.5.2', 'libnvdla_compiler.so'],
                 'extra_links': list(TRT_LIBS.values()) + ['libcudla.so.1']},
        # 1.31 links only libcudnn (cudnn_frontend and the sub-libraries are loaded at run time, cudnn_stub.cc) and
        # does not link NVRTC.
        # 1.31's bundled cudnn_frontend includes <nvrtc.h> in its dynamic-loading shim (experimental/nvrtc_shim.h): the
        # header only, no libnvrtc link
        'modern': {'cudnn': ['cudnn', 'cudnn_graph'], 'cudnn_major': 9, 'nvrtc': None, 'builtins': None,
                   'nvrtc_headers_only': True, 'extra_files': [], 'extra_links': []}}
VERSIONS = {
    'full': {'version': '1.20.1', 'url': 'https://github.com/microsoft/onnxruntime/archive/refs/tags/v1.20.1.tar.gz',
             'file': 'onnxruntime-1.20.1.tar.gz', 'sha256': 'd4c005506a2bbf88a838b14f8d1578406b8be2fb64abb50beeff908fb272529e',
             'size': 240601019, 'dir': 'onnxruntime-1.20.1', 'tensorrt': True},
    # the CUDA EP of 1.31.1 is still in-tree (onnxruntime_BUILD_CUDA_EP_AS_PLUGIN defaults OFF)
    'modern': {'version': '1.31.1', 'url': 'https://github.com/microsoft/onnxruntime/archive/refs/tags/v1.31.1.tar.gz',
               'file': 'onnxruntime-1.31.1.tar.gz', 'sha256': '92ffbf8b97872fd1e73c9eebdf3319d9a3b24919ae438d27db903b72ee08939e',
               'size': 280354523, 'dir': 'onnxruntime-1.31.1', 'tensorrt': False},
}
PROTOC = {'1.20.1': ('https://github.com/protocolbuffers/protobuf/releases/download/v21.12/protoc-21.12-linux-x86_64.zip',
                     '338462004aa5be9fba45b35b5b4be43f69b47a90',
                     '3a4c1e5f2516c639d3079b1586e703fc7bcfa2136d58bda24d1d54f949c315e8'),
          '1.31.1': ('https://github.com/protocolbuffers/protobuf/releases/download/v33.6/protoc-33.6-linux-x86_64.zip',
                     '44c6aeb3f494e4f8e46d283b05e087c47cf6369d',
                     '9c49962391ff8b5754342509efc3885db91dfe11a358e1e98c9a71518f0ad199')}
DEPS = ROOT / 'manifests/onnxruntime-dependencies.lock.json'      # archives of cmake/deps.txt that the build uses
# Eigen: 1.20.1 pins the GitLab archive of commit e7248b26 by sha1 be8be39f, but GitLab now serves a regenerated archive
# of that commit (sha1 32b145f5), so the pinned zip cannot be fetched.  The same commit is
# fetched with git (commit and tree ids verified) and given to ORT as a preinstalled Eigen.  1.31.1 pins a
# github.com/eigen-mirror archive whose sha1 05b19b49 still matches, so it comes with the other dependencies.
EIGEN = {'1.20.1': {'repo': 'https://gitlab.com/libeigen/eigen.git', 'commit': 'e7248b26a1ed53fa030c5c459f7ea095dfd276ac',
                    'tree': '3142f2e6ec15a2cb94c6d1bb751953cbc5f1c948',
                    'files_sha256': '177ea3e72b0d6a53b8f376335e7890ae6f02097ce77aee90741182c3e3454bf3'}}
# Source patches (exact text, each must match once).  The Full cuBLAS is Jetson cuBLAS 11.6.6 (the only CUDA 11 cuBLAS
# with sm_53), older than the CUDA 11.8 toolkit; ORT gates its cuBLASLt 11.8 matmul
# attributes on CUDA_VERSION, so they are gated on the cuBLAS version as well (otherwise gemm_float8.cu fails: undefined
# CUBLASLT_MATMUL_DESC_SM_COUNT_TARGET / FAST_ACCUM / *_SCALE_POINTER / BIAS_DATA_TYPE).  FP8 GEMM needs sm_89 anyway.
JNR = ' && CUBLAS_VERSION >= 11800  /* jnr: Jetson cuBLAS 11.6.6 has no cuBLASLt 11.8 attributes */'
TRT_EP = 'onnxruntime/core/providers/tensorrt/tensorrt_execution_provider.cc'
TRT86 = '#if NV_TENSORRT_MAJOR == 8 && NV_TENSORRT_MINOR > 5 || NV_TENSORRT_MAJOR > 8  /* jnr: TRT 8.6+ API */\n'
CONTRIB = 'onnxruntime/contrib_ops/cuda/cuda_contrib_kernels.cc'
MOE_OPS = [('float', 'MoE'), ('MLFloat16', 'MoE'), ('BFloat16', 'MoE'), ('BFloat16', 'QMoE'), ('MLFloat16', 'QMoE')]
PATCHES = {'1.20.1': [
    ('onnxruntime/contrib_ops/cuda/math/gemm_float8.cu',
     '#if CUDA_VERSION >= 11060\n  // CUBLASLT_MATMUL_DESC_SM_COUNT_TARGET', f'#if CUDA_VERSION >= 11060{JNR}\n  // CUBLASLT_MATMUL_DESC_SM_COUNT_TARGET'),
    ('onnxruntime/contrib_ops/cuda/math/gemm_float8.cu',
     '#if CUDA_VERSION >= 11080\n    // CUBLASLT_MATMUL_DESC_FAST_ACCUM', f'#if CUDA_VERSION >= 11080{JNR}\n    // CUBLASLT_MATMUL_DESC_FAST_ACCUM'),
    ('onnxruntime/contrib_ops/cuda/math/gemm_float8.cu',
     '#if !defined(DISABLE_FLOAT8_TYPES)\n    if (dtype_Y == ONNX_TENSOR_ELEMENT_DATA_TYPE_FLOAT8E4M3FN ||',
     f'#if !defined(DISABLE_FLOAT8_TYPES){JNR}\n    if (dtype_Y == ONNX_TENSOR_ELEMENT_DATA_TYPE_FLOAT8E4M3FN ||'),
    # TensorRT 8.5: setHardwareCompatibilityLevel is TRT 8.6+.  The constructor already forces engine_hw_compatible_ to
    # false below 8.6 (its own #if), but the two call sites are unguarded.
    (TRT_EP, '    trt_config->setHardwareCompatibilityLevel(nvinfer1::HardwareCompatibilityLevel::kAMPERE_PLUS);\n    cache_hw_compat',
     f'{TRT86}    trt_config->setHardwareCompatibilityLevel(nvinfer1::HardwareCompatibilityLevel::kAMPERE_PLUS);\n#endif\n    cache_hw_compat'),
    (TRT_EP, '        trt_config->setHardwareCompatibilityLevel(nvinfer1::HardwareCompatibilityLevel::kAMPERE_PLUS);\n        LOGS_DEFAULT(INFO)',
     f'{TRT86}        trt_config->setHardwareCompatibilityLevel(nvinfer1::HardwareCompatibilityLevel::kAMPERE_PLUS);\n#endif\n        LOGS_DEFAULT(INFO)'),
],
    # 1.31.1 builds every contrib_ops/cuda/llm/*.cu only into an object library whose archs are filtered with
    # MIN_SM 75 (cmake/onnxruntime_providers_cuda.cmake); with 53-real that library is empty, but the MoE / QMoE
    # contrib ops (moe/moe.cc, moe/moe_quantization.cc: CutlassMoeFCRunner, moe_gemv, weight_only preprocess) are still
    # compiled and registered, so libonnxruntime_providers_cuda.so has 51 undefined onnxruntime::llm symbols and the
    # CUDA EP dlopen fails.  Those two units and their five kernel registrations are removed; MatMulNBits
    # stays (its fpA_intB path is already off, onnxruntime_USE_FPA_INTB_GEMM=OFF).  Removed CUDA kernels: MoE
    # float/MLFloat16/BFloat16, QMoE MLFloat16/BFloat16 (upstream builds them only for sm_75+ anyway).
    '1.31.1': [
        ('cmake/onnxruntime_providers_cuda.cmake', '    if (NOT onnxruntime_ENABLE_ATEN)\n',
         '    # jnr: MoE/QMoE need the sm_75+ llm kernels, not built for 53-real\n'
         '    list(REMOVE_ITEM onnxruntime_cuda_contrib_ops_cc_srcs\n'
         '      "${ONNXRUNTIME_ROOT}/contrib_ops/cuda/moe/moe.cc"\n'
         '      "${ONNXRUNTIME_ROOT}/contrib_ops/cuda/moe/moe_quantization.cc"\n    )\n'
         '    if (NOT onnxruntime_ENABLE_ATEN)\n'),
    ] + [(CONTRIB, f'{pre}CUDA_MS_OP_TYPED_CLASS_NAME(1, {t}, {op}{post}', f'// jnr sm_53: no {op} {t} (sm_75+ llm kernels)\n')
         for t, op in MOE_OPS for pre, post in (('class ', ');\n'), ('      BuildKernelCreateInfo<', ')>,\n'))]}
MODEL_RX =re.compile(r'\.(onnx|ort|pb|pt|pth|safetensors)$', re.I)
# after strip_models (every version): onnxruntime.datasets keeps only __init__.py, its *.pb/*.onnx glob is empty and the
# pybind post-link `cmake -E copy <dest>` fails with no source; copy __init__.py there instead
DATASETS_GLOB = ('file(GLOB onnxruntime_python_datasets_data CONFIGURE_DEPENDS\n'
                 '    "${ONNXRUNTIME_ROOT}/python/datasets/*.pb"\n    "${ONNXRUNTIME_ROOT}/python/datasets/*.onnx"\n)\n')
STRIPPED_PATCHES = [('cmake/onnxruntime_python.cmake', DATASETS_GLOB, DATASETS_GLOB +
                     'if(NOT onnxruntime_python_datasets_data)  # jnr: example models stripped\n'
                     '  set(onnxruntime_python_datasets_data "${ONNXRUNTIME_ROOT}/python/datasets/__init__.py")\nendif()\n')]


def apply_patches(version, src, patches=None):
    out = []
    for rel, old, new in (PATCHES.get(version, []) if patches is None else patches):
        f = src / rel
        t = f.read_text()
        if t.count(old) != 1:
            raise SystemExit(f'patch {rel}: expected text found {t.count(old)} times')
        before = sha(f)
        f.write_text(t.replace(old, new))
        out.append({'file': rel, 'before_sha256': before, 'after_sha256': sha(f)})
    return out


def strip_models(src):
    """No example models in the image: the packaged Python tree carries example models
    (onnxruntime.datasets mul_1/sigmoid/logreg_iris, tools/microbench models, TRT perf test data); they are removed from
    the source before configure (CMake globs them, setup.py package_data skips absent files) and recorded."""
    out = {}
    for f in sorted((src / 'onnxruntime/python').rglob('*')):
        if f.is_file() and MODEL_RX.search(f.name):
            out[f.relative_to(src).as_posix()] = sha(f)
            f.unlink()
    return out


def sha1(p):
    h = hashlib.sha1()
    with open(p, 'rb') as f:
        for b in iter(lambda: f.read(1 << 20), b''):
            h.update(b)
    return h.hexdigest()


def eigen_src(version):
    e = EIGEN[version]
    d = git_source.checkout(SRC / 'ort' / f'eigen-{e["commit"]}', e['repo'], e['commit'], e['tree'], e['files_sha256'])
    return d, dict(e, verified=GIT_CHECKS)


def dependencies(version, src):
    """Puts the archives that ORT's CMake build downloads into its mirror folder, checked by SHA-256.

    cmake/deps.txt pins them by SHA-1 only. Any other entry of deps.txt gets a URL that cannot be opened, so an option
    that needs one more archive stops at configure time instead of downloading it.
    """
    want = {r['name']: r for r in load_json(DEPS)[version]}
    deps = src / 'cmake/deps.txt'
    rec = {'deps_txt_sha256': sha(deps), 'archives': list(want.values())}
    out = []
    for line in deps.read_text().splitlines():
        if line and not line.startswith('#'):
            name, url, digest = line.strip().split(';')
            r = want.pop(name, None)
            if r is None:
                line = f'{name};file:///not-pinned/{name};{digest}'
            elif (r['url'], r['sha1']) != (url, digest.lower()):
                raise SystemExit(f'onnxruntime {version}: deps.txt entry {name} differs from {DEPS.name}')
            else:
                rel = url.removeprefix('https://')
                to = src / 'mirror' / rel
                to.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(fetch(url, SRC / 'dl/ort-deps' / rel, r['sha256'], r['size']), to)
        out.append(line)
    if want:
        raise SystemExit(f'onnxruntime {version}: not in deps.txt: {sorted(want)}')
    deps.write_text('\n'.join(out) + '\n')
    return rec


def numpy_include(ed, work):
    """numpy 1.26.4 headers from the pinned edition wheel (the board's numpy is Noble python3-numpy 1.26.4)."""
    whl = next((SRC / 'edition-wheels' / ed).glob('numpy-1.26.4-cp312-cp312-*aarch64*.whl'))
    d = work / 'numpy'
    with zipfile.ZipFile(whl) as z:
        for n in z.namelist():
            if n.startswith('numpy/core/include/'):
                z.extract(n, d)
    return d / 'numpy/core/include', {'wheel': whl.name, 'sha256': sha(whl)}


def link_dir(ed, work, extra_links=()):
    """The cuDNN / TensorRT / NVRTC files for link time and QEMU: links to NVIDIA's unmodified files, each checked against
    manifests/cuda-runtime-libs.lock.json.  extra_links: further link names a caller links (jetson-inference:
    libnvparsers.so.8)."""
    d = work / 'ort-link'
    d.mkdir(exist_ok=True)
    files, _ = B.c1_members(ed)
    L = LINK[ed]
    names = [f'lib{n}.so.{L["cudnn_major"]}' for n in L['cudnn']] + L['extra_links'] + [x for x in (L['nvrtc'], L['builtins']) if x] + list(extra_links)
    want = {B.c1_soname_file(ed, so)[0]: so for so in names}
    want.update({f: None for f in L['extra_files']})
    rec = {'files': {}}
    for f, so in want.items():
        found = next((sd / f for sd in B.EDITIONS[ed]['stage_libs'] if (sd / f).is_file()), None)
        if found is None or sha(found) != files[f]:
            raise SystemExit(f'{ed}: {f} is missing or not the published file (scripts/stage-nvidia-inputs.py)')
        (d / f).symlink_to(found.resolve())
        if so and so != f:
            (d / so).symlink_to(f)
        rec['files'][f] = {'link': so, 'sha256': files[f]}
    return d, rec


def nvrtc_dev(ed, top, links):
    """nvrtc.h from the edition's CUDA redist cuda_nvrtc archive (the toolkit tree of build.py has no NVRTC) and the dev link
    targets/aarch64-linux/lib/libnvrtc.so -> the c1 file; cudnn_frontend (an ORT dependency) links CUDA::nvrtc."""
    m, _ = B.redist_manifest(ed)
    arc, e = B.redist_archive(m, 'cuda_nvrtc')
    tgt = top / 'targets/aarch64-linux'
    got = []
    with tarfile.open(arc) as t:
        for mem in t.getmembers():
            rel = mem.name.split('/', 1)[1] if '/' in mem.name else ''
            if rel.startswith('include/') and mem.isfile():
                dst = tgt / rel
                if dst.exists():
                    raise SystemExit(f'toolkit collision {rel}')
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.write_bytes(t.extractfile(mem).read())
                got.append(rel)
    if LINK[ed]['nvrtc']:
        (tgt / 'lib/libnvrtc.so').symlink_to(links / LINK[ed]['nvrtc'])
    return {'link': LINK[ed]['nvrtc'], 'archive': arc.name, 'sha256': e['sha256'], 'version': m['cuda_nvrtc']['version'], 'headers': sorted(got)}


def trt_home(ed, work, links):
    """TensorRT 8.5.2 (Full): headers from the Jetson stage, unversioned dev links -> NVIDIA's files."""
    h = work / 'trt'
    (h / 'include').mkdir(parents=True)
    (h / 'lib').mkdir()
    inc = STAGE_JETSON / 'usr/include/aarch64-linux-gnu'
    rec = {'headers': {}}
    for n in TRT_HEADERS:
        if (inc / n).is_file():
            shutil.copyfile(inc / n, h / 'include' / n)
            rec['headers'][n] = sha(inc / n)
    for name, so in TRT_LIBS.items():
        (h / 'lib' / f'lib{name}.so').symlink_to(links / so)
    return h, rec


def cudnn_home(ed, work, top, links):
    h = work / 'cudnn'
    (h / 'lib').mkdir(parents=True)
    (h / 'include').symlink_to(top / 'targets/aarch64-linux/include')
    for n in LINK[ed]['cudnn']:
        (h / 'lib' / f'lib{n}.so').symlink_to(links / f'lib{n}.so.{LINK[ed]["cudnn_major"]}')
    return h


def options(ed, v, top, trt, cudnn, protoc, npinc, sysroot):
    o = {'CMAKE_BUILD_TYPE': 'Release', 'onnxruntime_DEV_MODE': 'OFF', 'onnxruntime_BUILD_UNIT_TESTS': 'OFF',
         'onnxruntime_BUILD_SHARED_LIB': 'ON', 'onnxruntime_ENABLE_PYTHON': 'ON', 'onnxruntime_CROSS_COMPILING': 'ON',
         'onnxruntime_USE_CUDA': 'ON', 'onnxruntime_CUDA_HOME': str(top), 'onnxruntime_CUDNN_HOME': str(cudnn),
         'CMAKE_CUDA_ARCHITECTURES': '53-real', 'onnxruntime_USE_FLASH_ATTENTION': 'OFF',
         'onnxruntime_USE_MEMORY_EFFICIENT_ATTENTION': 'OFF', 'onnxruntime_USE_NCCL': 'OFF', 'onnxruntime_USE_MPI': 'OFF',
         'onnxruntime_NVCC_THREADS': '1', 'onnxruntime_ENABLE_LTO': 'OFF', 'onnxruntime_USE_CUDA_NHWC_OPS': 'OFF',
         'ONNX_CUSTOM_PROTOC_EXECUTABLE': str(protoc), 'Python_EXECUTABLE': '/usr/bin/python3',
         'Python_INCLUDE_DIR': str(sysroot / 'usr/include/python3.12'), 'Python_NumPy_INCLUDE_DIR': str(npinc),
         'CMAKE_CUDA_STANDARD_REQUIRED': 'ON', 'onnxruntime_ENABLE_CPUINFO': 'ON',
         # no build-dir RUNPATHs (the provider libraries keep $ORIGIN, which ORT sets through LINK_FLAGS)
         'CMAKE_SKIP_BUILD_RPATH': 'ON'}
    if v['version'] != '1.20.1':
        # 1.31 options that build sm_75+/sm_80+/sm_89+ kernels or prebuilt cubins (none has sm_53 code)
        o.update({'onnxruntime_USE_TRT_FUSED_ATTENTION': 'OFF', 'onnxruntime_USE_FP4_QMOE': 'OFF',
                  'onnxruntime_USE_FP8_QMOE': 'OFF', 'onnxruntime_USE_FPA_INTB_GEMM': 'OFF',
                  'onnxruntime_USE_FP8_KV_CACHE': 'OFF', 'onnxruntime_USE_LEAN_ATTENTION': 'OFF',
                  'onnxruntime_BUILD_CUDA_EP_AS_PLUGIN': 'OFF'})
    if v['tensorrt']:
        o.update({'onnxruntime_USE_TENSORRT': 'ON', 'onnxruntime_TENSORRT_HOME': str(trt),
                  'onnxruntime_USE_TENSORRT_BUILTIN_PARSER': 'ON'})
    return o


def build_wheel(ed, v, src, bld, work, env):
    """ORT's setup.py on the host Python 3.12 (pure packaging of the aarch64 build tree)."""
    args = ['/usr/bin/python3', src / 'setup.py', 'bdist_wheel', '--plat-name', 'linux_aarch64', '--wheel_name_suffix=gpu',
            f'--cuda_version={B.EDITIONS[ed]["cuda"]}']
    w = run(args, cwd=bld, env=dict(env, PYTHONDONTWRITEBYTECODE='1'), timeout=3600)
    (work / 'wheel.log').write_text(w['stdout'][-200000:] + w['stderr'][-100000:])
    whl = sorted((bld / 'dist').glob('*.whl'))
    return w['exit_code'], whl


def wheel_audit(whl, work):
    d = work / 'wheel-x'
    shutil.rmtree(d, ignore_errors=True)
    with zipfile.ZipFile(whl) as z:
        names = z.namelist()
        z.extractall(d)
    elf = elf_audit(d)
    blob = str(work).encode()
    leaks = sorted(n for n in names if (d / n).is_file() and blob in (d / n).read_bytes())
    return {'members': len(names), 'models': sorted(n for n in names if MODEL_RX.search(n)), 'elf': elf,
            'build_path_leaks': leaks}, d


QCHK = r'''
import json, sys
sys.path.insert(0, sys.argv[1])
r = {}
import numpy as np
import onnxruntime as ort
r['version'] = ort.__version__
r['file'] = ort.__file__
r['available'] = ort.get_available_providers()
try:
    r['device'] = ort.get_device()
except Exception as e:
    r['device'] = 'error: %s' % e
import importlib.util
spec = importlib.util.spec_from_file_location('cv2c', sys.argv[2])
m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
rng = np.random.default_rng(5)
cin, cout, hw = 3, 8, 16
w = rng.standard_normal((cout, cin, 3, 3)).astype(np.float32); b = rng.standard_normal(cout).astype(np.float32)
x = rng.standard_normal((1, cin, hw, hw)).astype(np.float32)
model = m.conv_relu_onnx(w.ravel().tolist(), b.tolist(), cin, cout, hw)
s = ort.InferenceSession(model, providers=['CPUExecutionProvider'])
y = s.run(None, {s.get_inputs()[0].name: x})[0]
r['cpu_vs_numpy'] = float(np.abs(y - m.conv_relu_ref(x, w, b)).max())
for p in [q for q in ('TensorrtExecutionProvider', 'CUDAExecutionProvider') if q in r['available']]:
    try:
        s = ort.InferenceSession(model, providers=[p])
        r[p] = {'providers': s.get_providers()}
    except Exception as e:
        r[p] = {'error': ('%s: %s' % (type(e).__name__, e))[:300]}
print('JSDK_ORTQ=' + json.dumps(r), flush=True)
'''


def qemu_check(ed, wx, top, sysroot, work):
    from .common import EX
    lp = ':'.join(str(x) for x in [wx / 'onnxruntime/capi', top / 'targets/aarch64-linux/lib', work / 'ort-link', top / 'c1-link',
                                   *B.EDITIONS[ed]['stage_libs'], GFX_R36, sysroot / 'usr/lib/aarch64-linux-gnu',
                                   BASE_ROOT / 'usr/lib/aarch64-linux-gnu'])
    tsite = work / 'numpy-site'
    shutil.rmtree(tsite, ignore_errors=True)
    whl = next((SRC / 'edition-wheels' / ed).glob('numpy-1.26.4-cp312-cp312-*aarch64*.whl'))
    with zipfile.ZipFile(whl) as z:
        z.extractall(tsite)
    ld = BASE_ROOT / 'usr/lib/ld-linux-aarch64.so.1'
    (work / 'qchk.py').write_text(QCHK)
    r = run([QEMU, '-L', BASE_ROOT, ld, '--library-path', lp, BASE_ROOT / 'usr/bin/python3.12', work / 'qchk.py', wx,
             EX / 'tools/jsdk_cv2cuda.py'], env={'PATH': '/usr/bin:/bin', 'LANG': 'C', 'PYTHONPATH': str(tsite)}, timeout=1800)
    line = next((l for l in r['stdout'].splitlines() if l.startswith('JSDK_ORTQ=')), '')
    return {'rc': r['exit_code'], 'result': json.loads(line[len('JSDK_ORTQ='):]) if line else None,
            'tail': (r['stdout'] + r['stderr'])[-3000:], 'libcuda': {'dir': str(GFX_R36), 'sha256': sha(GFX_R36 / 'libcuda.so.1')}}


def build_ed(ed, out, sysroot):
    v = VERSIONS[ed]
    work = out / ed
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)
    top, tk = B.assemble_toolkit(ed, work)
    B.deterministic_nvvm(top)
    dev = B.install_dev(ed, top)
    w = wrappers(ed, work, sysroot, top, 'onnxruntime')
    tc = toolchain(work, sysroot, top, w)
    links, lrec = link_dir(ed, work)
    lrec['nvrtc_dev'] = nvrtc_dev(ed, top, links) if LINK[ed]['nvrtc'] or LINK[ed].get('nvrtc_headers_only') else None
    trt, trec = trt_home(ed, work, links) if v['tensorrt'] else (None, None)
    cud = cudnn_home(ed, work, top, links)
    with tc.open('a') as f:
        f.write(f'list(APPEND CMAKE_FIND_ROOT_PATH "{cud}"' + (f' "{trt}"' if trt else '') + ')\n')
    purl, psha1, psha256 = PROTOC[v['version']]
    pz = fetch(purl, SRC / 'dl' / Path(purl).name, psha256)
    if sha1(pz) != psha1:
        raise SystemExit(f'protoc sha1 {sha1(pz)} != deps.txt {psha1}')
    with zipfile.ZipFile(pz) as z:
        z.extractall(work / 'protoc')
    protoc = work / 'protoc/bin/protoc'
    protoc.chmod(0o755)
    npinc, nprec = numpy_include(ed, work)
    arc = fetch(v['url'], SRC / 'ort' / v['file'], v['sha256'], v['size'])
    sd = work / 'src'
    sd.mkdir()
    with tarfile.open(arc) as t:
        t.extractall(sd, filter='data')
    src = sd / v['dir']
    patches = apply_patches(v['version'], src)
    stripped = strip_models(src)
    patches += apply_patches(v['version'], src, STRIPPED_PATCHES)
    deps = dependencies(v['version'], src)
    o = options(ed, v, top, trt, cud, protoc, npinc, sysroot)
    erec = None
    if v['version'] in EIGEN:
        eig, erec = eigen_src(v['version'])
        o.update({'onnxruntime_USE_PREINSTALLED_EIGEN': 'ON', 'eigen_SOURCE_PATH': str(eig)})
    o['CMAKE_SHARED_LINKER_FLAGS'] = o['CMAKE_EXE_LINKER_FLAGS'] = o['CMAKE_MODULE_LINKER_FLAGS'] = f'-Wl,-rpath-link,{links}'
    env = {'PATH': '/usr/bin:/bin', 'LD_LIBRARY_PATH': str(TC / 'usr/lib/x86_64-linux-gnu'), 'LANG': 'C',
           'HOME': str(work / 'home'), 'SOURCE_DATE_EPOCH': '1760313600', 'GIT_CEILING_DIRECTORIES': str(sd),
           'NVCC_PREPEND_FLAGS': '-target-dir aarch64-linux' + (f' -I{SVE_SHIM}' if B.EDITIONS[ed]['sve_shim'] else ''),
           'TMPDIR': str(work / 'tmp')}
    (work / 'tmp').mkdir()
    (work / 'home').mkdir()
    bld = work / 'build'
    rec = {'edition': ed, 'source': {k: v[k] for k in ('url', 'sha256', 'size', 'version')},
           'dependencies': deps, 'protoc': {'url': purl, 'sha1': psha1, 'sha256': sha(pz)},
           'numpy': nprec, 'tensorrt': trec, 'c1_link_files': lrec, 'eigen': erec, 'patches': patches, 'stripped_models': stripped, 'toolkit': {k: tk[k] for k in ('redist_manifest', 'nvcc_version')},
           'dev_links': dev['dev_links'], 'options': o, 'nvcc_prepend': env['NVCC_PREPEND_FLAGS']}
    cfg = run(['cmake', '-S', src / 'cmake', '-B', bld, '-G', 'Ninja', f'-DCMAKE_TOOLCHAIN_FILE={tc}',
               *[f'-D{k}={x}' for k, x in o.items()]], env=env, timeout=3600)
    (work / 'configure.log').write_text(cfg['stdout'] + cfg['stderr'])
    rec['configure_rc'] = cfg['exit_code']
    if cfg['exit_code']:
        rec['log_tail'] = (cfg['stdout'] + cfg['stderr'])[-6000:]
        return rec
    if os.environ.get('JSDK_ORT_STOP') == 'configure':
        return rec
    b = run(['cmake', '--build', bld, '-j', jobs(4), '--', '-k', '0'], env=env, timeout=12 * 3600)
    (work / 'build.log').write_text(b['stdout'][-400000:] + b['stderr'][-200000:])
    rec['build_rc'] = b['exit_code']
    if b['exit_code']:
        rec['log_tail'] = (b['stdout'] + b['stderr'])[-6000:]
        return rec
    wrc, whl = build_wheel(ed, v, src, bld, work, env)
    rec['wheel_rc'] = wrc
    if wrc or len(whl) != 1:
        rec['log_tail'] = (work / 'wheel.log').read_text()[-6000:]
        return rec
    dest = out / 'wheels' / ed
    dest.mkdir(parents=True, exist_ok=True)
    shutil.copy2(whl[0], dest / whl[0].name)
    rec['wheel'] = {'file': whl[0].name, 'sha256': sha(whl[0]), 'bytes': whl[0].stat().st_size}
    rec['audit'], wx = wheel_audit(whl[0], work)
    rec['qemu'] = qemu_check(ed, wx, top, sysroot, work)
    for d in (bld, work / 'tmp', sd):
        shutil.rmtree(d, ignore_errors=True)
    return rec


def ok(rec, ed):
    if rec.get('wheel_rc') != 0 or rec['audit']['models'] or rec['audit']['build_path_leaks']:
        return False
    elf = rec['audit']['elf']
    cuda = [k for k in elf if k.endswith('libonnxruntime_providers_cuda.so')]
    if not cuda or elf[cuda[0]]['cubins'] != ['sm_53']:
        return False
    if any(e['ptx'] or any(c != 'sm_53' for c in e['cubins']) for e in elf.values()):
        return False
    if 'Failed to load library' in (rec.get('qemu') or {}).get('tail', ''):
        return False
    q = (rec.get('qemu') or {}).get('result') or {}
    want = ['CUDAExecutionProvider'] + (['TensorrtExecutionProvider'] if VERSIONS[ed]['tensorrt'] else [])
    if VERSIONS[ed]['tensorrt'] and not any(k.endswith('libonnxruntime_providers_tensorrt.so') for k in elf):
        return False
    return (q.get('cpu_vs_numpy', 1) < 1e-4 and all(p in q.get('available', []) for p in want))


def main(argv):
    out = Path(argv[0]).resolve() if argv else ART / f'ort-{utc()}'
    eds = [x for x in argv[1:] if x in VERSIONS] or list(VERSIONS)
    out.mkdir(parents=True, exist_ok=True)
    sysroot, pkgs = NS.build(out / 'sysroot', SYSROOT_REQUEST)
    rec = {'class': 'cross-build on the build host + import under QEMU (R36 libcuda, no GPU)', 'sysroot_packages': pkgs, 'builds': {}}
    # one ort.json per out dir: the build records of editions not rebuilt now are kept (editions are built one at a time)
    prev = out / 'ort.json'
    if prev.exists():
        old = json.loads(prev.read_text())
        keep = {e: r for e, r in old.get('builds', {}).items() if e not in eds}
        if keep:
            if old.get('sysroot_packages') != pkgs:
                raise SystemExit('ort: kept build records used another sysroot package set')
            rec['builds'].update(keep)
            rec['kept_from_previous_run'] = sorted(keep)
    for ed in eds:
        r = build_ed(ed, out, sysroot)
        r['pass'] = ok(r, ed) if r.get('wheel_rc') == 0 else False
        rec['builds'][ed] = r
        print(ed, 'configure', r['configure_rc'], 'build', r.get('build_rc'), 'wheel', r.get('wheel_rc'), 'pass', r['pass'],
              flush=True)
        write_json(out / 'ort.json', rec)
    rec['pass'] = all(r['pass'] for r in rec['builds'].values())
    write_json(out / 'ort.json', rec)
    return 0 if rec['pass'] else 1
