"""Locked inputs of the Nano Reborn SDK components and their verification.

Every input is pinned: signed repository indexes (gpgv against a pinned key) -> Packages sha in the signed Release ->
deb sha256/size; upstream source archives by sha256 (+ git commit); redist archives by NVIDIA's manifest sha256 (the
manifest itself pinned by sha256).  Large archives are reduced to the members the builds use: the kept members are
written under SRC/extract/<name>/ together with MEMBERS.json (archive sha256 + per-member sha256), and the archive is
deleted.  A later build re-verifies the extract against MEMBERS.json instead of downloading again.
"""
import gzip
import json
import re
import shutil
import subprocess
import time
import tarfile
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

from .common import (ART, IDX, PR, REF, SRC, deb_fields, fetch, gz_text, load_json, packages_entries, run, sha,
                     sha_bytes, write_json)

JETSON_REPO = 'https://repo.download.nvidia.com/jetson/'
JETSON_KEY = PR / 'artifacts/rm36-package-discovery/jetson-ota-public.asc'
JETSON_KEY_SHA = '576f852981855e5c6cfb9b625ffb51b984ca451f1181b2e70435b005034fad55'
CUDA_REPO = 'https://developer.download.nvidia.com/compute/cuda/repos/ubuntu2404/sbsa/'
CUDA_KEY_FPR = 'EB693B3035CD5710E231E123A4B469963BF863CC'      # cudatools@nvidia.com (3bf863cc.pub)
NOBLE_INDEX = (ROOT / 'artifacts/graphics-desktop/noble-index-20261012')
UBUNTU_KEYRING = '/usr/share/keyrings/ubuntu-archive-keyring.gpg'
PORTS = 'http://ports.ubuntu.com/ubuntu-ports/'
LAUNCHPAD_FILES = 'https://launchpad.net/ubuntu/+archive/primary/+files/'

# ---- upstream sources (sha256 pinned at first download) ----
CUDA_SAMPLES = {
    'v11.8': {'url': 'https://github.com/NVIDIA/cuda-samples/archive/refs/tags/v11.8.tar.gz',
              'sha256': '1bc02c0ca42a323f3c7a05b5682eae703681a91e95b135bfe81f848b2d6a2c51',
              'commit': '81992093d2b8c33cab22dbf6852c070c330f1715', 'top': 'cuda-samples-11.8'},
    'v12.9': {'url': 'https://github.com/NVIDIA/cuda-samples/archive/refs/tags/v12.9.tar.gz',
              'sha256': '2e67e1f6bdb15bf11b21e07e988e2f9f60fb054eff51ef01cebdd47229788015',
              'commit': 'cab7c66b4fcf35b09ea8fbc4c3c1a9272e92d997', 'top': 'cuda-samples-12.9'},
}
# v12.9 removed bandwidthTest; the last tag that has it (v12.8, commit db3eea23) is used for Modern, file by file
# (git blob sha1 from the GitHub tree API, and sha256).
BANDWIDTH_V128 = {
    'commit': 'db3eea23946bca2e90a75eca2b5b3e07158a9e11',
    'files': {'bandwidthTest.cu': ('01cb00b07ee91b3979a6714a0f02dd1ca9c2c1f0',
                                   '6c2df12866a2dfd12198d04e0092c32eefaad7f31f5972ed776dd57614d85f58'),
              'CMakeLists.txt': ('04375e504fe43a571e598e7df9522566f6aea481',
                                 'dcc533a2b8bbf1e574c1b432b69197e97e1bbd534703f557be74a1ecd5424cfd'),
              'README.md': ('0cfbd1547c2041b646f975ef06f6764a2b4991bb',
                            '26346977efaf79514b147f8bdc7b5189e389a5cac0ddd8395c97f7756da5a254')}}
# what is kept of each samples archive; samples.py leaves out the parts for other systems
SAMPLE_DIRS = {
    'v11.8': ['Common/', 'Samples/', 'LICENSE', 'README.md', 'CHANGELOG.md'],
    'v12.9': ['Common/', 'cmake/', 'Samples/', 'LICENSE', 'README.md', 'CHANGELOG.md'],
}
JETSON_GPIO = {'name': 'jetson_gpio-2.1.13.tar.gz', 'version': '2.1.13', 'license': 'MIT',
               'url': 'https://files.pythonhosted.org/packages/ab/02/bc497bd9aabf390785bac5feeeb3e070e539912ed835ff3b41daa3c7c1fb/jetson_gpio-2.1.13.tar.gz',
               'sha256': '45d4b1de074497d51227929e654bd51bf7fd96f006a7be702dc07a78968a8b66', 'size': 37716}

