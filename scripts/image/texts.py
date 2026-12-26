# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Nano Reborn contributors
"""Texts of small image files that are made here: loader and EGL configuration, start menu, system names, stand-ins."""
import json
import re

GFX_CONF = ('# Nano Reborn: R36.4.4 graphics and multimedia driver libraries (Jetson Linux)\n'
            '/opt/nvidia-gfx-r36/current/lib\n')
KIT_R36_CONF = ('# Nano Reborn SDK kit: R36.4.4 multimedia supplement (libnvjpeg, nvosd, GStreamer plugin helpers)\n'
                '/opt/nano-reborn/sdk-kit/r36/lib\n')
GNOME_NV_CONF = '/opt/jnr-gnome-nv/lib\n'


def _egl_platform(library):
    return ('{\n    "file_format_version" : "1.0.0",\n    "ICD" : {\n        "library_path" : "%s"\n    }\n}\n' % library)


EGL_GBM = _egl_platform('/opt/jnr-gnome-nv/lib/libnvidia-egl-gbm.so.1')
EGL_WAYLAND = _egl_platform('/opt/jnr-gnome-nv/lib/libnvidia-egl-wayland.so.1')
EGL_XLIB = ('{"file_format_version": "1.0.0", "ICD": {"library_path": '
            '"/opt/nano-reborn/sdk-kit/egl-x11/lib/libjnr-egl-xlib.so.1"}}\n')
EGL_VENDOR = json.dumps({'file_format_version': '1.0.0', 'ICD': {
    'library_path': '/opt/nvidia-gfx-r36/current/lib/libEGL_nvidia.so.0'}}, indent=4) + '\n'
VULKAN_DRIVER = json.dumps({'file_format_version': '1.0.0', 'ICD': {
    'library_path': 'libGLX_nvidia.so.0', 'api_version': '1.3.251'}}, indent=4) + '\n'

HOST_KEYS_UNIT = '''[Unit]
Description=Generate unique SSH host keys on first boot
Before=ssh.service
[Service]
Type=oneshot
ExecStart=/usr/bin/ssh-keygen -A
[Install]
WantedBy=multi-user.target
'''
HOST_KEYS_ORDER = '''[Unit]
Requires=nano-reborn-ssh-host-keys.service
After=nano-reborn-ssh-host-keys.service
'''
SDK_CONDITION = '''# Nano Reborn: the CDI spec describes the GPU SDK, which the image does not carry until nano-reborn-sdk install
[Unit]
ConditionPathExists=/etc/nano-reborn/sdk-installed
'''
PORTS = 'deb [signed-by=/usr/share/keyrings/ubuntu-archive-keyring.gpg] http://ports.ubuntu.com/ubuntu-ports %s main universe restricted multiverse\n'
APT_SOURCES = ''.join(PORTS % s for s in ('noble', 'noble-updates', 'noble-security'))


def tegra210_only(reason):
    return ('# Nano Reborn: %s\n[Unit]\nConditionFirmware=device-tree-compatible(nvidia,tegra210)\n' % reason)


def fstab(title, partuuid):
    return ('# Nano Reborn %s edition: root by PARTUUID (first boot grows partition 1 and the filesystem to the card)\n'
            'PARTUUID=%s  /  ext4  rw,noatime,errors=remount-ro  0  0\n' % (title, partuuid))


def hosts(name):
    return '127.0.0.1 localhost\n127.0.1.1 %s\n::1 localhost ip6-localhost ip6-loopback\n' % name


# -- start menu -------------------------------------------------------------------------------------------------------
APPEND = ('earlycon=uart8250,mmio32,0x70006000 console=tty0 console=ttyS0,115200n8 root=PARTUUID=%s rw rootwait '
          'rootfstype=ext4 net.ifnames=0 firmware_class.path=/usr/lib/firmware pm_async=off no_console_suspend '
          'transparent_hugepage=madvise')
SLEEP = 'mem_sleep_default=s2idle'


