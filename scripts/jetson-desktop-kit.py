#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Jetson desktop kit (Nano Reborn): the Jetson desktop tools and applications for the Ubuntu 24.04 GNOME images.

  jetson-desktop-kit.py fetch          download and check the packages, package indexes and publisher keys
  jetson-desktop-kit.py kit OUT_DIR    build the kit twice, compare the two builds, then run the host checks

Before this: the NVIDIA R32.7.6 driver package and the kernel sources (scripts/fetch-sources.py and
scripts/prepare-sources.py), the toolchain, the runtime layers (scripts/fetch-runtime-layer.py), the base root
filesystem (scripts/rootfs-tool.py) and the Ubuntu index (scripts/fetch-ubuntu-index.py). docs/BUILD.md has the order.

Result in OUT_DIR: a/jetson-desktop-kit.tar, lock.json (the exact packages in the kit) and result.json (the checks).
The kit and lock.json are written before the checks start. A check whose tool is missing on this machine is reported as
"not run"; a check that fails makes the command fail.

The kit holds the project's own files, Ubuntu and publisher packages, and these NVIDIA files: nvgstplayer-1.0,
nvgstcapture-1.0 and their README files, copied unchanged from the driver package; Jetson-IO and the graphics samples,
which NVIDIA publishes as MIT-licensed source and which are patched and built here; the 40-pin header overlay, built
from its GPL-2.0 source. NVIDIA programs are only copied, never read or changed.

Everything runs on the build host (some checks run arm64 programs under qemu-aarch64); no Jetson Nano is touched.
"""
import datetime
import gzip
import hashlib
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import nvpmodel_conf  # noqa: E402
import ubuntu_debs  # noqa: E402

EX = ROOT / 'examples/jetson_desktop'
PAYLOAD = EX / 'payload'
ART = Path(os.environ.get('JNR_DESKTOP_KIT_ART') or ROOT / 'artifacts/jetson-desktop')   # downloads


def _load_gdk():
    spec = importlib.util.spec_from_file_location('gdk', ROOT / 'scripts/graphics-desktop-kit.py')
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


gdk = _load_gdk()
PR = gdk.PR
TC = gdk.TC
WITH_ENV = gdk.WITH_ENV
QEMU = gdk.QEMU
sha = gdk.sha
run = gdk.run

# Signed Ubuntu index of 2026-10-12 (scripts/fetch-ubuntu-index.py); every file is checked again here.
INDEX = ROOT / 'artifacts/graphics-desktop/noble-index-20261012'
gdk.INDEX = INDEX
GNOME_LOCK = ROOT / 'manifests/gnome-desktop-packages.lock.json'     # the GNOME desktop the kit is installed on
APPS_LOCK = ROOT / 'manifests/jetson-desktop-packages.lock.json'     # what the kit adds

BSP = PR / 'third_party/sources/nvidia-bsp-r32.7.6/Linux_for_Tegra'
L4T_DEBS = BSP / 'nv_tegra/l4t_deb_packages'
L4T_V = '32.7.6-20241104234540'
STOCK_DEBS = {  # NVIDIA's R32.7.6 packages with MIT-licensed source: name -> sha256
    'nvidia-l4t-jetson-io': '058ebb15ec3c689ccfef3cd30e8aca122d83d09f39d1389f9dd7b7b8d139dc61',
    'nvidia-l4t-graphics-demos': '1664eb94fd5613596d4059623a4d590e81677964a7538196ff8267ead4a5f582',
}
NVGSTAPPS_SHA = '6960c0c668b6a47d69615f99aaf48ff15d93d5072153a7d7dee5a567814b69a9'
NVGSTAPPS = BSP / 'nv_tegra/nv_sample_apps/nvgstapps.tbz2'
DTC = (WITH_ENV, 'dtc')
BASE_ROOTFS = PR / 'output/rootfs/noble-arm64/root'

# Runtime additions to the GNOME desktop set (apt resolves the closure; --no-install-recommends).
RUNTIME_REQUEST = [
    'gir1.2-ayatanaappindicator3-0.1',   # power-mode indicator (AyatanaAppIndicator3 GI bindings)
    'device-tree-compiler',              # jetson-io (dtc/fdtoverlay/fdtget/fdtput)
    'gstreamer1.0-tools',                # gst-launch-1.0/gst-inspect-1.0 for the multimedia apps and tests
    'vulkan-tools',                      # vkcube, vkcube-wayland, vulkaninfo (stock JetPack had vkcube)
]
# Build-only headers (arm64 debs from ports.ubuntu.com, sha256 from the signed index; never installed on the board).
BUILD_DEBS = ['libwayland-dev', 'libxkbcommon-dev', 'libx11-dev', 'x11proto-dev', 'wayland-protocols']
RUNTIME_LAYERS = PR / '.local/runtime-layers'


def utc():
    return datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%dT%H%M%SZ')


def verify_index():
    rel = {}
    for suite in ('noble', 'noble-updates', 'noble-security'):
        inr = INDEX / suite / 'InRelease'
        g = run(['gpgv', '--keyring', '/usr/share/keyrings/ubuntu-archive-keyring.gpg', inr])
        # exit code, exactly as jd-install.sh tests it (a 'Good signature' line alone is not enough)
        rel[suite] = {'InRelease_sha256': sha(inr), 'gpgv_rc': g['exit_code'], 'gpgv_good': g['exit_code'] == 0}
        txt = inr.read_text()
        for comp in ('main', 'universe'):
            h = sha(INDEX / suite / comp / 'Packages.gz')
            rel[suite][comp] = {'sha256': h, 'in_signed_release':
                                re.search(rf' {h} +\d+ {comp}/binary-arm64/Packages.gz$', txt, re.M) is not None}
    ok = all(v['gpgv_good'] and v['main']['in_signed_release'] and v['universe']['in_signed_release']
             for v in rel.values())
    if not ok:
        raise SystemExit('signed index verification failed: %s' % json.dumps(rel))
    return rel


_IDX = None


def index_entry(pkg, version=None):
    """Newest (or the exact) index entry for pkg: {'package','version','filename','sha256',...}."""
    global _IDX
    if _IDX is None:
        _IDX = gdk.packages_index(INDEX)
    cands = [e for (p_, v), e in _IDX.items() if p_ == pkg and (version is None or v == version)]
    if not cands:
        raise SystemExit(f'{pkg} {version or ""} not in the signed index')
    best = cands[0]
    for e in cands[1:]:
        if subprocess.run(['dpkg', '--compare-versions', e['version'], 'gt', best['version']]).returncode == 0:
            best = e
    return best


def fetch_row(e):
    """The package file of a lock row, downloaded once into artifacts/jetson-desktop/debs and checked."""
    dst = ART / 'debs' / e['filename'].rsplit('/', 1)[1]
    if not dst.is_file() or sha(dst) != e['sha256']:
        base = e.get('repository', 'http://ports.ubuntu.com/ubuntu-ports')
        ubuntu_debs.fetch(base + '/' + e['filename'], dst, e['sha256'])
    return dst


def fetch_deb(pkg, version=None):
    """An Ubuntu package from the signed index -> (file, index entry)."""
    e = index_entry(pkg, version)
    return fetch_row(e), e


def gnome_lock():
    return json.loads(GNOME_LOCK.read_text())


def newer(a, b):
    return subprocess.run(['dpkg', '--compare-versions', a, 'gt', b]).returncode == 0


def thirdparty_rows():
    """Firefox, Thunderbird and Chromium at the newest version in the publishers' signed indexes. They delete old
    versions, so the ones in the published images (thirdparty_published in the lock) cannot be pinned for a new build."""
    entries = tp_index_entries()
    rows = []
    for old in json.loads(APPS_LOCK.read_text())['thirdparty_published']:
        best = None
        for e in entries.values():
            if (e['package'], e['suite']) == (old['package'], old['suite']) and (best is None or newer(e['version'], best['version'])):
                best = e
        if best is None:
            raise SystemExit(f"{old['package']}: not in the {old['suite']} index")
        rows.append(best)
    return rows


_LOCK = None


def app_lock():
    """The packages of this kit: the pinned Ubuntu rows and the publishers' current ones -> {'lock', 'lock_txt', ...}."""
    global _LOCK
    if _LOCK is None:
        ubuntu = json.loads(APPS_LOCK.read_text())['ubuntu']
        for e in ubuntu:
            if index_entry(e['package'], e['version'])['sha256'] != e['sha256']:
                raise SystemExit(f"{e['package']}: the lock differs from the signed Ubuntu index")
        rows = sorted(ubuntu + thirdparty_rows(), key=lambda e: e['package'])
        _LOCK = {'lock': rows, 'lock_txt': [f"{e['package']}={e['version']}" for e in rows],
                 'download_bytes': sum(e['size'] for e in rows), 'installed_kib': sum(e['installed_size_kib'] for e in rows),
                 'thirdparty_packages': [f"{e['package']}={e['version']} ({e['repository']})" for e in rows if 'repository' in e]}
    return _LOCK


EDITION_LOCKS = [ROOT / 'manifests/rootfs-network.lock.json', ROOT / 'manifests/rootfs-initramfs.lock.json',
                 ROOT / 'manifests/edition-base-packages.lock.json']


def edition_stanzas():
    """{package: dpkg stanza} of the packages the Full image adds to the base before the desktop, from the packages."""
    out = {}
    for lock in EDITION_LOCKS:
        d = json.loads(lock.read_text())
        for e in d['packages']:
            url = e.get('url') or f"{d['archive']}/{e['filename']}"
            deb = ART / 'edition-debs' / url.rsplit('/', 1)[1]
            deb.parent.mkdir(parents=True, exist_ok=True)
            if not deb.is_file() or sha(deb) != e['sha256']:
                ubuntu_debs.fetch(url, deb, e['sha256'])
            ctl = subprocess.run(['dpkg-deb', '-f', str(deb)], capture_output=True, text=True, check=True).stdout.strip()
            first, rest = ctl.split('\n', 1)
            if first != 'Package: ' + e['package']:
                raise SystemExit(f'{deb.name}: unexpected control file')
            out[e['package']] = f'{first}\nStatus: install ok installed\n{rest}'
    return out


_BASE_STATUS = None


def base_status():
    """dpkg status of the Full image with the GNOME desktop: base root filesystem, edition packages, GNOME packages."""
    global _BASE_STATUS
    if _BASE_STATUS is not None:
        return _BASE_STATUS
    want = {(e['package'], e['version']): e for e in gnome_lock()}
    found = {}
    for suite in ('noble', 'noble-updates', 'noble-security'):
        for comp in ('main', 'universe'):
            for blk in gzip.open(INDEX / suite / comp / 'Packages.gz', 'rt').read().split('\n\n'):
                lines = blk.strip().split('\n')
                if not lines[0].startswith('Package: '):
                    continue
                ver = next((x[9:] for x in lines if x.startswith('Version: ')), None)
                if (lines[0][9:], ver) in want and lines[0][9:] not in found:
                    keep = [x for x in lines if x.split(':', 1)[0] not in
                            ('Filename', 'Size', 'SHA256', 'SHA512', 'MD5sum', 'Description-md5', 'SHA1')]
                    found[lines[0][9:]] = '\n'.join([keep[0], 'Status: install ok installed', *keep[1:]])
    if len(found) != len(want):
        raise SystemExit('GNOME lock packages are missing from the index')
    found = {**edition_stanzas(), **found}
    base = [b for b in (BASE_ROOTFS / 'var/lib/dpkg/status').read_text().strip().split('\n\n')
            if b.split('\n', 1)[0][9:] not in found]
    _BASE_STATUS = '\n\n'.join(base + list(found.values())) + '\n'
    return _BASE_STATUS


_DESKTOP_IDS = None


def desktop_ids():
    """Names of the desktop entries in the application packages."""
    global _DESKTOP_IDS
    if _DESKTOP_IDS is None:
        rows = {e['package']: e for e in gnome_lock() + app_lock()['lock']}
        _DESKTOP_IDS = set()
        for pkg in APP_PKGS:
            p = subprocess.run(['dpkg-deb', '--fsys-tarfile', str(fetch_row(rows[pkg]))], capture_output=True, check=True)
            names = tarfile.open(fileobj=io.BytesIO(p.stdout)).getnames()
            _DESKTOP_IDS |= {n.rsplit('/', 1)[1] for n in names if re.fullmatch(r'\./usr/share/applications/[^/]+\.desktop', n)}
    return _DESKTOP_IDS


# ---------------- the desktop applications of stock JetPack (Ubuntu 18.04) ----------------
# Ubuntu 24.04 packages for the same applications, resolved with --no-install-recommends.
APPS_REQUEST = [
    'libreoffice-writer', 'libreoffice-calc', 'libreoffice-impress', 'libreoffice-draw', 'libreoffice-math',
    'libreoffice-gtk3', 'libreoffice-gnome', 'libreoffice-style-colibre',
    'rhythmbox', 'rhythmbox-plugins', 'rhythmbox-plugin-alternative-toolbar',
    'shotwell', 'cheese', 'remmina', 'remmina-plugin-rdp', 'remmina-plugin-vnc', 'remmina-plugin-secret',
    'transmission-gtk', 'aisleriot', 'gnome-mahjongg', 'gnome-mines', 'gnome-sudoku', 'simple-scan',
    'totem', 'totem-plugins', 'deja-dup', 'gnome-calendar', 'endeavour', 'file-roller', 'gedit',
    'gnome-screenshot', 'gnome-software', 'gucharmap', 'onboard', 'xterm', 'system-config-printer', 'vim',
    'gstreamer1.0-libav', 'gstreamer1.0-plugins-bad', 'gstreamer1.0-plugins-ugly', 'gstreamer1.0-pulseaudio',
    'gstreamer1.0-gtk3',
]
THIRDPARTY_REQUEST = ['firefox', 'thunderbird', 'chromium']
THIRDPARTY = {  # name -> (base URL, suite, keyring in payload)
    'mozilla': ('https://packages.mozilla.org/apt', 'mozilla', 'jetson-desktop-mozilla.gpg'),
    'mozillateam': ('https://ppa.launchpadcontent.net/mozillateam/ppa/ubuntu', 'noble', 'jetson-desktop-mozillateam.gpg'),
    'xtradeb': ('https://ppa.launchpadcontent.net/xtradeb/apps/ubuntu', 'noble', 'jetson-desktop-xtradeb.gpg'),
}
# Pinned signing keys.  Launchpad PPAs: the API's signing_key_fingerprint.  The Mozilla Team PPA InRelease is also
# signed by its legacy RSA-1024 key 0AB215679C571D1C8325275B9BDB3D89CE49EC21 (2009, "Launchpad PPA for Mozilla Team"),
# which is deliberately not trusted; jd-verify-inrelease.sh accepts the pinned key's VALIDSIG and tolerates that one.
TP_FPR = {'mozilla': '35BAA0B33E9EB396F59CA838C0BA5CE6DC6315A3',
          'mozillateam': '738BEB9321D1AAEC13EA9391AEBDF4819BE21867',
          'xtradeb': '5301FA4FD93244FBC6F6149982BB6851C64F6880'}
VERIFY_SH = EX / 'jd-verify-inrelease.sh'
TP_INDEX = ART / 'thirdparty-index'


KEYRINGS = ART / 'keyrings'
TP_KEYS = {  # publisher -> where the signing key comes from; the fingerprint in TP_FPR decides
    'mozilla': 'https://packages.mozilla.org/apt/repo-signing-key.gpg',
    'mozillateam': 'https://keyserver.ubuntu.com/pks/lookup?op=get&search=0x' + TP_FPR['mozillateam'],
    'xtradeb': 'https://keyserver.ubuntu.com/pks/lookup?op=get&search=0x' + TP_FPR['xtradeb'],
}


def key_fingerprints(path):
    with tempfile.TemporaryDirectory() as home:     # gpg stops when its home folder does not exist
        r = run(['gpg', '--no-options', '--homedir', home, '--batch', '--show-keys', '--with-colons', path])
    return re.findall(r'^pub:.*\n(?:.*\n)*?fpr:+([0-9A-F]{40}):', r['stdout'], re.M)


def fetch_keyrings():
    """The publishers' APT keys, each checked against its pinned fingerprint -> {name: facts}."""
    KEYRINGS.mkdir(parents=True, exist_ok=True)
    info = {}
    for name, (_, _, key) in THIRDPARTY.items():
        dst = KEYRINGS / key
        if not dst.is_file():
            with tempfile.TemporaryDirectory() as td:
                raw = Path(td) / 'key'
                r = run(['curl', '-fsSL', '--retry', '3', '-o', raw, TP_KEYS[name]])
                if r['exit_code']:
                    raise SystemExit(f'{name}: key download failed: ' + r['stderr'][-300:])
                if raw.read_bytes().startswith(b'-----BEGIN PGP'):
                    r = run(['gpg', '--no-options', '--homedir', td, '--batch', '--yes', '--dearmor', '-o', raw.with_name('bin'), raw])
                    if r['exit_code']:
                        raise SystemExit(f'{name}: key cannot be read: ' + r['stderr'][-300:])
                    raw = raw.with_name('bin')
                if key_fingerprints(raw) != [TP_FPR[name]]:
                    raise SystemExit(f'{name}: the downloaded key is not {TP_FPR[name]}')
                shutil.copyfile(raw, dst)
        if key_fingerprints(dst) != [TP_FPR[name]]:
            raise SystemExit(f'{dst}: not the key {TP_FPR[name]}')
        info[name] = {'url': TP_KEYS[name], 'fingerprint': TP_FPR[name], 'sha256': sha(dst)}
    return info


def thirdparty_index():
    """The publishers' signed indexes: downloaded once into artifacts/, checked on every run."""
    info = {}
    for name, (url, suite, key) in THIRDPARTY.items():
        d = TP_INDEX / name
        if not (d / 'Packages').is_file():
            d.mkdir(parents=True, exist_ok=True)
            # Mozilla has the plain file, Launchpad only the compressed one; InRelease lists the plain file for both
            for f, path in (('InRelease', 'InRelease'), ('Packages', 'main/binary-arm64/Packages'), ('Packages', 'main/binary-arm64/Packages.gz')):
                if f == 'Packages' and (d / f).is_file():
                    continue
                part = d / (f + '.part')
                r = run(['curl', '-fsS', '--retry', '3', '-o', part, f'{url}/dists/{suite}/{path}'], timeout=600)
                if r['exit_code'] == 0:
                    if path.endswith('.gz'):
                        part.write_bytes(gzip.decompress(part.read_bytes()))
                    part.rename(d / f)
                elif f == 'InRelease' or path.endswith('.gz'):
                    raise SystemExit(f'{name}: {f} download failed: ' + r['stderr'][-300:])
        g = run(['sh', VERIFY_SH, KEYRINGS / key, d / 'InRelease', TP_FPR[name]])
        h, signed = sha(d / 'Packages'), (d / 'InRelease').read_text()
        listed = re.search(rf' {h} +\d+ main/binary-arm64/Packages$', signed, re.M) is not None
        if g['exit_code'] or not listed:
            raise SystemExit(f'{name}: the index in {d} is not signed by {TP_FPR[name]}; delete the folder to download it again')
        info[name] = {'url': url, 'suite': suite, 'date': re.search(r'^Date: (.*)$', signed, re.M).group(1),
                      'InRelease_sha256': sha(d / 'InRelease'), 'Packages_sha256': h, 'fingerprint': TP_FPR[name]}
    return info


def tp_index_entries():
    out = {}
    for name in THIRDPARTY:
        for blk in (TP_INDEX / name / 'Packages').read_text().split('\n\n'):
            d = dict(l.split(': ', 1) for l in blk.split('\n') if ': ' in l and not l.startswith(' '))
            if 'Package' in d:
                out[(d['Package'], d['Version'])] = {
                    'package': d['Package'], 'version': d['Version'], 'suite': name, 'component': 'main',
                    'filename': d.get('Filename'), 'size': int(d.get('Size', 0)),
                    'installed_size_kib': int(d.get('Installed-Size', 0)), 'sha256': d.get('SHA256'),
                    'repository': THIRDPARTY[name][0]}
    return out


APP_PKGS = ['chromium', 'firefox', 'thunderbird', 'libreoffice-writer', 'libreoffice-calc', 'libreoffice-impress',
            'libreoffice-draw', 'libreoffice-math', 'libreoffice-common', 'rhythmbox', 'shotwell', 'cheese', 'remmina',
            'transmission-gtk', 'aisleriot', 'gnome-mahjongg', 'gnome-mines', 'gnome-sudoku', 'simple-scan', 'totem',
            'deja-dup', 'gnome-calendar', 'endeavour', 'file-roller', 'gedit', 'gnome-screenshot', 'gnome-software',
            'gucharmap', 'onboard', 'xterm', 'system-config-printer', 'vim', 'nautilus', 'eog', 'evince',
            'gnome-calculator', 'baobab', 'gnome-disk-utility', 'gnome-system-monitor', 'gnome-font-viewer',
            'gnome-power-manager', 'seahorse', 'yelp', 'gnome-terminal', 'gnome-control-center',
            'gnome-startup-applications', 'gnome-characters', 'software-properties-gtk', 'update-manager',
            'language-selector-gnome', 'network-manager-gnome', 'gnome-text-editor', 'vim-common']


