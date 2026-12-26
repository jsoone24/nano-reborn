#!/usr/bin/env python3
"""Fetch the inputs of the build steps of this folder (c05, d05, d03), of hwenc, of graphics_desktop/egl_gbm and of the camera
application (scripts/public_edition/prepare_swaps.py) from their public addresses.

  inputs.py egl-x11 | nveglglessink | jpeg-helper | hwenc-plugin | egl-gbm    fetch and check what that step needs, print NAME=PATH lines

Everything goes into artifacts/multimedia-inputs/ and is checked by SHA-256. The arm64 build sysroot is made from Ubuntu
packages of the signed index (scripts/fetch-ubuntu-index.py). NVIDIA's driver packages, the CUDA tree and the outputs of
earlier builds come from the steps of docs/BUILD.md section 5; this script only finds and checks them. These variables
name another place:

  JNR_SDK_BUILD   jpeg-helper: an output folder of `scripts/nano-reborn-sdk-kit.py build` (default: the newest finished one)
  JNR_LGPL_DIR    nveglglessink: the output folder of `scripts/public_edition/build_nvidia_lgpl.py`
  JNR_CUDA_129    the CUDA 12.9 tree of `scripts/stage-nvidia-inputs.py stage modern`
  JNR_GFX_R32     the R32 graphics bundle folder of `scripts/nvidia-full-gfx-r32-bundle.py build`

nveglglessink downloads NVIDIA's Jetson Linux R36.4.4 public sources (226 MB) once; the licence files are inside. It reads
no output of the SDK kit.
"""
import json
import os
import sys
import tarfile
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts'))
from nano_reborn_sdk import noblesysroot, sources  # noqa: E402
from nano_reborn_sdk.common import deb_extract, fetch, gfx_bundle, load_json, sha  # noqa: E402

OUT = ROOT / 'artifacts/multimedia-inputs'
REQUEST = ['libgstreamer1.0-dev', 'libgstreamer-plugins-base1.0-dev', 'libwayland-dev', 'libegl-dev', 'libgles-dev',
           'libx11-dev', 'libxext-dev', 'libx11-xcb-dev', 'libxcb1-dev', 'libxcb-present-dev', 'libxcb-dri3-dev', 'libc6-dev',
           'libgbm-dev', 'libdrm-dev', 'libgcc-13-dev', 'libstdc++-13-dev']
PUBLIC_SOURCES = ('https://developer.download.nvidia.com/embedded/L4T/r36_Release_v4.4/sources/public_sources.tbz2',
                  'cd4fa3bd2bbd73af7bec6cc4e1e2ec179a8933a217c830d346a0a0c48ea90661')
GSTEGL = ('Linux_for_Tegra/source/gstegl_src.tbz2', '9d6008a8d1e875f966bde545b03c57d1ec6e1b6de3dc6f28ccbc6e4192b2e1e6')
WESTON = ('https://launchpad.net/ubuntu/+archive/primary/+files/weston_13.0.0.orig.tar.xz',
          '52ff1d4aa2394a2e416c85a338b627ce97fa71d43eb762fd4aaf145d36fc795a')
IVI = ('weston-13.0.0/protocol/ivi-application.xml', '452b1080dded455bfd0f36a24f5a65787db64220e75268a3df1490289804c5cc')
EXTERNAL_PLATFORM = {'1.2': 'aba414e6f441b1253684b4bb838b3fecde2a851374a71f32a7ba2ca80daf1709',
                     '1.1': '72725c4c9dd06b4d44bceb8794e1e78f75ed8702be23201282f8f937252a6b32'}
EGL_GBM = ('https://codeload.github.com/NVIDIA/egl-gbm/tar.gz/refs/tags/1.1.0',
           '21e08ec5442eac08ed87d9d1f7fc5aeb86592f4756a3cd264e9c60620b9b8437')
WAYLAND_PROTOCOLS = {'stable/xdg-shell/xdg-shell.xml': '9d9e27038ca722f159a361293f8c6cd270dab907ab52de5b8ecfbb8d6b9651c2',
                     'stable/presentation-time/presentation-time.xml':
                         'dffac93bcb2bb1d8c385e72b8a8c2c0d4d79a336866322f3ba886dce2b27b1e2'}


def check(path, want):
    path = Path(path)
    if not path.is_file():
        raise SystemExit(f'{path}: missing')
    got = sha(path)
    if got != want:
        raise SystemExit(f'{path}: sha256 {got}, expected {want}')
    return path


def member(archive, name, want, dest):
    """One member of an archive as the file dest."""
    if dest.is_file() and sha(dest) == want:
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tarfile.open(archive) as t:
        for m in t:
            if m.name.removeprefix('./') == name:
                dest.write_bytes(t.extractfile(m).read())
                return check(dest, want)
    raise SystemExit(f'{archive}: no member {name}')


def sysroot():
    d = OUT / 'sysroot'
    if not (d / 'SYSROOT.json').is_file() or load_json(d / 'SYSROOT.json')['request'] != REQUEST:
        sources.noble_index()
        noblesysroot.build(d, REQUEST)
    return d


def sdk_build():
    if os.environ.get('JNR_SDK_BUILD'):
        return Path(os.environ['JNR_SDK_BUILD']).resolve()
    done = sorted(p.parent for p in (ROOT / 'artifacts/nano-reborn-sdk').glob('build-*/build.json'))
    if not done:
        raise SystemExit('run scripts/nano-reborn-sdk-kit.py build first, or set JNR_SDK_BUILD')
    return done[-1]


