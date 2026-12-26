"""jetson-inference (dusty-nv, MIT) for the Full edition only (TensorRT 8.5.2; Modern has no TensorRT).
Cross-build on the build host, import check under QEMU.  No models: none are downloaded at build time (BUILD_DEPS=NO skips
CMakePreBuild.sh, the model downloader) and none are installed; data/networks and data/images are not linked or copied.

- Source: master 45da40a8 with its pinned submodules: utils = jetson-utils v1 6d5471c9 with the kit's jetson-utils
  edits (jetsonutils.PATCHES: R36 element set, no x264 or x265, no NVJPG, no TensorRT header in jetson-utils), and
  c/plugins/pose = trt_pose 6fa5f5d3 (MIT).  The other submodules (camera-capture, training, docker, ros) are not
  built.  On Full, libjetson-utils and jetson_utils therefore come from this build (one tree, one library).
- CUDA 11.8 front end with host g++-11 and the SVE shim, sm_53 SASS only (upstream 62/72/87 gencodes removed).
- TensorRT 8.5.2: headers from the Jetson stage, link files libnvinfer / libnvinfer_plugin /
  libnvonnxparser / libnvparsers (ort.link_dir); nvcaffe_parser links libnvparsers.so.8 (caffe / UFF loaders kept).
- OpenCV and VPI are optional upstream and are disabled (the kit OpenCV 5 / VPI are not in the build sysroot).
- Python bindings for Python 3.12 (legacy FindPythonLibs path against the sysroot) with the pinned NumPy 1.26.4.
"""
import json
import re
import shutil
from pathlib import Path

from . import build as B
from . import jetsonutils as JU
from . import noblesysroot as NS
from . import ort as O
from .common import GIT_CHECKS, git_source, jobs, ROOT, ART, QEMU, SRC, SVE_SHIM, TC, run, sha, utc, write_json
from .opencv5 import stage_npp
from .pyext import BASE_ROOT

REPO = 'https://github.com/dusty-nv/jetson-inference'
COMMIT = '45da40a8f3c180191b269f57f736caaa025b8a69'
TREE = '90083b7a67b9e4e12905b5b649bc7d2185e97457'
FILES_SHA256 = 'a041b9dd36d4a9e700cc04ebb0845389e484ee505735ed90ee07efde2cc5a114'
TRT_POSE = {'repo': 'https://github.com/dusty-nv/trt_pose', 'commit': '6fa5f5d36c9be4bdf314838d840a82dd1f2960d3',
            'tree': 'f6d289e827f0482f6d4166c4c3ed02587f085f76',
            'files_sha256': '5a64e5ea8cff436ae87c524751485c1994ec3039a4633bbbf550b6c91ba5ba08', 'license': 'MIT'}
EXTRA_SONAMES = ['libnvparsers.so.8']
TRT_EXTRA_HEADERS = ['NvCaffeParser.h', 'NvUffParser.h', 'NvUtils.h']
SITE = JU.SITE
GENCODE53 = 'set(CUDA_NVCC_FLAGS ${CUDA_NVCC_FLAGS}; -gencode arch=compute_53,code=sm_53)  # jnr: T210 sm_53 SASS only'
NUMPY_SET = ('set(NUMPY_FOUND TRUE)  # jnr: the pinned numpy 1.26.4 wheel headers, not the build host interpreter\n'
             '  set(NUMPY_VERSION 1.26.4)\n  set(NUMPY_INCLUDE_DIR "${JNR_NUMPY_INCLUDE_DIR}")')
DL_REFUSE = ('\tLogError(LOG_TRT "jnr: built-in model download disabled (no models ship and none are downloaded); '
             'use --model=PATH\\n");\n\treturn false;  // jnr\n')
