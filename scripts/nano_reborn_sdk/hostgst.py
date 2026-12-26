"""Ubuntu 24.04's GStreamer 1.24 for the test of the camera bridge on the build host (examples/nano_reborn_sdk/src/argus).

  python3 -m nano_reborn_sdk.hostgst OUTDIR     (from scripts/)

The amd64 packages (GStreamer core and base with their headers, GLib, and what those need) are pinned in
manifests/host-gst.lock.json and unpacked privately under SRC/host-gst (nothing is installed). The host gives gcc, the C
library headers, pkg-config and python3. argus_host_test.sh then builds the bridge, its frame sink and the test programs
against that tree and runs them. The GStreamer-GL packages that libgstreamer-plugins-base1.0-dev names are not in the
lock: nothing here uses gstreamer-gl-1.0.
"""
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import ubuntu_debs

from .common import EX, ROOT, SRC, deb_extract, load_json, sha

HOST_LOCK = ROOT / 'manifests/host-gst.lock.json'
LIB = 'usr/lib/x86_64-linux-gnu'


def gst_root():
    """The unpacked packages; unpacked again when the lock changed."""
    x = SRC / 'host-gst'
    want = sha(HOST_LOCK)
    root = x / f'root-{want[:12]}'
    if not (root / '.complete').exists():
        lock = load_json(HOST_LOCK)
        debs = [(x / p['filename'].rsplit('/', 1)[1], p) for p in lock['packages']]
        with ThreadPoolExecutor(6) as pool:
            list(pool.map(lambda d: d[0].exists() and sha(d[0]) == d[1]['sha256']
                          or ubuntu_debs.fetch(lock['archive'] + d[1]['filename'], d[0], d[1]['sha256']), debs))
        for deb, _ in debs:
            deb_extract(deb, root)
        (root / '.complete').touch()
    return root


def env(root):
    """Compile, link and run against ROOT only: pkg-config looks nowhere else, gcc and the loader look there first."""
    lib = root / LIB
    return {'PATH': '/usr/bin:/bin', 'LANG': 'C', 'PKG_CONFIG_SYSROOT_DIR': str(root), 'PKG_CONFIG_PATH': '',
            'PKG_CONFIG_LIBDIR': f'{lib}/pkgconfig:{root}/usr/share/pkgconfig', 'LIBRARY_PATH': str(lib),
            'LD_LIBRARY_PATH': str(lib), 'JNR_GST_PLUGINS': str(lib / 'gstreamer-1.0')}


def main(argv):
    if len(argv) != 1:
        print(__doc__)
        return 64
    out = Path(argv[0]).resolve()
    return subprocess.run(['sh', str(EX / 'src/argus/argus_host_test.sh'), str(out)], env=env(gst_root()), timeout=1800).returncode


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