# Per-app route table: stock 18.04 package -> Noble route, the desktop entry that is launched and the batch check.
# test: 'app' = launch + window (AT-SPI/X11) step app_<id>; 'browser' = local page + https step; 'office' / 'media'
# = dedicated functional step as well; 'none' = no launcher (recorded); window timeout in seconds.
APP_TABLE = [
    # id, stock package(s), noble package, origin/route, desktop id, pgrep -f pattern, test, timeout
    ('chromium', 'chromium-browser', 'chromium', 'xtradeb PPA (deb; Ubuntu chromium-browser is a snap wrapper)', 'chromium.desktop', '(^|/)chromium( |$)', 'browser', 90),
    ('firefox', 'firefox (stock dock entry; not installed on the stock image)', 'firefox', 'Mozilla APT repository (official arm64 deb; Ubuntu firefox is a snap wrapper)', 'firefox.desktop', '(^|/)firefox( |$)', 'browser', 90),
    ('thunderbird', 'thunderbird', 'thunderbird', 'Mozilla Team PPA (deb; Ubuntu thunderbird is a snap wrapper)', 'thunderbird.desktop', '(^|/)thunderbird( |$)', 'app', 90),
    ('lo-writer', 'libreoffice-writer', 'libreoffice-writer', 'Ubuntu', 'libreoffice-writer.desktop', 'soffice.bin', 'office', 90),
    ('lo-calc', 'libreoffice-calc', 'libreoffice-calc', 'Ubuntu', 'libreoffice-calc.desktop', 'soffice.bin', 'app', 90),
    ('lo-impress', 'libreoffice-impress (+ogltrans, now part of impress)', 'libreoffice-impress', 'Ubuntu', 'libreoffice-impress.desktop', 'soffice.bin', 'app', 90),
    ('lo-draw', 'libreoffice-draw (+pdfimport, now part of draw)', 'libreoffice-draw', 'Ubuntu', 'libreoffice-draw.desktop', 'soffice.bin', 'app', 90),
    ('lo-math', 'libreoffice-math', 'libreoffice-math', 'Ubuntu', 'libreoffice-math.desktop', 'soffice.bin', 'app', 90),
    ('lo-start', 'libreoffice-common', 'libreoffice-common', 'Ubuntu', 'libreoffice-startcenter.desktop', 'soffice.bin', 'app', 90),
    ('rhythmbox', 'rhythmbox (+plugins)', 'rhythmbox', 'Ubuntu', 'org.gnome.Rhythmbox3.desktop', '(^|/)rhythmbox( |$)', 'media', 60),
    ('totem', 'totem (+plugins)', 'totem', 'Ubuntu', 'org.gnome.Totem.desktop', '(^|/)totem( |$)', 'media', 60),
    ('shotwell', 'shotwell', 'shotwell', 'Ubuntu', 'org.gnome.Shotwell.desktop', '(^|/)shotwell( |$)', 'app', 60),
    ('cheese', 'cheese', 'cheese', 'Ubuntu universe (gnome-snapshot is the GNOME 46 successor; cheese kept as the stock app)', 'org.gnome.Cheese.desktop', '(^|/)cheese( |$)', 'app', 60),
    ('remmina', 'remmina (+rdp, vnc, secret plugins)', 'remmina', 'Ubuntu', 'org.remmina.Remmina.desktop', '(^|/)remmina( |$)', 'app', 60),
    ('transmission', 'transmission-gtk', 'transmission-gtk', 'Ubuntu', 'transmission-gtk.desktop', 'transmission-gtk', 'app', 60),
    ('aisleriot', 'aisleriot', 'aisleriot', 'Ubuntu universe', 'sol.desktop', '(^|/)sol( |$)', 'app', 60),
    ('mahjongg', 'gnome-mahjongg', 'gnome-mahjongg', 'Ubuntu universe', 'org.gnome.Mahjongg.desktop', 'gnome-mahjongg', 'app', 60),
    ('mines', 'gnome-mines', 'gnome-mines', 'Ubuntu universe', 'org.gnome.Mines.desktop', 'gnome-mines', 'app', 60),
    ('sudoku', 'gnome-sudoku', 'gnome-sudoku', 'Ubuntu universe', 'org.gnome.Sudoku.desktop', 'gnome-sudoku', 'app', 60),
    ('simple-scan', 'simple-scan', 'simple-scan', 'Ubuntu', 'simple-scan.desktop', 'simple-scan', 'app', 60),
    ('deja-dup', 'deja-dup', 'deja-dup', 'Ubuntu', 'org.gnome.DejaDup.desktop', 'deja-dup', 'app', 60),
    ('calendar', 'gnome-calendar', 'gnome-calendar', 'Ubuntu', 'org.gnome.Calendar.desktop', 'gnome-calendar', 'app', 60),
    ('todo', 'gnome-todo', 'endeavour', 'Ubuntu universe (GNOME To Do was renamed Endeavour; gnome-todo is a transitional package)', 'org.gnome.Todo.desktop', '(^|/)endeavour', 'app', 60),
    ('file-roller', 'file-roller', 'file-roller', 'Ubuntu', 'org.gnome.FileRoller.desktop', 'file-roller', 'app', 60),
    ('gedit', 'gedit', 'gedit', 'Ubuntu universe', 'org.gnome.gedit.desktop', '(^|/)gedit', 'app', 60),
    ('screenshot', 'gnome-screenshot', 'gnome-screenshot', 'Ubuntu universe', 'org.gnome.Screenshot.desktop', 'gnome-screenshot', 'app', 60),
    ('software', 'gnome-software (snap plugin dropped)', 'gnome-software', 'Ubuntu universe (deb/PackageKit backend only)', 'org.gnome.Software.desktop', '(^|/)gnome-software', 'app', 90),
    ('gucharmap', 'gucharmap', 'gucharmap', 'Ubuntu universe', 'gucharmap.desktop', 'gucharmap', 'app', 60),
    ('onboard', 'onboard', 'onboard', 'Ubuntu universe', 'onboard.desktop', '(^|/)onboard( |$)', 'app', 60),
    ('xterm', 'xterm', 'xterm', 'Ubuntu universe (X11 client through Xwayland)', 'debian-xterm.desktop', '(^|/)xterm( |$)', 'app', 60),
    ('printers', 'system-config-printer', 'system-config-printer', 'Ubuntu universe', 'system-config-printer.desktop', 'system-config-printer', 'app', 60),
    ('vim', 'vim', 'vim', 'Ubuntu (terminal application)', 'vim.desktop', 'gnome-terminal-server', 'app', 60),
    ('nautilus', 'nautilus', 'nautilus', 'Ubuntu (GNOME desktop set)', 'org.gnome.Nautilus.desktop', '(^|/)nautilus( |$)', 'app', 60),
    ('eog', 'eog', 'eog', 'Ubuntu (GNOME desktop set)', 'org.gnome.eog.desktop', '(^|/)eog( |$)', 'app', 60),
    ('evince', 'evince', 'evince', 'Ubuntu (GNOME desktop set)', 'org.gnome.Evince.desktop', '(^|/)evince( |$)', 'app', 60),
    ('calculator', 'gnome-calculator', 'gnome-calculator', 'Ubuntu (GNOME desktop set)', 'org.gnome.Calculator.desktop', 'gnome-calculator', 'app', 60),
    ('baobab', 'baobab', 'baobab', 'Ubuntu (GNOME desktop set)', 'org.gnome.baobab.desktop', '(^|/)baobab', 'app', 60),
    ('disks', 'gnome-disk-utility', 'gnome-disk-utility', 'Ubuntu (GNOME desktop set)', 'org.gnome.DiskUtility.desktop', 'gnome-disks', 'app', 60),
    ('system-monitor', 'gnome-system-monitor', 'gnome-system-monitor', 'Ubuntu (GNOME desktop set)', 'org.gnome.SystemMonitor.desktop', 'gnome-system-monitor', 'app', 60),
    ('font-viewer', 'gnome-font-viewer', 'gnome-font-viewer', 'Ubuntu (GNOME desktop set)', 'org.gnome.font-viewer.desktop', 'gnome-font-viewer', 'app', 60),
    ('power-stats', 'gnome-power-manager', 'gnome-power-manager', 'Ubuntu (GNOME desktop set)', 'org.gnome.PowerStats.desktop', 'gnome-power-statistics', 'app', 60),
    ('seahorse', 'seahorse', 'seahorse', 'Ubuntu (GNOME desktop set)', 'org.gnome.seahorse.Application.desktop', '(^|/)seahorse', 'app', 60),
    ('yelp', 'yelp', 'yelp', 'Ubuntu (GNOME desktop set)', 'yelp.desktop', '(^|/)yelp( |$)', 'app', 60),
    ('terminal', 'gnome-terminal', 'gnome-terminal', 'Ubuntu (GNOME desktop set)', 'org.gnome.Terminal.desktop', 'gnome-terminal-server', 'app', 60),
    ('settings', 'gnome-control-center', 'gnome-control-center', 'Ubuntu (GNOME desktop set)', 'org.gnome.Settings.desktop', '(^|/)gnome-control-center( |$)', 'app', 60),
    ('startup-apps', 'gnome-startup-applications', 'gnome-startup-applications', 'Ubuntu (GNOME desktop set)', 'gnome-session-properties.desktop', 'gnome-session-properties', 'app', 60),
    ('characters', 'gucharmap / gnome-characters', 'gnome-characters', 'Ubuntu (GNOME desktop set)', 'org.gnome.Characters.desktop', 'gnome-characters|org[.]gnome[.]Characters', 'app', 60),
    ('software-sources', 'software-properties-gtk', 'software-properties-gtk', 'Ubuntu (GNOME desktop set)', 'software-properties-gtk.desktop', 'software-properties-gtk', 'app', 60),
    ('update-manager', 'update-manager', 'update-manager', 'Ubuntu (GNOME desktop set)', 'update-manager.desktop', 'update-manager', 'app', 90),
    ('language', 'language-selector-gnome', 'language-selector-gnome', 'Ubuntu (GNOME desktop set)', 'gnome-language-selector.desktop', 'gnome-language-selector', 'app', 60),
    ('network', 'network-manager-gnome', 'network-manager-gnome', 'Ubuntu (GNOME desktop set)', 'nm-connection-editor.desktop', 'nm-connection-editor', 'app', 60),
    ('text-editor', 'gedit (GNOME 46 default editor)', 'gnome-text-editor', 'Ubuntu (GNOME desktop set)', 'org.gnome.TextEditor.desktop', 'gnome-text-editor', 'app', 60),
    ('bluetooth', 'blueman', 'gnome-control-center (Bluetooth panel)', 'Ubuntu (GNOME desktop set): GNOME Settings Bluetooth replaces blueman, whose tray applet would duplicate the GNOME Bluetooth menu', 'cmd:gnome-control-center bluetooth', '(^|/)gnome-control-center( |$)', 'app', 60),
    ('remote-desktop', 'vino', 'gnome-remote-desktop (Settings > System > Remote Desktop)', 'Ubuntu (GNOME desktop set): vino is X11-only and cannot share a Wayland session; GNOME Remote Desktop (RDP) is the Noble equivalent', 'cmd:gnome-control-center system', '(^|/)gnome-control-center( |$)', 'app', 60),
]
ROUTE_NOTES = [  # stock items without a launcher of their own, or deliberately not reproduced
    ('gstreamer1.0-libav, -plugins-bad, -plugins-ugly, -pulseaudio, -gtk3', 'Ubuntu debs (same codec set as stock); used by Totem/Rhythmbox; software decode', 'installed'),
    ('libreoffice-pdfimport, libreoffice-ogltrans, libreoffice-avmedia-backend-gstreamer', 'merged into libreoffice-draw / -impress / -core in LibreOffice 24.2', 'covered'),
    ('rhythmbox-plugin-zeitgeist', 'not installed: zeitgeist activity logging is unmaintained and has no user-visible function', 'not installed (recorded)'),
    ('ubuntu-web-launchers (Amazon web link)', 'removed from Ubuntu after 18.04; no equivalent', 'dropped (recorded)'),
    ('apport-gtk, ibus, im-config, network-manager-gnome, update-notifier', 'in the GNOME desktop set already', 'present'),
    ('unity, lightdm, unity-greeter (stock alternatives)', 'GNOME Shell + GDM is the desktop of the images', 'replaced'),
    ('LXDE session: lxde-core, openbox, lxpanel, pcmanfm, lxterminal, lxtask, lxappearance, lxrandr, lxinput, lxhotkey-gtk, lxsession-edit/-logout, lxmusic, gpicview, leafpad->mousepad, galculator', 'Noble debs exist (universe), but the session is X11-only and needs an Xorg server path (xserver-xorg-core, modesetting/glamor on NVIDIA GBM) that was not tested on Linux 7.2.8', 'not installed'),
    ('cuda-samples-10-2, vpi1-demos, libvisionworks-samples, libnvinfer-samples', 'NVIDIA SDK samples, not desktop apps; the SDK components (CUDA/TensorRT) cover them where they exist', 'outside this bundle'),
    ('docker.io, nvidia-docker2, nvidia-container-*', 'command-line container runtime, not a desktop app', 'outside this bundle'),
    ('python3-jetson-gpio', 'library, not a desktop app; the image has Jetson.GPIO', 'outside this bundle'),
]
DOCK = ['firefox.desktop', 'thunderbird.desktop', 'org.gnome.Nautilus.desktop', 'org.gnome.Rhythmbox3.desktop',
        'libreoffice-writer.desktop', 'org.gnome.Software.desktop', 'yelp.desktop']
STOCK_DOCK = {'source': 'ubuntu-settings 18.04.7 (stock JetPack 4.6 version), [org.gnome.shell] favorite-apps',
              'deb_sha256': '519f8278ebb8d8dcd8a2e977ee168390cca6342d4f285116dbdf57af3cc85b3a',
              'index': 'ports.ubuntu.com bionic-updates InRelease (gpgv Good, Ubuntu Archive 2012 key), main/binary-arm64',
              'favorite_apps': ['ubiquity.desktop', 'firefox.desktop', 'thunderbird.desktop', 'org.gnome.Nautilus.desktop',
                                'rhythmbox.desktop', 'libreoffice-writer.desktop', 'org.gnome.Software.desktop', 'yelp.desktop'],
              'mapping': {'ubiquity.desktop': 'dropped (live-installer only)', 'rhythmbox.desktop': 'org.gnome.Rhythmbox3.desktop'}}


def apps_tsv():
    """Table for the on-device test, from APP_TABLE; every desktop id must exist in the packages."""
    known = desktop_ids()
    missing = [r[4] for r in APP_TABLE if not r[4].startswith('cmd:') and r[4] not in known] + [d for d in DOCK if d not in known]
    if missing:
        raise SystemExit(f'desktop entries not found in the packages: {missing}')
    return ''.join('\t'.join([aid, did, pat, test, str(tmo)]) + '\n' for aid, _, _, _, did, pat, test, tmo in APP_TABLE)


# ---------------- fake sysfs for the power tools ----------------


# CPU and GPU frequencies in the form that Linux 7.2.8 shows them. Test data only; the tools read the real table on the board.
CPU_T72 = ('204000 306000 408000 510000 612000 714000 816000 918000 1020000 1122000 1224000 1326000 1428000 1479000 '
           '1555500')
GPU_T = ('76800000 153600000 230400000 307200000 384000000 460800000 537600000 614400000 691200000 768000000 '
         '844800000 921600000')


def fake_sysfs(root, cpu_table):
    """The /sys files of Linux 7.2.8 that the power tools use, as plain files."""
    root = Path(root)
    for i in range(4):
        cpu = root / f'sys/devices/system/cpu/cpu{i}'
        cpu.mkdir(parents=True, exist_ok=True)
        (cpu / 'online').write_text('1\n')
        os.symlink('../cpufreq/policy0', cpu / 'cpufreq')
        for state in range(2):
            (cpu / f'cpuidle/state{state}').mkdir(parents=True)
            (cpu / f'cpuidle/state{state}/disable').write_text('0\n')
    pol = root / 'sys/devices/system/cpu/cpufreq/policy0'
    pol.mkdir(parents=True, exist_ok=True)
    t = cpu_table.split()
    (pol / 'scaling_available_frequencies').write_text(cpu_table + ' \n')
    (pol / 'scaling_min_freq').write_text(t[0] + '\n')
    (pol / 'scaling_max_freq').write_text(t[-1] + '\n')
    (pol / 'scaling_cur_freq').write_text(t[0] + '\n')
    g = root / 'sys/devices/platform/57000000.gpu/devfreq/57000000.gpu'
    g.mkdir(parents=True, exist_ok=True)
    (root / 'sys/class/devfreq').mkdir(parents=True, exist_ok=True)
    os.symlink('../../devices/platform/57000000.gpu/devfreq/57000000.gpu', root / 'sys/class/devfreq/57000000.gpu')
    (g / 'cur_freq').write_text('76800000\n')
    (g / 'available_frequencies').write_text(GPU_T + '\n')
    (g / 'min_freq').write_text('76800000\n')
    (g / 'max_freq').write_text('921600000\n')
    (root / 'sys/devices/platform/57000000.gpu/power').mkdir(parents=True, exist_ok=True)
    (root / 'sys/devices/platform/57000000.gpu/power/control').write_text('auto\n')
    e = root / 'sys/kernel/debug/emc'
    e.mkdir(parents=True, exist_ok=True)
    (e / 'available_rates').write_text('204000000 1600000000\n')
    (e / 'min_rate').write_text('204000000\n')
    (e / 'max_rate').write_text('1600000000\n')
    (root / 'proc').mkdir(exist_ok=True)
    (root / 'proc/version').write_text('Linux version 7.2.8-jnr61 (host check fixture) #1 SMP PREEMPT\n')


def power_tool(root, tool, *args):
    """Run nvpmodel or jetson_clocks on the files of fake_sysfs(); the two variables are their test overrides."""
    env = dict(os.environ, SYSFS_PATH=str(Path(root) / 'sys'), NANO_REBORN_STATE_DIR=str(Path(root) / 'state'))
    return run([sys.executable, '-I', tool, *args], env=env)


# ---------------- graphics demos ----------------
GD_PATCH = EX / 'graphics_demos/0001-nvgldemo-xdg-shell-noble.patch'
GD_DEMOS = {'gears-basic': 'gears', 'gears-cube': 'gearscube', 'bubble': 'bubble', 'ctree': 'ctree',
            'eglstreamcube': 'eglstreamcube'}
GD_WINSYS = ('wayland', 'x11')
# arm64 runtime libraries the demos link against (same Noble versions as the GNOME lock / Full image)
GD_LINK_LIBS = {
    'glvnd/libegl1': ['libEGL.so.1'], 'glvnd/libgles2': ['libGLESv2.so.2'], 'glvnd/libglvnd0': ['libGLdispatch.so.0'],
    'x11/libx11-6': ['libX11.so.6'], 'x11/libxau6': ['libXau.so.6'], 'x11/libxcb1': ['libxcb.so.1'],
    'x11/libxdmcp6': ['libXdmcp.so.6'], 'x11/libbsd0': ['libbsd.so.0'], 'x11/libmd0': ['libmd.so.0'],
    'wayland/libwayland-client0': ['libwayland-client.so.0'], 'wayland/libffi8': ['libffi.so.8'],
    'media-window/libwayland-egl1': ['libwayland-egl.so.1'], 'media-window/libxkbcommon0': ['libxkbcommon.so.0'],
}
HOST_WAYLAND_SCANNER = '/usr/bin/wayland-scanner'


def gd_sysroot(work):
    """Headers from the build-only -dev debs + the arm64 runtime libraries -> work/sysroot."""
    sr = Path(work) / 'sysroot'
    lib = sr / 'usr/lib/aarch64-linux-gnu'
    lib.mkdir(parents=True)
    info = {'debs': {}, 'libs': {}}
    for pkg in BUILD_DEBS:
        deb, e = fetch_deb(pkg)
        subprocess.run(['dpkg-deb', '-x', str(deb), str(sr)], check=True)
        info['debs'][pkg] = {'version': e['version'], 'sha256': e['sha256']}
    for layer, sonames in GD_LINK_LIBS.items():
        d = RUNTIME_LAYERS / layer / 'usr/lib/aarch64-linux-gnu'
        for so in sonames:
            real = (d / so).resolve()
            shutil.copyfile(real, lib / so)
            info['libs'][so] = sha(lib / so)
            dev = lib / (so.split('.so')[0] + '.so')     # link-time name (-lEGL); -dev debs ship some
            if not dev.exists() and not dev.is_symlink():
                os.symlink(so, dev)
    return sr, info


def gd_makefile(src):
    """Link the xdg-shell protocol code into the Wayland build of nvgldemo. This is not in GD_PATCH: the makefile is under
    NVIDIA's own licence, not MIT like the sources, and a patch would hold lines of it."""
    mk = Path(src) / 'nvgldemo/Makefile'
    lines = mk.read_text().splitlines(keepends=True)
    at = [n for n, line in enumerate(lines) if 'wayland/nvgldemo_win_wayland.o' in line]
    if len(at) != 1:
        raise SystemExit('graphics demos: nvgldemo/Makefile does not name the Wayland object once')
    lines.insert(at[0] + 1, ' NVGLDEMO_OBJS += wayland/xdg-shell-protocol.o\n')
    mk.write_text(''.join(lines))


def gd_build(work, sysroot, textures=True):
    """Patch and cross-build the samples for each window system -> {winsys: {demo: path}}."""
    work = Path(work)
    src = work / 'graphics_demos'
    shutil.copytree(STOCK_X / 'graphics-demos/usr/src/nvidia/graphics_demos', src)
    shutil.rmtree(src / 'prebuilts')
    p = run(['patch', '-p1', '-d', src, '-i', GD_PATCH])
    if p['exit_code']:
        raise SystemExit('graphics demos patch: ' + p['stdout'] + p['stderr'])
    gd_makefile(src)
    if textures:      # the project's textures in place of the NVIDIA logo
        r = run([sys.executable, PUBLIC_ART / 'graphics_demos_textures.py', src])
        if r['exit_code']:
            raise SystemExit('graphics demos textures: ' + r['stderr'])
    xml = sysroot / 'usr/share/wayland-protocols/stable/xdg-shell/xdg-shell.xml'
    for mode, name in (('client-header', 'xdg-shell-client-protocol.h'), ('private-code', 'xdg-shell-protocol.c')):
        r = run([HOST_WAYLAND_SCANNER, mode, xml, src / 'nvgldemo' / name])
        if r['exit_code']:
            raise SystemExit(r['stderr'])
    cc = f'aarch64-linux-gnu-gcc --sysroot={TC} -ffile-prefix-map={src}=/usr/src/nvidia/graphics_demos'
    env = dict(os.environ, SOURCE_DATE_EPOCH='1730764800', LC_ALL='C')
    out, logs = {}, {}
    for ws in GD_WINSYS:
        out[ws] = {}
        for d, binname in GD_DEMOS.items():
            args = [WITH_ENV, 'make', '-C', src / d, f'NV_WINSYS={ws}', 'TOOLCHAIN_PREFIX=aarch64-linux-gnu-',
                    f'ROOTFS={sysroot}', f'TARGET_ROOTFS={sysroot}', f'CC={cc}', f'LD={cc}',
                    f'WAYLAND_INC={sysroot}/usr/include', f'XKBCOMMON_INC={sysroot}/usr/include',
                    f'X11_INC={sysroot}/usr/include', 'AR=aarch64-linux-gnu-ar', 'STRIP=aarch64-linux-gnu-strip']
            r = run(args, env=env, timeout=900)
            logs[f'{ws}/{binname}'] = {'exit_code': r['exit_code'],
                                       'warnings': len(re.findall(r'warning:', r['stderr'])),
                                       'tail': (r['stdout'] + r['stderr'])[-1500:] if r['exit_code'] else ''}
            b = src / d / ws / binname
            if r['exit_code'] or not b.exists():
                raise SystemExit(f'build {ws}/{binname} failed:\n' + r['stdout'][-3000:] + r['stderr'][-3000:])
            run([WITH_ENV, 'aarch64-linux-gnu-strip', '--strip-unneeded', b])
            out[ws][binname] = b
    return src, out, logs


def readelf_needed(path):
    return re.findall(r'NEEDED.*\[(.*)\]', run([WITH_ENV, 'aarch64-linux-gnu-readelf', '-dW', path])['stdout'])


# ---------------- jetson-io ----------------
JIO_PATCH = EX / 'jetson-io/0001-jetson-io-linux-7.2.8.patch'
JNR_DTBO = 'tegra210-p3450-0000-jnr-hdr40.dtbo'
UPSTREAM = PR / 'third_party/sources/upstream/linux-7.2.8'
PROOT = PR / '.local/bin/proot-5.4.1'
# optional: the board's device tree from a kernel build (scripts/build-release-kernel.sh). Without it the Jetson-IO check is
# left out and counts as passed.
KERNEL_DTB = os.environ.get('JNR_KERNEL_DTB')


R32_KSRC = PR / 'third_party/sources/nvidia-kernel-r32.7.6'
HDR40_DTS = R32_KSRC / 'hardware/nvidia/platform/t210/porg/kernel-dts/tegra210-p3448-0000-p3449-0000-a02-hdr40.dts'
M2KE_DTS = HDR40_DTS.with_name('tegra210-p3448-0000-p3449-0000-a02-m2ke.dts')
M2KE_DTBO = 'tegra210-p3450-0000-jnr-m2ke.dtbo'
ADDON_DTS = ROOT / 'kernel/dt/jetson-io'        # one overlay (.dtso) for each add-on board


def hdr40_from_source(out_dir, board=None, src=None):
    """The R32.7.6 40-pin header overlay (or the header overlay src beside it), compiled from its GPL-2.0 source
    -> (dtbo, {source file: sha256}). board is put in front of the overlay's own compatible names."""
    src = src or HDR40_DTS
    inc = [HDR40_DTS.parent, R32_KSRC / 'hardware/nvidia/soc/tegra/kernel-include',
           R32_KSRC / 'hardware/nvidia/soc/t210/kernel-include']
    pp, dtbo = Path(out_dir) / 'hdr40-src.pp', Path(out_dir) / 'hdr40-src.dtbo'
    r = run(['cpp', '-nostdinc', '-undef', '-x', 'assembler-with-cpp', '-D__DTS__']
            + [a for d in inc for a in ('-I', d)] + [src, '-o', pp])
    if r['exit_code']:
        raise SystemExit('hdr40 cpp: ' + r['stderr'])
    if board:
        text, n = re.subn(r'(^\s*compatible\s*=\s*)', r'\g<1>"%s", ' % board, pp.read_text(), flags=re.M)
        if n != 1:
            raise SystemExit('unexpected hdr40 compatible')
        pp.write_text(text)
    r = run([*DTC, '-@', '-q', '-I', 'dts', '-O', 'dtb', '-o', dtbo, pp])
    pp.unlink()
    if r['exit_code']:
        raise SystemExit('hdr40 dtc: ' + r['stderr'])
    deps = sorted({src, src.parent / ('tegra210-p3448-0000-p3449-0000-%s.dtsi' % src.stem.rsplit('-', 1)[1]),
                   inc[1] / 'dt-common/jetson/tegra210-p3448-0000-p3449-0000-a02.h',
                   inc[1] / 'dt-bindings/pinctrl/pinctrl-tegra.h'})
    return dtbo, {str(p.relative_to(R32_KSRC)): sha(p) for p in deps}


def flat_dts(dtb):
    text = run([*DTC, '-q', '-I', 'dtb', '-O', 'dts', dtb])['stdout']
    return text.replace('\\0', '", "')               # some dtc versions write a string list as one string with \\0


def hdr40_dts(src=None):
    """That overlay as one flat device-tree source -> (text, {source file: sha256})."""
    with tempfile.TemporaryDirectory() as td:
        dtbo, sources = hdr40_from_source(td, src=src)
        return flat_dts(dtbo), sources


def pinctrl_missing(dts):
    """Pin groups and functions of an overlay that the kernel's pinctrl-tegra210 tables do not have."""
    pins = re.findall(r'nvidia,pins = "([^"]+)"', dts)
    fns = re.findall(r'nvidia,function = "([^"]+)"', dts)
    tbl = (UPSTREAM / 'drivers/pinctrl/tegra/pinctrl-tegra210.c').read_text()
    ufn = set(re.findall(r'FUNCTION\((\w+)\)', tbl))
    ugr = {g.lower() for g in re.findall(r'PINGROUP\((\w+),', tbl)}
    return {'functions': sorted(set(fns)), 'pins_missing_upstream': sorted(set(pins) - ugr),
            'functions_missing_upstream': sorted(set(fns) - ufn)}


def build_hdr40_dtbo(out_dir, src=None, name=JNR_DTBO):
    """The header overlay (pin functions only) with the upstream board name nvidia,p3450-0000 added. Pin groups and
    functions are checked against the kernel's pinctrl-tegra210 tables."""
    dst = Path(out_dir) / name
    with tempfile.TemporaryDirectory() as td:
        dtbo, sources = hdr40_from_source(td, 'nvidia,p3450-0000', src)
        shutil.copyfile(dtbo, dst)
    os.chmod(dst, 0o644)
    dts = hdr40_dts(src)[0]
    return {'built_from_source': sources, 'sha256': sha(dst),
            'pin_nodes': len(re.findall(r'(?:hdr40|m2ke)-pin\d+[ab]? \{', dts)), **pinctrl_missing(dts)}


def addon_dtbo(stem):
    return f'tegra210-p3450-0000-jnr-{stem}.dtbo'


def build_addon_dtbos(out_dir):
    """The Jetson-IO add-on board overlays of kernel/dt/jetson-io -> {file name: facts}. Jetson-IO finds an overlay by
    its board name in /boot/*.dtbo and offers it under its overlay-name."""
    res = {}
    for src in sorted(ADDON_DTS.glob('*.dtso')):
        dst = Path(out_dir) / addon_dtbo(src.stem)
        with tempfile.TemporaryDirectory() as td:
            pp = Path(td) / 'src.pp'
            r = run(['cpp', '-nostdinc', '-undef', '-x', 'assembler-with-cpp', '-D__DTS__', '-I', ADDON_DTS,
                     '-I', UPSTREAM / 'include', src, '-o', pp])
            if r['exit_code']:
                raise SystemExit(f'{src.name} cpp: ' + r['stderr'])
            # -q: dtc checks the endpoint links inside the overlay alone, where the other half is not visible
            r = run([*DTC, '-@', '-q', '-I', 'dts', '-O', 'dtb', '-o', dst, pp])
            if r['exit_code']:
                raise SystemExit(f'{src.name} dtc: ' + r['stderr'])
        os.chmod(dst, 0o644)
        dts = flat_dts(dst)
        res[dst.name] = {'source': str(src.relative_to(ROOT)), 'sha256': sha(dst),
                         'overlay_name': re.search(r'overlay-name = "([^"]+)"', dts).group(1), **pinctrl_missing(dts)}
    return res