PATCHES = [
    ('CMakeLists.txt', '\tset(CUDA_NVCC_FLAGS ${CUDA_NVCC_FLAGS}; -gencode arch=compute_53,code=sm_53 -gencode arch=compute_62,code=sm_62)',
     '\t' + GENCODE53, 1),
    ('CMakeLists.txt', '\t\tset(CUDA_NVCC_FLAGS ${CUDA_NVCC_FLAGS}; -gencode arch=compute_72,code=sm_72)\n', '', 1),
    ('CMakeLists.txt', '\t\tset(CUDA_NVCC_FLAGS ${CUDA_NVCC_FLAGS}; -gencode arch=compute_87,code=sm_87)\n', '', 1),
    ('CMakeLists.txt', 'include_directories(/usr/include/gstreamer-1.0 /usr/lib/${CMAKE_SYSTEM_PROCESSOR}/gstreamer-1.0/include '
     '/usr/include/glib-2.0 /usr/include/libxml2 /usr/lib/${CMAKE_SYSTEM_PROCESSOR}/glib-2.0/include/)',
     'include_directories(${CMAKE_SYSROOT}/usr/include/gstreamer-1.0 ${CMAKE_SYSROOT}/usr/include/glib-2.0 '
     '${CMAKE_SYSROOT}/usr/include/libxml2 ${CMAKE_SYSROOT}/usr/lib/${CMAKE_SYSTEM_PROCESSOR}-linux-gnu/glib-2.0/include/)'
     '  # jnr: cross sysroot', 1),
    ('CMakeLists.txt', '\tlink_directories(/usr/lib/aarch64-linux-gnu/tegra)\n', '\t# jnr: no host Tegra library path\n', 1),
    ('CMakeLists.txt', 'execute_process( COMMAND "${CMAKE_COMMAND}" "-E" "create_symlink" "${PROJECT_SOURCE_DIR}/data/networks" '
     '"${CMAKE_RUNTIME_OUTPUT_DIRECTORY}/networks" )\n', '# jnr: no networks (model) link\n', 1),
    ('CMakeLists.txt', 'execute_process( COMMAND "${CMAKE_COMMAND}" "-E" "create_symlink" "${PROJECT_SOURCE_DIR}/data/images" '
     '"${CMAKE_RUNTIME_OUTPUT_DIRECTORY}/images" )\n', '# jnr: no sample images link\n', 1),
    ('CMakeLists.txt', 'install(CODE "execute_process( COMMAND ${CMAKE_COMMAND} -E create_symlink ${PROJECT_SOURCE_DIR}/data/networks '
     '${CMAKE_INSTALL_PREFIX}/bin/networks )" )\n', '# jnr: no models / networks link into the build tree\n', 1),
    ('CMakeLists.txt', 'install(CODE "execute_process( COMMAND ${CMAKE_COMMAND} -E create_symlink ${PROJECT_SOURCE_DIR}/data/images '
     '${CMAKE_INSTALL_PREFIX}/bin/images )" )\n', '# jnr: no sample images link into the build tree\n', 1),
    ('CMakeLists.txt', 'install(CODE "execute_process( COMMAND ldconfig )")', '# jnr: DESTDIR staging; the kit installer runs ldconfig', 1),
    ('python/CMakeLists.txt', 'message("-- trying to build Python bindings',
     'set(PYTHON_BINDING_VERSIONS 3.12)  # jnr: Noble\nmessage("-- trying to build Python bindings', 1),
    ('python/bindings/CMakeLists.txt', 'find_package(Python3 ${PYTHON_BINDING_VERSION} QUIET COMPONENTS Interpreter Development NumPy)',
     'set(Python3_Interpreter_FOUND FALSE)  # jnr: cross build: the legacy path with the sysroot libpython and pinned NumPy', 1),
    ('python/bindings/CMakeLists.txt', '  find_package(NumPy QUIET)', '  ' + NUMPY_SET, 1),
    ('python/bindings/CMakeLists.txt', '  set(PYTHON_BINDING_INSTALL_DIR /usr/lib/python${PYTHON_VERSION_MAJOR}.${PYTHON_VERSION_MINOR}/dist-packages)',
     '  set(PYTHON_BINDING_INSTALL_DIR /usr/local/lib/python${PYTHON_VERSION_MAJOR}.${PYTHON_VERSION_MINOR}/dist-packages)  # jnr', 1),
    ('tools/CMakeLists.txt', 'add_subdirectory(camera-capture)\n', '# jnr: camera-capture submodule (Qt dataset tool) not fetched\n', 1),
    ('tools/CMakeLists.txt', 'file(COPY "tao-model-downloader.sh" DESTINATION ${CMAKE_RUNTIME_OUTPUT_DIRECTORY})\n', '', 1),
    ('tools/CMakeLists.txt', 'install(PROGRAMS "tao-model-downloader.sh" DESTINATION bin)\n', '# jnr: no model downloader shipped\n', 1),
    # built-in model names never download (upstream: wget --no-check-certificate or the TAO command, both via system());
    # an already-present networks/<dir> still loads, and --model=PATH is unaffected
    ('c/modelDownloader.cpp', '\tif( url.length() > 0 )\n', DL_REFUSE + '\tif( url.length() > 0 )\n', 1),
]
MODEL_RX = re.compile(r'\.(onnx|engine|caffemodel|prototxt|uff|pb|pth|pt|tar\.gz|gguf)$', re.I)
CHECK_PY = r'''
import json, jetson_inference as ji, jetson_utils as ju
r = {'inference': ji.__file__, 'utils': ju.__file__,
     'has': {n: hasattr(ji, n) for n in ('imageNet', 'detectNet', 'segNet', 'poseNet', 'depthNet', 'actionNet', 'backgroundNet', 'tensorNet')}}
print('JNR_JI=' + json.dumps(r), flush=True)
'''