# ---- NVIDIA Jetson debs (signed index) ----
#   name: (repo, suite, package, version, keep regex over data members)
HDR = r'^usr/local/cuda-1[12]\.\d/targets/aarch64-linux/include/'
JETSON_DEBS = {
    # Full (CUDA 11.4 Jetson math libraries, the versions the image has at run time; headers only)
    'full-cublas-dev': ('common', 'r35.6', 'libcublas-dev-11-4', '11.6.6.84-1', HDR),
    'full-cufft-dev': ('common', 'r35.6', 'libcufft-dev-11-4', '10.6.0.202-1', HDR),
    'full-curand-dev': ('common', 'r35.6', 'libcurand-dev-11-4', '10.2.5.297-1', HDR),
    'full-cusolver-dev': ('common', 'r35.6', 'libcusolver-dev-11-4', '11.2.0.297-1', HDR),
    'full-cusparse-dev': ('common', 'r35.6', 'libcusparse-dev-11-4', '11.6.0.299-1', HDR),
    'full-cudnn-dev': ('common', 'r35.6', 'libcudnn8-dev', '8.6.0.166-1+cuda11.4', r'^usr/include/aarch64-linux-gnu/cudnn.*\.h$'),
    'full-cudnn-samples': ('common', 'r35.6', 'libcudnn8-samples', '8.6.0.166-1+cuda11.4', r'^usr/src/'),
    # Modern (CUDA 12.2 Jetson math libraries, the versions the image has at run time; headers only)
    'modern-cublas-dev': ('common', 'r36.3', 'libcublas-dev-12-2', '12.2.5.6-1', HDR),
    'modern-cufft-dev': ('common', 'r36.3', 'libcufft-dev-12-2', '11.0.8.103-1', HDR),
    'modern-curand-dev': ('common', 'r36.3', 'libcurand-dev-12-2', '10.3.3.141-1', HDR),
    'modern-cusolver-dev': ('common', 'r36.3', 'libcusolver-dev-12-2', '11.5.2.141-1', HDR),
    'modern-cusparse-dev': ('common', 'r36.3', 'libcusparse-dev-12-2', '12.1.2.141-1', HDR),
    # Jetson Multimedia API: R36.4.4 (the release of the image's R36 driver bundle) for decode/JPEG/convert, R32.7.6 (that of
    # the R32 bundle) for encode/JPEG. argus/include/ too: stock include/Argus and include/EGLStream are links into it
    'mmapi-r36': ('common', 'r36.4', 'nvidia-l4t-jetson-multimedia-api', '36.4.4-20250616085344',
                  r'^usr/src/jetson_multimedia_api/(include/|argus/include/|samples/(common|00_video_decode|05_jpeg_encode|06_jpeg_decode|07_video_convert)/|samples/Rules\.mk$|LICENSE|README)'),
    'mmapi-r32': ('t210', 'r32.7', 'nvidia-l4t-jetson-multimedia-api', '32.7.6-20241104234540',
                  r'^usr/src/jetson_multimedia_api/(include/|samples/(common|01_video_encode|05_jpeg_encode|06_jpeg_decode)/|samples/Rules\.mk$|LICENSE|README)'),
    # argus_camera: the R32.7.6 Argus public headers, sample utils and apps/camera sources (argus.py builds them against
    # the R32 camera libraries); the same verified deb as mmapi-r32, a separate reduced extract
    'mmapi-r32-argus': ('t210', 'r32.7', 'nvidia-l4t-jetson-multimedia-api', '32.7.6-20241104234540',
                        r'^usr/src/jetson_multimedia_api/(argus/|LICENSE|README)'),
    # NVIDIA container toolkit (Jetson build, Apache-2.0): whole packages
    'nct': ('common', 'r36.4', 'nvidia-container-toolkit', '1.16.2-1', r'.'),
    'nct-base': ('common', 'r36.4', 'nvidia-container-toolkit-base', '1.16.2-1', r'.'),
    'libnvc': ('common', 'r36.4', 'libnvidia-container1', '1.16.2-1', r'.'),
    'libnvc-tools': ('common', 'r36.4', 'libnvidia-container-tools', '1.16.2-1', r'.'),
    # VPI 1.2.3 of R32 for vpi1.py (the VPI of JetPack 4.6, the last JetPack release for the Nano) plus the
    # two CUDA runtime packages that the Depends field of libnvvpi1 names (cuFFT and the CUDA runtime), in the 10.2
    # release of the same JetPack
    'vpi1-lib': ('common', 'r32.7', 'libnvvpi1', '1.2.3', r'^opt/nvidia/vpi1/'),
    'vpi1-dev': ('common', 'r32.7', 'vpi1-dev', '1.2.3', r'.'),
    'vpi1-samples': ('common', 'r32.7', 'vpi1-samples', '1.2.3', r'.'),
    # VPI 2.4.8 (vpi2.py): libraries and headers to build against, and NVIDIA's BSD-licensed Python binding source
    'vpi2-lib': ('common', 'r35.6', 'libnvvpi2', '2.4.8', r'^opt/nvidia/vpi2/'),
    'vpi2-dev': ('common', 'r35.6', 'vpi2-dev', '2.4.8', r'^opt/nvidia/vpi2/'),
    'cupva-2.3': ('common', 'r35.6', 'cupva-2.3-l4t', '2.3.0', r'^(opt/nvidia/cupva-2\.3|usr/share/doc)/'),
    'vpi3-python-src': ('common', 'r36.2', 'vpi3-python-src', '3.0.10', r'^opt/nvidia/vpi3/src/python/'),
    'cudart-dev-11-4': ('common', 'r35.6', 'cuda-cudart-dev-11-4', '11.4.298-1', r'/include/'),
    'cuda-driver-dev-11-4': ('common', 'r35.6', 'cuda-driver-dev-11-4', '11.4.298-1', r'/include/'),
    'cuda-nvcc-inc-11-4': ('common', 'r35.6', 'cuda-nvcc-11-4', '11.4.315-1', r'^usr/local/cuda-11\.4/targets/aarch64-linux/include/'),
    'cudart-10-2': ('common', 'r32.7', 'cuda-cudart-10-2', '10.2.300-1', r'/libcudart\.so'),
    'cufft-10-2': ('common', 'r32.7', 'libcufft-10-2', '10.1.2.300-1', r'/libcufft\.so'),
    # cuda-gdb 10.2 (cudagdb10.py): the JetPack 4.6 debugger, its two tools, and nvcc 10.2
    # (+ its runtime/driver headers) for CUDA 10.2 sm_53 -G apps, in /opt/nano-reborn/sdk-kit/cudagdb10-r32
    'cuda-gdb-10-2': ('common', 'r32.7', 'cuda-gdb-10-2', '10.2.300-1', r'^usr/local/cuda-10\.2/'),
    'cuda-nvdisasm-10-2': ('common', 'r32.7', 'cuda-nvdisasm-10-2', '10.2.300-1', r'^usr/local/cuda-10\.2/'),
    'cuda-cuobjdump-10-2': ('common', 'r32.7', 'cuda-cuobjdump-10-2', '10.2.300-1', r'^usr/local/cuda-10\.2/'),
    'cuda-nvcc-10-2': ('common', 'r32.7', 'cuda-nvcc-10-2', '10.2.300-1', r'^usr/local/cuda-10\.2/(bin|nvvm/(bin|include|lib64|libdevice)|targets/aarch64-linux/include)/|^usr/local/cuda-10\.2/include$'),
    'cuda-cudart-dev-10-2': ('common', 'r32.7', 'cuda-cudart-dev-10-2', '10.2.300-1', r'^usr/local/cuda-10\.2/'),
    'cuda-driver-dev-10-2': ('common', 'r32.7', 'cuda-driver-dev-10-2', '10.2.300-1', r'^usr/local/cuda-10\.2/'),
    # cuda-memcheck 10.2 (JetPack 4.6 memory checker), beside cuda-gdb 10.2
    'cuda-memcheck-10-2': ('common', 'r32.7', 'cuda-memcheck-10-2', '10.2.300-1', r'^usr/local/cuda-10\.2/'),
    # NPP headers and libraries for the OpenCV 5 CUDA build
    'full-npp-dev': ('common', 'r35.6', 'libnpp-dev-11-4', '11.4.0.287-1', HDR),
    'modern-npp-dev': ('common', 'r36.3', 'libnpp-dev-12-2', '12.2.1.4-1', HDR),
    'full-npp': ('common', 'r35.6', 'libnpp-11-4', '11.4.0.287-1', r'^usr/local/cuda-11\.4/targets/aarch64-linux/lib/libnpp'),
    'modern-npp': ('common', 'r36.3', 'libnpp-12-2', '12.2.1.4-1', r'^usr/local/cuda-12\.2/targets/aarch64-linux/lib/libnpp'),
    # Modern NPP 12.3.1.54 (r36.4, the release of the R36.4.4 driver packages), in a folder of its own on the board
    # (no cuda-12-6 config-common deb)
    'modern-npp-123': ('common', 'r36.4', 'libnpp-12-6', '12.3.1.54-1', r'^usr/local/cuda-12\.6/targets/aarch64-linux/lib/libnpp'),
    'modern-npp-123-dev': ('common', 'r36.4', 'libnpp-dev-12-6', '12.3.1.54-1', HDR),
    # samples.py: the files with an NVIDIA EULA notice that the CUDA samples tree lacks (samples.NVIDIA_FILES)
    'cuda-samples-10-2': ('common', 'r32.7', 'cuda-samples-10-2', '10.2.300-1',
                          r'/(cuSolverSp_LowlevelCholesky|particleSystem|fluidsGLES|volumeFiltering)\.cpp$|/fluidsGLES_kernels\.h$|'
                          r'/smokeParticles/(nv(Math|Matrix|Quaternion|Vector)\.h|renderbuffer\.(cpp|h))$'),
    # samples.py: simpleCUFFT_callback links the static cuFFT library, because callbacks need device linking
    'full-cufft-static': ('common', 'r35.6', 'libcufft-dev-11-4', '10.6.0.202-1', r'/libcufft_static\.a$'),
    'modern-cufft-static': ('common', 'r36.3', 'libcufft-dev-12-2', '11.0.8.103-1', r'/libcufft_static\.a$'),
}
# pinned sha256 of some packages (the signed index must agree; a mismatch stops the build)
DOC_PINS = {
    'cuda-gdb-10-2': '662c7e43a4cce180f187cf5f2b00d8634d9276a6ecb415eeca638778e27c215f',
    'cuda-nvdisasm-10-2': '6b9a6f123bc46d525abf351e8720fa6da5573fd9caeebe312590105bef71a146',
    'cuda-cuobjdump-10-2': '1a6c02ae2786fadeac0888e8998d47e28282319b36909b6cdc3c0a546afa578a',
    'cuda-nvcc-10-2': '86c138d6903fa35bb512414bbb98dfd519d3e5ee743dc846e9fb1aa42f7e0391',
    'cuda-cudart-dev-10-2': 'd37a94a3fb858db2cf41cde1bcbe1042b9a66d4fd3fd30882805a478523acb18',
    'cuda-driver-dev-10-2': '5ea760773de2685acfac3931bcdc2eff3a18eceb28fc86f80061e215e9e81456',
    'vpi2-lib': '9731fb1aca401455831c6d4703d48c530e6463d3a53e39377f14ee2f75aa3819',
    'vpi2-dev': 'd79d44eab50eeee7ab666b63a6d9e85fa5e12ef36e5d50cc0c632d7b2088fc95',
    'cupva-2.3': '2808c39298a5b208feffdfbb9d69ffe860a6949771f12bb9b5496d0f09a490b1',
    'vpi3-python-src': 'd672a4ea82e98116fe6d3251ed7cfecfb54c25e9a95eb7ebfc1464c9963f2991',
    'cudart-dev-11-4': 'fbeb7d4ea372feaeaed88780490981cd239ae3a3fcf63bc83d87a7288902b9ba',
    'cuda-driver-dev-11-4': '8366c37ee1088cc27cb48b572de612bb2f1df5a4598c7b59a6a0aeebc0c8bede',
    'cuda-nvcc-inc-11-4': '17899cc7c04d3766f768c5a41094d09c393043165efe86732ee09ea4f83479cc',
    # sha256 from the signed index
    'cuda-memcheck-10-2': '2027d40d3302ecfbfa42790b365f8c097726d5a8b05fb7087971dec7e6bc1f35',
    'full-npp': 'c86078219861dc4830f1d63cb6d70844e98b71287cb9431617325f5aa6783c02',
    'full-npp-dev': '4f459484bb2586d06da56fccb72544df7ce36b928815e477673ab417b15a9daf',
    'modern-npp': '6985d46919b4514ddd1b067ce70fb89ea709ba026b5a344acef9743f3cf62167',
    'modern-npp-dev': 'd6b1b981a5b78b2129d369332be7a1400c0bca67ce47afe3e4de27ee1beb9ef4',
    # sizes 102432276 / 101687322 bytes
    'modern-npp-123': '65284b80a1fdbfe7fe3ee4e53720a71e4496df37b4702b5a2559f4bc15614b0f',
    'cuda-samples-10-2': 'bb7726194bac9252863da80ae13e4fdd7e69a657314cb8ff6edf8ba1cd789e2d',
    'modern-npp-123-dev': '7ca13092a34005bda3b82a8e61a156dee2b0c04c729d265501a1d2827783a258',
}
# libncurses5/libtinfo5 (cuda-gdb 10.2 was released for Ubuntu 18.04, which has ncurses 5; Noble has only the 6 ABI): Ubuntu jammy-updates
# universe arm64, signed InRelease (Ubuntu archive keyring), package sha256 pinned here
JAMMY = {'suite': 'jammy-updates', 'component': 'universe',
         'debs': {'libncurses5': ('6.3-2ubuntu0.3', '1f6c7f7375b9b4e98621a925047c1fd904e7bc58672797cc8ffedfba483cb959'),
                  'libtinfo5': ('6.3-2ubuntu0.3', 'a87dad04d7291e8648947d600cead7d5cf054191854b940142c5ece8b260172c')}}
