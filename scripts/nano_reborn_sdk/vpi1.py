"""VPI 1.2.3 in a folder of its own (the "island") with the R32 driver libraries.

VPI 1.2 is the VPI of JetPack 4.6.1 and later 4.6 releases, the last JetPack releases for the Nano.  It is
an R32-generation library, so its programs run like the R32 encoder: with the libraries of the island and of the
R32 driver bundle, called G3 here (/opt/nvidia-gfx-r32/current/lib), only, ld.so --inhibit-cache, clean environment
(tools/jsdk-vpi1-run), checked per run by the linked maps audit.

Inputs (signed Jetson r32.7 common index, pinned key): libnvvpi1 1.2.3, vpi1-dev 1.2.3, vpi1-samples 1.2.3,
cuda-cudart-10-2 10.2.300-1 (libcudart.so.10.2 only), libcufft-10-2 10.1.2.300-1 (libcufft.so.10 only), which the
libnvvpi1 package depends on.
Island layout on the board: /opt/nano-reborn/sdk-kit/vpi1-r32/{lib64,include,lib64/cmake/vpi,samples,bin}.
The stock paths work too: /opt/nvidia/vpi1 -> the
island, the (patched) cmake config at /usr/share/vpi1/cmake (find_package(vpi 1.2) needs no -Dvpi_DIR),
/usr/bin/vpi1_install_samples.sh.  There is no Python binding for Python 3.12.
"""
import shutil
from pathlib import Path

from . import mmapi as M
from . import sources as S
from .common import EX, TC, run, sha

ISLAND = '/opt/nano-reborn/sdk-kit/vpi1-r32'
G3_RUN = '/opt/nvidia-gfx-r32/current/lib'
RPATH = f'{ISLAND}/lib64:{G3_RUN}'
INPUTS = ('vpi1-lib', 'vpi1-dev', 'vpi1-samples', 'cudart-10-2', 'cufft-10-2')
CUDART = 'usr/local/cuda-10.2/targets/aarch64-linux/lib'
# the VPI 1.2 C/C++ samples that the test on the board builds
SAMPLES = ('01-convolve_2d', '02-stereo_disparity', '04-rescale', '11-fisheye')
CMAKE_PREFIX_OLD = 'set(_IMPORT_PREFIX "/opt/nvidia/vpi1")'
CMAKE_PREFIX_NEW = f'set(_IMPORT_PREFIX "{ISLAND}")'
CMAKE_TARGET_OLD = 'set_target_properties(vpi PROPERTIES\n  INTERFACE_INCLUDE_DIRECTORIES "${_IMPORT_PREFIX}/include"\n)'
CMAKE_TARGET_NEW = (
    '# Nano Reborn: the island links against R32 libraries that are not on the edition loader path;\n'
    '# rpath-link gives the linker both directories (link time only). Run with jsdk-vpi1-run.\n'
    'set_target_properties(vpi PROPERTIES\n  INTERFACE_INCLUDE_DIRECTORIES "${_IMPORT_PREFIX}/include"\n'
    f'  INTERFACE_LINK_OPTIONS "-Wl,-rpath-link,{ISLAND}/lib64:{G3_RUN}"\n)')


def inputs():
    out = {}
    for n in INPUTS:
        x, m = S.jetson_deb(n)
        out[n] = (x / 'tree', m)
    return out


