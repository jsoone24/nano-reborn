"""Check that an image has every Ubuntu package the SDK components need (apt-get -s on the build host, with a private state).

The packages an image installs are pinned in manifests/image-packages.lock.json. This check makes the dpkg state of the
finished image from the control data of Ubuntu Base and of those packages, and asks apt what an installation of REQUESTS
would still add. The answer must be: nothing, and no broken dependency. scripts/build-image.py checks the SHA-256 of each
package; the desktop browsers are left out here, because their versions change.

    nano-reborn-sdk-kit.py lock [OUT.json]
"""
import json
import re
import sys
import tarfile
import tempfile
from pathlib import Path

from .common import ART, ROOT, run, write_json
from .opencv import FFMPEG_NEEDS

BASE = ROOT / 'downloads/ubuntu-base-24.04.5-base-arm64.tar.gz'
# component -> Ubuntu packages
REQUESTS = {
    'CUDA samples, build': ['cmake', 'libglut-dev', 'freeglut3-dev', 'libglu1-mesa-dev', 'libglfw3-dev', 'libvulkan-dev',
                            'libxi-dev', 'libxmu-dev', 'libxrandr-dev'],
    'CUDA samples, run': ['libglut3.12', 'libglu1-mesa'],
    'cuDNN samples': ['libfreeimage-dev'],
    'Vulkan': ['libvulkan1', 'vulkan-tools'],
    'GStreamer': ['gstreamer1.0-plugins-good', 'gstreamer1.0-plugins-bad', 'gstreamer1.0-libav'],
    'Multimedia API samples, build': ['libx11-dev', 'libegl-dev', 'libgles-dev', 'libdrm-dev', 'libjpeg-dev', 'libpng-dev',
                                      'libv4l-dev', 'libgstreamer1.0-dev', 'libgstreamer-plugins-base1.0-dev'],
    'FFmpeg of the SDK kit and OpenCV': FFMPEG_NEEDS,
    'GPIO tools': ['gpiod'],
    'containers': ['docker.io'],
    'PyTorch C++ extensions': ['python3-dev'],
    'CUDA 10.2 debugger samples, build': ['g++-9'],
    'jetson-utils and jetson-inference': ['libgstrtspserver-1.0-0', 'libglew2.2', 'gstreamer1.0-plugins-ugly'],
}


def stanzas(text):
    """{package: stanza} of a dpkg status file or of control files"""
    out = {}
    for block in re.split(r'\n\s*\n', text.strip()):
        m = re.search(r'^Package: (\S+)$', block, re.M)
        if m:
            out[m[1]] = block.strip()
    return out


def installed(block):
    """The control data of a package as the status of an installed one"""
    lines = [l for l in block.split('\n') if not l.startswith(('Status:', 'Filename:', 'Size:', 'SHA256:'))]
    return '\n'.join([lines[0], 'Status: install ok installed'] + lines[1:])


def state(edition):
    """The dpkg status of the finished image, without the browsers"""
    sys.path.insert(0, str(ROOT / 'scripts'))
    from image import packages as P
    lock = json.loads(P.LOCK.read_text())
    rows = P.rows_for(lock, edition)
    for r in lock['rebuilt'].values():          # the unpatched Ubuntu packages have the same dependencies
        rows += [u for u in r['ubuntu'] if u['package'] not in {x['package'] for x in rows}]
    P.fetch(lock, rows)
    with tarfile.open(BASE) as t:
        pkgs = {k: v for k, v in stanzas(t.extractfile(next(m for m in t if m.name.removeprefix('./') == 'var/lib/dpkg/status'))
                                         .read().decode()).items()}
    with tempfile.TemporaryDirectory() as td:
        P.index(rows, Path(td))
        pkgs.update(stanzas((Path(td) / 'Packages').read_text()))
    return '\n\n'.join(installed(v) for v in pkgs.values()) + '\n', len(pkgs)


def check(edition):
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        for d in ('state/lists/partial', 'cache/archives/partial', 'etc/parts'):
            (td / d).mkdir(parents=True)
        (td / 'etc/sources.list').write_text('')
        text, count = state(edition)
        (td / 'status').write_text(text)
        opts = ['-o', f'Dir::State={td}/state', '-o', f'Dir::State::status={td}/status', '-o', f'Dir::Cache={td}/cache',
                '-o', f'Dir::Etc::sourcelist={td}/etc/sources.list', '-o', f'Dir::Etc::sourceparts={td}/etc/parts',
                '-o', f'Dir::Etc::preferencesparts={td}/etc/parts', '-o', f'Dir::Etc::parts={td}/etc/parts',
                '-o', 'APT::Architecture=arm64', '-o', 'APT::Architectures=arm64', '-o', 'Debug::NoLocking=1']
        want = sorted({p for v in REQUESTS.values() for p in v})
        sim = run(['apt-get', *opts, '-s', 'install', '--no-install-recommends', *want], timeout=900)
    have = set(re.findall(r'^Package: (\S+)$', text, re.M))
    return {'packages': count, 'missing': {k: m for k, v in REQUESTS.items() if (m := sorted(set(v) - have))},
            'would_change': re.findall(r'^(?:Inst|Remv) (\S+)', sim['stdout'], re.M),
            'error': (sim['stdout'] + sim['stderr'])[-3000:] if sim['exit_code'] else ''}


def main(argv):
    out = Path(argv[0]) if argv else ART / 'components-lock.json'
    res = {'requests': REQUESTS, 'editions': {ed: check(ed) for ed in ('full', 'modern')}}
    res['pass'] = not any(r['missing'] or r['would_change'] or r['error'] for r in res['editions'].values())
    write_json(out, res)
    for ed, r in res['editions'].items():
        print(ed, r['packages'], 'packages, missing', r['missing'], 'would change', r['would_change'], r['error'][-600:])
    print(out, 'PASS' if res['pass'] else 'FAIL')
    return 0 if res['pass'] else 1