# whole packages kept
KEEP_DEB = {'nct', 'nct-base', 'libnvc', 'libnvc-tools'}
# CUDA network repository (ubuntu2404/sbsa, signed with 3bf863cc): the cuDNN 9.10.2 samples are an arch-all deb
CUDA_REPO_DEBS = {
    'modern-cudnn-samples': ('libcudnn9-samples', '9.10.2.21-1', r'^usr/src/'),
}
# cuDNN redist (cuDNN 9.10.2 for linux-aarch64, the run-time version of Modern): headers only. NVIDIA does not sign the manifest; its
# SHA-256 is pinned here, and it names the SHA-256 of the archive.
CUDNN_REDIST = {'manifest': 'https://developer.download.nvidia.com/compute/cudnn/redist/redistrib_9.10.2.json',
                'manifest_sha256': '73a33a12bbb8eb12b105a515b5921db2e328b3ca679f92b6184c7f32fe94a8b0',
                'component': 'cudnn', 'platform': 'linux-aarch64', 'variant': 'cuda12', 'keep': r'^[^/]+/include/cudnn.*\.h$'}

# ---- R36.4.4 packages, also used for the graphics bundle and the desktop (read-only shared inputs) ----
R36V = '36.4.4-20250616085344'
R36_DIR = REF / 'nvidia-full-graphics-video/debs-r36.4.4'
R36_DEBS = {
    'nvidia-l4t-3d-core': (R36_DIR, '12440f0eff87ff22906726fdad61d87a2681bf8ace9d824b8b208e0ee8dfdbcc'),
    'nvidia-l4t-multimedia': (R36_DIR, '55c001ffe6b17b886e008bd54ce46fb1ab6fea70c123548acf7f30a67f23f986'),
    'nvidia-l4t-multimedia-utils': (R36_DIR, 'fc10f2033350baef0f00b06f52d119286d0a035a1c0440ee170c0f6371ffd523'),
    'nvidia-l4t-gstreamer': (R36_DIR, 'f69922d5a90f462335d057b0312929f5f4b1c81d98c0c18001a64188588e76e7'),
    'nvidia-l4t-nvsci': (R36_DIR, '3ed76f92c9933be9b52e905fe0cb683e9b3840282db3aec075af54f3e7bbc024'),
    'nvidia-l4t-core': (PR / 'cache/rm36', '04975607d121dd679a9f026939d5c126dd9e682bbba6b71c01942212ebc2b090'),
}