def extlinux(edition, title, build_id, partuuid, kernels):
    """extlinux.conf. KERNELS: [{label, name, release, dtb}], the default one first."""
    base = APPEND % partuuid

    def entry(label, menu, k, append):
        return ('\nLABEL %s\n      MENU LABEL %s\n      LINUX /boot/nano-reborn/%s/Image\n      FDT /boot/nano-reborn/%s/%s\n'
                '      INITRD /boot/nano-reborn/initrd-xusb-fw.img\n      APPEND %s\n'
                % (label, menu, k['name'], k['name'], k['dtb'], append))
    out = 'TIMEOUT 30\nDEFAULT %s\n\nMENU TITLE Nano Reborn %s edition (%s)\n' % (kernels[0]['label'], edition, build_id)
    for i, k in enumerate(kernels):
        quiet = 'quiet systemd.show_status=yes ' if i == 0 else ''
        out += entry(k['label'], 'Nano Reborn %s %s (Linux %s, Ubuntu 24.04)' % (title, k['name'], k['release']), k,
                     '%s %s%s' % (base, quiet, SLEEP))
    first = kernels[0]
    return out + entry('jnr-oem-config-text', 'Nano Reborn %s %s: first-boot setup on the text console (recovery)'
                       % (title, first['name']), first, '%s %s jnr-oem-config=text' % (base, SLEEP))


# -- names of the system ----------------------------------------------------------------------------------------------
def _fields(text):
    return dict(re.findall(r'^([A-Z_]+)=(.*)$', text, re.M))


def os_release(orig):
    """The project's name and logo; ID stays ubuntu, because unattended-upgrades and other tools choose the Ubuntu
    archive by it, and every package still comes from there."""
    kv = _fields(orig)
    vid = kv.get('VERSION_ID', '"24.04"').strip('"')
    base = re.match(r'[\d.]+', kv.get('VERSION', '').strip('"'))
    out = [('PRETTY_NAME', '"Nano Reborn %s"' % vid), ('NAME', '"Nano Reborn"'), ('VERSION_ID', '"%s"' % vid),
           ('VERSION', '"%s (Ubuntu %s base)"' % (vid, base.group(0) if base else vid)), ('ID', kv.get('ID', 'ubuntu')),
           ('ID_LIKE', kv.get('ID_LIKE', 'debian')), ('VERSION_CODENAME', kv.get('VERSION_CODENAME', 'noble')),
           ('UBUNTU_CODENAME', kv.get('UBUNTU_CODENAME', kv.get('VERSION_CODENAME', 'noble'))), ('LOGO', 'nano-reborn-logo')]
    return ''.join('%s=%s\n' % x for x in out)


def lsb_release(orig):
    kv = _fields(orig)
    release = kv.get('DISTRIB_RELEASE', '24.04')
    return ('DISTRIB_ID=%s\nDISTRIB_RELEASE=%s\nDISTRIB_CODENAME=%s\nDISTRIB_DESCRIPTION="Nano Reborn %s"\n'
            % (kv.get('DISTRIB_ID', 'Ubuntu'), release, kv.get('DISTRIB_CODENAME', 'noble'), release))


# -- stand-ins for SDK modules and commands ---------------------------------------------------------------------------
STUB_DIR = '/usr/lib/nano-reborn/sdk-stubs'
STUB_PTH = '/usr/lib/python3/dist-packages/zzz-nano-reborn-sdk-stubs.pth'
STUB_PROFILE = '/etc/profile.d/zz-nano-reborn-sdk-stubs.sh'
INSTALL = 'sudo nano-reborn-sdk install'
HEAD = '# SPDX-License-Identifier: MIT\n# Copyright (c) 2026 Nano Reborn contributors\n'
# Python module -> the name its message gives
MODULES = {'torch': 'torch', 'functorch': 'torch', 'torchgen': 'torch', 'torchvision': 'torchvision',
           'torchaudio': 'torchaudio', 'torio': 'torchaudio', 'cupy': 'cupy', 'cupyx': 'cupy', 'cupy_backends': 'cupy',
           'pycuda': 'pycuda', 'tensorrt': 'tensorrt', 'onnxruntime': 'onnxruntime', 'jetson': 'jetson',
           'jetson_utils': 'jetson_utils', 'jetson_utils_python': 'jetson_utils',
           'jetson_inference': 'jetson_inference', 'jetson_inference_python': 'jetson_inference',
           'numba_cuda': 'numba_cuda', 'cuda': 'cuda-python'}
