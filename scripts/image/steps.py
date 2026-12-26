# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Nano Reborn contributors
"""Build steps of the parts whose work is more than copying files. manifests/image-parts.json names them ("run").

Each function gets the Build of scripts/build-image.py: root, guest, values, work, edition, title, version, build_id,
epoch. The functions run in the order of the list, after the copies of their part.
"""
import gzip
import json
import os
import re
import subprocess
import tarfile
import urllib.parse
from pathlib import Path

import gpio_cleanup_fix
import image_content as content
import public_cleanup
import public_texts
import ubuntu_source_packages

from . import kernel, packages as pkg, texts as text, vendor
from .common import BuildError, TREE, sha256
from .parts import find

KIT = '/opt/nano-reborn/sdk-kit'
SITE = '/usr/local/lib/python3.12/dist-packages'
GROUPS = TREE / 'manifests/device-groups.json'
MULTIARCH = '/usr/lib/aarch64-linux-gnu'
DPKG_FILTER = '''# Nano Reborn: the image's own NVIDIA firmware (R32 tegra210 xusb/vic, the tegra21x set and its links) is
# authoritative; Ubuntu firmware packages never unpack files under nvidia/ (linux-firmware-misc ships tegra xusb/vic).
path-exclude=/lib/firmware/nvidia/*
path-exclude=/usr/lib/firmware/nvidia/*
'''
# package files that move aside: Mesa's GLX and GBM parts, bwrap (a wrapper takes its place), two desktop programs
MESA = ['/usr/share/glvnd/egl_vendor.d/50_mesa.json'] + [MULTIARCH + '/' + n for n in (
    'gbm/dri_gbm.so', 'libGLX_indirect.so.0', 'libGLX_mesa.so.0', 'libGLX_mesa.so.0.0.0')]
KIT_OFF = [MULTIARCH + '/gstreamer-1.0/libgstnvcodec.so', '/usr/bin/totem']


def setup_list(name):
    return json.loads((TREE / 'manifests/image-setup.json').read_text())[name]


def device_groups():
    """({group: number} of the udev rules, {group: number} of the image)."""
    d = json.loads(GROUPS.read_text())
    return d['groups'], {k: v['gid'] for k, v in d['image_groups']['groups'].items()}


# -- packages -----------------------------------------------------------------------------------------------------------
def packages(b):
    lock = json.loads(pkg.LOCK.read_text())
    kit = json.loads((TREE / 'artifacts/public-edition/desktop-kit/lock.json').read_text())
    rows = pkg.rows_for(lock, b.edition) + pkg.moving_rows(lock, kit)
    # Ubuntu's own PipeWire goes in first; the rebuilt one replaces it in the next part
    rows = sorted(rows + lock['rebuilt']['pipewire']['ubuntu'], key=lambda r: r['package'])
    pkg.fetch(lock, rows)
    b.root.source = 'Ubuntu Base'
    pkg.unpack_base(b.root, find('downloads/ubuntu-base-24.04.*-base-arm64.tar.gz', b.values))
    b.root.source = 'scripts/image/steps.py:DPKG_FILTER'
    b.root.put('/etc/dpkg/dpkg.cfg.d/50-jnr-no-nvidia-firmware', DPKG_FILTER)
    udev, image = device_groups()
    with b.guest() as g:
        pkg.undo_minimize(b.root, g)
        pkg.add_groups(g, dict(udev, **image))
        pkg.install(b.root, g, lock, rows, b.work)


def pipewire(b):
    debs = sorted((TREE / 'artifacts/pipewire-jnr1').glob('*.deb'))
    lock = json.loads(pkg.LOCK.read_text())
    want = {r['package'] for r in lock['rebuilt']['pipewire']['ubuntu']}
    have = {d.name.split('_')[0]: d for d in debs}
    if not want <= set(have):
        raise BuildError('artifacts/pipewire-jnr1 lacks %s' % ', '.join(sorted(want - set(have))))
    with b.guest() as g:
        g.run(['dpkg', '--force-unsafe-io', '--install'] + ['/run/jnr-debs/' + have[n].name for n in sorted(want)],
              binds=[(TREE / 'artifacts/pipewire-jnr1', '/run/jnr-debs')])