def git_pin(name, repo, commit, tree, files_sha256):
    return git_source.checkout(SRC / 'jetson-apps' / f'{name}-{commit}', repo, commit, tree, files_sha256)


def source(out):
    inf = git_pin('jetson-inference', REPO, COMMIT, TREE, FILES_SHA256)
    gl = run(['git', '-C', inf, 'ls-tree', 'HEAD', 'utils', 'c/plugins/pose'])['stdout']
    pins = dict(reversed(l.split()[2:4]) for l in gl.splitlines())
    if pins != {'utils': JU.COMMIT, 'c/plugins/pose': TRT_POSE['commit']}:
        raise SystemExit(f'jetson-inference submodule pins changed: {pins}')
    pose = git_pin('trt_pose', TRT_POSE['repo'], TRT_POSE['commit'], TRT_POSE['tree'],
                   TRT_POSE['files_sha256'])
    work = out / 'src/jetson-inference'
    shutil.rmtree(work, ignore_errors=True)
    # data/ (sample images, network lists) is not needed to build; keep the build tree small
    shutil.copytree(inf, work, ignore=shutil.ignore_patterns('.git', 'images', 'docs'), symlinks=True)
    (work / 'docs').mkdir(exist_ok=True)
    (work / 'docs/CMakeLists.txt').write_text('# jnr: documentation not built\n')
    shutil.rmtree(work / 'utils', ignore_errors=True)
    usrc, uprov = JU.git_src(out)
    shutil.copytree(usrc, work / 'utils', symlinks=True)
    (work / 'utils/.git').write_text('gitdir: jnr-kit-copy\n')   # upstream's submodule presence check
    shutil.rmtree(work / 'c/plugins/pose', ignore_errors=True)
    shutil.copytree(pose, work / 'c/plugins/pose', ignore=shutil.ignore_patterns('.git'), symlinks=True)
    return work, {'jetson_inference': {'repo': REPO, 'commit': COMMIT, 'tree': TREE, 'license': 'MIT',
                                       'files_sha256': FILES_SHA256, 'verified': GIT_CHECKS + ', submodule gitlinks'},
                  'jetson_utils': uprov, 'trt_pose': dict(TRT_POSE, verified=GIT_CHECKS),
                  'excluded': ['data/images (65 MB sample images)', 'docs', 'submodules camera-capture, training, docker, ros']}


