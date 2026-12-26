#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Nano Reborn contributors
"""Texts of the image that go with the SDK installer, written by scripts/build-image.py.

The image does not carry NVIDIA's GPU SDK: the user installs it with `nano-reborn-sdk install` after the first boot and
sees NVIDIA's licences then. texts_ops writes the first-boot licence notice (text and PDF) and the pointers to the
installer: a login message (update-motd), a launcher and a line in /etc/issue. The notice files and READMEs in
examples/oem_config and examples/graphics_desktop/gnome/edition say the same; a test compares them."""
from pathlib import Path

DOC = '/usr/share/doc/nano-reborn'
NOTICE = DOC + '/licenses/Nano-Reborn-notice.txt'
L4T = DOC + '/L4T-README/README-nano-reborn.txt'
MOTD = '/etc/update-motd.d/60-nano-reborn-sdk'

SDK = {'full': 'CUDA 11.8, cuDNN 8.6.0, TensorRT 8.5.2 and VPI',
       'modern': 'CUDA 12.9, cuDNN 9.10.2, the CUDA math libraries and VPI'}
GPU_BUILDS = {'full': 'PyTorch 2.7.1', 'modern': 'PyTorch 2.14.1'}

TRADEMARKS = ('Nano Reborn is not affiliated with, endorsed or sponsored by NVIDIA or Canonical. NVIDIA, Jetson,\n'
              'JetPack, CUDA, Tegra, TensorRT and Ubuntu are trademarks of their owners.\n')

NOTICE_TEXT = """Nano Reborn: software licenses on this Jetson Nano image

This image combines packages of Ubuntu 24.04 LTS, a maintained Linux kernel with Tegra support
patches (GPL-2.0), the Nano Reborn project's own software (MIT), and the unmodified
NVIDIA Jetson Linux user-space driver libraries for this board (graphics, GPU driver,
multimedia, camera), which NVIDIA licenses under the Jetson Linux license. That license
text is installed beside them, in /opt/nvidia-gfx-r36/LICENSE and
/opt/nvidia-gfx-r32/LICENSE.

NVIDIA's GPU software ({sdk}) is NOT in this image. After this setup you can install it
with "sudo nano-reborn-sdk install". It downloads each part from NVIDIA and shows you
NVIDIA's license for it; nothing is installed unless you accept that license there.
The same command then sets up the open-source GPU builds that need it ({gpu} and the
others in /usr/share/nano-reborn/gpu-payload).

By going on with this setup you accept the licenses of the software in this image, including
the Jetson Linux license for the NVIDIA driver libraries named above.

Video codecs: H.264 and H.265 may be covered by patents in some countries. No patent
license comes with this image; commercial users must check whether they need one.

All license texts: /usr/share/doc/nano-reborn/licenses and THIRD-PARTY.txt there.
Ubuntu packages: /usr/share/doc/*/copyright. Source code of the GPL and LGPL parts:
/usr/share/doc/nano-reborn/SOURCE.

""" + TRADEMARKS

MOTD_TEXT = """#!/bin/sh
# Nano Reborn: point to the NVIDIA GPU software installer until it has run.
[ -e /etc/nano-reborn/sdk-installed ] && exit 0
printf '\\n NVIDIA GPU software (CUDA, cuDNN and the rest) is not installed yet.\\n'
printf ' Install it with:  sudo nano-reborn-sdk install    (needs a 32 GB card and a network)\\n\\n'
"""

ISSUE_LINE = 'NVIDIA GPU software: sudo nano-reborn-sdk install (see /usr/share/doc/nano-reborn/README)\n\n'


def texts_ops(b, tree, ed, work, rep, new_files, put):
    """put(ip, data_str, mode, why): write through public_cleanup._put. Returns the paths written."""
    tree = Path(tree)
    out = []
    notice = NOTICE_TEXT.format(sdk=SDK[ed], gpu=GPU_BUILDS[ed])
    put(NOTICE, notice, 0o644, 'public_notice')
    out.append(NOTICE)
    put(MOTD, MOTD_TEXT, 0o755, 'sdk_pointer')
    for ip, body, mode in ((SDK_LAUNCHER_SCRIPT, SDK_LAUNCHER_SCRIPT_TEXT, 0o755), (SDK_LAUNCHER, SDK_LAUNCHER_TEXT, 0o644)):
        if (tree / ip.lstrip('/')).exists():
            raise SystemExit('texts: %s exists already' % ip)
        put(ip, body, mode, 'sdk_pointer')
        out.append(ip)
    if (tree / GD_LICENSE.lstrip('/')).exists():
        put(GD_LICENSE, GD_LICENSE_TEXT, 0o644, 'graphics_demos_mit')
        out.append(GD_LICENSE)
    out.append(MOTD)
    if (tree / EULA_PDF.lstrip('/')).exists():
        paras = '\n\n'.join(' '.join(p.split('\n')).strip() for p in notice.split('\n\n'))
        put(EULA_PDF, notice_pdf(paras), 0o644, 'public_notice')
        out.append(EULA_PDF)
    return out