def r36_deb(pkg):
    d, h = R36_DEBS[pkg]
    p = d / f'{pkg}_{R36V}_arm64.deb'
    if not p.is_file():
        d.mkdir(parents=True, exist_ok=True)
        fetch(f'{JETSON_REPO}{'common' if pkg == 'nvidia-l4t-gstreamer' else 't234'}/pool/main/n/{pkg}/{p.name}', p, h)
    if sha(p) != h:
        raise SystemExit(f'{p}: sha mismatch')
    return p, h


# ---------------- signed indexes ----------------
def _gpg_keyring(asc, td):
    kr = Path(td) / 'k.gpg'
    subprocess.run(['gpg', '--homedir', td, '--batch', '--yes', '--dearmor', '-o', str(kr), str(asc)],
                   check=True, capture_output=True)
    fprs = re.findall(r'^fpr:+([0-9A-F]+):', subprocess.run(
        ['gpg', '--homedir', td, '--batch', '--show-keys', '--with-colons', str(kr)],
        capture_output=True, text=True, check=True).stdout, re.M)
    return kr, fprs


def signer(status):
    """Primary key fingerprint of the one good signature in gpgv's status output; None without exactly one."""
    good = re.findall(r'^\[GNUPG:\] VALIDSIG (.+)$', status, re.M)
    return good[0].split()[-1] if len(good) == 1 else None