def patch(src):
    rec = JU.patch(src / 'utils')
    for r in rec:
        r['file'] = 'utils/' + r['file']
    for f, old, new, n in PATCHES:
        p = src / f
        t = p.read_text()
        if t.count(old) != n:
            raise SystemExit(f'jetson-inference patch {f}: anchor found {t.count(old)}x, expected {n}: {old[:80]!r}')
        before = sha(p)
        p.write_text(t.replace(old, new))
        rec.append({'file': f, 'count': n, 'before_sha256': before, 'after_sha256': sha(p)})
    return rec


def trt_home(work, links):
    h, rec = O.trt_home('full', work, links)
    inc = O.STAGE_JETSON / 'usr/include/aarch64-linux-gnu'
    for n in TRT_EXTRA_HEADERS:
        shutil.copyfile(inc / n, h / 'include' / n)
        rec['headers'][n] = sha(inc / n)
    (h / 'lib/libnvparsers.so').symlink_to(links / 'libnvparsers.so.8')
    (h / 'lib/libnvcaffe_parser.so').symlink_to(links / 'libnvparsers.so.8')
    return h, rec


DLA = ROOT / 'artifacts/nvidia-full-bundle/stage-jetson/dla'     # the DLA files of NVIDIA's packages that TensorRT's libraries load


def qemu_check(dest, sysroot, top, links, npinc):
    pfx = BASE_ROOT
    ld = pfx / 'usr/lib/ld-linux-aarch64.so.1'
    tgt = top / 'targets/aarch64-linux'
    lp = [dest / 'usr/local/lib', links, DLA, sysroot / 'usr/lib/aarch64-linux-gnu', tgt / 'lib', top / 'c1-link',
          O.GFX_R36, pfx / 'usr/lib/aarch64-linux-gnu']
    q = run([QEMU, '-L', pfx, ld, '--library-path', ':'.join(map(str, lp)), pfx / 'usr/bin/python3.12', '-c', CHECK_PY],
            env={'PATH': '/usr/bin:/bin', 'LANG': 'C', 'QEMU_CPU': 'cortex-a57', 'PYTHONPATH': f"{dest / SITE.lstrip('/')}:{npinc.parents[2]}",
                 'PYTHONDONTWRITEBYTECODE': '1'},
            timeout=900)
    m = re.search(r'JNR_JI=(\{.*\})$', q['stdout'], re.M)
    return {'rc': q['exit_code'], 'result': json.loads(m.group(1)) if m else None, 'tail': (q['stdout'] + q['stderr'])[-1500:]}