# -- system configuration ------------------------------------------------------------------------------------------------
def system_files(b):
    r, ed = b.root, b.edition
    name = 'nano-reborn-' + ed
    r.source = 'scripts/image/steps.py:system_files'
    r.put('/etc/fstab', text.fstab(b.title, b.values['partuuid']))
    r.put('/etc/hostname', name + '\n')
    r.put('/etc/hosts', text.hosts(name))
    r.put('/etc/machine-id', '')
    r.link('/var/lib/dbus/machine-id', '/etc/machine-id')
    # the first choice of the graphical setup is the language of the system; GNOME calls C.UTF-8 "Unspecified"
    r.put('/etc/locale.conf', 'LANG=en_US.UTF-8\n')
    r.link('/etc/default/locale', '../locale.conf')
    r.link('/etc/localtime', '/usr/share/zoneinfo/Etc/UTC')
    r.put('/etc/timezone', 'Etc/UTC\n')
    # an initramfs that the owner builds on the board must fit every kernel and card
    r.put('/etc/initramfs-tools/conf.d/nano-reborn', 'COMPRESS=gzip\nMODULES=most\nFSTYPE=ext4\nUMASK=0077\n')
    base = r.read('/etc/environment').decode()
    r.put('/etc/environment', content.etc_environment(base, ed).decode()
          + '# Nano Reborn desktop: X GL clients use NVIDIA libGLX_nvidia\n__GLX_VENDOR_LIBRARY_NAME=nvidia\n')
    for d in ('system', 'user'):
        r.put('/etc/systemd/%s.conf.d/60-nano-reborn-env.conf' % d, content.systemd_env(ed))
    r.put('/etc/profile.d/nano-reborn-sdk.sh', content.profile_d(ed))
    r.put(content.GST_RANK_ENVD, content.gst_rank_envd())
    r.put('/etc/adduser.conf', r.read('/etc/adduser.conf') + content.ADDUSER_EXTRA)
    udev, image = device_groups()
    for n, groups in (('device', udev), ('image', image)):
        r.put('/usr/lib/sysusers.d/nano-reborn-%s-groups.conf' % n, ''.join('g %s %d\n' % x for x in sorted(groups.items())))
    r.put(content.RELEASE_UPGRADES_PATH, content.release_upgrades_never(r.read(content.RELEASE_UPGRADES_PATH).decode()))
    # USB device mode with a small read-only drive that explains the login
    r.put(content.USB_DM_SCRIPT_PATH, content.USB_DM_SCRIPT.replace(b'Linux for Tegra', b'Jetson Nano'), 0o755)
    r.put(content.USB_DM_IMG_PATH, content.usb_dm_image(ed, b.build_id, b.epoch, TREE / content.USB_DM_TEXT_DIR))
    b.cleanup(public_cleanup.usb_readme_ops)
    # Ubuntu's archive in one file; the deb822 file stays beside it, switched off
    old = '/etc/apt/sources.list.d/ubuntu.sources'
    if r.exists(old):
        data = r.read(old)
        r.remove(old)
        r.put(old + '.disabled', data)
    r.put('/etc/apt/sources.list', text.APT_SOURCES)
    r.put('/etc/systemd/system/nano-reborn-ssh-host-keys.service', text.HOST_KEYS_UNIT)
    r.put('/etc/systemd/system/ssh.service.d/10-nano-reborn-host-keys.conf', text.HOST_KEYS_ORDER)
    r.put('/etc/ssh/sshd_config.d/10-nano-reborn.conf', 'PermitRootLogin no\nPasswordAuthentication no\n'
          'KbdInteractiveAuthentication no\nPubkeyAuthentication yes\n')
    for unit, why in (('jnr-header-sfio', 'the 40-pin SFIO pads exist only on the Jetson Nano (T210)'),
                      ('nvpmodel', 'Jetson Nano (T210) power modes only')):
        r.put('/etc/systemd/system/%s.service.d/50-jnr-tegra210-only.conf' % unit, text.tegra210_only(why))
    for p in content.DESKTOP_NETWORKD_REMOVE:
        if r.exists(p):
            r.remove(p)


def stock_tools(b):
    """rpcbind comes with the NFS client. Only NFS 2 and 3 mounts need it, and they start it: no open port before that."""
    for u in ('multi-user.target.wants/rpcbind.service', 'sockets.target.wants/rpcbind.socket'):
        b.root.remove('/etc/systemd/system/' + u)


def permission_rules(source, groups):
    """Jetson Linux's 99-tegra-devices.rules as plain permission lines. Programs that a rule starts are left out."""
    out = []
    for line in source.splitlines():
        m = re.fullmatch(r'KERNEL=="([A-Za-z0-9*._-]+)" OWNER="root" GROUP="([a-z]+)" MODE="0660"', line)
        if m:
            if m[2] not in groups:
                raise BuildError('udev rules: no group %s' % m[2])
            out.append('KERNEL=="%s", OWNER="root", GROUP="%s", MODE="0660"' % m.groups())
        elif line.strip() and not line.startswith('#') and not re.match(r'ACTION=="remove" |LABEL="|KERNEL=="[^"]+", RUN\+=', line):
            raise BuildError('udev rules: a line of another form: %r' % line)
    return '\n'.join(out) + '\n'


def device_permissions(b):
    deb = vendor.driver_package('nvidia-l4t-init')
    rules = vendor.members(deb, lambda n: n == '/etc/udev/rules.d/99-tegra-devices.rules')
    if len(rules) != 1:
        raise BuildError('%s has no 99-tegra-devices.rules' % deb.name)
    groups = {l.split(':')[0] for l in b.root.read('/etc/group').decode().splitlines()}
    body = next(iter(rules.values()))[0].decode()
    b.root.source = 'permissions of %s, scripts/public_edition/public_cleanup.py:udev_rewrite' % deb.name
    b.root.put(public_cleanup.UDEV_RULES, public_cleanup.udev_rewrite(permission_rules(body, groups))[0])


def desktop_files(b):
    r = b.root
    r.source = 'package file, moved aside by scripts/image/steps.py:desktop_files'
    for p in MESA:
        if r.exists(p):
            r.divert(p, '/usr/lib/jnr-mesa-off/' + p.rsplit('/', 1)[1])
    r.divert('/usr/bin/bwrap', '/usr/lib/jnr-bwrap/bwrap')
    r.source = 'examples/graphics_desktop/gnome/edition/jnr-bwrap'
    r.copy('/usr/bin/bwrap', TREE / r.source, 0o755)
    r.source = 'scripts/image/steps.py:desktop_files'
    r.put('/usr/share/glvnd/egl_vendor.d/10_nvidia.json', text.EGL_VENDOR)
    r.put('/etc/fwupd/fwupd.conf', content.fwupd_conf(['bnr_dp', 'kinetic_dp', 'synaptics_mst']),
          uid=r.owner('/etc/fwupd/fwupd.conf')[0], gid=r.owner('/etc/fwupd/fwupd.conf')[1],
          mode=r.mode('/etc/fwupd/fwupd.conf'))
    # Thunderbird is a transitional snap package in 24.04; the image has a launcher that installs it on first use
    mail = (('.gschema.override', "'thunderbird.desktop'", "'nano-reborn-mail.desktop'"),
            ('mimeapps.list', 'x-scheme-handler/mailto=thunderbird.desktop;',
             'x-scheme-handler/mailto=nano-reborn-mail.desktop;thunderbird.desktop;'),
            ('README-nano-reborn.txt', 'mail: Thunderbird.', 'mail: Thunderbird, installed on first use.'))
    for path in (public_cleanup.SCHEMA_OVERRIDE, public_cleanup.MIMEAPPS, public_texts.L4T):
        if not r.exists(path):
            continue
        old = r.read(path).decode()
        new = old
        for end, a, c in mail:
            if path.endswith(end):
                new = new.replace(a, c)
        if new != old:
            r.source = r.origin.get(path, 'desktop kit') + ', mail launcher'
            r.put(path, new)