def jetson_index(repo, suite):
    """Fetch (or re-verify) Release/Release.gpg/Packages.gz of repo.download.nvidia.com/jetson/<repo>/<suite>."""
    d = IDX / f'jetson-{repo}-{suite}'
    base = f'{JETSON_REPO}{repo}/dists/{suite}/'
    if not (d / 'INDEX.json').exists():
        d.mkdir(parents=True, exist_ok=True)
        for n, rel in (('Release', 'Release'), ('Release.gpg', 'Release.gpg'), ('Packages.gz', 'main/binary-arm64/Packages.gz')):
            (d / n).unlink(missing_ok=True)             # left by a run whose check failed
            fetch(base + rel, d / n)
    fetch('https://repo.download.nvidia.com/jetson/jetson-ota-public.asc', JETSON_KEY, JETSON_KEY_SHA)
    if sha(JETSON_KEY) != JETSON_KEY_SHA:
        raise SystemExit('Jetson key hash mismatch')
    with tempfile.TemporaryDirectory() as td:
        kr, fprs = _gpg_keyring(JETSON_KEY, td)
        v = run(['gpgv', '--keyring', kr, d / 'Release.gpg', d / 'Release'])
    if v['exit_code']:
        raise SystemExit(f'{repo}/{suite}: Release signature FAIL {v["stderr"]}')
    block = (d / 'Release').read_text().split('SHA256:', 1)[1]
    m = re.search(r'^\s*([0-9a-f]{64})\s+(\d+)\s+main/binary-arm64/Packages\.gz$', block, re.M)
    if not m or m.group(1) != sha(d / 'Packages.gz'):
        raise SystemExit(f'{repo}/{suite}: Packages.gz not in the signed Release')
    rec = {'url': base, 'release_sha256': sha(d / 'Release'), 'packages_gz_sha256': m.group(1), 'key_sha256': JETSON_KEY_SHA,
           'key_fingerprints': fprs, 'gpgv_rc': v['exit_code'],
           'release_date': re.search(r'^Date: (.*)$', (d / 'Release').read_text(), re.M).group(1)}
    old = d / 'INDEX.json'
    if old.exists() and load_json(old).get('packages_gz_sha256') not in (None, rec['packages_gz_sha256']):
        raise SystemExit(f'{d}: cached index changed')
    write_json(old, rec)
    return d, rec


def cuda_repo_index():
    d = IDX / 'cuda-ubuntu2404-sbsa'
    if not (d / 'INDEX.json').exists():
        d.mkdir(parents=True, exist_ok=True)
        for n in ('Release', 'Release.gpg', 'Packages.gz', '3bf863cc.pub'):
            (d / n).unlink(missing_ok=True)
            fetch(CUDA_REPO + n, d / n)
    with tempfile.TemporaryDirectory() as td:
        kr, fprs = _gpg_keyring(d / '3bf863cc.pub', td)
        if CUDA_KEY_FPR not in fprs:
            raise SystemExit(f'CUDA repo key fingerprint mismatch {fprs}')
        v = run(['gpgv', '--status-fd', '1', '--keyring', kr, d / 'Release.gpg', d / 'Release'])
    if v['exit_code'] or signer(v['stdout']) != CUDA_KEY_FPR:
        raise SystemExit('CUDA repo Release: no good signature of the pinned key ' + v['stderr'])
    m = re.search(r'^\s*([0-9a-f]{64})\s+(\d+)\s+Packages\.gz$', (d / 'Release').read_text().split('SHA256:', 1)[1], re.M)
    if not m or m.group(1) != sha(d / 'Packages.gz'):
        raise SystemExit('CUDA repo Packages.gz not in the signed Release')
    rec = {'url': CUDA_REPO, 'release_sha256': sha(d / 'Release'), 'packages_gz_sha256': m.group(1),
           'key_fingerprint': CUDA_KEY_FPR, 'gpgv_rc': v['exit_code']}
    write_json(d / 'INDEX.json', rec)
    return d, rec