NVPM_CONF = 'etc/nvpmodel/nvpmodel_t210_jetson-nano-jnr.conf'
HEADER_PADS = PAYLOAD / 'usr/share/jetson-desktop/header-pads.tsv'


def tegra_gpio_offset(pad):
    """T210 tegra-gpio line of a pad name such as spi1_mosi_pc0 or pe6: port letters A..Z, AA..FF, 8 lines each."""
    m = re.search(r'(?:^|_)p([a-z]{1,2})([0-7])$', pad)
    port = m.group(1)
    idx = ord(port[0]) - ord('a') if len(port) == 1 else 26 + ord(port[0]) - ord('a')
    return idx * 8 + int(m.group(2))


def header_pads_table():
    """The pads of the 40-pin header and of the M.2 Key E slot (pin written as m2ke-N) in the overlay sources with
    their GPIO lines, checked against the kernel's pin numbers. Only M.2 pads that have a selectable function count."""
    rows = [(0, int(a), b) for a, b in re.findall(r'hdr40-pin(\d+) \{\s*nvidia,pins = "([^"]+)";', hdr40_dts()[0])]
    rows += [(1, int(a), b) for a, b in {
        x for x in re.findall(r'm2ke-pin(\d+)[ab] \{\s*nvidia,pins = "([^"]+)";', hdr40_dts(M2KE_DTS)[0])}]
    up = dict(re.findall(r'#define TEGRA_PIN_(\w+)\s+_GPIO\((\d+)\)', (UPSTREAM / 'drivers/pinctrl/tegra/pinctrl-tegra210.c').read_text()))
    out, mism = [], []
    for slot, pin, pad in sorted(rows):
        off = tegra_gpio_offset(pad)
        if int(up.get(pad.upper(), -1)) != off:
            mism.append(pad)
        out.append(f'{"m2ke-" if slot else ""}{pin}\t{pad}\t{off}\n')
    head = ('# Nano Reborn: 40-pin header and M.2 Key E pads (Jetson-IO definitions) and their tegra-gpio line offsets\n'
            '# (gpiochip "tegra-gpio", gpiochip1 on 7.2.8; gpiochip0 is the max77620 PMIC).  pin<TAB>pad<TAB>offset\n')
    return head + ''.join(out), mism