def first_boot(b):
    r = b.root
    r.source = 'examples/oem_config'
    setup = setup_list('first_boot')
    for row in setup['files']:
        row = content.edition_row(row, b.edition)
        if 'gnome' in row.get('variants', ['gnome']):
            to = row['install']
            for path in [to] if isinstance(to, str) else to:
                r.copy(path, TREE / setup['files_dir'] / row['src'], int(row['mode'], 8))
    r.source = 'scripts/image/steps.py:first_boot'
    r.put('/var/lib/nano-reborn/oem-config.pending',
          'Nano Reborn: first-boot system configuration (oem-config) has not been completed\n')
    r.mkdir('/etc/skel/.config', 0o700)
    r.put('/etc/skel/.config/gnome-initial-setup-done', 'yes')
    r.put(public_texts.EULA_PDF, b'')          # the texts part writes the licence notice there
    wants = '/etc/systemd/system/graphical.target.wants/ubiquity.service'
    if r.exists(wants):
        r.remove(wants)


# -- NVIDIA driver and firmware ---------------------------------------------------------------------------------------
def _bundle(b, kind, pattern):
    src = find(pattern, b.values)
    base = '/opt/nvidia-gfx-' + kind
    r = b.root
    r.source = str(src.relative_to(TREE))
    r.copy_tree('%s/%s' % (base, src.name), src)
    r.source = 'state of the driver folder, scripts/image/steps.py'
    r.link(base + '/current', src.name)
    r.put(base + '/STATE', 'current=%s\nprevious=\n' % src.name)
    return src, base


FIRMWARE_LINKS = {'nvdec.bin': 'nvhost_nvdec020_ns.fw', 'nvenc.bin': 'nvhost_nvenc050.fw', 'vic04_ucode.bin': 'vic04_ucode.bin'}


def driver_r36(b):
    src, base = _bundle(b, 'r36', 'artifacts/public-edition/bundle-h9/gfx-r36-*')
    r = b.root
    r.put(base + '/SYSTEM_LINKS', ''.join('/usr/lib/firmware/nvidia/tegra210/%s ../../tegra21x/%s\n' % (n, t) for n, t in
                                          sorted(FIRMWARE_LINKS.items(), key=lambda x: ('vic' not in x[0], x[0]))))
    r.mkdir(base + '/bin')
    r.link(base + '/bin/jnr-r36-gfx', '../current/bin/jnr-r36-gfx')
    r.source = str((src / 'lib').relative_to(TREE))
    for n in ('libnvddk_2d_v2.so', 'libnvddk_vic.so', 'libnvjpeg.so', 'libnvmmlite_image.so', 'libnvosd.so'):
        r.copy('%s/r36/lib/%s' % (KIT, n), src / 'lib' / n, 0o644)
    r.source = 'scripts/image/texts.py:VULKAN_DRIVER'
    r.put('/etc/vulkan/icd.d/nvidia_icd.json', text.VULKAN_DRIVER)


def driver_r32(b):
    _, base = _bundle(b, 'r32', 'artifacts/public-edition/bundle-g5/gfx-r32-*')
    b.root.put(base + '/SYSTEM_LINKS', '')


def _xusb():
    deb = vendor.driver_package('nvidia-l4t-xusb-firmware')
    got = {k: v for k, v in vendor.members(deb).items() if k.endswith('/tegra21x_xusb_firmware') and isinstance(v, tuple)}
    if len(got) != 1:
        raise BuildError('%s: tegra21x_xusb_firmware not found' % deb.name)
    return deb, next(iter(got.values()))[0]


# texts of nvidia-l4t-firmware for firmware in the image that has more or other terms than the Jetson Linux licence
FIRMWARE_LICENCES = ('LICENSE.adsp', 'LICENSE.cypress_wifibt', 'LICENSE.realtek_8822ce_wifibt')


def firmware_licences(r, deb):
    got = vendor.members(deb, lambda n: n.startswith('/usr/share/doc/nvidia-tegra/LICENSE.'))
    texts = {}
    for path, (data, _) in got.items():
        name = path.rsplit('/', 1)[1]
        texts[name.removesuffix('.gz')] = gzip.decompress(data) if name.endswith('.gz') else data
    for name in FIRMWARE_LICENCES:
        if name not in texts:
            raise BuildError('%s has no %s' % (deb.name, name))
        r.source = '%s:/usr/share/doc/nvidia-tegra/%s' % (deb.name, name)
        r.put('%s/licenses/jetson-linux-firmware/%s' % (DOC, name), texts[name])


def firmware(b):
    r = b.root
    deb = vendor.driver_package('nvidia-l4t-firmware')
    for path, item in sorted(vendor.members(deb, lambda n: n.startswith('/lib/firmware/')).items()):
        r.source = '%s:%s' % (deb.name, path)
        if isinstance(item, str):
            r.link('/usr' + path, item)
        else:
            r.put('/usr' + path, *item)
    firmware_licences(r, deb)
    deb, data = _xusb()
    r.source = '%s:/lib/firmware/tegra21x_xusb_firmware' % deb.name
    r.put('/usr/lib/firmware/tegra21x_xusb_firmware', data)
    r.put('/usr/lib/firmware/nvidia/tegra210/xusb.bin', data)
    # the boot loader and the first seconds of the kernel read it unpacked
    zst = r.host('/usr/lib/firmware/rtl_nic/rtl8168h-2.fw.zst', follow=True)
    if not zst.is_file():
        raise BuildError('linux-firmware-realtek has no rtl8168h-2.fw.zst')
    before = r.snapshot()
    with b.guest() as g:
        g.run(['zstd', '-dq', '/usr/lib/firmware/rtl_nic/rtl8168h-2.fw.zst'])
    r.note_new(before, 'rtl8168h-2.fw.zst of the Ubuntu firmware package, unpacked')