def noble_index():
    """Check the signed Noble arm64 index of 2026-10-12 (the desktop's package locks were resolved against it): gpgv
    InRelease (exit code) and each Packages.gz sha in the signed text."""
    rel = {}
    for suite in ('noble', 'noble-updates', 'noble-security'):
        inr = NOBLE_INDEX / suite / 'InRelease'
        g = run(['gpgv', '--keyring', UBUNTU_KEYRING, inr])
        txt = inr.read_text()
        rel[suite] = {'InRelease_sha256': sha(inr), 'gpgv_rc': g['exit_code']}
        for comp in ('main', 'universe'):
            h = sha(NOBLE_INDEX / suite / comp / 'Packages.gz')
            rel[suite][comp] = h
            if g['exit_code'] or not re.search(rf' {h} +\d+ {comp}/binary-arm64/Packages.gz$', txt, re.M):
                raise SystemExit(f'Noble index {suite}/{comp} verification failed')
    return rel


_NOBLE = None


def noble_entry(pkg, version=None):
    global _NOBLE
    if _NOBLE is None:
        _NOBLE = {}
        for suite in ('noble', 'noble-updates', 'noble-security'):
            for comp in ('main', 'universe'):
                for f in packages_entries(gz_text(NOBLE_INDEX / suite / comp / 'Packages.gz')):
                    _NOBLE.setdefault(f['Package'], []).append(dict(f, _suite=suite, _comp=comp))
    cands = [f for f in _NOBLE.get(pkg, []) if version is None or f['Version'] == version]
    if not cands:
        raise SystemExit(f'{pkg} {version or ""}: not in the Noble index')
    best = cands[0]
    for f in cands[1:]:
        if subprocess.run(['dpkg', '--compare-versions', f['Version'], 'gt', best['Version']]).returncode == 0:
            best = f
    return best


def noble_deb(pkg, version=None):
    f = noble_entry(pkg, version)
    dest = SRC / 'noble-debs' / Path(f['Filename']).name
    try:
        fetch(PORTS + f['Filename'], dest, f['SHA256'], f['Size'])
    except Exception:   # superseded in the pool since the index date: Launchpad's librarian keeps every published file
        for attempt in range(4):   # the librarian answers 503 under load; same sha256/size check on every try
            try:
                fetch(LAUNCHPAD_FILES + Path(f['Filename']).name, dest, f['SHA256'], f['Size'])
                break
            except Exception:
                if attempt == 3:
                    raise
                time.sleep(30 * (attempt + 1))
    return dest, {'package': pkg, 'version': f['Version'], 'sha256': f['SHA256'], 'size': int(f['Size']),
                  'suite': f['_suite'], 'component': f['_comp'], 'filename': f['Filename']}


def index_lookup(d, pkg, ver):
    hits = [f for f in packages_entries(gz_text(d / 'Packages.gz')) if f['Package'] == pkg and f['Version'] == ver]
    if len(hits) != 1:
        raise SystemExit(f'{pkg}={ver}: {len(hits)} entries in {d.name}')
    return hits[0]


# ---------------- reduced extracts ----------------
def _members_ok(x):
    """Re-verify an extract against its MEMBERS.json; True when every kept member is present with its sha256."""
    mf = x / 'MEMBERS.json'
    if not mf.exists():
        return False
    m = load_json(mf)
    for rel, e in m['members'].items():
        p = x / 'tree' / rel
        if e['type'] == 'symlink':
            if not p.is_symlink() or str(p.readlink()) != e['target']:
                return False
        elif not p.is_file() or p.is_symlink() or sha(p) != e['sha256']:
            return False
    return True


def _record_tree(x, rec):
    members = {}
    for p in sorted((x / 'tree').rglob('*')):
        rel = p.relative_to(x / 'tree').as_posix()
        if p.is_symlink():
            members[rel] = {'type': 'symlink', 'target': str(p.readlink())}
        elif p.is_file():
            members[rel] = {'type': 'file', 'sha256': sha(p), 'size': p.stat().st_size, 'mode': oct(p.stat().st_mode & 0o777)}
    rec['members'] = members
    write_json(x / 'MEMBERS.json', rec)
    return rec