def build(out, sysroot, src, npinc):
    ed = 'full'
    work = out / ed
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)
    top, tk = B.assemble_toolkit(ed, work)
    dev = B.install_dev(ed, top)
    npp = stage_npp(ed, top)
    links, lrec = O.link_dir(ed, work, EXTRA_SONAMES)
    trt, trec = trt_home(work, links)
    tc = JU.toolchain(work, sysroot, top)
    # the TensorRT home and the edition link dir go into the toolchain's *_INIT flags: a -DCMAKE_*_FLAGS on the command
    # line replaces them, and the sysroot -L order then lets the cross toolchain's own libm.so script win.
    # The R36 graphics bundle resolves libnvdla_compiler.so's libnvos.so when the programs link.  The -L for npymath is
    # needed because the jetson-utils binding's bare 'npymath' reaches this binding without its link_directories.
    t = tc.read_text()
    t = t.replace('set(CMAKE_CXX_FLAGS_INIT "', f'set(CMAKE_CXX_FLAGS_INIT "-I{trt}/include ')
    for k in ('SHARED', 'EXE', 'MODULE'):
        t = t.replace(f'set(CMAKE_{k}_LINKER_FLAGS_INIT "', f'set(CMAKE_{k}_LINKER_FLAGS_INIT "-L{trt}/lib -Wl,-rpath-link,{links} -Wl,-rpath-link,{DLA} -Wl,-rpath-link,{O.GFX_R36} -L{npinc.parent}/lib ')
    tc.write_text(t)
    tgt = top / 'targets/aarch64-linux'
    c = B.EDITIONS[ed]
    nvflags = [f'-Xcompiler=--sysroot={sysroot}', f'-Xcompiler=-ffile-prefix-map={out}=/jetson-inference-build',
               f'-I{trt}/include']
    if c['sve_shim']:
        nvflags += [f'-I{SVE_SHIM}']
    o = {'CMAKE_BUILD_TYPE': 'Release', 'CMAKE_INSTALL_PREFIX': '/usr/local', 'BUILD_DEPS': 'NO', 'BUILD_INTERACTIVE': 'NO',
         'BUILD_EXPERIMENTAL': 'NO', 'CUDA_TOOLKIT_ROOT_DIR': top, 'CUDA_TOOLKIT_TARGET_DIR': tgt, 'CUDA_HOST_COMPILER': c['cxx'],
         'CUDA_NVCC_FLAGS': ';'.join(nvflags), 'CUDA_PROPAGATE_HOST_FLAGS': 'OFF', 'ENABLE_NVMM': 'OFF',
         'JNR_NUMPY_INCLUDE_DIR': npinc, 'PYTHON_EXECUTABLE': '/usr/bin/python3',
         'PYTHON_INCLUDE_DIR': f'{sysroot}/usr/include/python3.12',
         'PYTHON_LIBRARY': f'{sysroot}/usr/lib/aarch64-linux-gnu/libpython3.12.so',
         'NPYMATH_LIB': npinc.parent / 'lib/libnpymath.a',
         'CMAKE_DISABLE_FIND_PACKAGE_OpenCV': 'ON', 'CMAKE_DISABLE_FIND_PACKAGE_VPI': 'ON',
         'LSB_RELEASE_EXEC': '/bin/false', 'CMAKE_POLICY_VERSION_MINIMUM': '3.5'}
    env = {'PATH': '/usr/bin:/bin', 'LD_LIBRARY_PATH': str(TC / 'usr/lib/x86_64-linux-gnu'), 'LANG': 'C',
           'PKG_CONFIG_SYSROOT_DIR': str(sysroot), 'SOURCE_DATE_EPOCH': '1760313600',
           'PKG_CONFIG_LIBDIR': f'{sysroot}/usr/lib/aarch64-linux-gnu/pkgconfig:{sysroot}/usr/share/pkgconfig',
           'PKG_CONFIG_PATH': '', 'NVCC_PREPEND_FLAGS': '-target-dir aarch64-linux',
           'CUDA_TOOLKIT_ROOT': str(top),  # the bundled FindCUDA takes the cross toolkit root from the environment
           'TMPDIR': str(work / 'tmp')}
    (work / 'tmp').mkdir()
    bld = work / 'build'
    cfg = run(['cmake', '-S', src, '-B', bld, '-G', 'Ninja', f'-DCMAKE_TOOLCHAIN_FILE={tc}',
               *[f'-D{k}={v}' for k, v in o.items()]], env=env, timeout=1800)
    (work / 'configure.log').write_text(cfg['stdout'] + cfg['stderr'])
    rec = {'edition': ed, 'toolkit': {k: tk[k] for k in ('redist_manifest', 'nvcc_version')}, 'npp': npp,
           'dev_links': dev['dev_links'], 'link_files': lrec, 'tensorrt': trec,
           'options': {k: str(v) for k, v in o.items()}, 'configure_rc': cfg['exit_code'],
           'python_found': (cfg['stdout'] + cfg['stderr']).count('found Python version:  3.12') >= 2, 'nvmm': 'ENABLE_NVMM=OFF' in cfg['stdout'] + cfg['stderr']}
    if cfg['exit_code']:
        rec['log_tail'] = (cfg['stdout'] + cfg['stderr'])[-4000:]
        return rec
    b = run(['cmake', '--build', bld, '-j', jobs(6)], env=env, timeout=6 * 3600)
    (work / 'build.log').write_text(b['stdout'][-300000:] + b['stderr'][-100000:])
    rec['build_rc'] = b['exit_code']
    if b['exit_code']:
        rec['log_tail'] = (b['stdout'] + b['stderr'])[-4000:]
        return rec
    dest = work / 'install'
    shutil.rmtree(dest, ignore_errors=True)
    i = run(['cmake', '--install', bld], env=dict(env, DESTDIR=str(dest)), timeout=1800)
    rec['install_rc'] = i['exit_code']
    JU.library_names(dest)
    rec['files'] = {p.relative_to(dest).as_posix(): sha(p) for p in sorted(dest.rglob('*')) if p.is_file() and not p.is_symlink()}
    rec['symlinks'] = {p.relative_to(dest).as_posix(): str(p.readlink()) for p in sorted(dest.rglob('*')) if p.is_symlink()}
    rec['outside_prefix'] = [k for k in rec['files'] if not k.startswith('usr/local/')]
    rec['models'] = [k for k in rec['files'] if MODEL_RX.search(k)]
    rec['bytes'] = sum(p.stat().st_size for p in dest.rglob('*') if p.is_file() and not p.is_symlink())
    rec['elf'], rec['build_path_leaks'] = JU.audit(dest, work)
    lib = dest / 'usr/local/lib/libjetson-inference.so'
    lb = lib.read_bytes() if lib.is_file() else b''
    rec['model_download'] = {'refusal_compiled': b'jnr: built-in model download disabled' in lb,
                             'wget_string_present': b'--no-check-certificate' in lb}
    rec['qemu'] = qemu_check(dest, sysroot, top, links, npinc)
    shutil.rmtree(bld, ignore_errors=True)
    shutil.rmtree(work / 'tmp', ignore_errors=True)
    return rec