def power_hints(b):
    """The R32.7.6 power hinting daemon in a folder of its own, started through the project's wrapper."""
    r, to = b.root, content.NVPHS_PREFIX
    where = {'nvidia-l4t-core': [(r'/usr/sbin/nvphsd', to + '/sbin/'), (r'/usr/lib/aarch64-linux-gnu/tegra/lib(nvphsd|nvgov_\w+)\.so', to + '/lib/')],
             'nvidia-l4t-init': [(r'/etc/nvphsd(_common)?\.conf', '/etc/'), (r'/etc/systemd/system/nvphs\.service', '/etc/systemd/system/'),
                                 (r'/usr/sbin/nvphsd_setup\.sh', '/usr/sbin/')]}
    for name, rows in where.items():
        deb = vendor.driver_package(name)
        rows = rows + [(r'/usr/share/doc/%s/copyright' % name, None)]
        got = vendor.members(deb, lambda n, rows=rows: any(re.fullmatch(rx, n) for rx, _ in rows))
        for rx, folder in rows:
            hits = [n for n in sorted(got) if re.fullmatch(rx, n)]
            if not hits:
                raise BuildError('%s has no member %s' % (deb.name, rx))
            for n in hits:
                r.source = '%s:%s' % (deb.name, n)
                r.put(folder + n.rsplit('/', 1)[1] if folder else '%s/share/doc/%s.copyright' % (to, name), *got[n])
    r.source = 'scripts/public_edition/image_content.py:NVPHSD_WRAPPER'
    r.put('/usr/sbin/nvphsd', content.NVPHSD_WRAPPER, 0o755)


# -- kernels -----------------------------------------------------------------------------------------------------------
def kernels(b):
    b.releases = kernel.install(b.root, TREE / b.values['kernels'], b.work, b.edition, b.title, b.build_id,
                                b.values['partuuid'], _xusb()[1])


def kernel_policy(b):
    kernel.policy(b.root, json.loads((TREE / 'kernel/module-updates/policy-4/spec.json').read_text()))


def kernel_headers(b):
    kernel.headers(b.root, TREE / b.values['kernels'], b.work)


# -- Python packages and libraries -------------------------------------------------------------------------------------
def python_wheels(b):
    """Only the wheels of the lock: the folder may also hold wheels for the SDK, such as PyTorch."""
    src = TREE / 'artifacts/nano-reborn-sdk/src/edition-wheels' / b.edition
    want = []
    for w in json.loads((TREE / 'manifests/python-wheels.lock.json').read_text())['wheels']:
        if b.edition not in w['sets']:
            continue
        path = src / urllib.parse.unquote(w['url'].rsplit('/', 1)[1])
        if not path.is_file() or sha256(path) != w['sha256']:
            raise BuildError('%s is missing or is not the file of manifests/python-wheels.lock.json; run '
                             'scripts/fetch-python-wheels.py' % path)
        want.append('%s==%s' % tuple(path.name.split('-')[:2]))
    with b.guest() as g:
        before = b.root.snapshot()
        g.run(['python3', '-m', 'pip', 'install', '--no-index', '--no-deps', '--no-compile', '--no-cache-dir', '--ignore-installed',
               '--break-system-packages', '--root-user-action=ignore', '--disable-pip-version-check',
               '--find-links', '/run/jnr-wheels'] + sorted(want), binds=[(src, '/run/jnr-wheels')],
              env={'PIP_CONFIG_FILE': '/dev/null'})
        b.root.note_new(before, 'wheels in ' + str(src.relative_to(TREE)))


def jetson_gpio(b):
    """The Jetson.GPIO source package as pip lays it out, with the project's fix of cleanup()."""
    import base64
    import hashlib
    top, r = 'jetson_gpio-2.1.13/', b.root
    files = {}
    with tarfile.open(TREE / 'artifacts/nano-reborn-sdk/src/jetson_gpio-2.1.13.tar.gz') as tf:
        for m in tf:
            if m.isfile():
                files[m.name.removeprefix(top)] = tf.extractfile(m).read()
    info = 'Jetson.GPIO-2.1.13.dist-info/'
    out = {k.removeprefix('lib/python/'): v for k, v in files.items() if k.startswith(('lib/python/Jetson/', 'lib/python/RPi/'))}
    out['Jetson/GPIO/gpio.py'] = gpio_cleanup_fix.patch_gpio(out['Jetson/GPIO/gpio.py'])
    out[info + 'METADATA'] = files['PKG-INFO']
    out[info + 'LICENSE.txt'] = files['LICENSE.txt']
    out[info + 'INSTALLER'] = b'nano-reborn-sdk-kit\n'
    out[info + 'top_level.txt'] = files['lib/python/Jetson.GPIO.egg-info/top_level.txt']
    out[info + 'WHEEL'] = b'Wheel-Version: 1.0\nGenerator: nano-reborn-sdk-kit\nRoot-Is-Purelib: true\nTag: py3-none-any\n'
    record = ''
    for path, data in sorted(out.items()):
        h = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b'=').decode()
        record += '%s,sha256=%s,%d\n' % (path, h, len(data))
    out[info + 'RECORD'] = (record + info + 'RECORD,,\n').encode()
    r.source = 'artifacts/nano-reborn-sdk/src/jetson_gpio-2.1.13.tar.gz, scripts/public_edition/gpio_cleanup_fix.py'
    for path, data in sorted(out.items()):
        r.put('%s/%s' % (SITE, path), data)
    r.put('/etc/udev/rules.d/99-gpio.rules', out['Jetson/GPIO/99-gpio.rules'])
    for name, member in (('README.md', 'README.md'), ('LICENSE', 'LICENSE.txt')):        # where stock Jetson Linux has them
        r.put('/usr/share/doc/jetson-gpio-common/' + name, files[member])