def reduced_deb(name, url, sha256, size, keep, provenance, cache_deb=False):
    """Keep only the members matching keep (regex over data paths) under SRC/extract/name/tree."""
    x = SRC / 'extract' / name
    # the cached extract is valid only for the same deb AND the same keep regex (a widened regex re-extracts)
    if _members_ok(x) and load_json(x / 'MEMBERS.json')['sha256'] == sha256 and load_json(x / 'MEMBERS.json').get('keep') == keep:
        return x, load_json(x / 'MEMBERS.json')
    shutil.rmtree(x, ignore_errors=True)
    deb = fetch(url, SRC / 'dl' / Path(url).name, sha256, size)
    from .common import deb_extract
    deb_extract(deb, x / 'tree', lambda rel: re.search(keep, rel) is not None)
    rec = dict(provenance, url=url, sha256=sha256, size=int(size), keep=keep)
    _record_tree(x, rec)
    if not cache_deb:
        deb.unlink()
    return x, load_json(x / 'MEMBERS.json')


def jetson_deb(name):
    repo, suite, pkg, ver, keep = JETSON_DEBS[name]
    d, rec = jetson_index(repo, suite)
    f = index_lookup(d, pkg, ver)
    if name in DOC_PINS and f['SHA256'] != DOC_PINS[name]:
        raise SystemExit(f'{name}: index sha {f["SHA256"]} != pinned sha256 {DOC_PINS[name]}')
    return reduced_deb(name, f'{JETSON_REPO}{repo}/{f["Filename"]}', f['SHA256'], f['Size'], keep,
                       {'kind': 'jetson-deb', 'repo': repo, 'suite': suite, 'package': pkg, 'version': ver,
                        'filename': f['Filename'], 'index': rec}, cache_deb=name in KEEP_DEB)


def jetson_deb_file(name):
    """The verified .deb itself (KEEP_DEB entries)."""
    repo, suite, pkg, ver, keep = JETSON_DEBS[name]
    d, rec = jetson_index(repo, suite)
    f = index_lookup(d, pkg, ver)
    return fetch(f'{JETSON_REPO}{repo}/{f["Filename"]}', SRC / 'dl' / Path(f['Filename']).name, f['SHA256'], f['Size']), f


def jammy_index():
    """Ubuntu jammy-updates InRelease (gpgv, Ubuntu archive keyring) + universe/binary-arm64/Packages.gz in it.
    Fetched once from Ubuntu's snapshot of 2026-10-26 and re-verified on every use."""
    d = IDX / 'ubuntu-jammy-updates'
    if not (d / 'INDEX.json').exists():
        d.mkdir(parents=True, exist_ok=True)
        base = f'https://snapshot.ubuntu.com/ubuntu/20261026T120000Z/dists/{JAMMY["suite"]}/'
        fetch(base + 'InRelease', d / 'InRelease')
        fetch(base + f'{JAMMY["component"]}/binary-arm64/Packages.gz', d / 'Packages.gz')
    g = run(['gpgv', '--keyring', UBUNTU_KEYRING, d / 'InRelease'])
    h = sha(d / 'Packages.gz')
    if g['exit_code'] or not re.search(rf' {h} +\d+ {JAMMY["component"]}/binary-arm64/Packages.gz$', (d / 'InRelease').read_text(), re.M):
        raise SystemExit('jammy-updates index verification failed')
    rec = {'suite': JAMMY['suite'], 'component': JAMMY['component'], 'InRelease_sha256': sha(d / 'InRelease'),
           'packages_gz_sha256': h, 'gpgv_rc': g['exit_code'], 'keyring': UBUNTU_KEYRING,
           'date': re.search(r'^Date: (.*)$', (d / 'InRelease').read_text(), re.M).group(1)}
    old = d / 'INDEX.json'
    if old.exists() and load_json(old)['packages_gz_sha256'] != h:
        raise SystemExit(f'{d}: cached index changed')
    write_json(old, rec)
    return d, rec


def jammy_deb(pkg):
    """(deb path, record) of a pinned jammy-updates deb: in the signed index at the pinned version and sha256."""
    ver, pin = JAMMY['debs'][pkg]
    d, rec = jammy_index()
    f = index_lookup(d, pkg, ver)
    if f['SHA256'] != pin:
        raise SystemExit(f'{pkg}: jammy index sha {f["SHA256"]} != pin {pin}')
    dest = SRC / 'jammy-debs' / Path(f['Filename']).name
    try:
        fetch(PORTS + f['Filename'], dest, pin, f['Size'])
    except SystemExit:
        raise
    except Exception:
        fetch(LAUNCHPAD_FILES + Path(f['Filename']).name, dest, pin, f['Size'])
    return dest, {'package': pkg, 'version': ver, 'sha256': pin, 'size': int(f['Size']), 'filename': f['Filename'],
                  'index': rec}


def cuda_repo_deb(name):
    pkg, ver, keep = CUDA_REPO_DEBS[name]
    d, rec = cuda_repo_index()
    f = index_lookup(d, pkg, ver)
    return reduced_deb(name, CUDA_REPO + f['Filename'].lstrip('./'), f['SHA256'], f['Size'], keep,
                       {'kind': 'cuda-repo-deb', 'package': pkg, 'version': ver, 'filename': f['Filename'], 'index': rec})