# the licence page of gnome-initial-setup renders this PDF with an accept switch; the
# public image shows the same notice there as in the licences folder the text and ubiquity frontends read
EULA_PDF = '/usr/share/desktop-provision/eula/EULA.pdf'
# a start point in the application grid for the SDK installer: a terminal that runs it and stays open
SDK_LAUNCHER = '/usr/share/applications/nano-reborn-sdk-install.desktop'
SDK_LAUNCHER_SCRIPT = '/usr/lib/nano-reborn/nano-reborn-sdk-terminal'
SDK_LAUNCHER_TEXT = '''[Desktop Entry]
Version=1.0
Type=Application
Name=Install NVIDIA GPU software
Comment=Download CUDA, cuDNN and the rest from NVIDIA after you accept their licences (nano-reborn-sdk install)
Icon=system-software-install
Exec=x-terminal-emulator -e /usr/lib/nano-reborn/nano-reborn-sdk-terminal
Terminal=false
Categories=System;Settings;
'''
SDK_LAUNCHER_SCRIPT_TEXT = '''#!/bin/sh
# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Nano Reborn contributors
# Runs "sudo nano-reborn-sdk install" in the terminal the desktop launcher opened, and keeps the window open.
if [ -e /etc/nano-reborn/sdk-installed ]; then
    echo "The NVIDIA GPU software is installed. Status: nano-reborn-sdk status"
else
    sudo nano-reborn-sdk install
fi
printf '\\nPress Enter to close this window. '
read _
'''
# the graphics demos are builds of the MIT demo sources (R32.7.6 nvidia-l4t-graphics-demos, usr/src/nvidia/
# graphics_demos)
GD_LICENSE = '/opt/nvidia/graphics_demos/LICENSE'
GD_LICENSE_TEXT = '''Graphics demos (bubble, ctree, eglstreamcube, gears, gearscube) for X11 and Wayland, built from the
graphics demo sources of NVIDIA Jetson Linux R32.7.6. ctree and eglstreamcube were rebuilt by Nano Reborn with
project textures. The sources are under this licence:

Copyright (c) 2003-2022, NVIDIA CORPORATION. All rights reserved.

Permission is hereby granted, free of charge, to any person obtaining a
copy of this software and associated documentation files (the "Software"),
to deal in the Software without restriction, including without limitation
the rights to use, copy, modify, merge, publish, distribute, sublicense,
and/or sell copies of the Software, and to permit persons to whom the
Software is furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in
all copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT.  IN NO EVENT SHALL
THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING
FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER
DEALINGS IN THE SOFTWARE.
'''


def notice_pdf(text, title='Nano Reborn'):
    """A deterministic one-font PDF (A4, Helvetica 10 pt, no dates or ids) of a plain-text notice."""
    def esc(s):
        return s.replace('\\', '\\\\').replace('(', '\\(').replace(')', '\\)')
    lines = []
    for para in text.splitlines():
        para = para.rstrip()
        if not para:
            lines.append('')
            continue
        cur = ''
        for w in para.split(' '):
            if cur and len(cur) + 1 + len(w) > 92:
                lines.append(cur)
                cur = w
            else:
                cur = w if not cur else cur + ' ' + w
        lines.append(cur)
    if any(ord(c) > 126 for line in lines for c in line):
        raise SystemExit('notice_pdf: notice is not ASCII')
    per = 60
    pages = [lines[i:i + per] for i in range(0, max(len(lines), 1), per)] or [[]]
    objs = ['<< /Type /Catalog /Pages 2 0 R >>', None,
            '<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>']
    kids = []
    for pl in pages:
        body = 'BT /F1 10 Tf 12 TL 56 790 Td\n' + ''.join('(%s) Tj T*\n' % esc(x) for x in pl) + 'ET\n'
        objs.append('<< /Length %d >>\nstream\n%sendstream' % (len(body.encode()), body))
        objs.append('<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 3 0 R >> >> '
                    '/Contents %d 0 R >>' % len(objs))
        kids.append('%d 0 R' % len(objs))
    objs[1] = '<< /Type /Pages /Kids [%s] /Count %d >>' % (' '.join(kids), len(kids))
    objs.append('<< /Title (%s) /Producer (Nano Reborn) >>' % esc(title))
    out = b'%PDF-1.4\n%\xe2\xe3\xcf\xd3\n'
    offs = []
    for i, o in enumerate(objs, 1):
        offs.append(len(out))
        out += ('%d 0 obj\n%s\nendobj\n' % (i, o)).encode()
    xref = len(out)
    out += ('xref\n0 %d\n0000000000 65535 f \n' % (len(objs) + 1)).encode() + b''.join(b'%010d 00000 n \n' % o for o in offs)
    out += ('trailer\n<< /Size %d /Root 1 0 R /Info %d 0 R >>\nstartxref\n%d\n%%%%EOF\n' % (
        len(objs) + 1, len(objs), xref)).encode()
    return out


def issue_text(version):
    return 'Nano Reborn %s \\n \\l\n\n%s' % (version, ISSUE_LINE)