def opencv4(b):
    """OpenCV 4.14: run-time libraries in /usr/local/lib, development files in the kit. The plain names (libopencv_core.so,
    opencv_version, cv2) belong to OpenCV 5."""
    src = find('artifacts/nano-reborn-sdk/opencv-*/install/usr/local/lib/libopencv_core.so.4.14.0', b.values).parents[1]
    r, dev = b.root, KIT + '/opencv414'
    r.source = str(src.relative_to(TREE))
    for f in sorted((src / 'lib').iterdir()):
        if not f.name.startswith('libopencv_'):
            continue
        if f.name.endswith('.so'):
            r.link('%s/lib/%s' % (dev, f.name), '/usr/local/lib/%s.414' % f.name)
        elif f.is_symlink():
            r.link('/usr/local/lib/' + f.name, os.readlink(f))
        else:
            r.copy('/usr/local/lib/' + f.name, f, 0o644)
            r.link('%s/lib/%s' % (dev, f.name), '/usr/local/lib/' + f.name)
    r.copy_tree(dev + '/include/opencv4', src / 'include/opencv4')
    r.copy_tree(dev + '/lib/cmake', src / 'lib/cmake')
    pc = (src / 'lib/pkgconfig/opencv4.pc').read_text()
    r.put(dev + '/lib/pkgconfig/opencv4.pc', re.sub(r'^prefix=.*$', 'prefix=' + dev, pc, flags=re.M))
    r.copy_tree('/usr/local/share/opencv4', src / 'share/opencv4')


def opencv5(b):
    """OpenCV 5 without CUDA is the default. Its Python module lies outside dist-packages and is named by a .pth file, so
    that the CUDA build of the SDK can come before it."""
    src = find('artifacts/nano-reborn-sdk/opencv5cpu-*/install/usr/local', b.values)
    r = b.root
    r.source = str(src.relative_to(TREE))
    r.copy_tree('/usr/local', src, lambda rel: re.match(r'lib/python3', rel) is not None)
    cv2 = sorted((src / 'lib').glob('python3*/*-packages/cv2'))
    if len(cv2) != 1:
        raise BuildError('OpenCV 5: %d cv2 folders in %s' % (len(cv2), src))
    own = '/usr/local/lib/python3.12/nano-reborn/opencv-cpu'
    r.copy_tree(own + '/cv2', cv2[0])
    # the loader finds the libraries relative to its own folder, which is one level deeper here
    cfg = own + '/cv2/config.py'
    body = r.read(cfg).decode()
    if "'../../../../'" in body:
        r.put(cfg, body.replace("'../../../../'", "'../../../../../'"))
    r.source = 'scripts/image/steps.py:opencv5'
    r.put(SITE + '/zz-nano-reborn-opencv-cpu.pth', own + '\n')


# -- camera and multimedia --------------------------------------------------------------------------------------------
def argus(b):
    r = b.root
    build = find('artifacts/nano-reborn-sdk/build-*/argus-build/debs/nvidia-l4t-camera', b.values)
    for f in sorted((build / 'var/nvidia/nvcam').rglob('*')):
        if f.is_file():
            r.source = 'nvidia-l4t-camera 32.7.6: /' + str(f.relative_to(build))
            r.copy('/' + str(f.relative_to(build)), f, 0o644)


def argus_watchdog(b):
    debs = sorted((TREE / 'artifacts/argwd').glob('*.deb'))
    with b.guest() as g:
        before = b.root.snapshot()
        g.run(['dpkg', '--force-unsafe-io', '--install'] + ['/run/jnr-debs/' + d.name for d in debs],
              binds=[(TREE / 'artifacts/argwd', '/run/jnr-debs')])
        b.root.note_new(before, 'artifacts/argwd')


HWENC_FLAGS = ['-O2', '-Wall', '-Wextra', '-Werror', '-fstack-protector-strong', '-D_FORTIFY_SOURCE=2', '-fPIE', '-pie',
               '-Wl,--disable-new-dtags,-rpath,/opt/nvidia-gfx-r32/current/lib', '-Wl,-z,relro,-z,now', '-Wl,--build-id=sha1', '-s']


def hardware_encoder(b):
    src = TREE / 'examples/hwenc/jnr-hwenc.c'
    bundle = find('artifacts/public-edition/bundle-g5/gfx-r32-*', b.values)
    if bundle is None:
        raise BuildError('jnr-hwenc needs the R32 driver bundle')
    exe = b.work / 'jnr-hwenc'
    subprocess.run([kernel.ENV, 'aarch64-linux-gnu-gcc', '--sysroot=%s' % (TREE / '.local/toolchain')] + HWENC_FLAGS
                   + ['-ffile-prefix-map=%s=/usr/src/jnr-hwenc' % src.parent, '-DJNR_G3_ID="%s"' % bundle.name, '-o', str(exe), str(src)],
                   check=True)
    b.root.source = 'compiled from examples/hwenc/jnr-hwenc.c'
    b.root.copy('/opt/nvidia-gfx-r32/libexec/jnr-hwenc', exe, 0o755)


# (NVIDIA package of R36.4.4, file name); each must be there
GRAPHICS_FILES = [('nvidia-l4t-3d-core', r'libGLX_nvidia\.so\.0'), ('nvidia-l4t-3d-core', r'libnvidia-glcore\.so\.[0-9.]+'),
                  ('nvidia-l4t-core', r'libnvidia-tls\.so\.[0-9.]+'), ('nvidia-l4t-gbm', r'libnvidia-allocator\.so(\.[0-9.]+)?'),
                  ('nvidia-l4t-wayland', r'libnvidia-egl-wayland\.so\.1[0-9.]*')]