_MODULE = re.compile(r'^/?usr/(?:local/)?lib/python3(?:\.\d+)?/dist-packages/([A-Za-z_][A-Za-z0-9_]*)'
                     r'(?:/__init__\.py|(?:\.[^/]*)?\.(?:py|so))$')
_COMMAND = re.compile(r'^/?usr/(?:local/)?bin/([A-Za-z0-9][A-Za-z0-9._+-]*)$')


def python_modules(paths):
    """Top-level names of the regular Python modules among PATHS."""
    return {m[1] for m in map(_MODULE.match, paths) if m}


def commands(paths):
    return {m[1] for m in map(_COMMAND.match, paths) if m}


def _message(name):
    return '%s is part of the NVIDIA GPU SDK, which is not installed yet. Install it with: %s' % (name, INSTALL)


def stubs(payload, image):
    """{path: (text, mode)} of the stand-ins: SDK modules and commands that the payload has and the image lacks.
    They come last on sys.path and PATH, so the real ones win once they are installed."""
    out = {}
    for n in sorted((python_modules(payload) - python_modules(image)) & set(MODULES)):
        out['%s/%s.py' % (STUB_DIR, n)] = (
            HEAD + '# Nano Reborn: imported only while no real %s module is on sys.path (this directory is last on it).\n'
            'raise ModuleNotFoundError(%r, name=%r)\n' % (n, _message(MODULES[n]), n), 0o644)
    for n in sorted(commands(payload) - commands(image)):
        out['%s/bin/%s' % (STUB_DIR, n)] = (
            '#!/bin/sh\n' + HEAD + "# Nano Reborn: runs only while no real %s is on PATH (this directory is last on it)\n"
            "echo '%s' >&2\nexit 127\n" % (n, _message(n)), 0o755)
    if out:
        out[STUB_PTH] = (HEAD + '# Nano Reborn: GPU SDK module stubs that name the installer, last on sys.path '
                         '(real modules win)\n%s\n' % STUB_DIR, 0o644)
        out[STUB_PROFILE] = (HEAD + '# Nano Reborn: GPU SDK command stubs that name the installer, last on PATH '
                             '(real commands win)\ncase ":${PATH}:" in\n\t*":%s/bin:"*) ;;\n'
                             '\t*) PATH="${PATH:+${PATH}:}%s/bin"; export PATH ;;\nesac\n' % (STUB_DIR, STUB_DIR), 0o644)
    return out


# -- defaults that stock Jetson Linux also sets ------------------------------------------------------------------------
FALLBACK_DNS = '''# Name servers for the case that no network connection names one, for example with only the USB cable to a PC.
# All of them are in the list of public servers in systemd's resolved.conf.
[Resolve]
FallbackDNS=1.1.1.1 8.8.8.8 9.9.9.9 2606:4700:4700::1111 2001:4860:4860::8888 2620:fe::9
'''
FALLBACK_NTP = '''# Time servers for the case that neither the network nor /etc/systemd/timesyncd.conf names one.
[Time]
FallbackNTP=ntp.ubuntu.com 0.ubuntu.pool.ntp.org 1.ubuntu.pool.ntp.org 2.ubuntu.pool.ntp.org
'''
SUSPEND = '''# Suspend to RAM only; never fall back to a lighter sleep state.
[Sleep]
SuspendState=mem
'''