def cudnn_headers():
    c = CUDNN_REDIST
    mpath = fetch(c['manifest'], IDX / 'cudnn-redistrib_9.10.2.json', c['manifest_sha256'])
    m = load_json(mpath)
    e = m[c['component']][c['platform']][c['variant']]
    x = SRC / 'extract' / 'modern-cudnn-headers'
    if _members_ok(x) and load_json(x / 'MEMBERS.json')['sha256'] == e['sha256']:
        return x, load_json(x / 'MEMBERS.json')
    shutil.rmtree(x, ignore_errors=True)
    url = 'https://developer.download.nvidia.com/compute/cudnn/redist/' + e['relative_path']
    arc = fetch(url, SRC / 'dl' / Path(url).name, e['sha256'], e['size'])
    with tarfile.open(arc) as t:
        for mem in t.getmembers():
            if mem.isfile() and re.search(c['keep'], mem.name):
                out = x / 'tree' / mem.name.split('/', 1)[1]
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_bytes(t.extractfile(mem).read())
            elif mem.issym() and re.search(c['keep'], mem.name):
                out = x / 'tree' / mem.name.split('/', 1)[1]
                out.parent.mkdir(parents=True, exist_ok=True)
                out.symlink_to(mem.linkname)
    rec = {'kind': 'cudnn-redist', 'url': url, 'sha256': e['sha256'], 'size': int(e['size']),
           'version': m['cudnn']['version'], 'manifest_sha256': c['manifest_sha256'], 'keep': c['keep']}
    _record_tree(x, rec)
    arc.unlink()
    return x, load_json(x / 'MEMBERS.json')


def cuda_samples(tag):
    s = CUDA_SAMPLES[tag]
    x = SRC / 'extract' / f'cuda-samples-{tag}'
    if _members_ok(x) and (m := load_json(x / 'MEMBERS.json'))['sha256'] == s['sha256'] and m['kept_dirs'] == SAMPLE_DIRS[tag]:
        return x, m
    shutil.rmtree(x, ignore_errors=True)
    arc = fetch(s['url'], SRC / 'dl' / f'cuda-samples-{tag}.tar.gz', s['sha256'])
    keep = tuple(s['top'] + '/' + d for d in SAMPLE_DIRS[tag])
    with tarfile.open(arc) as t:
        for mem in t.getmembers():
            if not mem.name.startswith(keep) or '/.vscode/' in mem.name:
                continue
            rel = mem.name.split('/', 1)[1]
            out = x / 'tree' / rel
            if mem.isfile():
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_bytes(t.extractfile(mem).read())
                out.chmod(0o755 if mem.mode & 0o111 else 0o644)
    if tag == 'v12.9':          # bandwidthTest from v12.8 (removed in v12.9)
        import hashlib
        base = f'https://raw.githubusercontent.com/NVIDIA/cuda-samples/{BANDWIDTH_V128["commit"]}/Samples/1_Utilities/bandwidthTest/'
        for n, (blob, digest) in BANDWIDTH_V128['files'].items():
            dst = x / 'tree/Samples/1_Utilities/bandwidthTest' / n
            fetch(base + n, dst, digest)
            b = dst.read_bytes()
            if hashlib.sha1(b'blob %d\0' % len(b) + b).hexdigest() != blob:
                raise SystemExit(f'bandwidthTest {n}: git blob mismatch')
    rec = {'kind': 'github-archive', 'url': s['url'], 'sha256': s['sha256'], 'commit': s['commit'], 'tag': tag,
           'kept_dirs': SAMPLE_DIRS[tag], 'license': 'BSD-3-Clause (cuda-samples LICENSE)'}
    if tag == 'v12.9':
        rec['bandwidthTest_from'] = BANDWIDTH_V128
    _record_tree(x, rec)
    arc.unlink()
    return x, load_json(x / 'MEMBERS.json')


def jetson_gpio():
    g = JETSON_GPIO
    return fetch(g['url'], SRC / g['name'], g['sha256'], g['size']), g


ALL_DEBS = list(JETSON_DEBS) + list(CUDA_REPO_DEBS)


def fetch_all():
    """Fetch and verify every locked input; return the provenance summary (no member lists)."""
    out = {'jetson_indexes': {}, 'inputs': {}}
    for name in JETSON_DEBS:
        x, m = jetson_deb(name)
        out['inputs'][name] = {k: v for k, v in m.items() if k != 'members'} | {'kept_members': len(m['members'])}
    for name in CUDA_REPO_DEBS:
        x, m = cuda_repo_deb(name)
        out['inputs'][name] = {k: v for k, v in m.items() if k != 'members'} | {'kept_members': len(m['members'])}
    x, m = cudnn_headers()
    out['inputs']['modern-cudnn-headers'] = {k: v for k, v in m.items() if k != 'members'} | {'kept_members': len(m['members'])}
    for tag in CUDA_SAMPLES:
        x, m = cuda_samples(tag)
        out['inputs'][f'cuda-samples-{tag}'] = {k: v for k, v in m.items() if k != 'members'} | {'kept_members': len(m['members'])}
    p, g = jetson_gpio()
    out['inputs']['jetson-gpio'] = dict(g, verified_sha256=sha(p))
    for pkg in R36_DEBS:
        p, h = r36_deb(pkg)
        out['inputs'][pkg] = {'kind': 'r36-deb', 'path': str(p), 'sha256': h}
    for pkg in JAMMY['debs']:
        p, r = jammy_deb(pkg)
        out['inputs'][pkg] = {k: v for k, v in r.items()}
    out['noble_index'] = noble_index()
    return out