def desktop_graphics(b):
    """The GLX, Wayland and GBM parts of the R36 driver that the desktop loads from /opt/jnr-gnome-nv/lib."""
    r, to = b.root, '/opt/jnr-gnome-nv/lib/'
    for name, rx in GRAPHICS_FILES:
        deb = find('cache/nvidia-gfx-bundles/%s_36.4.4-*_arm64.deb' % name, b.values)
        got = vendor.members(deb, lambda n, rx=rx: re.fullmatch(rx, n.rsplit('/', 1)[1]) is not None)
        files = {n.rsplit('/', 1)[1]: v for n, v in got.items() if isinstance(v, tuple)}
        if not files:
            raise BuildError('%s: no member %s' % (deb.name, rx))
        for n, (data, _) in sorted(files.items()):
            soname = {'libnvidia-allocator': 'libnvidia-allocator.so.1', 'libnvidia-egl-wayland': 'libnvidia-egl-wayland.so.1'}.get(n.split('.so')[0], n)
            r.source = '%s:%s' % (deb.name, n)
            r.put(to + soname, data)
    r.source = 'artifacts/graphics-desktop/egl-gbm'
    r.copy(to + 'libnvidia-egl-gbm.so.1', TREE / r.source / 'libnvidia-egl-gbm.so.1', 0o644)
    # the GBM backend that gives GNOME a hardware mouse cursor; it works in front of NVIDIA's tegra_gbm.so
    build, out = TREE / 'examples/graphics_desktop/gbm_cursor/build.sh', b.work / 'gbm-cursor'
    subprocess.run(['sh', str(build), str(out)], check=True)
    r.source = 'compiled from examples/graphics_desktop/gbm_cursor/jnr-cursor-gbm.c'
    r.copy(MULTIARCH + '/gbm/jnr-cursor_gbm.so', out / 'jnr-cursor_gbm.so', 0o644)


# -- containers and the SDK installer ---------------------------------------------------------------------------------
def container_runtime(b):
    r, sdk = b.root, setup_list('containers')
    r.source = 'manifests/image-setup.json: containers'
    for k in ('cdi_unit', 'cdi_refresh_unit', 'cdi_udev_rule'):
        r.put(sdk[k]['install'], sdk[k]['content'])
    r.source = 'scripts/image/texts.py:SDK_CONDITION'
    for u in ('jnr-cdi-gen', 'jnr-cdi-refresh'):
        r.put('/etc/systemd/system/%s.service.d/10-nano-reborn-sdk.conf' % u, text.SDK_CONDITION)
    with b.guest() as g:
        before = r.snapshot()
        g.run(['nvidia-ctk', 'runtime', 'configure', '--runtime=docker', '--cdi.enabled'])
        g.run(['nvidia-ctk', 'config', '--in-place', '--set', 'nvidia-container-runtime.mode=cdi'])
        r.note_new(before, 'nvidia-ctk')


def sdk_stubs(b):
    payload = find('artifacts/public-edition/sdk/{edition}/{edition}.tar', b.values)
    with tarfile.open(payload) as tf:
        names = [m.name for m in tf if not m.isdir()]
    b.payload = ['/' + n.removeprefix('./').lstrip('/') for n in names]
    r = b.root
    r.source = 'scripts/image/texts.py:stubs'
    for path, (body, mode) in text.stubs(names, r.snapshot()).items():
        r.put(path, body, mode)


# -- texts and licences ------------------------------------------------------------------------------------------------
def texts(b):
    r = b.root
    for p in ('/usr/lib/os-release', '/etc/lsb-release', '/etc/issue', '/etc/issue.net'):
        r.divert(p, p + '.ubuntu')
    r.source = 'scripts/image/texts.py'
    r.put('/usr/lib/os-release', text.os_release(r.read('/usr/lib/os-release.ubuntu').decode()))
    r.put('/etc/lsb-release', text.lsb_release(r.read('/etc/lsb-release.ubuntu').decode()))
    r.put('/etc/issue', public_texts.issue_text(b.version))
    r.put('/etc/issue.net', 'Nano Reborn %s\n' % b.version)
    logo = 'examples/public_edition/artwork/nano-reborn-logo.svg'
    r.source = logo
    r.copy('/usr/share/icons/hicolor/scalable/apps/nano-reborn-logo.svg', TREE / logo, 0o644)
    r.source = 'scripts/public_edition/public_texts.py'
    public_texts.texts_ops(None, r.path, b.edition, {}, {}, {}, lambda path, data, mode, why: r.put(path, data, mode))
    r.source = 'scripts/public_edition/public_cleanup.py'
    for op in (public_cleanup.services_ops, public_cleanup.branding_ops, public_cleanup.nvpmodel_conf_ops):
        b.cleanup(op)


ARCHIVES = ['', 'downloads', 'artifacts/nano-reborn-sdk/src/dl', 'artifacts/nano-reborn-sdk/src/ort',
            'artifacts/nano-reborn-sdk/src/jetson-apps', 'artifacts/nano-reborn-sdk/src', 'third_party/sources']
DOC = '/usr/share/doc/nano-reborn'
OVERVIEW = '''Nano Reborn: third-party software in this image

Ubuntu packages: the licence of each is in /usr/share/doc/<package>/copyright.

Python packages: the licence texts of each are listed in licenses/python-packages.json.

Components built or added by the project (their texts are listed in licenses/index.json):

'''


def archive_member(name, member):
    for d in ARCHIVES:
        p = TREE / d / name
        if p.is_dir() and (p / member).is_file():
            return (p / member).read_bytes()
        if p.is_file():
            with tarfile.open(p, 'r|*') as tf:
                for m in tf:
                    if m.name == member and m.isfile():
                        return tf.extractfile(m).read()
            raise BuildError('%s has no member %s' % (p, member))
    raise BuildError('no source archive or folder %s with %s (needed for its licence text)' % (name, member))


SOURCE_NAME = re.compile(r'\.(?:c|cc|cpp|cxx|cu|cuh|h|hh|hpp|hxx|inl|cl|py|S)$')
NOT_BUILT = re.compile(r'/(?:tests?|perf|samples|tutorials|misc|docs?)/')
COMMENT = re.compile(rb'/\*.*?\*/|(?:^[ \t]*(?://|#)[^\n]*(?:\n|\Z))+', re.S | re.M)
NOTICE_WORDS = re.compile(rb'redistribution and use in source|permission is hereby granted|permission to use, copy|'
                          rb'authors? be held liable for any damages|free and unencumbered software', re.I)