def stage(out):
    """-> (stage dir laid out as ISLAND, record).  cmake config patched (prefix, rpath-link), recorded."""
    ins = inputs()
    st = Path(out) / 'vpi1-island'
    shutil.rmtree(st, ignore_errors=True)
    lib = st / 'lib64'
    lib.mkdir(parents=True)
    vl = ins['vpi1-lib'][0] / 'opt/nvidia/vpi1/lib64'
    shutil.copyfile(vl / 'libnvvpi.so.1.2.3', lib / 'libnvvpi.so.1.2.3')
    (lib / 'libnvvpi.so.1').symlink_to('libnvvpi.so.1.2.3')
    (lib / 'libnvvpi.so').symlink_to('libnvvpi.so.1')
    shutil.copyfile(ins['cudart-10-2'][0] / CUDART / 'libcudart.so.10.2.300', lib / 'libcudart.so.10.2.300')
    (lib / 'libcudart.so.10.2').symlink_to('libcudart.so.10.2.300')
    shutil.copyfile(ins['cufft-10-2'][0] / CUDART / 'libcufft.so.10.1.2.300', lib / 'libcufft.so.10.1.2.300')
    (lib / 'libcufft.so.10').symlink_to('libcufft.so.10.1.2.300')
    shutil.copytree(ins['vpi1-dev'][0] / 'opt/nvidia/vpi1/include', st / 'include')
    cm = st / 'lib64/cmake/vpi'
    cm.mkdir(parents=True)
    patch = {}
    for p in sorted((ins['vpi1-dev'][0] / 'usr/share/vpi1/cmake').iterdir()):
        t = p.read_text()
        if p.name == 'vpi-config.cmake':
            before = sha(p)
            if t.count(CMAKE_PREFIX_OLD) != 1 or t.count(CMAKE_TARGET_OLD) != 1:
                raise SystemExit('vpi1 cmake config anchors')
            t = t.replace(CMAKE_PREFIX_OLD, CMAKE_PREFIX_NEW).replace(CMAKE_TARGET_OLD, CMAKE_TARGET_NEW)
            patch = {'file': 'vpi-config.cmake', 'before_sha256': before, 'prefix': ISLAND,
                     'rpath_link': f'{ISLAND}/lib64:{G3_RUN}'}
        (cm / p.name).write_text(t)
    smp = ins['vpi1-samples'][0] / 'opt/nvidia/vpi1/samples'
    shutil.copytree(smp, st / 'samples', symlinks=True)
    # the videos stay (dashcam.mp4 + dashcam_bboxes.txt are the KLT sample's input); the stock
    # samples helper, which the vpi1-samples postinst links as /usr/bin/vpi1_install_samples.sh
    (st / 'bin').mkdir()
    shutil.copyfile(ins['vpi1-samples'][0] / 'opt/nvidia/vpi1/bin/vpi_install_samples.sh', st / 'bin/vpi_install_samples.sh')
    (st / 'bin/vpi_install_samples.sh').chmod(0o755)
    rec = {'island': ISLAND, 'inputs': {n: {k: m[k] for k in ('package', 'version', 'sha256', 'filename')}
                                        for n, (x, m) in ins.items()},
           'cmake_patch': patch,
           'libs': {p.name: sha(p) for p in sorted(lib.iterdir()) if p.is_file() and not p.is_symlink()}}
    return st, rec


def build_check(out, st, name='jsdk_vpi1_check'):
    """jsdk_vpi1_check, jsdk_vpi1_algos and jsdk_vpi1_demo (our C programs) against the island headers; DT_RPATH island+G3; maps audit
    with the island root allowed (JSDK_AUDIT_ISLAND)."""
    bd = Path(out) / 'vpi1-build' / name
    shutil.rmtree(bd, ignore_errors=True)
    bd.mkdir(parents=True)
    env = M.env()
    gcc = TC / 'usr/bin/aarch64-linux-gnu-gcc'
    common = [f'--sysroot={TC}', '-O2', '-Wall', '-Wextra', '-Werror', f'-ffile-prefix-map={EX}=.']
    ra = run([gcc, *common, f'-DJSDK_AUDIT_ISLAND="{ISLAND}/"', '-c', EX / 'src/jsdk_maps_audit.c', '-o', bd / 'audit.o'],
             env=env)
    rc = run([gcc, *common, '-std=gnu11', f'-I{st}/include', '-c', EX / f'src/{name}.c', '-o', bd / 'check.o'],
             env=env)
    exe = bd / name
    rl = {'exit_code': 1}
    if ra['exit_code'] == 0 and rc['exit_code'] == 0:
        rl = run([gcc, f'--sysroot={TC}', '-o', exe, bd / 'check.o', bd / 'audit.o', '-Wl,--build-id=none',
                  '-Wl,--allow-shlib-undefined', '-Wl,--disable-new-dtags', f'-Wl,-rpath,{RPATH}', f'-L{st}/lib64',
                  '-lnvvpi', '-lm'], env=env)
    e = {'exit_code': ra['exit_code'] or rc['exit_code'] or rl['exit_code'],
         'log_tail': (ra['stderr'] + rc['stderr'] + rl.get('stderr', ''))[-1500:]}
    if e['exit_code'] == 0:
        e.update(M.readelf(exe), sha256=sha(exe), bytes=exe.stat().st_size)
        e['nvidia_needed'] = [n for n in e['needed'] if n.startswith(('libnv', 'libcu', 'libEGL'))]
        e['path'] = str(exe)
    return e


def build(out):
    st, rec = stage(out)
    rec['check'] = build_check(out, st)
    # stereo disparity, KLT and remap, CUDA against CPU and an analytic truth
    rec['algos'] = build_check(out, st, 'jsdk_vpi1_algos')
    rec['demo'] = build_check(out, st, 'jsdk_vpi1_demo')        # the VPI half of tools/jsdk-vpi1-demo
    rec['stage'] = str(st)
    return rec