def header_sfio_sim(script, pads, work):
    """Run the header-sfio helper on this computer with a fake debugfs/sysfs.  export/unexport are FIFOs served by a thread
    that, like gpio-tegra's free(), clears the pad's CNF bit in the fake tegra_gpio file on unexport.  Fixture:
    SPI1 (pins 19/21/23/24) muxed spi1 and in GPIO mode; pin 26 muxed spi1 but already SFIO; pin 12 muxed i2s4b
    with its GPIO claimed; pin 7 rsvd; pin 32 pwm0 already sysfs-exported; M.2 pin 12 muxed i2s3 and in GPIO mode;
    everything else has no mux record.  Two SPI devices: spi0.0 has no driver and must be probed again, spi1.0 has."""
    import threading
    w = Path(work) / 'sfio'
    dbg, gp = w / 'debug', w / 'gpio'
    (dbg / 'pinctrl/700008d4.pinmux').mkdir(parents=True)
    (gp / 'gpiochip0').mkdir(parents=True)
    (gp / 'gpiochip1').mkdir()
    (gp / 'gpiochip0/label').write_text('max77620-gpio\n'); (gp / 'gpiochip0/base').write_text('504\n')
    (gp / 'gpiochip0/ngpio').write_text('8\n')
    (gp / 'gpiochip1/label').write_text('tegra-gpio\n'); (gp / 'gpiochip1/base').write_text('0\n')
    (gp / 'gpiochip1/ngpio').write_text('256\n')
    rows = {int(l.split('\t')[2]): (l.split('\t')[0], l.split('\t')[1]) for l in pads.read_text().splitlines()
            if l and not l.startswith('#')}
    fx = {16: ('spi1', False), 17: ('spi1', False), 18: ('spi1', False), 19: ('spi1', False), 20: ('spi1', False),
          79: ('i2s4b', True), 216: ('rsvd1', False), 168: ('pwm0', False), 33: ('i2s3', False)}
    gpio_mode = {16, 17, 18, 19, 33, 79, 216, 168}
    spi = w / 'spi'
    (spi / 'devices/spi0.0').mkdir(parents=True)
    (spi / 'devices/spi1.0/driver').mkdir(parents=True)
    (spi / 'drivers_probe').write_text('')
    lines = []
    for off, (pin, pad) in sorted(rows.items()):
        name = pad.upper().rsplit('_', 1)
        nm = (name[0] + ' ' + name[1]) if len(name) == 2 else pad.upper()
        if off in fx:
            fn, claimed = fx[off]
            lines.append(f'pin {off} ({nm}): 700008d4.pinmux {"6000d000.gpio:" + str(off) if claimed else "(GPIO UNCLAIMED)"}'
                         f' (HOG) function {fn} group {pad}\n')
        else:
            lines.append(f'pin {off} ({nm}): (MUX UNCLAIMED) (GPIO UNCLAIMED)\n')
    (dbg / 'pinctrl/700008d4.pinmux/pinmux-pins').write_text(''.join(lines))
    cnf = {}
    for off in gpio_mode:
        k = (off // 32, (off // 8) % 4)
        cnf[k] = cnf.get(k, 0) | (1 << (off % 8))

    def write_tg():   # atomic (rename): the helper may read the file while the FIFO thread updates it
        (dbg / 'tegra_gpio.new').write_text(''.join(f'{b}:{p} {cnf.get((b, p), 0):02x} 00 00 00 00 00 000000\n'
                                                     for b in range(8) for p in range(4)))
        os.replace(dbg / 'tegra_gpio.new', dbg / 'tegra_gpio')
    write_tg()
    (gp / 'gpio168').mkdir()
    os.mkfifo(gp / 'export')
    os.mkfifo(gp / 'unexport')
    log = {'export': [], 'unexport': []}
    stop = threading.Event()

    def serve(name):   # until the 'stop' token: queued writes are always drained
        # one descriptor, open for reading and writing: no write falls between a close and the next open
        with os.fdopen(os.open(gp / name, os.O_RDWR), 'rb', buffering=0) as f:
            for line in iter(f.readline, b''):
                v = line.decode().strip()
                if v == 'stop':
                    return
                log[name].append(int(v))
                if name == 'unexport':
                    o = int(v)
                    k = (o // 32, (o // 8) % 4)
                    cnf[k] = cnf.get(k, 0) & ~(1 << (o % 8))
                    write_tg()
    ts = [threading.Thread(target=serve, args=(n,), daemon=True) for n in ('export', 'unexport')]
    for t in ts:
        t.start()
    r = subprocess.run(['sh', script], env={'PATH': '/usr/bin:/bin', 'JNR_SFIO_DEBUGFS': str(dbg),
                                            'JNR_SFIO_SYSFS_GPIO': str(gp), 'JNR_SFIO_PADS': str(pads),
                                            'JNR_SFIO_SYSFS_SPI': str(spi)},
                       capture_output=True, text=True, timeout=60)
    stop.set()
    for n in ('export', 'unexport'):
        with open(gp / n, 'w') as f:
            f.write('stop\n')
    for t in ts:
        t.join(5)
    out = r.stdout
    ok = (r.returncode == 0 and sorted(log['export']) == [16, 17, 18, 19, 33] == sorted(log['unexport']) and
          (spi / 'drivers_probe').read_text() == 'spi0.0\n' and
          'touched=5 already_sfio=1 skipped_in_use=2 ' in out and 'pin 12 dap4_sclk_pj7 (line 79): GPIO claimed' in out and
          'gpio168 is exported by someone, skipped' in out and 'aud_mclk_pbb0 (line 216): function rsvd1: no special function' in out)
    return {'class': 'build host: fake debugfs/sysfs (FIFO export/unexport emulating gpio-tegra free -> CNF=0)',
            'exit_code': r.returncode, 'exported': log['export'], 'unexported': log['unexport'],
            'log': out[-2500:], 'stderr': r.stderr[-500:], 'pass': ok}

def fake_pinctrl(dbg):
    """Upstream pinctrl-tegra debugfs files built from the 7.2.8 pinctrl-tegra210 tables.  Fixture state: every
    group muxed to its function 3 (mostly rsvdN, i.e. no special function), tristate=0, enable-input=1, so
    every header function Jetson-IO enables is a change."""
    tbl = (UPSTREAM / 'drivers/pinctrl/tegra/pinctrl-tegra210.c').read_text()
    funcs = re.findall(r'^\tFUNCTION\((\w+)\),', tbl, re.M)
    groups = re.findall(r'^\tPINGROUP\((\w+),\s*(\w+),\s*(\w+),\s*(\w+),\s*(\w+),', tbl, re.M)
    d = Path(dbg) / 'pinctrl/700008d4.pinmux'
    d.mkdir(parents=True)
    cg = []
    for i, (g, *f) in enumerate(groups):
        cg.append(f'{i} ({g.lower()}): \n\tpull=0\n\ttristate=0\n\tenable-input=1\n\tfunction={f[3].lower()}\n')
    (d / 'pinconf-groups').write_text('Pin config settings per pin group\nFormat: group (name): configs\n' + ''.join(cg))
    fl = []
    for i, fn in enumerate(funcs):
        gs = [g.lower() for g, *f in groups if fn.upper() in f]
        fl.append(f'function {i}: {fn}, groups = [ {" ".join(gs)} ]\n')
    (d / 'pinmux-functions').write_text(''.join(fl))
    return len(groups), len(funcs)


def header_functions(dts):
    """nvidia,function values inside the merged exp-header-pinmux node only."""
    lines = dts.splitlines()
    for i, l in enumerate(lines):
        if l.strip().endswith('exp-header-pinmux {'):
            ind = l[:len(l) - len(l.lstrip())]
            fns = []
            for x in lines[i + 1:]:
                if x == ind + '};':
                    break
                m = re.search(r'nvidia,function = "([^"]+)"', x)
                if m:
                    fns.append(m.group(1))
            return sorted(set(fns))
    return []


# overlay-name of each add-on board -> (the driver name its overlay adds, the header functions it selects)
ADDONS = {'Adafruit SPH0645LM4H': (None, {'i2s4b'}), 'Adafruit UDA1334A': (None, {'i2s4b'}),
          'FE-PI Audio V1 and Z V2': ('fsl,sgtl5000', {'i2s4b'}),
          'MCP251x CAN Controller': ('microchip,mcp2515', {'spi1', 'spi2'}),
          'ReSpeaker 4 Mic Array': ('x-powers,ac108', {'i2s4b'}),
          'ReSpeaker 4 Mic Linear Array': ('x-powers,ac108', {'i2s4b'})}


def jetson_io_test(jio_dir, dtbo, work):
    """The patched Jetson-IO (host python3) under proot with fake /boot, devicetree and debugfs;
    dtc/fdtget/fdtput/fdtoverlay are the arm64 Noble device-tree-compiler binaries under qemu-aarch64."""
    if not KERNEL_DTB:
        return {'result': 'NOT_RUN', 'reason': 'JNR_KERNEL_DTB is not set', 'pass': True}
    work = Path(work)
    work.mkdir(parents=True, exist_ok=True)
    res = {'class': 'QEMU: Jetson-IO python on the host under proot (fake /boot, /sys/firmware/devicetree/base, '
                    'debugfs pinctrl from the upstream tables); arm64 Noble dtc/fdt* under qemu-aarch64; no Nano'}
    # arm64 dtc tools
    tr = work / 'dtcroot'
    for pkg in ('device-tree-compiler', 'libfdt1', 'libyaml-0-2'):
        deb, e = fetch_deb(pkg)
        subprocess.run(['dpkg-deb', '-x', str(deb), str(tr)], check=True)
        res.setdefault('debs', {})[pkg] = e['version']
    for so in ('libc.so.6', 'ld-linux-aarch64.so.1'):
        shutil.copyfile(BASE_ROOTFS / 'usr/lib/aarch64-linux-gnu' / so, tr / 'usr/lib/aarch64-linux-gnu' / so)
    (tr / 'lib').mkdir(exist_ok=True)
    if not (tr / 'lib/ld-linux-aarch64.so.1').exists():
        os.symlink('../usr/lib/aarch64-linux-gnu/ld-linux-aarch64.so.1', tr / 'lib/ld-linux-aarch64.so.1')
    wb = work / 'bin'
    wb.mkdir()
    for t in ('dtc', 'fdtget', 'fdtput', 'fdtoverlay'):
        (wb / t).write_text(f'#!/bin/sh\nexec {QEMU} -L {tr} {tr}/usr/bin/{t} "$@"\n')
        os.chmod(wb / t, 0o755)
    (wb / 'lsblk').write_text('#!/bin/sh\nexit 0\n')     # no partition labelled APP
    os.chmod(wb / 'lsblk', 0o755)
    # fake boot
    boot = work / 'boot'
    (boot / 'extlinux').mkdir(parents=True)
    (boot / 'nano-reborn/v61-jnr61').mkdir(parents=True)
    shutil.copyfile(KERNEL_DTB, boot / 'nano-reborn/v61-jnr61/tegra210-p3450-0000-nvgpu.dtb')
    ext = ('TIMEOUT 30\nDEFAULT jnr-v61\n\nMENU TITLE L4T boot options\n\n'
           'LABEL jnr-v61\n      MENU LABEL Nano Reborn 7.2.8-jnr61\n'
           '      LINUX /boot/nano-reborn/v61-jnr61/Image\n'
           '      FDT /boot/nano-reborn/v61-jnr61/tegra210-p3450-0000-nvgpu.dtb\n'
           '      INITRD /boot/nano-reborn/v61-jnr61/initrd\n'
           '      APPEND console=ttyS0,115200n8 root=PARTUUID=00000000-0000-0000-0000-000000000001 rw rootwait\n\n'
           'LABEL jnr-v58\n      MENU LABEL fallback\n      LINUX /boot/nano-reborn/v58-jnr58/Image\n'
           '      FDT /boot/nano-reborn/v58-jnr58/tegra210-p3450-0000-nvgpu.dtb\n'
           '      APPEND console=ttyS0,115200n8 root=PARTUUID=00000000-0000-0000-0000-000000000001 rw rootwait\n')
    (boot / 'extlinux/extlinux.conf').write_text(ext)
    for f in sorted(Path(dtbo).parent.glob('tegra210-p3450-0000-jnr-*.dtbo')):
        shutil.copyfile(f, boot / f.name)
    # fake live device tree (the running kernel's DT = the v61 DTB)
    dtb = boot / 'nano-reborn/v61-jnr61/tegra210-p3450-0000-nvgpu.dtb'
    base = work / 'dtbase'
    (base / '__symbols__').mkdir(parents=True)
    for prop in ('compatible', 'model'):
        v = run([wb / 'fdtget', dtb, '/', prop])['stdout'].strip()
        vals = v.split(' ') if prop == 'compatible' else [v]
        (base / prop).write_bytes(b''.join(x.encode() + b'\0' for x in vals))
    (base / '__symbols__/pinmux').write_bytes(
        run([wb / 'fdtget', dtb, '/__symbols__', 'pinmux'])['stdout'].strip().encode() + b'\0')
    dbg = work / 'debug'
    res['fake_pinctrl_groups_functions'] = fake_pinctrl(dbg)
    cwd = work / 'cwd'
    cwd.mkdir()

    def jio(*args):
        cmd = [WITH_ENV, PROOT, '-b', f'{boot}:/boot', '-b', f'{base}:/sys/firmware/devicetree/base',
               '-b', f'{dbg}:/sys/kernel/debug', '-w', cwd, 'env', f'PATH={wb}:/usr/bin:/bin',
               'python3', '-E', '-s', *[str(a) for a in args]]
        r = run(cmd, timeout=900)
        return {'argv': [str(a) for a in args[1:]], 'exit_code': r['exit_code'],
                'stdout': r['stdout'][-4000:], 'stderr': r['stderr'][-4000:]}
    res['list_all'] = jio(jio_dir / 'config-by-function.py', '-l', 'all')
    res['list_hw'] = jio(jio_dir / 'config-by-hardware.py', '-l')
    res['configure'] = jio(jio_dir / 'config-by-function.py', '-o', 'dtb', '1=pwm0 spi1')
    conf = (boot / 'extlinux/extlinux.conf').read_text()
    res['extlinux_after'] = conf
    bk = boot / 'extlinux/extlinux.conf.jetson-io-backup'
    res['backup_kept'] = bk.exists() and bk.read_text() == ext
    out_dtb = boot / 'tegra210-p3450-0000-nvgpu-user-custom.dtb'
    res['custom_dtb_exists'] = out_dtb.exists()
    chk = {}
    if out_dtb.exists():
        dts = run([wb / 'dtc', '-q', '-I', 'dtb', '-O', 'dts', out_dtb])['stdout']
        chk['pinmux_has_pinctrl0'] = re.search(r'pinmux@700008d4 \{\n(\t\t[^\n]*\n)*?\t\tpinctrl-0 = <', dts) is not None
        chk['functions_in_dtb'] = header_functions(dts)
        chk['pin_label_props_removed'] = 'nvidia,pin-label' not in dts and 'nvidia,pin-group' not in dts
        chk['base_dtb_unchanged'] = sha(dtb) == sha(KERNEL_DTB)
    res['custom_dtb'] = chk
    labels = re.findall(r'^LABEL (\S+)', conf, re.M)
    default = re.search(r'^DEFAULT (\S+)', conf, re.M)
    jent = conf[conf.index('LABEL JetsonIO'):] if 'LABEL JetsonIO' in conf else ''
    res['extlinux'] = {'labels': labels, 'default': default.group(1) if default else None,
                       'jetsonio_linux_from_default': 'LINUX /boot/nano-reborn/v61-jnr61/Image' in jent,
                       'jetsonio_initrd_from_default': 'INITRD /boot/nano-reborn/v61-jnr61/initrd' in jent,
                       'jetsonio_fdt': re.findall(r'FDT (\S+)', jent),
                       'previous_entries_kept': all(l in labels for l in ('jnr-v61', 'jnr-v58'))}
    # second run: base DTB must again come from the original DEFAULT entry (backup), not the merged one
    res['second_run'] = jio(jio_dir / 'config-by-function.py', '-o', 'dtb', '1=pwm2')
    conf2 = (boot / 'extlinux/extlinux.conf').read_text()
    res['second_run_single_jetsonio_entry'] = conf2.count('LABEL JetsonIO') == 1
    dts2 = run([wb / 'dtc', '-q', '-I', 'dtb', '-O', 'dts', out_dtb])['stdout'] if out_dtb.exists() else ''
    res['second_run_functions'] = header_functions(dts2)
    # every add-on board: offered by name, merged, and nothing of the board before it left
    res['addons'] = {}
    for name, (codec, fns) in ADDONS.items():
        r = jio(jio_dir / 'config-by-hardware.py', '-n', f'1={name}')
        d = run([wb / 'dtc', '-q', '-I', 'dtb', '-O', 'dts', out_dtb])['stdout'] if r['exit_code'] == 0 else ''
        found = {c for c, _ in ADDONS.values() if c and f'"{c}"' in d}
        res['addons'][name] = {'exit_code': r['exit_code'], 'listed': name in res['list_hw']['stdout'],
                               'drivers': sorted(found), 'functions': header_functions(d), 'stderr': r['stderr'][-500:],
                               'pass': r['exit_code'] == 0 and name in res['list_hw']['stdout'] and
                               found == ({codec} if codec else set()) and set(header_functions(d)) == fns}
    n = re.search(r'Header (\d+): Jetson M.2 Key E Slot', res['list_all']['stdout'])
    res['m2ke'] = jio(jio_dir / 'config-by-function.py', '-o', 'dtb', f'{n.group(1) if n else 0}=i2s3')
    d = run([wb / 'dtc', '-q', '-I', 'dtb', '-O', 'dts', out_dtb])['stdout'] if out_dtb.exists() else ''
    res['m2ke_functions'] = header_functions(d)
    res['pass'] = (res['list_all']['exit_code'] == 0 and res['configure']['exit_code'] == 0 and
                   res['custom_dtb_exists'] and chk.get('pinmux_has_pinctrl0') and chk.get('base_dtb_unchanged') and
                   {'pwm0', 'spi1'} <= set(chk.get('functions_in_dtb', [])) and res['backup_kept'] and
                   res['extlinux']['default'] == 'JetsonIO' and res['extlinux']['jetsonio_linux_from_default'] and
                   res['extlinux']['previous_entries_kept'] and res['second_run']['exit_code'] == 0 and
                   res['second_run_single_jetsonio_entry'] and 'pwm2' in res['second_run_functions'] and
                   'spi1' not in res['second_run_functions'] and all(a['pass'] for a in res['addons'].values()) and
                   res['m2ke']['exit_code'] == 0 and res['m2ke_functions'] == ['i2s3'])
    return res


# ---------------- H.264 test vector (host generated, I_PCM) ----------------
class BitWriter:
    def __init__(self):
        self.bits = []

    def u(self, n, v):
        self.bits += [(v >> (n - 1 - i)) & 1 for i in range(n)]

    def ue(self, v):
        v += 1
        n = v.bit_length()
        self.bits += [0] * (n - 1)
        self.u(n, v)

    def se(self, v):
        self.ue(2 * v - 1 if v > 0 else -2 * v)

    def align0(self):
        while len(self.bits) % 8:
            self.bits.append(0)

    def trailing(self):
        self.bits.append(1)
        self.align0()

    def bytes(self):
        assert len(self.bits) % 8 == 0
        return bytes(int(''.join(map(str, self.bits[i:i + 8])), 2) for i in range(0, len(self.bits), 8))


def nal(nal_byte, rbsp):
    out = bytearray(b'\x00\x00\x00\x01' + bytes([nal_byte]))
    zeros = 0
    for b in rbsp:
        if zeros >= 2 and b <= 3:
            out.append(3)
            zeros = 0
        out.append(b)
        zeros = zeros + 1 if b == 0 else 0
    return bytes(out)


def h264_ipcm(width=192, height=128, frames=45, fps=30):
    """Baseline H.264 elementary stream, every frame an IDR of I_PCM macroblocks (lossless raw samples, no
    prediction or entropy-coded residual), with a moving pattern; samples kept in 16..235."""
    mbw, mbh = width // 16, height // 16
    sps = BitWriter()
    sps.u(8, 66); sps.u(8, 0xC0); sps.u(8, 30)      # Baseline, constraint_set0/1, level 3.0
    sps.ue(0); sps.ue(0); sps.ue(2); sps.ue(1); sps.u(1, 0)
    sps.ue(mbw - 1); sps.ue(mbh - 1)
    sps.u(1, 1); sps.u(1, 1); sps.u(1, 0)          # frame_mbs_only, direct_8x8, no cropping
    sps.u(1, 1)                                      # VUI: timing only
    for _ in range(4):
        sps.u(1, 0)                                  # aspect, overscan, video_signal, chroma_loc
    sps.u(1, 1); sps.u(32, 1); sps.u(32, 2 * fps); sps.u(1, 1)
    sps.u(1, 0); sps.u(1, 0); sps.u(1, 0); sps.u(1, 0)
    sps.trailing()
    pps = BitWriter()
    pps.ue(0); pps.ue(0); pps.u(1, 0); pps.u(1, 0); pps.ue(0); pps.ue(0); pps.ue(0)
    pps.u(1, 0); pps.u(2, 0); pps.se(0); pps.se(0); pps.se(0)
    pps.u(1, 1); pps.u(1, 0); pps.u(1, 0)
    pps.trailing()
    out = [nal(0x67, sps.bytes()), nal(0x68, pps.bytes())]
    for t in range(frames):
        s = BitWriter()
        s.ue(0); s.ue(7); s.ue(0); s.u(4, 0); s.ue(t % 2)       # IDR I slice, frame_num 0, idr_pic_id
        s.u(1, 0); s.u(1, 0)                                      # dec_ref_pic_marking
        s.se(0); s.ue(1)                                          # qp delta, deblocking off
        for my in range(mbh):
            for mx in range(mbw):
                s.ue(25)                                          # mb_type I_PCM
                s.align0()
                for y in range(16):
                    for x in range(16):
                        X, Y = mx * 16 + x, my * 16 + y
                        inbox = abs(X - (t * 4) % width) < 24 and abs(Y - height // 2) < 24
                        s.u(8, 235 if inbox else 16 + ((X + Y + 3 * t) % 200))
                for c in (0, 1):
                    for y in range(8):
                        for x in range(8):
                            s.u(8, 16 + ((mx * 8 + x) * (2 + c) + (my * 8 + y) + 5 * t) % 220)
        s.trailing()
        out.append(nal(0x65, s.bytes()))
    return b''.join(out)


def h264_ipcm_selfcheck(data, width=192, height=128):
    """Independent parse of the generated stream: start codes, NAL types, frame count, sizes."""
    parts = [p for p in data.split(b'\x00\x00\x00\x01') if p]
    types = [p[0] & 0x1f for p in parts]
    mbs = (width // 16) * (height // 16)
    raw = [len(p.replace(b'\x00\x00\x03', b'\x00\x00')) for p in parts[2:]]
    return {'nal_types_head': types[:3], 'idr_frames': types.count(5), 'sps': types.count(7), 'pps': types.count(8),
            'min_slice_bytes': min(raw), 'expected_min_pcm_bytes': mbs * 384,
            'pass': types[:2] == [7, 8] and all(t == 5 for t in types[2:]) and min(raw) > mbs * 384}


X264_SRC = EX / 'testclip/jd_x264clip.c'
CLIP_NAME = 'jd-x264-320x240-8s.mp4'
CLIP_FRAMES, CLIP_FPS, CLIP_W, CLIP_H = 240, 30, 320, 240


def x264_records(work):
    """Cross-build testclip/jd_x264clip.c against Noble libx264 (libx264-dev headers, libx264-164 runtime, both
    from the signed index; libx264-164 is the version in the lock) and run it under qemu-aarch64 -> records."""
    work = Path(work) / 'x264clip'
    sr = work / 'sysroot'
    sr.mkdir(parents=True)
    info = {'debs': {}}
    for pkg in ('libx264-dev', 'libx264-164'):
        deb, e = fetch_deb(pkg)
        subprocess.run(['dpkg-deb', '-x', str(deb), str(sr)], check=True)
        info['debs'][pkg] = {'version': e['version'], 'sha256': e['sha256']}
    lib = sr / 'usr/lib/aarch64-linux-gnu'
    exe = work / 'jd_x264clip'
    r = run([WITH_ENV, 'aarch64-linux-gnu-gcc', f'--sysroot={TC}', '-O2', '-Wall', '-Wextra', '-Werror',
             f'-I{sr}/usr/include', '-o', exe, X264_SRC, f'-L{lib}', '-l:libx264.so.164'])
    if r['exit_code']:
        raise SystemExit('jd_x264clip build: ' + r['stderr'][-2000:])
    q = subprocess.run(['env', '-i', 'PATH=/usr/bin:/bin', QEMU, '-L', BASE_ROOTFS, '-E', f'LD_LIBRARY_PATH={lib}',
                        exe, str(CLIP_FRAMES)], capture_output=True, timeout=900)
    if q.returncode:
        raise SystemExit(f'jd_x264clip run rc={q.returncode}: {q.stderr[-500:]!r}')
    data, recs, i = q.stdout, [], 0
    while i < len(data):
        n = int.from_bytes(data[i:i + 4], 'big')
        recs.append((bool(data[i + 4]), data[i + 5:i + 5 + n]))
        i += 5 + n
    info['records'] = len(recs)
    info['source_sha256'] = sha(X264_SRC)
    return recs, info


def annexb_nals(b):
    out = []
    starts = [m.start() for m in re.finditer(b'\x00\x00\x01', b)]
    for k, st in enumerate(starts):
        end = starts[k + 1] if k + 1 < len(starts) else len(b)
        nal_ = b[st + 3:end]
        if k + 1 < len(starts) and nal_.endswith(b'\x00'):
            nal_ = nal_[:-1]                       # the leading zero of the next 4-byte start code
        out.append(nal_)
    return out


def _box(t, *parts):
    body = b''.join(parts)
    return (8 + len(body)).to_bytes(4, 'big') + t + body


def _full(t, ver, flags, *parts):
    return _box(t, bytes([ver]) + flags.to_bytes(3, 'big'), *parts)


def mp4_mux(recs, width, height, fps):
    """Minimal, deterministic ISO BMFF (moov before mdat): one avc1 track, constant frame duration, every sample
    with a decode/presentation time (no B-frames, so no ctts), sync-sample table, zero creation times."""
    import struct
    sps = pps = None
    samples, keys = [], []
    for n, (key, frame) in enumerate(recs):
        out = []
        for u in annexb_nals(frame):
            t = u[0] & 0x1f
            if t == 7:
                sps = sps or u
            elif t == 8:
                pps = pps or u
            elif t == 9:
                continue                                   # access unit delimiters are not stored in MP4
            else:
                out.append(len(u).to_bytes(4, 'big') + u)
        samples.append(b''.join(out))
        if key:
            keys.append(n + 1)
    if not sps or not pps:
        raise SystemExit('mp4_mux: no SPS/PPS')
    count = len(samples)
    dur_ms = count * 1000 // fps
    matrix = struct.pack('>9I', 0x10000, 0, 0, 0, 0x10000, 0, 0, 0, 0x40000000)
    avcc = _box(b'avcC', bytes([1, sps[1], sps[2], sps[3], 0xFF, 0xE1]), len(sps).to_bytes(2, 'big'), sps,
                b'\x01', len(pps).to_bytes(2, 'big'), pps)
    avc1 = _box(b'avc1', b'\x00' * 6, struct.pack('>H', 1), b'\x00' * 16, struct.pack('>HH', width, height),
                struct.pack('>III', 0x480000, 0x480000, 0), struct.pack('>H', 1), bytes([7]) + b'jnr-x264'.ljust(31, b'\x00'),
                struct.pack('>Hh', 0x18, -1), avcc)

    def moov(chunk_offset):
        stbl = _box(b'stbl',
                    _full(b'stsd', 0, 0, struct.pack('>I', 1), avc1),
                    _full(b'stts', 0, 0, struct.pack('>III', 1, count, 1)),
                    _full(b'stss', 0, 0, struct.pack('>I', len(keys)), b''.join(struct.pack('>I', k) for k in keys)),
                    _full(b'stsc', 0, 0, struct.pack('>IIII', 1, 1, count, 1)),
                    _full(b'stsz', 0, 0, struct.pack('>II', 0, count), b''.join(struct.pack('>I', len(x)) for x in samples)),
                    _full(b'stco', 0, 0, struct.pack('>II', 1, chunk_offset)))
        minf = _box(b'minf', _full(b'vmhd', 0, 1, b'\x00' * 8),
                    _box(b'dinf', _full(b'dref', 0, 0, struct.pack('>I', 1), _full(b'url ', 0, 1))), stbl)
        mdia = _box(b'mdia', _full(b'mdhd', 0, 0, struct.pack('>IIIIHH', 0, 0, fps, count, 0x55C4, 0)),
                    _full(b'hdlr', 0, 0, b'\x00' * 4, b'vide', b'\x00' * 12, b'VideoHandler\x00'), minf)
        tkhd = _full(b'tkhd', 0, 3, struct.pack('>IIIII', 0, 0, 1, 0, dur_ms), b'\x00' * 8,
                     struct.pack('>hhHH', 0, 0, 0, 0), matrix, struct.pack('>II', width << 16, height << 16))
        mvhd = _full(b'mvhd', 0, 0, struct.pack('>IIII', 0, 0, 1000, dur_ms), struct.pack('>IH', 0x10000, 0x100),
                     b'\x00' * 10, matrix, b'\x00' * 24, struct.pack('>I', 2))
        return _box(b'moov', mvhd, _box(b'trak', tkhd, mdia))

    ftyp = _box(b'ftyp', b'isom', struct.pack('>I', 0x200), b'isomiso2avc1mp41')
    head = len(ftyp) + len(moov(0)) + 8
    mdat = _box(b'mdat', *samples)
    return ftyp + moov(head) + mdat


def mp4_selfcheck(data):
    """Independent walk of the boxes written by mp4_mux: sizes nest, sample table matches mdat, the first sample
    is an IDR, every sample is length-prefixed NAL units, timing gives the expected duration."""
    import struct

    def boxes(b, off, end):
        while off < end:
            size, t = struct.unpack('>I4s', b[off:off + 8])
            if size < 8 or off + size > end:
                raise ValueError(f'bad box {t} at {off}')
            yield t, off + 8, off + size
            off += size
    try:
        top = {t: (a, e) for t, a, e in boxes(data, 0, len(data))}
        path = {}

        def walk(a, e, prefix):
            for t, x, y in boxes(data, a, e):
                k = prefix + t.decode()
                path[k] = (x, y)
                if t in (b'moov', b'trak', b'mdia', b'minf', b'stbl'):
                    walk(x, y, k + '/')
        walk(*top[b'moov'], 'moov/')
        st = 'moov/trak/mdia/minf/stbl/'
        x, _ = path[st + 'stsz']
        _, _, n = struct.unpack('>III', data[x:x + 12])
        sizes = struct.unpack(f'>{n}I', data[x + 12:x + 12 + 4 * n])
        x, _ = path[st + 'stco']
        off = struct.unpack('>I', data[x + 8:x + 12])[0]
        ma, me = top[b'mdat']
        x, _ = path[st + 'stts']
        _, entries, cnt, delta = struct.unpack('>IIII', data[x:x + 16])
        x, _ = path['moov/trak/mdia/mdhd']
        timescale, duration = struct.unpack('>II', data[x + 12:x + 20])
        x, _ = path[st + 'stss']
        nkeys = struct.unpack('>I', data[x + 4:x + 8])[0]
        first_keys = struct.unpack(f'>{min(nkeys, 3)}I', data[x + 8:x + 8 + 4 * min(nkeys, 3)])
        nal_ok, first_types, p = True, [], off
        for i, sz in enumerate(sizes):
            q = p
            while q < p + sz:
                ln = int.from_bytes(data[q:q + 4], 'big')
                if i == 0:
                    first_types.append(data[q + 4] & 0x1f)
                q += 4 + ln
            nal_ok = nal_ok and q == p + sz
            p += sz
        res = {'ftyp': data[8:12].decode(), 'samples': n, 'mdat_matches_stsz': off == ma and sum(sizes) == me - ma,
               'stts': [entries, cnt, delta], 'timescale': timescale, 'duration_s': duration / timescale,
               'sync_samples': nkeys, 'first_sync': list(first_keys), 'first_sample_nal_types': first_types,
               'length_prefixed_nals': nal_ok, 'moov_before_mdat': top[b'moov'][0] < ma}
        res['pass'] = (res['mdat_matches_stsz'] and nal_ok and entries == 1 and cnt == n and 5 in first_types
                       and first_keys[:1] == (1,) and res['moov_before_mdat'] and abs(res['duration_s'] - n / timescale) < 1e-9)
        return res
    except (KeyError, ValueError, struct.error) as e:
        return {'pass': False, 'error': repr(e)}


def write_test_clip(d, work):
    recs, info = x264_records(work)
    data = mp4_mux(recs, CLIP_W, CLIP_H, CLIP_FPS)
    (d / CLIP_NAME).write_bytes(data)
    info['mp4'] = {'file': f'testdata/{CLIP_NAME}', 'bytes': len(data), 'sha256': hashlib.sha256(data).hexdigest(),
                   'selfcheck': mp4_selfcheck(data)}
    return info

DEMUX_DEBS = ['libgstreamer1.0-0', 'gstreamer1.0-tools', 'libgstreamer-plugins-base1.0-0', 'gstreamer1.0-plugins-good',
              'libgstreamer-plugins-bad1.0-0', 'gstreamer1.0-plugins-bad', 'liborc-0.4-0t64', 'libunwind8']


def mp4_qemu_demux(clip, work):
    """Noble GStreamer (gst-launch-1.0, qtdemux, h264parse; lock versions where the lock has them) under
    qemu-aarch64 demuxes the clip: caps, buffer count and per-buffer timestamps.  No decoder runs here."""
    work = Path(work) / 'gstdemux'
    root, plug = work / 'root', work / 'plugins'
    plug.mkdir(parents=True)
    lock = json.dumps(app_lock()['lock_txt'])
    debs = {}
    for pkg in DEMUX_DEBS:
        m = re.search('"' + re.escape(pkg) + '=([^"]*)"', lock)
        deb, e = fetch_deb(pkg, m.group(1) if m else None)
        subprocess.run(['dpkg-deb', '-x', str(deb), str(root)], check=True)
        debs[pkg] = e['version']
    lib = root / 'usr/lib/aarch64-linux-gnu'
    for so in ('coreelements', 'isomp4', 'videoparsersbad'):
        shutil.copyfile(lib / f'gstreamer-1.0/libgst{so}.so', plug / f'libgst{so}.so')
    r = run(['env', '-i', 'PATH=/usr/bin:/bin', QEMU, '-L', BASE_ROOTFS, '-E', f'LD_LIBRARY_PATH={lib}',
             '-E', 'GST_REGISTRY_FORK=no', '-E', f'GST_REGISTRY={work}/registry.bin', '-E', f'GST_PLUGIN_SYSTEM_PATH={plug}',
             '-E', 'GST_PLUGIN_PATH=', root / 'usr/bin/gst-launch-1.0', '-v', 'filesrc', f'location={clip}', '!', 'qtdemux',
             '!', 'h264parse', '!', 'video/x-h264,stream-format=byte-stream,alignment=au', '!',
             'fakesink', 'silent=false', 'sync=false'], timeout=300)
    out = r['stdout'] + r['stderr']
    pts = re.findall(r'chain .*?dts: ([0-9:.]+), pts: ([0-9:.]+)', out)
    caps = re.search(r'h264parse0\.GstPad:sink: caps = (video/x-h264[^\n]*)', out)
    caps = caps.group(1) if caps else ''
    res = {'class': 'QEMU: Noble gst-launch-1.0 qtdemux ! h264parse ! fakesink under qemu-aarch64 (container and '
                    'timestamps; decoding is checked on the board)', 'debs': debs, 'exit_code': r['exit_code'],
           'buffers': len(pts), 'first_pts': pts[0][1] if pts else None, 'last_pts': pts[-1][1] if pts else None,
           'every_buffer_timestamped': all(a != 'none' and b != 'none' for a, b in pts),
           'caps': re.sub(r'codec_data=\(buffer\)[0-9a-f]+', 'codec_data=...', caps)[:300]}
    res['pass'] = (r['exit_code'] == 0 and res['buffers'] == CLIP_FRAMES and res['every_buffer_timestamped'] and
                   res['first_pts'] == '0:00:00.000000000' and res['last_pts'] == '0:00:07.966666666' and
                   'profile=(string)main' in caps and f'width=(int){CLIP_W}' in caps and
                   f'framerate=(fraction){CLIP_FPS}/1' in caps)
    return res


STOCK_X = None


def extract_stock(work):
    """Check and unpack the NVIDIA driver-package members the kit uses -> their sha256."""
    global STOCK_X
    work = Path(work)
    shas = {}
    for name, want in STOCK_DEBS.items():
        deb = L4T_DEBS / f'{name}_{L4T_V}_arm64.deb'
        shas[name] = sha(deb)
        if shas[name] != want:
            raise SystemExit(f'{deb.name}: sha mismatch')
        d = work / name.replace('nvidia-l4t-', '')
        d.mkdir(parents=True)
        subprocess.run(['dpkg-deb', '-x', str(deb), str(d)], check=True)
    shas['nvgstapps.tbz2'] = sha(NVGSTAPPS)
    if shas['nvgstapps.tbz2'] != NVGSTAPPS_SHA:
        raise SystemExit('nvgstapps.tbz2: sha mismatch')
    (work / 'nvgstapps').mkdir()
    subprocess.run(['tar', '-xjf', str(NVGSTAPPS), '-C', str(work / 'nvgstapps')], check=True)
    STOCK_X = work
    return shas


# ---------------- Vulkan WSI layer (VK_LAYER_JNR_wsi) ----------------
# Without this layer, vkcube-wayland aborted in our test on the Nano when it created its swapchain.  Our implicit layer presents through zwp_linux_dmabuf_v1 (pitch-linear dma-buf copy),
# wl_shm or xcb_put_image.  Design reference only: ARM vulkan-wsi-layer (see VKWSI_ARM_REFERENCE); not built here.
VKWSI = EX / 'vkwsi'
VKWSI_SRC = ['jnr_vkwsi.c', 'jnr_vkclear.c', 'VkLayer_jnr_wsi.json.in', 'test/jnr_mockcomp.c', 'test/jnr_vkwsi_loadcheck.c']
VKWSI_LIBDIR = 'usr/lib/aarch64-linux-gnu/jnr-vkwsi'
VKWSI_SO = 'libVkLayer_jnr_wsi.so'
VKWSI_JSON = 'usr/share/vulkan/implicit_layer.d/VkLayer_jnr_wsi.json'
VKWSI_ENTRY = ['vkCreateInstance', 'vkCreateDevice', 'vkCreateWaylandSurfaceKHR', 'vkCreateXcbSurfaceKHR',
               'vkCreateXlibSurfaceKHR', 'vkDestroySurfaceKHR', 'vkGetPhysicalDeviceSurfaceSupportKHR',
               'vkGetPhysicalDeviceSurfaceCapabilitiesKHR', 'vkGetPhysicalDeviceSurfaceFormatsKHR',
               'vkGetPhysicalDeviceSurfacePresentModesKHR', 'vkCreateSwapchainKHR', 'vkGetSwapchainImagesKHR',
               'vkAcquireNextImageKHR', 'vkQueuePresentKHR', 'vkDestroySwapchainKHR']
# arm64 build inputs (headers/link names; signed Noble index); libvulkan1 at the GNOME lock version
VK_BUILD_DEBS = {'libvulkan-dev': '1.3.275.0-1build1', 'libvulkan1': '1.3.275.0-1build1', 'libxcb1-dev': '1.15-1ubuntu2'}
VKWSI_PROTOCOLS = {'linux-dmabuf-v1': 'stable/linux-dmabuf/linux-dmabuf-v1.xml',
                   'presentation-time': 'stable/presentation-time/presentation-time.xml',
                   'xdg-shell': 'stable/xdg-shell/xdg-shell.xml'}
VKWSI_CFLAGS = ['-O2', '-g0', '-Wall', '-Wextra', '-Wno-missing-field-initializers', '-Werror']
# for the checks on the build host: the real vkcube of the same Noble vulkan-tools version (amd64 build), pinned
HOST_VULKAN_TOOLS = ('http://archive.ubuntu.com/ubuntu/pool/universe/v/vulkan-tools/vulkan-tools_1.3.275.0+dfsg1-1_amd64.deb',
                     '994e429b5a4550b46c5bd9a938af1f60c4aa4890e08f661603b9518a8df824d1')
HOST_LVP_ICD = Path('/usr/share/vulkan/icd.d/lvp_icd.json')
VKWSI_ARM_REFERENCE = {
    'repository': 'https://gitlab.freedesktop.org/mesa/vulkan-wsi-layer.git', 'commit': 'f5148d4f8c541f8aeddc88170b9e2dbbea2e8b43',
    'not_used_because': [
        'wsi/wayland/surface.cpp:265 requires zwp_linux_explicit_synchronization_v1, which mutter does not offer',
        'wsi/wayland/swapchain.cpp:238/389 always allocates through an external wsialloc (dma_buf_heaps) and imports '
        'into the ICD (foreign dma-buf import into nvgpu), the opposite of the export the R36 ICD advertises',
        'layer requires VK_KHR_calibrated_timestamps; the R36 540.4.0 ICD has only VK_EXT_calibrated_timestamps',
        'validated against Vulkan headers 1.4.356; Noble ships 1.3.275']}


def vkwsi_protocols(out, xmldir, scanner=HOST_WAYLAND_SCANNER):
    """client/server headers + private code for the three protocols -> out/"""
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    for name, rel in VKWSI_PROTOCOLS.items():
        for mode, fn in (('client-header', f'{name}-client-protocol.h'), ('server-header', f'{name}-server-protocol.h'),
                         ('private-code', f'{name}-protocol.c')):
            r = run([scanner, mode, Path(xmldir) / rel, out / fn])
            if r['exit_code']:
                raise SystemExit('wayland-scanner: ' + r['stderr'])
    return out


def vkwsi_sources(work):
    """copy of the sources (fixed build paths for reproducible objects)"""
    src = Path(work) / 'src'
    for f in VKWSI_SRC:
        (src / f).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(VKWSI / f, src / f)
    return src


_VKWSI_INTERNAL = {}


def build_vkwsi(pl, work):
    """cross-build the layer and jnr-vkclear into the payload -> facts"""
    work = Path(work) / 'vkwsi'
    sr, sinfo = gd_sysroot(work)
    for pkg, ver in VK_BUILD_DEBS.items():
        deb, e = fetch_deb(pkg, ver)
        subprocess.run(['dpkg-deb', '-x', str(deb), str(sr)], check=True)
        sinfo['debs'][pkg] = {'version': e['version'], 'sha256': e['sha256']}
    # link only against the shared runtime libraries: no static archives, dev links re-pointed to the copied .so.N
    lib = sr / 'usr/lib/aarch64-linux-gnu'
    for a in lib.glob('*.a'):
        a.unlink()
    for dev in lib.glob('lib*.so'):
        if dev.is_symlink() and not dev.exists():
            cand = sorted(lib.glob(dev.name + '.[0-9]*'), key=lambda x: len(x.name))
            dev.unlink()   # a library not in the sysroot cannot be linked by accident
            if cand:
                os.symlink(cand[0].name, dev)
    src = vkwsi_sources(work)
    gen = vkwsi_protocols(work / 'gen', sr / 'usr/share/wayland-protocols')
    lib = sr / 'usr/lib/aarch64-linux-gnu'
    env = dict(os.environ, SOURCE_DATE_EPOCH='1730764800', LC_ALL='C')
    cc = [WITH_ENV, 'aarch64-linux-gnu-gcc', f'--sysroot={TC}', f'-ffile-prefix-map={work}=/usr/src/jnr-vkwsi',
          *VKWSI_CFLAGS, f'-I{gen}', f'-I{sr}/usr/include', f'-L{lib}', f'-Wl,-rpath-link,{lib}', '-Wl,--build-id=sha1']
    out = work / 'out'
    out.mkdir()
    logs = {}
    for name, args in (
            (VKWSI_SO, ['-fPIC', '-shared', '-fvisibility=hidden', '-Wl,-Bsymbolic', '-Wl,-z,defs', '-Wl,-soname,' + VKWSI_SO,
                        src / 'jnr_vkwsi.c', gen / 'linux-dmabuf-v1-protocol.c', gen / 'presentation-time-protocol.c',
                        '-lwayland-client', '-lxcb', '-ldl', '-lpthread']),
            ('jnr-vkclear', [src / 'jnr_vkclear.c', gen / 'xdg-shell-protocol.c', '-lvulkan', '-lwayland-client', '-lxcb']),
            ('jnr-vkwsi-loadcheck', [src / 'test/jnr_vkwsi_loadcheck.c', '-lvulkan', '-ldl'])):
        r = run([*cc, '-o', out / name, *args], env=env, timeout=600)
        logs[name] = {'exit_code': r['exit_code'], 'warnings': len(re.findall(r'warning:', r['stderr']))}
        if r['exit_code']:
            raise SystemExit(f'vkwsi build {name}:\n' + r['stderr'][-4000:])
        run([WITH_ENV, 'aarch64-linux-gnu-strip', '--strip-unneeded', out / name])
    d = pl / VKWSI_LIBDIR
    d.mkdir(parents=True)
    shutil.copyfile(out / VKWSI_SO, d / VKWSI_SO)
    os.chmod(d / VKWSI_SO, 0o644)
    (pl / 'usr/bin').mkdir(parents=True, exist_ok=True)
    shutil.copyfile(out / 'jnr-vkclear', pl / 'usr/bin/jnr-vkclear')
    os.chmod(pl / 'usr/bin/jnr-vkclear', 0o755)
    j = pl / VKWSI_JSON
    j.parent.mkdir(parents=True)
    j.write_text((VKWSI / 'VkLayer_jnr_wsi.json.in').read_text().replace('@LIBRARY_PATH@', '/' + VKWSI_LIBDIR + '/' + VKWSI_SO))
    os.chmod(j, 0o644)
    facts = {'sources': {f: sha(VKWSI / f) for f in VKWSI_SRC}, 'build_debs': sinfo['debs'], 'link_libs': sinfo['libs'],
             'protocols_from': 'wayland-protocols ' + sinfo['debs']['wayland-protocols']['version'],
             'wayland_scanner': {'path': HOST_WAYLAND_SCANNER, 'sha256': sha(HOST_WAYLAND_SCANNER)},
             'compiler': run([WITH_ENV, 'aarch64-linux-gnu-gcc', '--version'])['stdout'].splitlines()[0],
             'cflags': VKWSI_CFLAGS, 'build_logs': logs, 'arm_reference': VKWSI_ARM_REFERENCE,
             'payload': {'/' + VKWSI_LIBDIR + '/' + VKWSI_SO: sha(d / VKWSI_SO), '/usr/bin/jnr-vkclear': sha(pl / 'usr/bin/jnr-vkclear'),
                         '/' + VKWSI_JSON: sha(j)}}
    # kept for the check under QEMU (temporary paths: never in the manifest)
    _VKWSI_INTERNAL.update({'_loadcheck': str(out / 'jnr-vkwsi-loadcheck'), '_sysroot_lib': str(lib)})
    return facts


def elf_facts(path):
    dyn = run([WITH_ENV, 'aarch64-linux-gnu-readelf', '-dW', path])['stdout']
    syms = run([WITH_ENV, 'aarch64-linux-gnu-readelf', '--dyn-syms', '-W', path])['stdout']
    exported = sorted({l.split()[-1] for l in syms.splitlines() if ' GLOBAL ' in l and ' DEFAULT ' in l and ' UND ' not in l
                       and len(l.split()) >= 8})
    glibc = sorted({tuple(int(x) for x in v.split('.')) for v in re.findall(r'GLIBC_([0-9.]+)', syms)})
    return {'needed': re.findall(r'NEEDED.*\[(.*)\]', dyn), 'exported': exported,
            'max_glibc': '.'.join(map(str, glibc[-1])) if glibc else None,
            'machine': 'aarch64' if 'AArch64' in run([WITH_ENV, 'aarch64-linux-gnu-readelf', '-h', path])['stdout'] else '?'}


def host_vkwsi_build(work):
    """native x86_64 build of the same sources against the host's Noble headers, for the functional checks on the build host"""
    work = Path(work)
    work.mkdir(parents=True, exist_ok=True)
    xml = work / 'wp'
    deb, _ = fetch_deb('wayland-protocols', None)
    subprocess.run(['dpkg-deb', '-x', str(deb), str(xml)], check=True)
    src = vkwsi_sources(work)
    gen = vkwsi_protocols(work / 'gen', xml / 'usr/share/wayland-protocols')
    b = work / 'bin'
    b.mkdir()
    cc = ['gcc', *VKWSI_CFLAGS, f'-I{gen}']
    for name, args in (
            (VKWSI_SO, ['-fPIC', '-shared', '-fvisibility=hidden', '-Wl,-Bsymbolic', '-Wl,-z,defs', src / 'jnr_vkwsi.c',
                        gen / 'linux-dmabuf-v1-protocol.c', gen / 'presentation-time-protocol.c', '-lwayland-client', '-lxcb',
                        '-ldl', '-lpthread']),
            ('jnr-vkclear', [src / 'jnr_vkclear.c', gen / 'xdg-shell-protocol.c', '-lvulkan', '-lwayland-client', '-lxcb']),
            ('jnr-mockcomp', [src / 'test/jnr_mockcomp.c', gen / 'xdg-shell-protocol.c', gen / 'linux-dmabuf-v1-protocol.c',
                              gen / 'presentation-time-protocol.c', '-lwayland-server']),
            ('jnr-vkwsi-loadcheck', [src / 'test/jnr_vkwsi_loadcheck.c', '-lvulkan', '-ldl'])):
        r = run([*cc, '-o', b / name, *args], timeout=600)
        if r['exit_code']:
            raise SystemExit(f'host vkwsi build {name}:\n' + r['stderr'][-4000:])
    vt = ART / 'hostdebs' / HOST_VULKAN_TOOLS[0].rsplit('/', 1)[1]
    if not vt.exists() or sha(vt) != HOST_VULKAN_TOOLS[1]:
        vt.parent.mkdir(parents=True, exist_ok=True)
        r = run(['curl', '-fsS', '--retry', '3', '-o', vt, HOST_VULKAN_TOOLS[0]], timeout=600)
        if r['exit_code'] or sha(vt) != HOST_VULKAN_TOOLS[1]:
            raise SystemExit('host vulkan-tools download/sha failed')
    subprocess.run(['dpkg-deb', '-x', str(vt), str(work / 'vt')], check=True)
    layer_dir = work / 'xdg/vulkan/implicit_layer.d'
    layer_dir.mkdir(parents=True)
    (layer_dir / 'VkLayer_jnr_wsi.json').write_text(
        (VKWSI / 'VkLayer_jnr_wsi.json.in').read_text().replace('@LIBRARY_PATH@', str(b / VKWSI_SO)))
    return b, work / 'vt/usr/bin', work / 'xdg'


def host_vkwsi_case(b, xdg, work, name, client, mock_args=(), env_extra=None, dump_frames='10'):
    """mock compositor + one client run with the layer -> dict"""
    w = Path(work) / name
    w.mkdir(parents=True)
    rt = Path('/run/user') / str(os.getuid())
    if not rt.is_dir():
        rt = Path(tempfile.mkdtemp(prefix='jnrw'))
    sock = f'jnr-mock-{os.getpid()}-{name}'[:60]
    mp = subprocess.Popen([str(b / 'jnr-mockcomp'), '--socket', sock, '--ppm', str(w / 'comp.ppm'), '--timeout', '120',
                           *mock_args], env=dict(os.environ, XDG_RUNTIME_DIR=str(rt)), stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, text=True)
    for _ in range(100):
        if (rt / sock).exists():
            break
        subprocess.run(['sleep', '0.05'])
    env = {'PATH': '/usr/bin:/bin', 'HOME': str(w), 'XDG_RUNTIME_DIR': str(rt), 'WAYLAND_DISPLAY': sock,
           'XDG_DATA_HOME': str(xdg), 'XDG_DATA_DIRS': str(w / 'none'), 'XDG_CONFIG_DIRS': str(w / 'none'),
           'VK_ICD_FILENAMES': str(HOST_LVP_ICD), 'JNR_VKWSI_FORCE': '1', 'JNR_VKWSI_LOG': '1',
           'JNR_VKWSI_STATS': str(w / 'stats.txt'), 'JNR_VKWSI_DUMP': str(w / 'dump-%d.ppm'),
           'JNR_VKWSI_DUMP_FRAME': dump_frames, **(env_extra or {})}
    r = run(['timeout', '120', *client], env=env, timeout=150)
    out, _ = mp.communicate(timeout=150)
    m = re.search(r'MOCKCOMP commits=.*', out)
    comp = dict(kv.split('=', 1) for kv in m.group(0).split()[1:]) if m else {}
    stats = dict(l.split('=', 1) for l in (w / 'stats.txt').read_text().splitlines() if '=' in l) if (w / 'stats.txt').exists() else {}
    res = {'client': [str(x).replace(str(b), '<bin>') for x in client], 'env': env_extra or {}, 'mock_args': list(mock_args),
           'client_rc': r['exit_code'], 'client_line': (re.findall(r'VKCLEAR .*', r['stdout']) or [''])[-1],
           'layer_log': [l for l in r['stderr'].splitlines() if l.startswith('jnr-vkwsi:')][:12], 'compositor': comp,
           'stats': {k: stats.get(k) for k in ('mode', 'fourcc', 'modifier', 'stride', 'width', 'height', 'presents',
                                               'commits', 'feedback_presented', 'releases', 'acquire_submit',
                                               'acquire_import', 'fallback_reason', 'errors', 'last_error', 'dumped',
                                               'dump_method', 'swapchains', 'dmabuf_version', 'dmabuf_feedback',
                                               'fence_wait_us_avg', 'cpu_copy_us_avg', 'cpu_copy_us_max',
                                               'present_us_avg')}}
    res['_dir'] = w
    return res


# the 64-bit block-linear modifier family NVIDIA's Tegra GBM/mutter advertise (DRM_FORMAT_MOD_NVIDIA_BLOCK_LINEAR_2D
# with log2 block height 5, kind 0x06, generation 2, sector layout 1); a stand-in for the checks on the build host: lavapipe cannot produce it, so it never matches
NV_BLOCKLINEAR_PROBE = '0x0300000000606015'


def host_vkwsi_checks(work):
    """Layer + jnr-vkclear + real vkcube (amd64, same Noble version) on lavapipe against the mock compositor,
    which reads every committed buffer through the CPU like a compositor import and compares it with the pattern."""
    work = Path(work) / 'vkwsi-host'
    b, vt, xdg = host_vkwsi_build(work)
    ppm = EX / 'v2/jd_ppmcheck.py'
    vkc = [b / 'jnr-vkclear', '--wsi', 'wayland', '--frames', '40']
    opq = {'JNR_VKWSI_TEST_HANDLE': 'opaque', 'JNR_VKWSI_TEST_OFFSET': '4096'}
    cases = {
        'shm_bgra': (vkc, (), {'JNR_VKWSI_MODE': 'shm'}, 'shm'),
        'shm_rgba_swizzle': (vkc + ['--format', 'rgba'], (), {'JNR_VKWSI_MODE': 'shm'}, 'shm'),
        'linear_bgra': (vkc, (), dict(opq, JNR_VKWSI_MODE='linear'), 'linear'),
        'linear_rgba': (vkc + ['--format', 'rgba'], (), dict(opq, JNR_VKWSI_MODE='linear'), 'linear'),
        'linear_250x190_pitch_padding': (vkc + ['--size', '250x190'], (), dict(opq, JNR_VKWSI_MODE='linear'), 'linear'),
        'linear_recreate_immediate': (vkc + ['--recreate', '10', '--present', 'immediate'], (), dict(opq, JNR_VKWSI_MODE='linear'), 'linear'),
        'auto_fallback_no_dmabuf_export': (vkc, (), {}, 'shm'),
        'auto_fallback_no_linux_dmabuf': (vkc, ('--no-dmabuf',), dict(opq), 'shm'),
        'auto_no_presentation_time': (vkc, ('--no-presentation',), dict(opq), 'linear'),
        'control_layer_disabled': (vkc, (), {'JNR_VKWSI_DISABLE': '1'}, None),
        # linux-dmabuf v4 feedback (format table + tranches, no modifier events) as mutter sends it
        'v4_feedback_linear': (vkc, ('--dmabuf-v4',), dict(opq), 'linear'),
        # mutter on the Nano advertised no LINEAR pair for the main device: linear must be skipped up front (no
        # rejected buffer), direct has no common exportable modifier on lavapipe, so shm carries the frames
        'v4_block_linear_only_fallback_shm': (vkc, ('--dmabuf-v4', '--modifier', NV_BLOCKLINEAR_PROBE), dict(opq), 'shm'),
        'v3_block_linear_only_fallback_shm': (vkc, ('--modifier', NV_BLOCKLINEAR_PROBE), dict(opq), 'shm'),
    }
    extra = {
        'v4_feedback_linear': lambda st_, comp: (st_['dmabuf_version'] == '4' and comp.get('feedbacks_sent') == '1' and
                                                 'XR24:0' in (st_['dmabuf_feedback'] or '') and
                                                 comp.get('dmabuf_failed') == '0'),
        'v4_block_linear_only_fallback_shm': lambda st_, comp: (
            st_['dmabuf_version'] == '4' and comp.get('dmabuf_failed') == '0' and comp.get('dmabuf_created') == '0' and
            'linear:compositor_does_not_advertise' in (st_['fallback_reason'] or '') and
            'direct:' in (st_['fallback_reason'] or '') and NV_BLOCKLINEAR_PROBE[2:].lstrip('0') in (st_['dmabuf_feedback'] or '')),
        'v3_block_linear_only_fallback_shm': lambda st_, comp: (
            st_['dmabuf_version'] == '3' and comp.get('dmabuf_created') == '0' and
            'linear:compositor_does_not_advertise' in (st_['fallback_reason'] or '')),
        'shm_bgra': lambda st_, comp: int(st_['cpu_copy_us_avg'] or 0) > 0 and int(st_['present_us_avg'] or 0) > 0,
    }
    out = {}
    for name, (client, margs, envx, mode) in cases.items():
        c = host_vkwsi_case(b, xdg, work, name, client, margs, envx)
        comp, st_ = c['compositor'], c['stats']
        dumps = sorted(c['_dir'].glob('dump-*.ppm'))
        pc = run([sys.executable, ppm, 'pattern', dumps[0]]) if dumps else {'exit_code': None, 'stdout': 'no dump'}
        c['dump_check'] = pc['stdout'].strip().replace(str(work) + '/', '')
        n = int(comp.get('commits', 0))
        ok = (c['client_rc'] == 0 and n == 40 and comp.get('matched') == str(n) and comp.get('last_mismatch') == '0')
        if mode:
            ok = ok and st_['mode'] == mode and st_['errors'] == '0' and pc['exit_code'] == 0 and st_['commits'] == '40'
            ok = ok and (st_['feedback_presented'] == ('0' if '--no-presentation' in margs else '40'))
        else:  # disable_environment honoured: no layer statistics written
            ok = ok and not st_.get('mode')
        if name in extra:
            c['extra_check'] = bool(extra[name](st_, comp))
            ok = ok and c['extra_check']
        c['pass'] = ok
        del c['_dir']
        out[name] = c
    # the real vkcube-wayland (Noble 1.3.275) through the layer: two dumps, non-blank and different (it rotates)
    for name, envx, mode in (('vkcube_wayland_linear', dict(opq), 'linear'), ('vkcube_wayland_shm', {'JNR_VKWSI_MODE': 'shm'}, 'shm')):
        c = host_vkwsi_case(b, xdg, work, name, [vt / 'vkcube-wayland', '--c', '120'], (), envx, dump_frames='30,90')
        d = c.pop('_dir')
        nb = run([sys.executable, ppm, 'nonblank', d / 'dump-30.ppm', d / 'dump-90.ppm'])
        cb = run([sys.executable, ppm, 'nonblank', d / 'comp.ppm'])
        c['dump_check'] = nb['stdout'].strip().replace(str(work) + '/', '')
        c['compositor_frame_check'] = cb['stdout'].strip().replace(str(work) + '/', '')
        c['pass'] = (c['client_rc'] == 0 and c['stats']['mode'] == mode and c['stats']['errors'] == '0' and
                     int(c['stats']['presents'] or 0) >= 120 and int(c['compositor'].get('commits', 0)) >= 120 and
                     nb['exit_code'] == 0 and cb['exit_code'] == 0)
        out[name] = c
    lvp = json.loads(HOST_LVP_ICD.read_text())
    host = {'loader': run(['dpkg-query', '-W', '-f=${Version}', 'libvulkan1'])['stdout'],
            'mesa_vulkan_drivers': run(['dpkg-query', '-W', '-f=${Version}', 'mesa-vulkan-drivers'])['stdout'],
            'libwayland': run(['dpkg-query', '-W', '-f=${Version}', 'libwayland-client0'])['stdout'],
            'icd': lvp['ICD']['library_path'], 'gcc': run(['gcc', '--version'])['stdout'].splitlines()[0],
            'vulkan_tools_amd64_deb': {'url': HOST_VULKAN_TOOLS[0], 'sha256': HOST_VULKAN_TOOLS[1]}}
    return {'class': 'build host: native x86_64 build of the same sources; lavapipe (llvmpipe) ICD; jnr-mockcomp reads every '
                     'committed shm/dma-buf through the CPU; linear cases export OPAQUE_FD (lavapipe cannot export DMA_BUF; '
                     'its fd carries a 4 KiB header, hence offset 4096); no NVIDIA ICD, no mutter',
            'host': host, 'cases': out, 'pass': all(v['pass'] for v in out.values())}


def qemu_vkwsi(kit, facts, work):
    """Under QEMU: the aarch64 layer as the Noble arm64 loader sees it (manifest parse, layer listing) and dlopen RTLD_NOW
    with the Noble arm64 runtime libraries (all symbols resolve, interface negotiation, own entry points)."""
    work = Path(work) / 'vkwsi-qemu'
    xdg = work / 'xdg/vulkan/implicit_layer.d'
    xdg.mkdir(parents=True)
    so = kit / 'payload' / VKWSI_LIBDIR / VKWSI_SO
    man = json.loads((kit / 'payload' / VKWSI_JSON).read_text())
    man['layer']['library_path'] = str(so)
    (xdg / 'VkLayer_jnr_wsi.json').write_text(json.dumps(man))
    lib = facts['_sysroot_lib']
    r = run(['env', '-i', 'PATH=/usr/bin:/bin', QEMU, '-L', BASE_ROOTFS, '-E', f'LD_LIBRARY_PATH={lib}',
             '-E', f'XDG_DATA_HOME={work / "xdg"}', '-E', f'XDG_DATA_DIRS={work / "none"}', '-E', f'HOME={work}',
             facts['_loadcheck'], so, *VKWSI_ENTRY], timeout=300)
    ldd = {}
    for name, p in (('layer', so), ('jnr-vkclear', kit / 'payload/usr/bin/jnr-vkclear')):
        x = run(['env', '-i', QEMU, '-L', BASE_ROOTFS, '-E', f'LD_LIBRARY_PATH={lib}',
                 Path(BASE_ROOTFS) / 'usr/lib/aarch64-linux-gnu/ld-linux-aarch64.so.1', '--list', p], timeout=120)
        ldd[name] = {'rc': x['exit_code'], 'not_found': x['stdout'].count('not found')}
    elf = {'layer': elf_facts(so), 'jnr-vkclear': elf_facts(kit / 'payload/usr/bin/jnr-vkclear')}
    want_exports = ['vkGetDeviceProcAddr', 'vkGetInstanceProcAddr', 'vkNegotiateLoaderLayerInterfaceVersion']
    res = {'class': 'QEMU: qemu-aarch64 user mode with the Noble arm64 loader (libvulkan1 1.3.275) and runtime libraries; '
                    'no ICD is loaded (no arm64 Vulkan driver here)',
           'loadcheck_rc': r['exit_code'], 'loadcheck': re.findall(r'LOADCHECK .*', r['stdout']), 'ldd': ldd, 'elf': elf,
           'manifest': {'library_path': json.loads((kit / 'payload' / VKWSI_JSON).read_text())['layer']['library_path'],
                        'disable_environment': man['layer']['disable_environment']}}
    res['pass'] = (r['exit_code'] == 0 and 'LOADCHECK result=ok' in r['stdout'] and
                   all(v['rc'] == 0 and v['not_found'] == 0 for v in ldd.values()) and
                   elf['layer']['exported'] == want_exports and elf['layer']['machine'] == 'aarch64' and
                   set(elf['layer']['needed']) <= {'libwayland-client.so.0', 'libxcb.so.1', 'libc.so.6', 'ld-linux-aarch64.so.1'} and
                   res['manifest']['library_path'] == '/' + VKWSI_LIBDIR + '/' + VKWSI_SO)
    return res


# ---------------- GNOME Software settings ----------------
GS_OVERRIDE = '90_nano-reborn-gnome-software.gschema.override'


def gs_override_check(pl, work):
    """the GNOME Software override compiles strictly against the locked gnome-software schema and gives
    download-updates=false over the package's own 10_gnome-software override"""
    work = Path(work) / 'gs-schema'
    work.mkdir(parents=True)
    v2v = {e['package']: e['version'] for e in app_lock()['lock']}
    deb, e = fetch_deb('gnome-software', v2v['gnome-software'])
    x = work / 'deb'
    subprocess.run(['dpkg-deb', '-x', str(deb), str(x)], check=True)
    sd = work / 'schemas'
    sd.mkdir(parents=True)
    for f in (x / 'usr/share/glib-2.0/schemas').iterdir():
        shutil.copyfile(f, sd / f.name)
    strict = work / 'strict'
    shutil.copytree(sd, strict)
    for f in strict.glob('*.override'):
        f.unlink()
    shutil.copyfile(pl / 'usr/share/glib-2.0/schemas' / GS_OVERRIDE, strict / GS_OVERRIDE)
    s1 = run(['glib-compile-schemas', '--strict', strict])
    shutil.copyfile(pl / 'usr/share/glib-2.0/schemas' / GS_OVERRIDE, sd / GS_OVERRIDE)
    s2 = run(['glib-compile-schemas', sd])
    env = {'PATH': '/usr/bin:/bin', 'HOME': str(work), 'GSETTINGS_SCHEMA_DIR': str(sd), 'GSETTINGS_BACKEND': 'memory'}
    vals = {k: run(['gsettings', 'get', 'org.gnome.software', k], env=env)['stdout'].strip()
            for k in ('download-updates', 'allow-updates', 'official-repos')}
    return {'gnome_software': e['version'], 'strict_rc': s1['exit_code'], 'strict_stderr': s1['stderr'][-300:],
            'compile_rc': s2['exit_code'], 'values': vals,
            'pass': s1['exit_code'] == 0 and s2['exit_code'] == 0 and vals['download-updates'] == 'false' and
            vals['allow-updates'] == 'true' and 'ubuntu-*' in vals['official-repos']}


# ---------------- every package inside the kit (offline, reproducible install) ----------------
def kit_debs(kit):
    """Copy the packages into the kit as a flat APT repository, each checked against its lock row."""
    d = Path(kit) / 'debs'
    d.mkdir()
    rows, blocks = [], []
    for e in sorted(app_lock()['lock'], key=lambda e: (e['package'], e['version'])):
        fn = e['filename'].rsplit('/', 1)[1]
        shutil.copyfile(fetch_row(e), d / fn)
        os.chmod(d / fn, 0o644)
        ctl = run(['dpkg-deb', '-f', d / fn])['stdout'].rstrip('\n')
        f = dict(x.split(': ', 1) for x in ctl.splitlines() if x and not x[0].isspace() and ': ' in x)
        if (f.get('Package'), f.get('Version')) != (e['package'], e['version']):
            raise SystemExit(f'{fn}: the package is not the one in the lock')
        blocks.append(ctl + f'\nFilename: ./{fn}\nSize: {(d / fn).stat().st_size}\nSHA256: {e["sha256"]}\n')
        rows.append(f"{e['package']}\t{e['version']}\t{fn}\t{e['sha256']}\n")
    (d / 'Packages').write_text('\n'.join(blocks))
    (d / 'INDEX.tsv').write_text(''.join(rows))
    return {'debs': len(rows), 'bytes': sum((d / r.split('\t')[2]).stat().st_size for r in rows),
            'packages_sha256': sha(d / 'Packages'), 'index_sha256': sha(d / 'INDEX.tsv')}


def offline_repo_check(kit, work):
    """apt, offered only the kit's own packages, installs exactly the lock on the base system with the GNOME desktop:
    nothing is missing, upgraded or removed."""
    kit = Path(kit)
    lock_txt = sorted((kit / 'lock.txt').read_text().split())
    idx = [x.split('\t') for x in (kit / 'debs/INDEX.tsv').read_text().splitlines()]
    shas = all(sha(kit / 'debs' / f) == h for _, _, f, h in idx)
    same = sorted(f'{p}={v}' for p, v, _, _ in idx) == lock_txt
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        gdk.full_status = lambda path: Path(path).write_text(base_status())
        opts = gdk.apt_sim_root(td / 'apt', kit / 'apt')
        (td / 'lists/partial').mkdir(parents=True)
        (td / 'kit.list').write_text(f'deb [trusted=yes] file:{kit}/debs ./\n')
        shutil.copyfile(PAYLOAD / 'etc/apt/preferences.d/50-jetson-desktop-thirdparty.pref',
                        td / 'apt/etc/preferences.d/50-jetson-desktop-thirdparty.pref')
        o = [*opts, '-o', f'Dir::State::lists={td}/lists', '-o', f'Dir::Etc::sourcelist={td}/kit.list',
             '-o', f'Dir::Etc::sourceparts={td}/none']
        up = run(['apt-get', *o, 'update'], timeout=600)
        sim = run(['apt-get', *o, '-s', 'install', '--no-install-recommends', *lock_txt], timeout=900)
    inst = re.findall(r'^Inst (\S+) (\[\S+\] )?\((\S+) ', sim['stdout'], re.M)
    res = {'debs': len(idx), 'every_deb_sha256_equals_lock': shas, 'index_equals_lock': same,
           'update_rc': up['exit_code'], 'simulate_rc': sim['exit_code'], 'inst': len(inst),
           'upgrades': [p for p, old, _ in inst if old], 'removals': re.findall(r'^Remv (\S+)', sim['stdout'], re.M),
           'inst_equals_lock': sorted(f'{p}={v}' for p, _, v in inst) == lock_txt,
           'tail': '' if sim['exit_code'] == 0 else (sim['stdout'] + sim['stderr'])[-1500:]}
    res['pass'] = (shas and same and up['exit_code'] == 0 and sim['exit_code'] == 0 and res['inst_equals_lock'] and
                   not res['upgrades'] and not res['removals'])
    return res


KIT_SCRIPTS = ['jd-install.sh', 'jd-uninstall.sh', 'jd-batch.sh', 'jd-verify-inrelease.sh']
ICON_FILES = ['gnome-terminal', 'nv_camera', 'nv_devzone', 'nv_forums', 'nv_graphics_demos', 'nv_jetson_io',
              'nv_jetson_projects', 'nv_jetson_zoo', 'nv_l4t_readme', 'nv_tegrastats', 'nv_video_player', 'chromium-browser']

NVGST = {  # kit payload path -> member of NVIDIA's driver package, copied unchanged
    'opt/nvidia/jetson-desktop/nvgst/bin/nvgstplayer-1.0': ('nvgstapps', 'usr/bin/nvgstplayer-1.0'),
    'opt/nvidia/jetson-desktop/nvgst/bin/nvgstcapture-1.0': ('nvgstapps', 'usr/bin/nvgstcapture-1.0'),
    'opt/nvidia/jetson-desktop/nvgst/doc/nvgstplayer-1.0_README.txt': ('BSP', 'nv_tegra/nv_sample_apps/nvgstplayer-1.0_README.txt'),
    'opt/nvidia/jetson-desktop/nvgst/doc/nvgstcapture-1.0_README.txt': ('BSP', 'nv_tegra/nv_sample_apps/nvgstcapture-1.0_README.txt'),
}

# The project's own artwork: the wallpaper, logo and indicator icon that the desktop files name.
PUBLIC_ART = ROOT / 'examples/public_edition/artwork'
PUBLIC_ADD = {  # payload path -> artwork file
    'usr/share/backgrounds/nano-reborn/nano-reborn-wallpaper.svg': 'nano-reborn-wallpaper.svg',
    'usr/share/backgrounds/nano-reborn/nano-reborn-logo.svg': 'nano-reborn-logo.svg',
    'usr/share/jetson-desktop/nano-reborn-indicator.svg': 'nano-reborn-indicator.svg',
    'usr/share/jetson-desktop/nano-reborn-indicator-alert.svg': 'nano-reborn-indicator-alert.svg',
}
WALLPAPER_URI = "'file:///usr/share/backgrounds/nano-reborn/nano-reborn-wallpaper.svg'"
LOGIN_LOGO = "'/usr/share/backgrounds/nano-reborn/nano-reborn-logo.svg'"


def public_branding(pl):
    """Project artwork in."""
    for dst, name in PUBLIC_ADD.items():
        (pl / dst).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(PUBLIC_ART / name, pl / dst)
        os.chmod(pl / dst, 0o644)
    return {'artwork': {k: sha(pl / k) for k in PUBLIC_ADD}}


def copy_tree(src, dst):
    for p in sorted(Path(src).rglob('*')):
        q = Path(dst) / p.relative_to(src)
        if p.is_symlink():
            q.parent.mkdir(parents=True, exist_ok=True)
            os.symlink(os.readlink(p), q)
        elif p.is_dir():
            q.mkdir(parents=True, exist_ok=True)
        else:
            q.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(p, q)
            os.chmod(q, 0o755 if os.access(p, os.X_OK) else 0o644)


# ---------------- optional environment for yelp (GNOME Help) ----------------
# Not used: in our test on the Nano yelp showed the Ubuntu Desktop Guide in the default environment.
# If yelp ever needs other variables, set YELP_FIX_ENV, e.g. (('WEBKIT_DISABLE_DMABUF_RENDERER', '1'),).
# The kit then ships, like the Totem fix: /usr/bin/yelp wrapper (the yelp package's binary diverted to
# /usr/lib/jetson-desktop-off/yelp by jd-install.sh, which diverts it only when the payload has the wrapper) and
# /etc/jetson-desktop/yelp.env.  yelp.desktop, help: URIs (x-scheme-handler/help -> yelp.desktop, Exec=yelp) and
# the command line all reach the wrapper; variables set by the caller win.  Empty = nothing shipped.
YELP_FIX_ENV = ()
YELP_FIX_REASON = ''
YELP_WRAPPER = """#!/bin/sh
# SPDX-License-Identifier: MIT
# Nano Reborn: yelp (GNOME Help) launcher.  /usr/bin/yelp of the yelp package is diverted to
# /usr/lib/jetson-desktop-off/yelp (jd-install.sh); the desktop entry, help: URIs and the command line reach this
# wrapper.  /etc/jetson-desktop/yelp.env sets the WebKit environment that paints the help pages on this system
# (the step yelp_content of jd-batch.sh checks it); variables already set by the caller win.
[ -r /etc/jetson-desktop/yelp.env ] && . /etc/jetson-desktop/yelp.env
exec /usr/lib/jetson-desktop-off/yelp "$@"
"""


def yelp_fix_files(env=None, reason=None):
    """(wrapper, env file) texts for YELP_FIX_ENV, or None when no fix is selected"""
    env = YELP_FIX_ENV if env is None else env
    if not env:
        return None
    for k, v in env:
        if not re.fullmatch(r'[A-Z_][A-Z0-9_]*', k) or not re.fullmatch(r'[A-Za-z0-9_.:-]*', v):
            raise ValueError(f'yelp fix variable {k}={v!r} is not a plain name/value')
    lines = ['# Nano Reborn: WebKit environment for yelp (sourced by /usr/bin/yelp; POSIX sh).',
             '# ' + (reason if reason is not None else YELP_FIX_REASON or 'needed to paint the help pages')]
    for k, v in env:
        lines += [f': "${{{k}:={v}}}"', f'export {k}']
    return YELP_WRAPPER, '\n'.join(lines) + '\n'


def write_yelp_fix(pl, env=None, reason=None):
    f = yelp_fix_files(env, reason)
    if f is None:
        return {'shipped': False}
    (pl / 'usr/bin').mkdir(parents=True, exist_ok=True)
    (pl / 'etc/jetson-desktop').mkdir(parents=True, exist_ok=True)
    (pl / 'usr/bin/yelp').write_text(f[0])
    os.chmod(pl / 'usr/bin/yelp', 0o755)
    (pl / 'etc/jetson-desktop/yelp.env').write_text(f[1])
    os.chmod(pl / 'etc/jetson-desktop/yelp.env', 0o644)
    return {'shipped': True, 'env': [f'{k}={v}' for k, v in (env or YELP_FIX_ENV)],
            'wrapper_sha256': sha(pl / 'usr/bin/yelp'), 'env_sha256': sha(pl / 'etc/jetson-desktop/yelp.env')}


def assemble(kit, work):
    """Build every kit file into kit/ (deterministic content and modes) -> facts dict."""
    kit, work = Path(kit), Path(work)
    facts = {}
    pl = kit / 'payload'
    copy_tree(PAYLOAD, pl)
    facts['yelp_fix'] = write_yelp_fix(pl)      # nothing shipped while YELP_FIX_ENV is empty
    (pl / 'etc/apt/keyrings').mkdir(parents=True, exist_ok=True)
    for _, _, key in THIRDPARTY.values():
        shutil.copyfile(KEYRINGS / key, pl / 'etc/apt/keyrings' / key)
        os.chmod(pl / 'etc/apt/keyrings' / key, 0o644)
    (pl / NVPM_CONF).parent.mkdir(parents=True, exist_ok=True)
    (pl / NVPM_CONF).write_text(nvpmodel_conf.render())
    os.chmod(pl / NVPM_CONF, 0o644)
    for dst, (srcdir, inner) in NVGST.items():
        src = (BSP / inner) if srcdir == 'BSP' else (STOCK_X / srcdir / inner)
        (pl / dst).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, pl / dst)
        os.chmod(pl / dst, 0o755 if '/bin/' in dst else 0o644)
    facts['nvidia_files'] = {k: sha(pl / k) for k in NVGST}
    # skel copies of the desktop icons
    (pl / 'etc/skel/Desktop').mkdir(parents=True)
    for n in ICON_FILES:
        shutil.copyfile(PAYLOAD / f'usr/share/jetson-desktop/Desktop/{n}.desktop', pl / f'etc/skel/Desktop/{n}.desktop')
        os.chmod(pl / f'etc/skel/Desktop/{n}.desktop', 0o755)
    facts['public_branding'] = public_branding(pl)
    # jetson-io (MIT) + patch
    jd = pl / 'opt/nvidia/jetson-io'
    copy_tree(STOCK_X / 'jetson-io/opt/nvidia/jetson-io', jd)
    r = run(['patch', '-p1', '--no-backup-if-mismatch', '-d', jd, '-i', JIO_PATCH])
    if r['exit_code']:
        raise SystemExit('jetson-io patch: ' + r['stdout'] + r['stderr'])
    facts['jetson_io'] = {'patch_sha256': sha(JIO_PATCH), 'files': len(list(jd.rglob('*.py')))}
    (pl / 'boot').mkdir()
    facts['hdr40_dtbo'] = build_hdr40_dtbo(pl / 'boot')
    facts['m2ke_dtbo'] = build_hdr40_dtbo(pl / 'boot', M2KE_DTS, M2KE_DTBO)
    facts['addon_dtbos'] = build_addon_dtbos(pl / 'boot')
    # graphics demos
    sr, sinfo = gd_sysroot(work / 'gd')
    src, out, logs = gd_build(work / 'gd', sr)
    gdst = pl / 'opt/nvidia/graphics_demos'
    gd = {}
    for ws, bins in out.items():
        (gdst / ws).mkdir(parents=True, exist_ok=True)
        for b, p in bins.items():
            shutil.copyfile(p, gdst / ws / b)
            os.chmod(gdst / ws / b, 0o755)
            gd[f'{ws}/{b}'] = {'sha256': sha(gdst / ws / b), 'needed': readelf_needed(gdst / ws / b)}
    shutil.copyfile(src / 'README', gdst / 'README')
    shutil.copyfile(src / 'docs/LICENSE.nvidia', gdst / 'LICENSE')
    os.chmod(gdst / 'README', 0o644)
    os.chmod(gdst / 'LICENSE', 0o644)
    facts['vkwsi'] = build_vkwsi(pl, work)
    facts['graphics_demos'] = {'patch_sha256': sha(GD_PATCH), 'build_debs': sinfo['debs'], 'link_libs': sinfo['libs'],
                               'wayland_scanner': {'path': HOST_WAYLAND_SCANNER, 'sha256': sha(HOST_WAYLAND_SCANNER),
                                                   'version': run([HOST_WAYLAND_SCANNER, '--version'])['stderr'].strip()},
                               'compiler': run([WITH_ENV, 'aarch64-linux-gnu-gcc', '--version'])['stdout'].splitlines()[0],
                               'binaries': gd, 'build_logs': logs}
    # apt index + lock
    lock = app_lock()
    (kit / 'lock.txt').write_text('\n'.join(lock['lock_txt']) + '\n')
    facts['kit_debs'] = kit_debs(kit)
    apt = kit / 'apt'
    for suite in ('noble', 'noble-updates', 'noble-security'):
        for comp in ('main', 'universe'):
            (apt / suite / comp).mkdir(parents=True)
            shutil.copyfile(INDEX / suite / comp / 'Packages.gz', apt / suite / comp / 'Packages.gz')
        shutil.copyfile(INDEX / suite / 'InRelease', apt / suite / 'InRelease')
    (apt / 'sources.list').write_text(''.join(
        f'deb [arch=arm64] http://ports.ubuntu.com/ubuntu-ports {s} main universe\n'
        for s in ('noble', 'noble-updates', 'noble-security')))
    # third-party signed indexes (deb routes for the snap-only apps), app table and window helpers
    tp = apt / 'thirdparty'
    for name, (url, suite, key) in THIRDPARTY.items():
        (tp / name).mkdir(parents=True)
        for f in ('InRelease', 'Packages'):
            shutil.copyfile(TP_INDEX / name / f, tp / name / f)
    (apt / 'thirdparty.txt').write_text(''.join(f'{n} {u} {s_} {TP_FPR[n]}\n' for n, (u, s_, k) in THIRDPARTY.items()))
    facts['thirdparty_index'] = thirdparty_index()
    (kit / 'apps.tsv').write_text(apps_tsv())
    for h in ('jd_windows.py', 'jd_httpd.py', 'jd_webkit.py', 'jd_webkit6.py', 'jd_atspi_find.py', 'jd_ppmcheck.py'):
        shutil.copyfile(EX / 'v2' / h, kit / h)
        os.chmod(kit / h, 0o755)
    facts['webkit_shim'] = build_webkit_shim(kit / 'diag', work)
    # test vector
    (kit / 'testdata').mkdir()
    write_v2_testdata(kit / 'testdata')
    facts['test_clip'] = write_test_clip(kit / 'testdata', work)
    os.chmod(kit / 'testdata' / CLIP_NAME, 0o644)
    facts['v2_testdata'] = {str(p.relative_to(kit)): sha(p) for p in sorted((kit / 'testdata').rglob('*')) if p.is_file()}
    clip = (kit / 'testdata/ipcm-192x128.h264').read_bytes()
    facts['test_vector'] = {'file': 'testdata/ipcm-192x128.h264', 'sha256': sha(kit / 'testdata/ipcm-192x128.h264'),
                            'bytes': len(clip), 'selfcheck': h264_ipcm_selfcheck(clip),
                            'long_clip_selfcheck': h264_ipcm_selfcheck((kit / 'testdata/ipcm-128x96-8s.h264').read_bytes(), 128, 96)}
    for s_ in KIT_SCRIPTS:
        shutil.copyfile(EX / s_, kit / s_)
        os.chmod(kit / s_, 0o755)
    return facts


TEST_PAGE = """<!doctype html>
<html><head><meta charset="utf-8"><title>JNR browser test</title></head>
<body><h1>Nano Reborn browser test</h1><p id="r">running</p>
<script>
// Every result is reported back to the local test server as a request path (jd_httpd.py logs them).
fetch('/ok-js?ua=' + encodeURIComponent(navigator.userAgent));
var r = 'none';
try {
  var gl = document.createElement('canvas').getContext('webgl');
  if (gl) {
    var d = gl.getExtension('WEBGL_debug_renderer_info');
    r = d ? gl.getParameter(d.UNMASKED_RENDERER_WEBGL) : gl.getParameter(gl.RENDERER);
  }
} catch (e) { r = 'error:' + e; }
fetch('/webgl?renderer=' + encodeURIComponent(r));
fetch('https://www.example.com/', {mode: 'no-cors', cache: 'no-store'})
  .then(function () { fetch('/ok-https'); document.getElementById('r').textContent = 'https ok'; })
  .catch(function (e) { fetch('/fail-https?e=' + encodeURIComponent(e)); });
</script></body></html>
"""
TEST_FODT = """<?xml version="1.0" encoding="UTF-8"?>
<office:document xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0"
 xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0" office:version="1.3"
 office:mimetype="application/vnd.oasis.opendocument.text">
 <office:body><office:text>
  <text:h text:outline-level="1">Nano Reborn</text:h>
  <text:p>LibreOffice document test (jd-test.fodt).</text:p>
 </office:text></office:body>
</office:document>
"""


# yelp content check: a Mallard page whose body text only reaches AT-SPI when WebKit's web process renders it
HELP_MARK = 'JNR-YELP-CONTENT-4711'
HELP_PAGE = f"""<?xml version="1.0" encoding="UTF-8"?>
<page xmlns="http://projectmallard.org/1.0/" type="guide" id="index">
  <title>Nano Reborn help test</title>
  <p>{HELP_MARK}</p>
</page>
"""
SHIM_SRC = EX / 'webkit/jnr_egl_webkit_sandbox.c'
SHIM_SO = 'libEGL_jnr_webkit_sandbox.so.0'
SHIM_DIR = '/usr/lib/aarch64-linux-gnu/jnr-webkit-diag'     # where jd-batch.sh places it, for its diagnosis only


def build_webkit_shim(out, work):
    """Cross-build the diagnostic glvnd vendor shim (examples/jetson_desktop/webkit) and its vendor JSON."""
    out.mkdir(parents=True, exist_ok=True)
    so = out / SHIM_SO
    r = run([WITH_ENV, 'aarch64-linux-gnu-gcc', f'--sysroot={TC}', '-O2', '-Wall', '-Wextra', '-Werror', '-fPIC', '-shared',
             '-fvisibility=hidden', '-Wl,-soname,' + SHIM_SO, '-ffile-prefix-map=' + str(EX) + '=.', '-o', so, SHIM_SRC],
            env=dict(os.environ, SOURCE_DATE_EPOCH='1730764800', LC_ALL='C'))
    if r['exit_code']:
        raise SystemExit('webkit shim build: ' + r['stderr'][-2000:])
    run([WITH_ENV, 'aarch64-linux-gnu-strip', '--strip-unneeded', so])
    os.chmod(so, 0o644)
    (out / '90_jnr_webkit_sandbox.json').write_text(json.dumps(
        {'file_format_version': '1.0.0', 'ICD': {'library_path': f'{SHIM_DIR}/{SHIM_SO}'}}, indent=4) + '\n')
    return {'so': SHIM_SO, 'sha256': sha(so), 'source_sha256': sha(SHIM_SRC), 'install_dir_for_diagnostic': SHIM_DIR}


def webkit_shim_check(kit, work):
    """The cross-built shim exports only __egl_Main and needs only libc; the same source built natively with
    test paths returns false and loads nothing outside a WebKit sandbox, and forwards to the vendor inside."""
    so = kit / 'diag' / SHIM_SO
    dyn = run([WITH_ENV, 'aarch64-linux-gnu-readelf', '-dW', '--dyn-syms', so])['stdout']
    needed = re.findall(r'NEEDED.*\[(.*)\]', dyn)
    exported = sorted(set(re.findall(r'FUNC\s+GLOBAL\s+DEFAULT\s+\d+\s+(\S+)', dyn)))
    w = Path(work) / 'shimtest'
    w.mkdir(parents=True)
    (w / 'fake.c').write_text('#include <stdint.h>\n#include <stdio.h>\nunsigned int __egl_Main(uint32_t v, const void *e, '
                              'void *ve, void *i) { (void)e; (void)ve; (void)i; FILE *f = fopen("' + str(w / 'fake.called') +
                              '", "w"); if (f) { fprintf(f, "%u", v); fclose(f); } return 1; }\n')
    (w / 'harness.c').write_text('#include <dlfcn.h>\n#include <stdint.h>\n#include <stdio.h>\nint main(int c, char **a) { (void)c; '
                                 'void *h = dlopen(a[1], RTLD_NOW); unsigned int (*m)(uint32_t, const void *, void *, void *) = '
                                 'dlsym(h, "__egl_Main"); unsigned int r = m(7, 0, 0, 0); void *f = dlopen("' + str(w / 'libfake.so') +
                                 '", RTLD_NOW | RTLD_NOLOAD); printf("%u %d\\n", r, f != 0); return 0; }\n')
    info = w / 'flatpak-info'
    b = []
    b.append(run(['gcc', '-shared', '-fPIC', '-o', w / 'libfake.so', w / 'fake.c']))
    b.append(run(['gcc', '-O2', '-Wall', '-Wextra', '-Werror', '-fPIC', '-shared', '-fvisibility=hidden', f'-DJNR_INFO_PATH="{info}"',
                  f'-DJNR_MESA_LIB="{w / "libfake.so"}"', '-o', w / 'shim.so', SHIM_SRC]))
    b.append(run(['gcc', '-o', w / 'harness', w / 'harness.c']))
    cases = {}
    for name, content in (('no_info_file', None), ('flatpak_app_not_webkit', '[Instance]\ninstance-id=12345\n'),
                          ('webkit_sandbox', '[Application]\nname=org.gnome.Yelp\n\n[Instance]\ninstance-id=webkit-77-3\n')):
        if content is None:
            info.unlink(missing_ok=True)
        else:
            info.write_text(content)
        (w / 'fake.called').unlink(missing_ok=True)
        r = run([w / 'harness', w / 'shim.so'])
        cases[name] = {'out': r['stdout'].strip(), 'vendor_called': (w / 'fake.called').read_text() if (w / 'fake.called').exists() else None}
    ok = (all(x['exit_code'] == 0 for x in b) and needed in (['libc.so.6'], ['libc.so.6', 'ld-linux-aarch64.so.1']) and exported == ['__egl_Main'] and
          cases['no_info_file'] == {'out': '0 0', 'vendor_called': None} and
          cases['flatpak_app_not_webkit'] == {'out': '0 0', 'vendor_called': None} and
          cases['webkit_sandbox'] == {'out': '1 1', 'vendor_called': '7'})
    return {'class': 'build host: cross-built ELF inspection + native build of the same source with test paths',
            'needed': needed, 'exported': exported, 'cases': cases, 'pass': ok}


def write_v2_testdata(d):
    import math
    import struct
    import wave
    (d / 'jd-page').mkdir()
    (d / 'jd-page/index.html').write_text(TEST_PAGE)
    (d / 'jd-test.fodt').write_text(TEST_FODT)
    (d / 'jd-help').mkdir()
    (d / 'jd-help/index.page').write_text(HELP_PAGE)
    buf = io.BytesIO()
    with wave.open(buf, 'wb') as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(b''.join(struct.pack('<h', int(8000 * math.sin(2 * math.pi * 440 * i / 16000)))
                               for i in range(16000 * 6)))
    (d / 'tone-440hz-6s.wav').write_bytes(buf.getvalue())
    clip = h264_ipcm(width=192, height=128, frames=45)
    (d / 'ipcm-192x128.h264').write_bytes(clip)
    long_clip = h264_ipcm(width=128, height=96, frames=240)
    (d / 'ipcm-128x96-8s.h264').write_bytes(long_clip)
    for p in d.rglob('*'):
        os.chmod(p, 0o755 if p.is_dir() else 0o644)


def manifest(kit, facts):
    pl = kit / 'payload'
    files = {}
    for p in sorted(pl.rglob('*')):
        rel = '/' + str(p.relative_to(pl))
        if p.is_symlink():
            files[rel] = {'link': os.readlink(p)}
        elif p.is_file():
            origin = ('nvidia-unmodified' if str(p.relative_to(pl)) in NVGST
                      else 'nvidia-mit-patched' if rel.startswith(('/opt/nvidia/jetson-io/', '/opt/nvidia/graphics_demos/'))
                      else 'nvidia-dt-overlay-rebuilt' if rel.endswith('.dtbo') else 'nano-reborn')
            files[rel] = {'sha256': sha(p), 'mode': oct(p.stat().st_mode & 0o777), 'origin': origin}
    lock = app_lock()
    return {'bundle': 'jetson-desktop', 'version': 1,
            'editions': ['full', 'modern'],
            'requires': 'Ubuntu 24.04 GNOME desktop set (manifests/gnome-desktop-packages.lock.json) on a Nano Reborn edition '
                        'with the R36 graphics bundle (/opt/nvidia-gfx-r36/current) and the nvgpu module',
            'apt_lock': lock['lock'], 'files': files, 'facts': facts}


class NotRun(Exception):
    """a check cannot run on this machine; the text says what is missing"""


class Ctx:
    def __init__(self, kit, work):
        self.kit, self.work = Path(kit), Path(work)
        self.pl = self.kit / 'payload'


CHECKS = {}     # name -> function(Ctx) -> dict with 'pass'; in the order they run
TOOL_PACKAGES = {'dash': 'dash', 'shellcheck': 'shellcheck', 'xmllint': 'libxml2-utils', 'systemd-analyze': 'systemd',
                 'systemctl': 'systemd', 'glib-compile-schemas': 'libglib2.0-bin', 'gsettings': 'libglib2.0-bin',
                 'unshare': 'util-linux', 'gcc': 'gcc', 'curl': 'curl', 'gpgv': 'gpgv', 'apt-get': 'apt'}
VKWSI_HOST_NEEDS = [('vulkan/vulkan.h', 'vulkan', 'libvulkan-dev'), ('wayland-client.h', 'wayland-client', 'libwayland-dev'),
                    ('wayland-server.h', 'wayland-server', 'libwayland-dev'), ('xcb/xcb.h', 'xcb', 'libxcb1-dev'),
                    ('X11/Xlib.h', 'X11', 'libx11-dev')]


def missing_needs(tools=(), build=(), files=None):
    """what a check needs and this machine does not have, each with its Ubuntu package"""
    out = [f'{t} (package {TOOL_PACKAGES[t]})' for t in tools if not shutil.which(t)]
    if 'gcc' in tools and shutil.which('gcc'):
        for header, lib, package in build:
            p = subprocess.run(['gcc', '-x', 'c', '-', '-o', '/dev/null', '-Wl,--no-as-needed', '-l' + lib], capture_output=True, text=True,
                               input=f'#include <{header}>\nint main(void) {{ return 0; }}\n')
            if p.returncode:
                out.append(f'{header} and lib{lib} (package {package})')
    return out + [f'{f} (package {package})' for f, package in (files or {}).items() if not Path(f).exists()]


def check(name, **needs):
    """Register a check. NEEDS are the host tools, headers and files that only the check uses, not the kit itself."""
    def add(f):
        def checked(c):
            missing = missing_needs(**needs)
            if missing:
                raise NotRun('missing: ' + ', '.join(missing))
            return f(c)
        CHECKS[name] = checked
        return checked
    return add


def host_checks(kit, work):
    """The checks of the assembled kit on this computer -> dict of named checks with 'pass'. A check whose tool is missing has the
    result 'not run' and pass None. One that stops with an error has failed; the others still run."""
    c = Ctx(kit, work)
    c.work.mkdir(parents=True, exist_ok=True)
    out = {}
    for name, f in CHECKS.items():
        try:
            out[name] = f(c)
        except NotRun as e:
            out[name] = {'result': 'not run', 'reason': str(e), 'pass': None}
        except (Exception, SystemExit) as e:
            tool = getattr(e, 'filename', None)
            if isinstance(e, FileNotFoundError) and tool and '/' not in str(tool) and not shutil.which(str(tool)):
                out[name] = {'result': 'not run', 'reason': f'missing: {tool}', 'pass': None}
            else:
                out[name] = {'error': traceback.format_exc()[-3000:], 'pass': False}
    return out


def failed_checks(checks):
    return sorted(k for k, v in checks.items() if v.get('result') != 'not run' and not v.get('pass'))


def kit_shell_files(c):
    kit, pl = c.kit, c.pl
    helpers = [p for p in sorted((pl / 'usr/libexec/jetson-desktop').iterdir()) if p.read_bytes().startswith(b'#!/bin/sh')]
    return KIT_SCRIPTS + [str(p.relative_to(kit)) for p in helpers] + \
        ['payload/usr/bin/nvgstplayer-1.0', 'payload/usr/bin/nvgstcapture-1.0']


@check('shell_syntax', tools=['dash'])
def check_shell_syntax(c):
    syn = {f: run(['dash', '-n', c.kit / f])['exit_code'] for f in kit_shell_files(c)}
    return {'files': syn, 'pass': all(v == 0 for v in syn.values())}


@check('shellcheck', tools=['shellcheck'])
def check_shellcheck(c):
    r = run(['shellcheck', '-s', 'sh', '-S', 'warning', *[c.kit / f for f in kit_shell_files(c)]])
    return {'exit_code': r['exit_code'], 'out': r['stdout'][-2000:], 'pass': r['exit_code'] == 0}


@check('python_syntax')
def check_python_syntax(c):
    pl = c.pl
    py = ['usr/sbin/nvpmodel', 'usr/bin/jetson_clocks', 'usr/bin/tegrastats', 'usr/libexec/jetson-desktop/clock-rates',
          'usr/share/jetson-desktop/nvpmodel_indicator.py']
    return {'pass': all(run([sys.executable, '-c', 'import ast,sys;ast.parse(open(sys.argv[1]).read())',
                             pl / f])['exit_code'] == 0 for f in py)}


def desktop_entries(pl):
    # desktop entries: minimal validation + every Exec program shipped or provided by the desktop/lock sets
    allowed = {'xdg-open', 'gnome-terminal', 'gio', 'chromium'}
    de = {}
    for p in sorted(list((pl / 'usr/share/jetson-desktop/Desktop').glob('*.desktop')) +
                    list((pl / 'usr/share/applications').glob('*.desktop')) + list((pl / 'etc/xdg/autostart').glob('*.desktop'))):
        kv = dict(l.split('=', 1) for l in p.read_text().splitlines() if '=' in l and not l.startswith('#'))
        prog = kv.get('Exec', '').split()[0] if kv.get('Exec') else ''
        ok = p.read_text().startswith('[Desktop Entry]') and kv.get('Type') == 'Application' and 'Name' in kv and \
            (prog in allowed or (pl / prog.lstrip('/')).exists())
        de[str(p.relative_to(pl))] = {'exec': prog, 'ok': ok}
    return de


@check('desktop_entries')
def check_desktop_entries(c):
    pl = c.pl
    de = desktop_entries(pl)
    return {'entries': de, 'pass': all(v['ok'] for v in de.values()) and
            len(list((pl / 'usr/share/jetson-desktop/Desktop').glob('*.desktop'))) == 12}


@check('exec_targets_executable')
def check_exec_targets_executable(c):
    pl = c.pl
    # every payload program a desktop entry or autostart runs must be executable in the kit (with mode 0644 the desktop
    # reports "Permission denied"); and every payload file with a #! line too
    ex = {}
    for k, v in desktop_entries(pl).items():
        prog = v['exec']
        if prog.startswith('/') and (pl / prog.lstrip('/')).exists():
            ex[prog] = os.access(pl / prog.lstrip('/'), os.X_OK)
    for p_ in sorted(pl.rglob('*')):
        if p_.is_file() and not p_.is_symlink() and p_.read_bytes()[:2] == b'#!':
            ex['/' + str(p_.relative_to(pl))] = os.access(p_, os.X_OK)
    return {'targets': ex, 'pass': bool(ex) and all(ex.values())}


@check('autostart_entries')
def check_autostart_entries(c):
    pl, work = c.pl, c.work
    # autostart entries: keys GNOME's session manager uses, and desktop-file-validate (Noble
    # desktop-file-utils under qemu-aarch64)
    dfu, dfe = fetch_deb('desktop-file-utils')
    dfr = work / 'desktop-file-utils'
    subprocess.run(['dpkg-deb', '-x', str(dfu), str(dfr)], check=True)
    au = {}
    for f_ in sorted((pl / 'etc/xdg/autostart').glob('*.desktop')):
        kv = dict(ln.split('=', 1) for ln in f_.read_text().splitlines()[1:] if '=' in ln)
        v = run(['env', '-i', 'PATH=/usr/bin:/bin', QEMU, '-L', BASE_ROOTFS, dfr / 'usr/bin/desktop-file-validate', f_])
        exe = kv.get('Exec', '').split()[0] if kv.get('Exec') else ''
        au[f_.name] = {'validate_rc': v['exit_code'], 'validate_out': (v['stdout'] + v['stderr'])[-500:],
                       'Exec': exe, 'exec_in_payload_executable': os.access(pl / exe.lstrip('/'), os.X_OK),
                       'Type': kv.get('Type'), 'OnlyShowIn': kv.get('OnlyShowIn'),
                       'X-GNOME-Autostart-enabled': kv.get('X-GNOME-Autostart-enabled'), 'Hidden': kv.get('Hidden')}
        au[f_.name]['ok'] = (v['exit_code'] == 0 and au[f_.name]['exec_in_payload_executable'] and
                             kv.get('Type') == 'Application' and 'GNOME' in kv.get('OnlyShowIn', '').split(';') and
                             kv.get('X-GNOME-Autostart-enabled') == 'true' and kv.get('Hidden', 'false') == 'false')
    return {'desktop_file_utils': dfe['version'], 'entries': au,
            'note': 'the session reports XDG_CURRENT_DESKTOP=ubuntu:GNOME; OnlyShowIn matches any component',
            'pass': len(au) == 2 and all(v['ok'] for v in au.values())}


@check('polkit_policy_xml', tools=['xmllint'])
def check_polkit_policy_xml(c):
    pl = c.pl
    x = run(['xmllint', '--noout', pl / 'usr/share/polkit-1/actions/org.nanoreborn.nvpmodel.policy'])
    policies = sorted(p.name for p in (pl / 'usr/share/polkit-1/actions').iterdir())
    return {'exit_code': x['exit_code'], 'stderr': x['stderr'][-500:], 'files': policies,
            'pass': x['exit_code'] == 0 and policies == ['org.nanoreborn.nvpmodel.policy']}


@check('systemd_unit_verify', tools=['systemd-analyze'])
def check_systemd_unit_verify(c):
    pl = c.pl
    u = run(['systemd-analyze', 'verify', '--man=no', pl / 'usr/lib/systemd/system/nvpmodel.service',
             pl / 'usr/lib/systemd/system/jnr-header-sfio.service', pl / 'usr/lib/systemd/system/jnr-clock-rates.socket'])
    errs = [l for l in (u['stdout'] + u['stderr']).splitlines()
            if any(n in l for n in ('nvpmodel.service', 'jnr-header-sfio.service', 'jnr-clock-rates'))]
    # on the host the ExecStart binary is not at /usr/sbin; accept only that message, for a binary the kit ships
    other = [l for l in errs if not (re.search(r'Command (/\S+) is not executable', l) and
                                     (pl / re.search(r'Command (/\S+) is', l).group(1).lstrip('/')).exists())]
    return {'exit_code': u['exit_code'], 'out': (u['stdout'] + u['stderr'])[-800:],
            'accepted_host_only_messages': [l for l in errs if l not in other], 'pass': not other}


@check('gschema_override', tools=['glib-compile-schemas', 'gsettings'])
def check_gschema_override(c):
    pl, work = c.pl, c.work
    # gschema override: strict compile against the locked schemas, then precedence over ubuntu-settings
    sd = work / 'schemas'
    sd.mkdir()
    lockv = {e['package']: e['version'] for e in gnome_lock()}
    xs = {}
    v2v = {e['package']: e['version'] for e in app_lock()['lock']}
    for pkg in ('gsettings-desktop-schemas', 'gnome-shell-common', 'libgdm1', 'ubuntu-settings'):
        deb, e = fetch_deb(pkg, lockv.get(pkg) or v2v.get(pkg))
        d = work / ('deb-' + pkg)
        subprocess.run(['dpkg-deb', '-x', str(deb), str(d)], check=True)
        xs[pkg] = e['version']
        for f in (d / 'usr/share/glib-2.0/schemas').glob('*.xml'):
            shutil.copyfile(f, sd / f.name)
    strict = work / 'strict'
    shutil.copytree(sd, strict)
    ov = '90_nano-reborn-jetson-desktop.gschema.override'
    shutil.copyfile(pl / 'usr/share/glib-2.0/schemas' / ov, strict / ov)
    s1 = run(['glib-compile-schemas', '--strict', strict])
    shutil.copyfile(work / 'deb-ubuntu-settings/usr/share/glib-2.0/schemas/10_ubuntu-settings.gschema.override',
                    sd / '10_ubuntu-settings.gschema.override')
    shutil.copyfile(pl / 'usr/share/glib-2.0/schemas' / ov, sd / ov)
    s2 = run(['glib-compile-schemas', sd])

    def gget(desktop, schema, key):
        env = {'PATH': '/usr/bin:/bin', 'HOME': str(work), 'GSETTINGS_SCHEMA_DIR': str(sd), 'GSETTINGS_BACKEND': 'memory',
               'XDG_CURRENT_DESKTOP': desktop}
        return run(['gsettings', 'get', schema, key], env=env)['stdout'].strip()
    W = WALLPAPER_URI
    vals = {f'{d}:{s}.{k}': gget(d, s, k) for d in ('ubuntu:GNOME', 'GNOME', 'GNOME-Greeter:GNOME')
            for s, k in (('org.gnome.desktop.background', 'picture-uri'), ('org.gnome.desktop.background', 'picture-uri-dark'),
                         ('org.gnome.desktop.screensaver', 'picture-uri'), ('org.gnome.login-screen', 'logo'),
                         ('org.gnome.shell', 'favorite-apps'))}
    return {'schema_debs': xs, 'strict_compile_rc': s1['exit_code'], 'strict_stderr': s1['stderr'][-500:],
            'with_ubuntu_settings_rc': s2['exit_code'], 'values': vals,
            'pass': s1['exit_code'] == 0 and s2['exit_code'] == 0 and
            all(vals[f'{d}:org.gnome.desktop.background.picture-uri{x}'] == W
                for d in ('ubuntu:GNOME', 'GNOME', 'GNOME-Greeter:GNOME') for x in ('', '-dark')) and
            all(vals[f'{d}:org.gnome.desktop.screensaver.picture-uri'] == W for d in ('ubuntu:GNOME', 'GNOME')) and
            vals['GNOME-Greeter:GNOME:org.gnome.login-screen.logo'] == LOGIN_LOGO and
            str(DOCK) == vals['ubuntu:GNOME:org.gnome.shell.favorite-apps']}


@check('install_uninstall_roundtrip', tools=['unshare', 'glib-compile-schemas', 'systemctl'])
def check_install_uninstall_roundtrip(c):
    kit, work = c.kit, c.work
    # install -> verify -> uninstall round trip into a fake root (user namespace root, --root mode)
    fr = work / 'fakeroot'
    for d in ('usr/share/glib-2.0/schemas', 'etc', 'var/lib/dpkg', 'usr/lib/systemd/system', 'boot'):
        (fr / d).mkdir(parents=True, exist_ok=True)
    (fr / 'var/lib/dpkg/status').write_text('')
    (fr / 'var/lib/dpkg/diversions').write_text('')
    (fr / 'etc/existing-marker').write_text('x')
    pre = {str(p.relative_to(fr)): sha(p) for p in fr.rglob('*') if p.is_file()}
    script = (f'set -e; cd {kit}; sh ./jd-install.sh --root {fr} > {work}/inst.log 2>&1; '
              f'sh ./jd-install.sh --root {fr} > {work}/inst2.log 2>&1; '
              f'find {fr} -type f | wc -l > {work}/count.txt; '
              f'sh {fr}/var/lib/jetson-desktop/jd-uninstall.sh --root {fr} > {work}/uninst.log 2>&1')
    rt = run(['unshare', '-r', 'sh', '-c', script], timeout=600)
    post = {str(p.relative_to(fr)): sha(p) for p in fr.rglob('*') if p.is_file()
            and 'var/lib/jetson-desktop.removed' not in str(p) and not str(p).endswith('gschemas.compiled')
            and not str(p.relative_to(fr)).startswith('var/lib/dpkg/diversions-old')}
    leftover = sorted(set(post) - set(pre))
    return {
        'class': 'build host: user-namespace root, --root mode (no apt, systemctl --root)', 'exit_code': rt['exit_code'],
        'stderr': rt['stderr'][-800:], 'install_log': (work / 'inst.log').read_text()[-800:] if (work / 'inst.log').exists() else '',
        'reinstall_verify_log': (work / 'inst2.log').read_text()[-300:] if (work / 'inst2.log').exists() else '',
        'files_in_root_after_install': (work / 'count.txt').read_text().strip() if (work / 'count.txt').exists() else None,
        'uninstall_log': (work / 'uninst.log').read_text()[-800:] if (work / 'uninst.log').exists() else '',
        'leftover_files': leftover, 'pre_files_unchanged': all(post.get(k) == v for k, v in pre.items()),
        'pass': rt['exit_code'] == 0 and not leftover and all(post.get(k) == v for k, v in pre.items())}


@check('nvpmodel_modes')
def check_nvpmodel_modes(c):
    pl, work = c.pl, c.work
    # the power modes: set, saved, and set again as the boot unit does, by the kit's own nvpmodel
    pm = {}
    for mode, name, cpus, cpu, gpu in (('1', '5W', '1100', '918000', '614400000'),
                                       ('0', 'MAXN', '1111', CPU_T72.split()[-1], '921600000')):
        fr_ = work / ('nvpmodel' + mode)

        def state(root=fr_):
            return (''.join((root / f'sys/devices/system/cpu/cpu{i}/online').read_text().strip() for i in range(4)),
                    (root / 'sys/devices/system/cpu/cpufreq/policy0/scaling_max_freq').read_text().strip(),
                    (root / 'sys/class/devfreq/57000000.gpu/max_freq').read_text().strip(),
                    (root / 'sys/kernel/debug/emc/max_rate').read_text().strip())
        fake_sysfs(fr_, CPU_T72)
        nv = (fr_, pl / 'usr/sbin/nvpmodel', '--config', pl / NVPM_CONF)
        a, q = power_tool(*nv, '-m', mode), power_tool(*nv, '-q')
        after_set = state()
        shutil.rmtree(fr_ / 'sys')
        fake_sysfs(fr_, CPU_T72)              # a restart: the limits are gone, the saved mode is not
        r = power_tool(*nv, '--restore', '--skip-missing')
        after_restore = state()
        pm[mode] = {'set_rc': a['exit_code'], 'set_stderr': a['stderr'][-500:], 'query': q['stdout'].strip(),
                    'restore_rc': r['exit_code'], 'state': after_set, 'state_after_restore': after_restore,
                    'ok': a['exit_code'] == q['exit_code'] == r['exit_code'] == 0 and not a['stderr'] and
                    q['stdout'] == 'NV Power Mode: %s\n%s\n' % (name, mode) and
                    after_set == after_restore == (cpus, cpu, gpu, '1600000000')}
    return {'modes': pm, 'pass': all(v['ok'] for v in pm.values())}


@check('jetson_clocks_fake_sysfs')
def check_jetson_clocks_fake_sysfs(c):
    pl, work = c.pl, c.work
    # jetson_clocks on a fake sysfs
    fs = work / 'jcsys'
    fake_sysfs(fs, CPU_T72)
    jc = pl / 'usr/bin/jetson_clocks'

    def clocks():
        return {'cpu_min': (fs / 'sys/devices/system/cpu/cpufreq/policy0/scaling_min_freq').read_text().strip(),
                'gpu_min': (fs / 'sys/class/devfreq/57000000.gpu/min_freq').read_text().strip(),
                'gpu_power': (fs / 'sys/devices/platform/57000000.gpu/power/control').read_text().strip(),
                'emc_min': (fs / 'sys/kernel/debug/emc/min_rate').read_text().strip(),
                'idle0_disable': (fs / 'sys/devices/system/cpu/cpu0/cpuidle/state0/disable').read_text().strip(),
                'idle1_disable': (fs / 'sys/devices/system/cpu/cpu0/cpuidle/state1/disable').read_text().strip()}
    before = clocks()
    st = power_tool(fs, jc, '--store', work / 'clocks.conf')
    ap = power_tool(fs, jc)
    pinned = clocks()
    rs = power_tool(fs, jc, '--restore', work / 'clocks.conf')
    restored = clocks()
    return {'class': 'build host', 'store_rc': st['exit_code'], 'apply_rc': ap['exit_code'],
            'restore_rc': rs['exit_code'], 'pinned': pinned, 'restored': restored,
            'stored': (work / 'clocks.conf').read_text() if (work / 'clocks.conf').exists() else '',
            'pass': st['exit_code'] == 0 and ap['exit_code'] == 0 and rs['exit_code'] == 0 and
            pinned == {'cpu_min': CPU_T72.split()[-1], 'gpu_min': '921600000', 'gpu_power': 'on',
                       'emc_min': '1600000000', 'idle0_disable': '0', 'idle1_disable': '1'} and
            restored == before}


@check('tegrastats_fake_sysfs')
def check_tegrastats_fake_sysfs(c):
    pl = c.pl
    work = c.work
    fs = work / 'tssys'
    fake_sysfs(fs, CPU_T72)
    (fs / 'proc/meminfo').write_text('MemTotal: 4050000 kB\nMemAvailable: 2900000 kB\nSwapTotal: 0 kB\nSwapFree: 0 kB\n'
                                     'SwapCached: 0 kB\n')
    (fs / 'proc/stat').write_text(''.join(f'cpu{i} 100 0 100 800 0 0 0 0 0 0\n' for i in range(4)))
    (fs / 'sys/devices/platform/57000000.gpu/load').write_text('570\n')
    ts = run([sys.executable, '-I', pl / 'usr/bin/tegrastats', '--sysroot', fs, '--interval', '10', '--count', '2'])
    return {'class': 'build host', 'exit_code': ts['exit_code'], 'lines': ts['stdout'].splitlines(),
            'pass': ts['exit_code'] == 0 and len(ts['stdout'].splitlines()) == 2 and
            all('GR3D_FREQ 57%@76' in l and 'RAM ' in l for l in ts['stdout'].splitlines())}


@check('graphics_demos_closure')
def check_graphics_demos_closure(c):
    pl = c.pl
    # graphics demos: every NEEDED soname is provided by the image (glvnd and the R36 graphics bundle) or the GNOME lock set
    provided = {'libm.so.6', 'libc.so.6', 'ld-linux-aarch64.so.1', 'libEGL.so.1', 'libGLESv2.so.2', 'libX11.so.6',
                'libxkbcommon.so.0', 'libwayland-client.so.0', 'libwayland-egl.so.1'}
    lockp = set(re.findall(r'^Package: (\S+)$', base_status(), re.M))
    needed = {k: v['needed'] for k, v in json.loads(json.dumps(
        {f'{ws}/{b}': {'needed': readelf_needed(pl / 'opt/nvidia/graphics_demos' / ws / b)}
         for ws in GD_WINSYS for b in GD_DEMOS.values()})).items()}
    return {'needed': needed, 'providers_in_full_or_gnome_lock':
            {p: p in lockp for p in ('libxkbcommon0', 'libwayland-client0', 'libwayland-egl1', 'libx11-6')},
            'pass': all(set(v) <= provided for v in needed.values()) and
            all(p in lockp for p in ('libxkbcommon0', 'libwayland-client0', 'libwayland-egl1', 'libx11-6'))}


@check('graphics_demos_qemu_load')
def check_graphics_demos_qemu_load(c):
    pl = c.pl
    # under QEMU each demo binary loads with the arm64 Noble libraries and reaches its own window-system connect
    lp = ':'.join(str(RUNTIME_LAYERS / l / 'usr/lib/aarch64-linux-gnu') for l in GD_LINK_LIBS)
    ql = {}
    for ws in GD_WINSYS:
        for b in GD_DEMOS.values():
            q = run(['env', '-i', 'PATH=/usr/bin:/bin', 'XDG_RUNTIME_DIR=/nonexistent', QEMU, '-L', BASE_ROOTFS,
                     '-E', 'LD_LIBRARY_PATH=' + lp, pl / 'opt/nvidia/graphics_demos' / ws / b], timeout=120)
            first = (q['stdout'] + q['stderr']).strip().splitlines()[:1]
            ql[f'{ws}/{b}'] = first[0] if first else ''
    return {
        'class': 'QEMU: qemu-aarch64 with the Noble arm64 runtime layers; no display, so each must stop at its connect',
        'first_line': ql, 'pass': all(v == ('connect to a wayland socket failed.' if k.startswith('wayland/')
                   else 'X failed to open display.') for k, v in ql.items())}


@check('jetson_io')
def check_jetson_io(c):
    return jetson_io_test(c.pl / 'opt/nvidia/jetson-io', c.pl / 'boot' / JNR_DTBO, c.work / 'jio')


@check('webkit_shim', tools=['gcc'])
def check_webkit_shim(c):
    return webkit_shim_check(c.kit, c.work)


@check('header_sfio')
def check_header_sfio(c):
    tbl, mism = header_pads_table()
    pads = c.pl / 'usr/share/jetson-desktop/header-pads.tsv'
    same = tbl == pads.read_text() and not mism
    sim = header_sfio_sim(c.pl / 'usr/libexec/jetson-desktop/header-sfio', pads, c.work)
    return {'table_matches_jetson_io_and_upstream': same, 'mismatches': mism, 'sim': sim, 'pass': same and sim['pass']}


@check('test_clip_mp4')
def check_test_clip_mp4(c):
    clip = c.kit / 'testdata' / CLIP_NAME
    own, demux = mp4_selfcheck(clip.read_bytes()), mp4_qemu_demux(clip, c.work / 'clip')
    return {'selfcheck': own, 'demux': demux, 'pass': own['pass'] and demux['pass']}


@check('test_vector')
def check_test_vector(c):
    kit = c.kit
    return {'pass': h264_ipcm_selfcheck((kit / 'testdata/ipcm-192x128.h264').read_bytes())['pass'] and
            h264_ipcm_selfcheck((kit / 'testdata/ipcm-128x96-8s.h264').read_bytes(), 128, 96)['pass']}


@check('v2_lock')
def check_v2_lock(c):
    kit = c.kit
    lk = app_lock()
    mesa = re.compile(r'mesa|vulkan-drivers|lavapipe|gallium|swrast|libllvm|libgl1-mesa|libegl-mesa|libgbm')
    return {'packages': len(lk['lock']), 'download_bytes': lk['download_bytes'], 'installed_kib': lk['installed_kib'],
            'thirdparty': lk['thirdparty_packages'], 'mesa_like_in_lock': [e['package'] for e in lk['lock'] if mesa.search(e['package'])],
            'lock_txt_in_kit_equal': (kit / 'lock.txt').read_text().split() == lk['lock_txt'],
            'pass': not [e for e in lk['lock'] if mesa.search(e['package'])] and
            (kit / 'lock.txt').read_text().split() == lk['lock_txt']}


@check('v2_apps_dock_defaults')
def check_v2_apps_dock_defaults(c):
    kit, pl = c.kit, c.pl
    known = desktop_ids()
    rows = [l.split('\t') for l in (kit / 'apps.tsv').read_text().splitlines()]
    mime = [x for l in (pl / 'etc/xdg/mimeapps.list').read_text().splitlines() if '=' in l for x in l.split('=', 1)[1].split(';') if x]
    ov = (pl / 'usr/share/glib-2.0/schemas/90_nano-reborn-jetson-desktop.gschema.override').read_text()
    return {'apps': len(rows), 'browser_rows': [r[0] for r in rows if r[3] == 'browser'],
            'dock_in_override': all(d in ov for d in DOCK), 'dock_known': all(d in known for d in DOCK),
            'mime_defaults_known': all(m in known for m in mime),
            'pass': len(rows) == len(APP_TABLE) and all(len(r) == 5 for r in rows) and
            all(d in ov for d in DOCK) and all(d in known for d in DOCK) and all(m in known for m in mime)}


@check('v2_testdata')
def check_v2_testdata(c):
    kit = c.kit
    import wave
    import xml.dom.minidom
    with wave.open(str(kit / 'testdata/tone-440hz-6s.wav')) as w:
        wav_ok = w.getnframes() == 16000 * 6 and w.getframerate() == 16000
    page = (kit / 'testdata/jd-page/index.html').read_text()
    xml.dom.minidom.parse(str(kit / 'testdata/jd-test.fodt'))
    return {'wav_ok': wav_ok, 'page_markers': all(m in page for m in ('/ok-js', '/webgl?renderer=', '/ok-https')),
            'fodt_xml_ok': True, 'pass': wav_ok and all(m in page for m in ('/ok-js', '/webgl?renderer=', '/ok-https'))}


@check('shipped_inrelease_signatures', tools=['gpgv'])
def check_shipped_inrelease_signatures(c):
    kit, pl = c.kit, c.pl
    # every shipped InRelease against the shipped keyring, with the installer's own commands. The exit code decides: for the
    # Mozilla Team PPA, which has two signatures, gpgv can print 'Good signature' and still end with 2
    sig = {}
    for s_ in ('noble', 'noble-updates', 'noble-security'):
        g = run(['gpgv', '--keyring', '/usr/share/keyrings/ubuntu-archive-keyring.gpg', kit / 'apt' / s_ / 'InRelease'])
        sig[f'ubuntu/{s_}'] = {'rc': g['exit_code']}
    for line in (kit / 'apt/thirdparty.txt').read_text().splitlines():
        name, url, suite, fpr = line.split()
        g = run(['sh', kit / 'jd-verify-inrelease.sh', pl / f'etc/apt/keyrings/jetson-desktop-{name}.gpg',
                 kit / f'apt/thirdparty/{name}/InRelease', fpr])
        h = sha(kit / f'apt/thirdparty/{name}/Packages')
        sig[name] = {'rc': g['exit_code'], 'out': (g['stdout'] + g['stderr']).strip(), 'fingerprint': fpr,
                     'packages_listed': re.search(rf' {h} +\d+ main/binary-arm64/Packages$',
                                                  (kit / f'apt/thirdparty/{name}/InRelease').read_text(), re.M) is not None}
    return {'class': 'build host: the installer verification commands on the kit files',
            'results': sig, 'pass': all(v['rc'] == 0 for v in sig.values()) and
            all(v.get('packages_listed', True) for v in sig.values())}


@check('offline_repo', tools=['apt-get'])
def check_offline_repo(c):
    return offline_repo_check(c.kit, c.work)


@check('vkwsi_host', tools=['gcc', 'curl'], build=VKWSI_HOST_NEEDS, files={HOST_LVP_ICD: 'mesa-vulkan-drivers'})
def check_vkwsi_host(c):
    return host_vkwsi_checks(c.work)


@check('vkwsi_qemu')
def check_vkwsi_qemu(c):
    return qemu_vkwsi(c.kit, _VKWSI_INTERNAL, c.work)


@check('gnome_software_override', tools=['glib-compile-schemas', 'gsettings'])
def check_gnome_software_override(c):
    return gs_override_check(c.pl, c.work)


@check('conffile_mode_switch', tools=['unshare', 'glib-compile-schemas', 'systemctl'])
def check_conffile_mode_switch(c):
    return conffile_check(c.kit, c.work)


@check('gdm_dropin_sim', tools=['systemctl'])
def check_gdm_dropin_sim(c):
    return gdm_dropin_sim()


@check('v286_fixes')
def check_v286_fixes(c):
    return v286_checks(c.kit, c.work)


@check('v289_vk_screenshot')
def check_v289_vk_screenshot(c):
    return v289_checks(c.kit, c.work)


@check('v2_thirdparty_pins')
def check_v2_thirdparty_pins(c):
    pl = c.pl
    pref = (pl / 'etc/apt/preferences.d/50-jetson-desktop-thirdparty.pref').read_text()
    return {'pass': pref.count('Pin-Priority: 1001') == 3 and pref.count('Pin-Priority: -1') == 5 and 'Pin: release o=Ubuntu' in pref and
            'Package: snapd' in pref}


# ---------------- checks of the helpers of the test on the board ----------------
def png_rgb(path, w, h, pixel):
    """write an 8-bit RGB PNG (filter 0) whose pixel(x, y) -> (r, g, b)"""
    import struct as st
    import zlib as zl
    raw = b''.join(b'\0' + bytes(c for x in range(w) for c in pixel(x, y)) for y in range(h))

    def chunk(t, d):
        return st.pack('>I', len(d)) + t + d + st.pack('>I', zl.crc32(t + d) & 0xffffffff)
    Path(path).write_bytes(b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', st.pack('>IIBBBBB', w, h, 8, 2, 0, 0, 0)) +
                           chunk(b'IDAT', zl.compress(raw)) + chunk(b'IEND', b''))


def v289_checks(kit, work):
    """The kit's screenshot checker on synthetic screens (exact, partly covered, mis-tiled, hidden), and the lines of
    jd-batch.sh that take the screenshot: it must come while the client still draws, and a dialog over the window must not
    count as a wrong picture."""
    work = Path(work) / 'v289'
    work.mkdir(parents=True, exist_ok=True)
    W, H, ox, oy = 256, 192, 832, 444
    q = [(255, 0, 0), (0, 255, 0), (0, 0, 255), (0x20, 0x40, 0x80)]

    def win(x, y):
        if ox <= x < ox + W and oy <= y < oy + H:
            return q[((y - oy) >= H // 2) * 2 + ((x - ox) >= W // 2)]
        return (60, 20, 80)

    def cover(x0, y0, x1, y1, inner):
        return lambda x, y: ((250, 250, 250) if (x + y) % 7 else (30, 30, 30)) if x0 <= x < x1 and y0 <= y < y1 else inner(x, y)

    def tiled(x, y):
        if ox <= x < ox + W and oy <= y < oy + H:
            xx = ((x - ox) // 16 * 37 % (W // 16)) * 16 + (x - ox) % 16
            yy = ((y - oy) + (x - ox) // 16 * 8) % H
            return q[(yy >= H // 2) * 2 + (xx >= W // 2)]
        return win(x, y)
    cases = {'exact': (win, 0, 'result=ok'), 'dialog_over_part': (cover(950, 500, 1300, 800, win), 4, 'result=obscured'),
             'dialog_over_red_top_left': (cover(700, 300, 900, 480, win), 4, 'result=obscured'),
             'hidden_by_dialog': (cover(700, 300, 1200, 750, win), 1, 'reason=no_window_quadrant_visible'),
             'mis_tiled': (tiled, 1, 'reason=window_colours_scrambled'),
             'mis_tiled_and_covered': (cover(1000, 560, 1200, 700, tiled), 1, 'reason=window_colours_scrambled')}
    res = {}
    for n, (f, want, mark) in cases.items():
        png_rgb(work / f'{n}.png', 1920, 1080, f)
        x = run([sys.executable, '-I', kit / 'jd_ppmcheck.py', 'screen', work / f'{n}.png', str(W), str(H)])
        out = x['stdout'].strip()
        res[n] = {'rc': x['exit_code'], 'out': out.split(' ', 3)[-1], 'ok': x['exit_code'] == want and mark in out}
    bt = (kit / 'jd-batch.sh').read_text()
    fn = lambda name: (re.search(r'^%s\(\) \{.*?^\}' % name, bt, re.S | re.M) or re.search('$^', '')).group(0)  # noqa: E731
    pat, vr = fn('s_vulkan_present_pattern'), fn('vk_run')
    wiring = {
        'no_loop_count_trigger': '$((VK_SHOT * 10))' not in bt,
        'wall_time_and_confirmed_presentation': '-ge $((VK_SHOT * 1000))' in vr and 'feedback_presented)" -gt 0' in vr,
        'attempt_log': 'shot-vk-$sl.attempts' in fn('vk_shot') and 'err=$(tr' in fn('vk_shot'),
        'bounded_retries': '${VK_SHOT_TMO:-10}' in fn('vk_shot'),
        # 10800 frames under a 240 s client cap: a screenshot of two displays took 25.9 s, longer than 1800 frames last
        'pattern_client_outlives_shot': '--frames 10800' in pat and 'vk_common_ok 10800' in pat and 'VK_RTMAX=240;' in pat,
        # the screenshot cap is 60 s: screenshots on the Nano took up to 26.5 s
        'screenshot_cap_60s': 'RTMAX=${VK_SHOT_RTMAX:-60} in_session gnome-screenshot' in fn('vk_shot') and 'RTMAX=8 ' not in fn('vk_shot'),
        'direct_client_outlives_shot': '--frames 1800' in fn('s_diag_vulkan_direct'),
        'pass_criterion_unchanged': 'REASON=direct_screen_pattern_mismatch_set_mode_shm; return 1' in pat
                                    and 'jd_ppmcheck.py" pattern "$RUN/vk-pattern.100.ppm"' in pat,
        'obscured_distinct_blocked': 'direct:obscured) SKIPRES=BLOCKED; REASON=screen_obscured_direct_$SHOT_WHY' in pat,
    }
    return {'class': 'build host: the kit checker on synthetic 1920x1080 screens; lines of jd-batch.sh', 'screen': res,
            'batch_wiring': wiring, 'pass': all(v['ok'] for v in res.values()) and all(wiring.values())}


FAKE_ATSPI = """
import os, sys, types
class Acc:
    def __init__(self, role, name='', text='', kids=(), pid=0):
        self.role, self.name, self.text, self.kids, self.pid = role, name, text, list(kids), pid
    def get_name(self): return self.name
    def get_role_name(self): return self.role
    def get_process_id(self): return self.pid
    def get_child_count(self): return len(self.kids)
    def get_child_at_index(self, i): return self.kids[i]
    def get_text_iface(self):
        if not self.text: return None
        t = types.SimpleNamespace()
        t.get_character_count = lambda: len(self.text)
        t.get_text = lambda a, b: self.text[a:b]
        return t
def tree(case):
    pid = int(os.environ['FAKE_PID'])
    doc = {'title_only_in_chrome': Acc('document web', kids=[Acc('paragraph', text='')]),
           'title_in_document': Acc('document web', kids=[Acc('heading', text='Ubuntu Desktop Guide'),
                                                        Acc('link', name='Desktop', text='Desktop')]),
           'marker_in_document': Acc('document web', kids=[Acc('heading', text='Nano Reborn help test'),
                                                         Acc('paragraph', text='JNR-YELP-CONTENT-4711')])}[case]
    frame = Acc('frame', name='Ubuntu Desktop Guide', kids=[Acc('panel', kids=[doc])])
    return Acc('desktop frame', kids=[Acc('application', name='yelp', kids=[frame], pid=pid)])
gi = types.ModuleType('gi'); gi.require_version = lambda *a: None
rep = types.ModuleType('gi.repository')
rep.Atspi = types.SimpleNamespace(get_desktop=lambda i: tree(os.environ['FAKE_CASE']))
gi.repository = rep
sys.modules['gi'] = gi; sys.modules['gi.repository'] = rep
script = sys.argv[1]; sys.argv = sys.argv[1:]
exec(compile(open(script).read(), script, 'exec'))
"""


def v286_checks(kit, work):
    """nvgstcapture-1.0 without HOME, the X11 platform of graphics-demos in its own process only, the helpers of the yelp test
    (window pixel score, AT-SPI document-only search), the optional yelp environment, and the lines of jd-batch.sh for them."""
    kit, work = Path(kit), Path(work) / 'v286'
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)
    pl = kit / 'payload'
    r = {}
    # 1. nvgstcapture-1.0 wrapper without HOME (Noble path: --help)
    w = (pl / 'usr/bin/nvgstcapture-1.0').read_text()
    b = work / 'bin'
    b.mkdir()
    (b / 'nvgst').write_text('#!/bin/sh\necho "BIN reg=${GST_REGISTRY_1_0:-none} $*"\n')
    (b / 'getent').write_text(f'#!/bin/sh\n[ "$1" = passwd ] && echo "u:x:$2:1000::{work}/pwhome:/bin/sh"\n')
    for f in ('nvgst', 'getent'):
        (b / f).chmod(0o755)
    (work / 'wrap').write_text(w.replace('BIN=/opt/nvidia/jetson-desktop/nvgst/bin/nvgstcapture-1.0\n', f'BIN={b}/nvgst\n'))
    path = f'{b}:/usr/bin:/bin'
    cases = {'no_home': ({'PATH': path}, f'{work}/pwhome/.cache/jetson-desktop/gst-registry-nvgstcapture.bin'),
             'home': ({'PATH': path, 'HOME': str(work / 'h')}, f'{work}/h/.cache/jetson-desktop/gst-registry-nvgstcapture.bin'),
             'xdg_cache': ({'PATH': path, 'XDG_CACHE_HOME': str(work / 'xc')}, f'{work}/xc/jetson-desktop/gst-registry-nvgstcapture.bin')}
    nv = {}
    for k, (env, want) in cases.items():
        x = subprocess.run(['sh', str(work / 'wrap'), '--help'], env=env, capture_output=True, text=True)
        nv[k] = {'rc': x.returncode, 'stdout': x.stdout.strip(), 'stderr': x.stderr.strip()[-300:],
                 'ok': x.returncode == 0 and x.stdout.strip() == f'BIN reg={want} --help'}
    old = subprocess.run(['sh', '-uc', 'c="${XDG_CACHE_HOME:-$HOME/.cache}/jetson-desktop"; echo "$c"'], env={'PATH': '/usr/bin:/bin'},
                         capture_output=True, text=True)
    nv['v285_line_aborts_without_home'] = {'rc': old.returncode, 'ok': old.returncode != 0}
    r['nvgstcapture_without_home'] = nv
    # 2. graphics-demos: the jnr-egl-x11 Xlib platform for the X11 variant only, per process
    gd = (pl / 'usr/libexec/jetson-desktop/graphics-demos').read_text()
    eglx = work / 'eglx'
    (work / 'gd').write_text(gd.replace('EGLX=/opt/nano-reborn/sdk-kit/egl-x11\n', f'EGLX={eglx}\n'))
    plat = f'{eglx}/json/15_jnr_xlib.json'

    def gdenv(env):
        x = subprocess.run(['sh', str(work / 'gd'), '--env'], env=dict({'PATH': '/usr/bin:/bin'}, **env), capture_output=True, text=True)
        return x.stdout.strip()
    gde = {'not_installed_x11': (gdenv({}), 'ws=x11 platform_files= egl_platform=')}
    (eglx / 'json').mkdir(parents=True)
    (eglx / 'lib').mkdir()
    (eglx / 'json/15_jnr_xlib.json').write_text('{}\n')
    (eglx / 'lib/libjnr-egl-xlib.so.1').write_text('')
    gde['x11'] = (gdenv({}), f'ws=x11 platform_files={plat} egl_platform=x11')
    gde['wayland'] = (gdenv({'WAYLAND_DISPLAY': 'wayland-0'}), 'ws=wayland platform_files= egl_platform=')
    gde['opt_out'] = (gdenv({'JNR_DEMOS_EGL_X11': '0'}), 'ws=x11 platform_files= egl_platform=')
    zen = re.search(r'demo_env\(\) \{.*?\n\}\n', gd, re.S)
    r['graphics_demos_env'] = {k: {'got': g, 'ok': g == want} for k, (g, want) in gde.items()}
    r['graphics_demos_env']['scoped_after_chooser'] = {'ok': bool(zen) and gd.index('choice=$(zenity') < gd.rindex('\ndemo_env\n')
                                                       and 'export __EGL' not in gd[:zen.start()]}
    # 3. window pixel score of the yelp test
    ppm = kit / 'jd_ppmcheck.py'
    blank, text = work / 'blank.png', work / 'text.png'
    hdr = lambda x, y: (0x30, 0x30, 0x30) if y < 48 else None   # noqa: E731
    png_rgb(blank, 320, 240, lambda x, y: hdr(x, y) or (0xfa, 0xfa, 0xfa))
    png_rgb(text, 320, 240, lambda x, y: hdr(x, y) or ((0x20, 0x20, 0x20) if (y // 6) % 3 == 0 and 20 < x < 260 and (x // 3) % 4 else
                                                    (0xfa, 0xfa, 0xfa)))
    pc = {}
    for n, f, want in (('blank', blank, 1), ('text', text, 0)):
        x = run([sys.executable, '-I', ppm, 'content', f])
        pc[n] = {'rc': x['exit_code'], 'out': x['stdout'].strip(), 'ok': x['exit_code'] == want}
    r['ppmcheck_content'] = pc
    # 4. AT-SPI document-only search (fake Atspi tree)
    fake = work / 'fake_atspi.py'
    fake.write_text(FAKE_ATSPI)
    af = kit / 'jd_atspi_find.py'
    at = {}
    for n, case, args, want in (
            ('chrome_title_not_content', 'title_only_in_chrome', ['--content', 'Desktop Guide'], (1, False, True)),
            ('chrome_title_legacy_mode', 'title_only_in_chrome', ['Desktop Guide'], (0, False, True)),
            ('control_title_in_document', 'title_in_document', ['--content', 'Desktop Guide'], (0, True, True)),
            ('page_marker_in_document', 'marker_in_document', ['--content', 'JNR-YELP-CONTENT-4711'], (0, True, True))):
        x = subprocess.run([sys.executable, '-I', str(fake), str(af), *args, '4242'], env={'FAKE_PID': '4242', 'FAKE_CASE': case,
                           'PATH': '/usr/bin:/bin'}, capture_output=True, text=True)
        try:
            d = json.loads(x.stdout.strip().splitlines()[-1])
        except (ValueError, IndexError):
            d = {}
        got = (x.returncode, d.get('found_in_content'), d.get('found_anywhere'))
        at[n] = {'got': list(got), 'dump': d.get('dump'), 'stderr': x.stderr[-300:], 'ok': got == want and bool(d.get('dump'))}
    r['atspi_content_search'] = at
    # 5. optional yelp environment: nothing shipped now; a selected environment gives a wrapper like Totem's + env file
    hook = {'shipped_now': (pl / 'usr/bin/yelp').exists() or (pl / 'etc/jetson-desktop/yelp.env').exists()}
    hp = work / 'hook'
    info = write_yelp_fix(hp, env=(('WEBKIT_DISABLE_DMABUF_RENDERER', '1'),), reason='test')
    real = work / 'yelp-real'
    real.write_text('#!/bin/sh\necho "dmabuf=${WEBKIT_DISABLE_DMABUF_RENDERER:-unset} $*"\n')
    real.chmod(0o755)
    wr = (hp / 'usr/bin/yelp').read_text().replace('/etc/jetson-desktop/yelp.env', str(hp / 'etc/jetson-desktop/yelp.env')) \
        .replace('/usr/lib/jetson-desktop-off/yelp', str(real))
    (work / 'yelp-wrap').write_text(wr)
    y1 = subprocess.run(['sh', str(work / 'yelp-wrap'), 'help:gnome-help'], env={'PATH': '/usr/bin:/bin'}, capture_output=True, text=True)
    y2 = subprocess.run(['sh', str(work / 'yelp-wrap'), 'x'], env={'PATH': '/usr/bin:/bin', 'WEBKIT_DISABLE_DMABUF_RENDERER': '0'},
                        capture_output=True, text=True)
    try:
        write_yelp_fix(work / 'bad', env=(('WEBKIT_X', '1; rm -rf /'),))
        bad_rejected = False
    except ValueError:
        bad_rejected = True
    inst = (kit / 'jd-install.sh').read_text()
    hook.update({'info': info, 'default_env': y1.stdout.strip(), 'caller_wins': y2.stdout.strip(), 'bad_value_rejected': bad_rejected,
                 'install_diverts_only_with_wrapper': '[ -f "$KIT/payload/usr/bin/yelp" ] && JD_DIVERTS="$JD_DIVERTS /usr/bin/yelp"' in inst})
    hook['ok'] = (not hook['shipped_now'] and hook['default_env'] == 'dmabuf=1 help:gnome-help' and hook['caller_wins'] == 'dmabuf=0 x'
                  and bad_rejected and hook['install_diverts_only_with_wrapper'] and os.access(hp / 'usr/bin/yelp', os.X_OK))
    r['yelp_fix_hook'] = hook
    # 6. the lines of jd-batch.sh
    bt = (kit / 'jd-batch.sh').read_text()
    m = re.search(r'^s_yelp_content\(\) \{.*?^\}', bt, re.S | re.M)
    yc = m.group(0) if m else ''
    yk = re.search(r'^yelp_check\(\) \{.*?^\}', bt, re.S | re.M)
    yk = yk.group(0) if yk else ''
    cl = re.search(r'^s_camera_launcher\(\) \{.*?^\}', bt, re.S | re.M)
    cl = cl.group(0) if cl else ''
    order = re.findall(r'^step (\S+) ', bt, re.M)
    wiring = {
        'no_ubuntu_help_control': 'ubuntu-help' not in yc and 'ubuntu-help' not in yk,
        'control_is_gnome_help_title': "YELP_CTL_URI=help:gnome-help YELP_CTL_MARK='Desktop Guide'" in bt,
        'content_only_search': 'jd_atspi_find.py" --content' in yk,
        'window_shot_at_20s': 'gnome-screenshot -w' in yk and '-lt 20' in yk and 'jd_ppmcheck.py" content' in yk,
        # only the default environment decides whether yelp passes; the variants are for diagnosis
        'variants_diagnostic_only': all(v in bt for v in ('nodmabuf:WEBKIT_DISABLE_DMABUF_RENDERER=1',
                                                          'nocomp:WEBKIT_DISABLE_COMPOSITING_MODE=1', 'x11:GDK_BACKEND=x11'))
                                    and 'if [ "${YELP_DIAG:-0}" = 1 ]' in yc and 'ptext=$YTEXT ppix=$YPIX' in yc,
        'gate_default_title_and_pixels': '[ "$gtext" = 1 ] && [ "$gpix" = ok ]' in yc
                                         and 'yelp_check gnome_help "$YELP_CTL_URI" "$YELP_CTL_MARK"; gtext=$YTEXT gpix=$YPIX' in yc,
        'gate_not_from_page_or_variants': '"$ptext" = 1' not in yc and '"$ppix" = ok' not in yc,
        'demos_x11_eglx_step': 'demos_x11_eglx' in order and order.index('demos_x11') < order.index('demos_x11_eglx'),
        'demos_eglx_uses_launcher_env': 'graphics-demos --env' in bt and 'eglx_stats' in bt,
        'camera_launcher_step': 'camera_launcher' in order and 'jetson-nv_camera.desktop' in cl and '$ISLAND/bin/nvgstcapture-1.0' in cl
                                and 'libgstnvegltransform' in cl,
        'capture_without_home': 'env -u HOME -u XDG_CACHE_HOME /usr/bin/nvgstcapture-1.0 --help' in bt,
    }
    r['batch_wiring'] = wiring
    oks = [v['ok'] for v in nv.values()] + [v['ok'] for v in r['graphics_demos_env'].values()] + \
        [v['ok'] for v in pc.values()] + [v['ok'] for v in at.values()] + [hook['ok']] + list(wiring.values())
    r['pass'] = all(oks)
    return r


def conffile_check(kit, work):
    """The user may change /etc/jnr-vkwsi.conf, for example to mode=shm, and a second run of the installer must accept that.
    It is a conffile -- install, edit it, re-run (verify passes and reports it), uninstall --root
    (the --keep-packages behaviour) keeps the edited file; a fresh install over an existing copy keeps it."""
    fr = Path(work) / 'conffile-root'
    for d in ('usr/share/glib-2.0/schemas', 'etc', 'var/lib/dpkg', 'usr/lib/systemd/system', 'boot'):
        (fr / d).mkdir(parents=True, exist_ok=True)
    (fr / 'var/lib/dpkg/status').write_text('')
    (fr / 'var/lib/dpkg/diversions').write_text('')
    cf = fr / 'etc/jnr-vkwsi.conf'
    script = (f'set -e; cd {kit}; sh ./jd-install.sh --root {fr} > {work}/cf-inst.log 2>&1; '
              f'sed -i "s/^mode=auto/mode=shm/" {cf}; '
              f'sh ./jd-install.sh --root {fr} > {work}/cf-inst2.log 2>&1; '
              f'sh {fr}/var/lib/jetson-desktop/jd-uninstall.sh --root {fr} > {work}/cf-uninst.log 2>&1; '
              f'sh ./jd-install.sh --root {fr} > {work}/cf-inst3.log 2>&1')
    rt = run(['unshare', '-r', 'sh', '-c', script], timeout=600)
    rd = lambda n: (Path(work) / n).read_text() if (Path(work) / n).exists() else ''
    shipped = (Path(kit) / 'payload/etc/jnr-vkwsi.conf').read_text()
    res = {'class': 'build host: user-namespace root, --root mode', 'exit_code': rt['exit_code'],
           # the installers' own lines only (systemctl lines carry the fake root path, which contains "conffile")
           'verify_log': [l for l in rd('cf-inst2.log').splitlines() if l.startswith('JD ') and
                          ('conffile ' in l or 'verif' in l)][-4:],
           'uninstall_log': [l for l in rd('cf-uninst.log').splitlines() if l.startswith('JDU conffile ')][-2:],
           'reinstall_log': [l for l in rd('cf-inst3.log').splitlines() if l.startswith('JD conffile ')][-2:],
           'shipped_default_mode_auto': 'mode=auto' in shipped,
           'edited_file_survives': cf.exists() and 'mode=shm' in cf.read_text()}
    res['pass'] = (rt['exit_code'] == 0 and res['shipped_default_mode_auto'] and res['edited_file_survives'] and
                   any('modified by the user (kept)' in l for l in res['verify_log']) and
                   any('exists: kept' in l for l in res['reinstall_log']))
    return res


def gdm_dropin_sim():
    """The failure to log in again under GDM and the systemd drop-in against it, with stand-in systemd --user units."""
    if run(['systemctl', '--user', 'is-system-running'])['stdout'].strip() not in ('running', 'degraded'):
        raise NotRun('no systemd --user manager on this host')
    r = run(['sh', EX / 'v2/jd_gdm_dropin_sim.sh'], timeout=300)
    return {'class': 'build host: systemd --user stand-in units (gdm/getty Conflicts=, the edition drop-in, systemd '
                     + run(['systemctl', '--version'])['stdout'].split()[1] + ')',
            'result': 'RUN', 'lines': re.findall(r'SIM .*', r['stdout']), 'exit_code': r['exit_code'],
            'pass': r['exit_code'] == 0 and len(re.findall(r'SIM .*match=yes', r['stdout'])) == 4}


def build_once(out, work):
    """Build the kit in OUT; WORK is an empty scratch folder that the checks read again."""
    out, work = Path(out), Path(work)
    out.mkdir(parents=True)
    kit = out / 'jetson-desktop-kit'
    kit.mkdir()
    shas = extract_stock(work / 'stock')
    facts = assemble(kit, work)
    facts['stock_inputs'] = shas
    (kit / 'MANIFEST.json').write_text(json.dumps(manifest(kit, facts), indent=1, sort_keys=True) + '\n')
    files = sorted(str(p.relative_to(kit)) for p in kit.rglob('*') if p.is_file() and not p.is_symlink())
    (kit / 'SHA256SUMS').write_text(''.join(f'{sha(kit / f)}  {f}\n' for f in files if f != 'SHA256SUMS'))
    return kit, gdk.det_tar_named(kit, out / 'jetson-desktop-kit.tar', 'jetson-desktop-kit'), facts


def fetch():
    """Everything the kit downloads -> facts about the indexes and keys."""
    facts = {'ubuntu_index': verify_index(), 'keys': fetch_keyrings(), 'thirdparty_index': thirdparty_index()}
    for n, e in enumerate(app_lock()['lock'], 1):
        fetch_row(e)
        if n % 50 == 0:
            print(f'{n} of {len(app_lock()["lock"])} packages', flush=True)
    desktop_ids()
    return facts


def cmd_kit(out):
    base = Path(out).resolve()
    if base.exists():
        raise SystemExit(f'{base} exists')
    res = {'class': 'host build and checks; not tested on a Jetson Nano', 'inputs': fetch(), 'started': utc()}
    # b first: extract_stock and build_vkwsi keep the paths of the last build, which the checks use
    with tempfile.TemporaryDirectory() as td:
        _, tar_sha2, _ = build_once(base / 'b', td)
    shutil.rmtree(base / 'b')
    with tempfile.TemporaryDirectory() as td:
        kit, tar_sha, facts = build_once(base / 'a', td)
        (base / 'lock.json').write_text(json.dumps(app_lock(), indent=1, sort_keys=True) + '\n')
        print('kit', base / 'a/jetson-desktop-kit.tar', tar_sha, flush=True)
        print('second build identical:', tar_sha == tar_sha2, flush=True)
        checks = host_checks(kit, Path(td) / 'checks')
    failed = failed_checks(checks)
    res.update({'tar': {'path': 'a/jetson-desktop-kit.tar', 'sha256': tar_sha, 'bytes': (base / 'a/jetson-desktop-kit.tar').stat().st_size},
                'reproducible': tar_sha == tar_sha2, 'checks': checks, 'facts': facts, 'failed': failed,
                'not_run': sorted(k for k, v in checks.items() if v.get('result') == 'not run'),
                'pass': tar_sha == tar_sha2 and not failed})
    (base / 'result.json').write_text(json.dumps(res, indent=1, sort_keys=True, default=str) + '\n')
    for k, v in sorted(checks.items()):
        print('%-28s %s' % (k, 'not run: ' + v['reason'] if v.get('result') == 'not run' else 'FAIL' if k in failed else 'PASS'))
    return 0 if res['pass'] else 1


def main(argv):
    if argv == ['fetch']:
        shutil.rmtree(TP_INDEX, ignore_errors=True)     # an old index names browsers that the publishers have replaced or deleted
        fetch()
        return 0
    if len(argv) == 2 and argv[0] == 'kit':
        return cmd_kit(argv[1])
    print(__doc__)
    return 2


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