def source_notices(name, prefixes):
    """The licence notices that stand only in the comments of source files: each text once, with the files that have it.
    NAME is a source archive or folder as in archive_member; PREFIXES are the folders or files of it to read."""
    def files():
        for d in ARCHIVES:
            p = TREE / d / name
            if p.is_dir():
                for q in sorted(p.rglob('*')):
                    m = q.relative_to(p).as_posix()
                    if m.startswith(prefixes) and SOURCE_NAME.search(m) and q.is_file():
                        yield m, q.read_bytes()
                return
            if p.is_file():
                with tarfile.open(p, 'r|*') as tf:
                    for m in tf:
                        if m.isfile() and m.name.startswith(prefixes) and SOURCE_NAME.search(m.name):
                            yield m.name, tf.extractfile(m).read()
                return
        raise BuildError('source archive %s not found (needed for its licence notices)' % name)
    found = {}
    for path, data in files():
        if NOT_BUILT.search('/' + path):
            continue
        for block in COMMENT.findall(data.replace(b'\r\n', b'\n')):
            plain = b' '.join(re.sub(rb'[*/#]+', b' ', block).split())
            if NOTICE_WORDS.search(plain):
                row = found.setdefault(plain, (block.strip(b'\n'), []))
                if path not in row[1]:
                    row[1].append(path)
    if not found:
        raise BuildError('%s has no licence notice under %s' % (name, ', '.join(prefixes)))
    return b''.join(b'Files: %s\n\n%s\n\n%s\n\n' % ('\n       '.join(sorted(names)).encode(), block, b'-' * 78)
                    for block, names in sorted(found.values(), key=lambda x: min(x[1])))


def component_paths(root, component, have):
    """The path prefixes of a component with links in their parent folders resolved: the driver bundles are named through
    /opt/nvidia-gfx-rNN/current, and HAVE lists real paths. A prefix that goes through a link must match something."""
    out = []
    for prefix in component['paths']:
        real = root.real(prefix) + ('/' if prefix.endswith('/') else '')
        if real != prefix and '/current/' in prefix and not any(p.startswith(real) for p in have):
            raise BuildError('%s of manifests/public-edition/components.json is not in the image: %s' % (component['name'], prefix))
        out.append(real)
    return tuple(out)


# {licence of manifests/public-edition/sdk-licences.json: its places in the image}
NVIDIA_TEXTS = {'jetson-linux-r36.4.4': ['/opt/nvidia-gfx-r36/LICENSE', '/opt/jnr-gnome-nv/LICENSE', KIT + '/r36/LICENSE',
                                         DOC + '/licenses/jetson-linux-r36/LICENSE.txt'],
                'jetson-linux-r32.7.6': ['/opt/nvidia-gfx-r32/LICENSE', '/usr/lib/firmware/nvidia/LICENSE.nvidia-l4t',
                                         content.NVPHS_PREFIX + '/LICENSE',
                                         DOC + '/licenses/jetson-linux-r32/LICENSE.txt'],
                'cuda': [DOC + '/licenses/cuda-static-runtime/LICENSE.txt']}
# Notices for the parts by others in NVIDIA's firmware and libraries. The licences of those parts ask for them beside every
# copy, and NVIDIA ships them apart from the files: in the firmware package, or only in the driver package around it.
# {text: components of manifests/public-edition/components.json whose files it is about}
FIRMWARE_NOTICES = {'LICENSE.adsp': ['jetson-linux-r32'], 'LICENSE.cypress_wifibt': ['jetson-linux-r32'],
                    'LICENSE.realtek_8822ce_wifibt': ['jetson-linux-r32'],
                    'LICENSE.nvdla': ['jetson-linux-r32', 'jetson-linux-r36']}      # libnvdla_compiler.so, libnvdla_runtime.so
DRIVER_NOTICES = {'LICENSE.libnvscf': ['jetson-linux-r32'],
                  'LICENSE.libtegrav4l2': ['jetson-linux-r32', 'jetson-linux-r36']}


def licence_texts(b, name, refs, payload):
    """Puts the licence texts REFS of the component NAME into the image -> their paths there."""
    r, rows = b.root, []
    for ref in [refs] if isinstance(refs, str) else refs or []:
        kind, _, rest = ref.partition(':')
        if kind in ('archive', 'notices'):
            archive, _, member = rest.partition('#')
            stem = re.sub(r'\.(tar\.\w+|tgz|zip)$', '', archive.rsplit('/', 1)[-1])
            if kind == 'archive':
                path = '%s/licenses/%s/%s-%s' % (DOC, name, stem, member.rsplit('/', 1)[-1])
                if path in rows:        # a second LICENSE of the same archive: with its folders in the name
                    path = '%s/licenses/%s/%s-%s' % (DOC, name, stem, member.replace('/', '-'))
                data = archive_member(archive, member)
            else:
                path = '%s/licenses/%s/%s-source-notices.txt' % (DOC, name, stem)
                data = source_notices(archive, tuple(member.split(',')))
            if path in rows:
                raise BuildError('two licence texts of %s have the name %s' % (name, path))
            r.source = 'source archive %s:%s' % (archive, member)
            r.put(path, data)
        elif kind == 'repo':
            path = '%s/licenses/%s/%s' % (DOC, 'nano-reborn' if rest == 'LICENSE' else name, rest.rsplit('/', 1)[-1])
            r.source = rest
            r.copy(path, TREE / rest, 0o644)
        elif kind in ('image', 'header', 'payload'):
            path = rest
            if not r.exists(rest) and rest not in payload:
                raise BuildError('licence text of %s is neither in the image nor in the SDK payload: %s' % (name, rest))
        else:                           # NVIDIA licences: the next part writes them
            path = '%s/licenses/%s/LICENSE.txt' % (DOC, name)
            if kind != 'sdk-licences' or path not in NVIDIA_TEXTS.get(rest, []):
                raise BuildError('licence text of %s: no step writes %s' % (name, ref))
        rows.append(path)
    return rows


DIST_INFO = re.compile(r'(/(?:usr/local|opt)/.*/([^/]+?)-[^/-]+\.dist-info)/(.+)$')
LICENCE_FILE = re.compile(r'(?:^|/)(?:LICEN[CS]E|COPYING|NOTICE)[^/]*$|^licenses/', re.I)