def external_platform(version):
    d = OUT / f'eglexternalplatform-{version}'
    t = fetch(f'https://codeload.github.com/NVIDIA/eglexternalplatform/tar.gz/refs/tags/{version}',
              OUT / f'{d.name}.tar.gz', EXTERNAL_PLATFORM[version])
    if not d.is_dir():
        with tempfile.TemporaryDirectory(dir=OUT) as td, tarfile.open(t) as f:
            f.extractall(td, filter='data')
            (Path(td) / d.name).rename(d)       # an interrupted run leaves no half folder
    return d / 'interface'


def egl_x11():
    return {'SYSROOT': sysroot(), 'EXTERNAL_PLATFORM': external_platform('1.2')}


def egl_gbm():
    return {'SYSROOT': sysroot(), 'EXTERNAL_PLATFORM': external_platform('1.1'),
            'TGZ': fetch(EGL_GBM[0], OUT / 'egl-gbm-1.1.0.tar.gz', EGL_GBM[1])}


def public_sources():
    """NVIDIA's Jetson Linux R36.4.4 public sources, downloaded once."""
    return fetch(PUBLIC_SOURCES[0], ROOT / 'downloads/nvidia-r36.4.4-public_sources.tbz2', PUBLIC_SOURCES[1])


def libgstnvegl():
    """The project build of libgstnvegl, checked against its build record."""
    d = Path(os.environ.get('JNR_LGPL_DIR') or ROOT / 'artifacts/public-edition/nvidia-lgpl').resolve() / 'libgstnvegl'
    if not (d / 'BUILD.json').is_file():
        raise SystemExit(f'{d}: run scripts/public_edition/build_nvidia_lgpl.py {d.parent} first')
    return check(d / 'libgstnvegl-1.0.so.0', json.loads((d / 'BUILD.json').read_text())['output']['sha256'])


def driver_file(path):
    """A file of the locked R36.4.4 driver packages (scripts/nvidia_gfx_bundle.py fetch) as a file in OUT."""
    import nvidia_gfx_bundle
    dest = OUT / 'nvidia-r36' / Path(path).name
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(nvidia_gfx_bundle.vendor_files('r36', {path})[path])
    return dest


def nvmm_headers():
    """The folder with NVIDIA's NvBufSurface headers. They are read at build time and not published here."""
    d = sources.jetson_deb('mmapi-r36')[0] / 'tree/usr/src/jetson_multimedia_api/include'
    check(d / 'nvbufsurface.h', '9d94af74797e501acca6e192d7d3360dff67ed81ba68df02049b3b0159ba9e99')
    check(d / 'nvbufsurftransform.h', '300f8d8d9a011d9dec307ee840bb1e754ae576e14769bcc80f41987681efea21')
    return d


def hwenc_plugin():
    return {'SYSROOT': sysroot(), 'NVINC': nvmm_headers()}


def nveglglessink():
    tarball = member(public_sources(), *GSTEGL, OUT / 'gstegl_src.tbz2')
    ivi = member(fetch(WESTON[0], OUT / 'weston_13.0.0.orig.tar.xz', WESTON[1]), *IVI, OUT / 'ivi-application.xml')
    wp = OUT / 'wayland-protocols'
    if not wp.is_dir():
        deb, _ = sources.noble_deb('wayland-protocols')
        deb_extract(deb, wp)
    wp = wp / 'usr/share/wayland-protocols'
    for rel, h in WAYLAND_PROTOCOLS.items():
        check(wp / rel, h)
    mmapi = sources.jetson_deb('mmapi-r36')[0] / 'tree/usr/src/jetson_multimedia_api'
    cuda = Path(os.environ.get('JNR_CUDA_129') or ROOT / 'artifacts/nvidia-modern-j122/stage-cuda129/cuda-12.9')
    cuda = cuda.resolve() / 'targets/aarch64-linux'
    r = {'SYSROOT': sysroot(), 'TARBALL': tarball, 'WP': wp, 'IVI': ivi, 'CUDA': cuda,
         'NVINC': mmapi / 'include', 'NVBUFSURFACE': driver_file('lib/libnvbufsurface.so.1.0.0'),
         'GSTNVEGL': libgstnvegl()}
    check(r['NVINC'] / 'nvbufsurface.h', '9d94af74797e501acca6e192d7d3360dff67ed81ba68df02049b3b0159ba9e99')
    check(r['NVBUFSURFACE'], 'c7b97209f306d8e0edcdd353f7cd9dc466031c0324e4fc999e6908bfbfd09017')
    check(cuda / 'lib/stubs/libcuda.so', '28dedeefb6376ee17cc46a3c1d19b08dcd8d971538f9089009d9e578b2bfec60')
    return r


def jpeg_helper():
    b = sdk_build() / 'mmapi'
    g = Path(os.environ['JNR_GFX_R32']).resolve() if os.environ.get('JNR_GFX_R32') else gfx_bundle('bundle-g5')
    for line in (Path(__file__).resolve().parent / 'd03/inputs.sha256').read_text().splitlines():
        h, name = line.split()
        top, rel = name.split('/', 1)
        check({'gfx-r32': g / 'lib', 'mmapi-r32': b / 'src-r32'}[top] / rel, h)
    return {'SYSROOT': sysroot(), 'MMAPI': b / 'src-r32', 'UAPI': b / 'r32-uapi', 'GFX': g / 'lib', 'NVINC': nvmm_headers()}


STEPS = {'egl-x11': egl_x11, 'nveglglessink': nveglglessink, 'jpeg-helper': jpeg_helper,
         'hwenc-plugin': hwenc_plugin, 'egl-gbm': egl_gbm}


def main(argv):
    if len(argv) != 2 or argv[1] not in STEPS:
        print(__doc__, file=sys.stderr)
        return 64
    OUT.mkdir(parents=True, exist_ok=True)
    for k, v in STEPS[argv[1]]().items():
        print(f"{k}='{v}'")
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