def ok(r):
    elf = r.get('elf') or {}
    libs = {k: elf.get(f'usr/local/lib/lib{k}.so', {}) for k in ('jetson-inference', 'jetson-utils')}
    py = [k for k in elf if k.endswith(('jetson_inference_python.so', 'jetson_utils_python.so'))]
    q = (r.get('qemu') or {}).get('result') or {}
    trt_needed = set(libs['jetson-inference'].get('needed', []))
    allowed_fb = re.compile(r'^libnv(infer|onnxparser|parsers)')
    return (r.get('install_rc') == 0 and r['python_found'] and r['nvmm'] and not r['outside_prefix'] and not r['models']
            and not r['symlinks'] and not r['build_path_leaks'] and all(v.get('archs') == ['53'] for v in libs.values())
            and len(py) == 2 and {'libnvinfer.so.8', 'libnvinfer_plugin.so.8', 'libnvonnxparser.so.8', 'libnvparsers.so.8'} <= trt_needed
            and all(v['archs'] in ([], ['53']) and not v['ptx']
                    and not [n for n in v['forbidden_needed'] if not allowed_fb.match(n)] for v in elf.values())
            and q and all(q['has'].values()) and (r.get('model_download') or {}).get('refusal_compiled') is True)


def main(argv):
    out = Path(argv[0]).resolve() if argv else ART / f'jetson-inference-{utc()}'
    out.mkdir(parents=True, exist_ok=True)
    sysroot, pkgs = NS.build(out / 'sysroot', JU.SYSROOT_REQUEST)
    src, prov = source(out)
    patches = patch(src)
    npinc = JU.numpy_dev(out)
    rec = {'class': 'cross-build on the build host + import under QEMU (no GPU)', 'source': prov, 'patches': patches,
           'jnr_header_sha256': __import__('hashlib').sha256(JU.JNR_JP.encode()).hexdigest(), 'sysroot_packages': pkgs,
           'runtime_request': JU.RUNTIME_REQUEST, 'numpy_wheel_sha256': JU.NUMPY_SHA}
    r = build(out, sysroot, src, npinc)
    r['pass'] = ok(r) if r.get('install_rc') == 0 else False
    rec['full'] = r
    rec['pass'] = r['pass']
    print('full configure', r['configure_rc'], 'build', r.get('build_rc'), 'install', r.get('install_rc'), 'pass', r['pass'],
          flush=True)
    write_json(out / 'jetson-inference.json', rec)
    return 0 if rec['pass'] else 1