def python_licences(b, overrides, have, payload):
    """{package: {folder, texts}} of every Python package outside Ubuntu's own folders, in the image and in the payload.
    A package without a licence file in its .dist-info needs a row in pip_overrides of components.json."""
    found, out = {}, {}
    for p in sorted(set(have) | set(payload)):
        m = DIST_INFO.match(p)
        if m:
            row = found.setdefault(m[1], (re.sub(r'[-_.]+', '-', m[2]).lower(), []))
            if LICENCE_FILE.search(m[3]):
                row[1].append(p)
    for folder, (name, texts) in found.items():
        if not texts and name in overrides:
            texts = licence_texts(b, name, overrides[name]['licence_text'], payload)
        if not texts:
            raise BuildError('Python package without a licence text: %s (add it to pip_overrides of '
                             'manifests/public-edition/components.json)' % folder)
        out[folder] = {'name': name, 'texts': texts}
    return out


def licences(b):
    """Licence texts of the components that are in this image or in the SDK payload it carries, an index and an overview.
    A component or a Python package without a text stops the build."""
    r = b.root
    doc = json.loads((TREE / 'manifests/public-edition/components.json').read_text())
    have, payload = r.snapshot(), set(b.payload)
    shipped, index = [], {}
    for c in doc['components']:
        if c['status'] != 'ship':
            continue
        prefixes = component_paths(r, c, have)
        if not any(p.startswith(prefixes) for p in have) and not any(p.startswith(tuple(c['paths'])) for p in payload):
            continue
        rows = licence_texts(b, c['name'], c.get('licence_text'), payload)
        if not rows:
            raise BuildError('%s of manifests/public-edition/components.json is shipped without a licence text' % c['name'])
        shipped.append(c)
        index[c['name']] = {'licence': c['licence'], 'texts': rows}
    for src, name in (('LICENSE', 'LICENSE'), ('NOTICE', 'NOTICE'), ('LICENSES/GPL-2.0-only.txt', 'GPL-2.0-only.txt')):
        r.source = src
        r.copy('%s/licenses/nano-reborn/%s' % (DOC, name), TREE / src, 0o644)
    r.source = 'manifests/public-edition/components.json'
    python = python_licences(b, doc.get('pip_overrides', {}), have, payload)
    r.source = 'manifests/public-edition/components.json'
    r.put(DOC + '/licenses/python-packages.json', json.dumps(python, indent=1, sort_keys=True) + '\n')
    r.put(DOC + '/licenses/index.json', json.dumps(index, indent=1, sort_keys=True) + '\n')
    r.put(DOC + '/THIRD-PARTY.txt', OVERVIEW + ''.join('  %s: %s\n' % (' '.join(filter(None, (c['name'], c.get('version')))), c['licence']) +
                                                      ('      Source: %s\n' % c['source'] if c.get('source') else '')
                                                      for c in shipped))
    owned = pkg.installed(r)
    r.put(DOC + '/THIRD-PARTY.json', json.dumps({'schema': 'nano-reborn-third-party-v1', 'edition': b.edition,
          'components': [{k: c[k] for k in ('name', 'version', 'licence', 'source', 'paths') if k in c} for c in shipped],
          'packages': [{'name': n, 'version': v, 'licence': '/usr/share/doc/%s/copyright' % n} for n, v in sorted(owned.items())]},
          indent=1) + '\n')


def nvidia_licences(b):
    want = {x['id']: x for x in json.loads((TREE / 'manifests/public-edition/sdk-licences.json').read_text())['licences']}
    for ident, paths in NVIDIA_TEXTS.items():
        f = TREE / 'artifacts/public-edition/licence-texts' / (ident + '.txt')
        pin = want.get(ident, {}).get('pre', {}).get('sha256')
        if pin and sha256(f) != pin:
            raise BuildError('%s is not the licence text the manifest pins' % f)
        b.root.source = 'licence text ' + ident
        for p in paths:
            if b.root.exists(os.path.dirname(p)) or p.startswith(DOC):
                b.root.copy(p, f, 0o644)
    deb, folder = vendor.driver_package('nvidia-l4t-firmware'), '/usr/share/doc/nvidia-tegra/'
    got = vendor.members(deb, lambda n: n.removeprefix(folder).removesuffix('.gz') in FIRMWARE_NOTICES)
    # the package keeps the longer texts compressed
    texts = {n.removeprefix(folder).removesuffix('.gz'): gzip.decompress(d) if n.endswith('.gz') else d for n, (d, _) in got.items()}
    if len(texts) != len(FIRMWARE_NOTICES):
        raise BuildError('%s has no %s' % (deb.name, ', '.join(sorted(set(FIRMWARE_NOTICES) - set(texts)))))
    for source, notices, data in ((deb.name, FIRMWARE_NOTICES, texts),
                                  (vendor.DRIVER, DRIVER_NOTICES, vendor.driver_texts(DRIVER_NOTICES))):
        for n, components in notices.items():
            b.root.source = '%s:%s' % (source, n)
            for c in components:
                b.root.put('%s/licenses/%s/%s' % (DOC, c, n), data[n])


def source_archive(b):
    src = TREE / 'artifacts/public-edition/sources'
    b.root.source = 'artifacts/public-edition/sources'
    b.root.copy(DOC + '/SOURCES.json', src / 'SOURCES.json', 0o644)
    # the archive's own list of checksums names it: the image is built before the archive is packed for the release
    body = (src / 'SOURCE.txt').read_text().replace('<SOURCE-SHA256>', sha256(src / 'SHA256SUMS'))
    if re.search(r'<SOURCE-[A-Z0-9]+>', body):
        raise BuildError('%s has a placeholder that no step fills in' % (src / 'SOURCE.txt'))
    b.root.put(DOC + '/SOURCE', body)
    b.root.source = 'scripts/public_edition/ubuntu_source_packages.py'
    b.root.put(ubuntu_source_packages.LIST, ubuntu_source_packages.table(b.edition, b.root.read('/var/lib/dpkg/status').decode()))
