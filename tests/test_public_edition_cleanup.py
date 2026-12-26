# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Nano Reborn contributors
"""public_cleanup, public_texts and public_textscan of the public edition post-step."""
import io
import json
import sys
import tarfile
import tempfile
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts/public_edition'))
sys.path.insert(0, str(ROOT / 'scripts'))
import public_cleanup as pc  # noqa: E402
import public_texts as pt  # noqa: E402
import public_textscan as ts  # noqa: E402

PROPRIETARY = (b'/*\n * Copyright 1993-2021 NVIDIA Corporation.  All rights reserved.\n *\n'
               b' * These Licensed Deliverables contained herein is PROPRIETARY and\n'
               b' * CONFIDENTIAL to NVIDIA and is being provided under the terms\n */\n')
MIT_NV = (b'# Copyright (c) 2019 NVIDIA CORPORATION & AFFILIATES. All rights reserved.\n#\n'
          b'# Permission is hereby granted, free of charge, to any person obtaining a copy\n')


class TextScan(unittest.TestCase):
    def test_marker_split_over_comment_lines(self):
        self.assertIn('PROPRIETARY and CONFIDENTIAL', ts.scan_bytes(PROPRIETARY))

    def test_nvidia_copyright_with_open_licence_passes(self):
        self.assertEqual(ts.scan_bytes(MIT_NV), [])

    def test_bare_nvidia_copyright_counts(self):
        self.assertTrue(ts.scan_bytes(b'// Copyright (c) 2021 NVIDIA CORPORATION & AFFILIATES. All rights reserved.\n'))

    def test_pixel_format_name_is_not_a_marker(self):
        self.assertEqual(ts.scan_bytes(b"'Nvidia proprietary Bayer ISP format'\n"), [])

    def test_older_nvidia_notices(self):
        for line in (b'# Copyright 1993-2013 NVIDIA Corporation.  All rights reserved.\n',
                     b'// Copyright (c) 2020, NVIDIA CORPORATION. All rights reserved.\n',
                     b' * Please refer to the NVIDIA end user license agreement (EULA) associated\n * with this source code\n'):
            self.assertTrue(ts.scan_bytes(line), line)

    def test_tar_and_wheel_members(self):
        with tempfile.TemporaryDirectory() as t:
            whl = io.BytesIO()
            with zipfile.ZipFile(whl, 'w') as z:
                z.writestr('pkg/include/cuda_fp16.h', PROPRIETARY)
                z.writestr('pkg/ok.py', MIT_NV)
            tp = Path(t) / 'p.tar'
            with tarfile.open(tp, 'w') as tf:
                for name, data in (('usr/x/a.whl', whl.getvalue()), ('usr/x/b.h', PROPRIETARY), ('usr/x/c.py', MIT_NV)):
                    ti = tarfile.TarInfo(name)
                    ti.size = len(data)
                    tf.addfile(ti, io.BytesIO(data))
            names = sorted(n for n, _h in ts.scan_tar(tp))
        self.assertEqual(names, ['/usr/x/a.whl!pkg/include/cuda_fp16.h', '/usr/x/b.h'])

    def test_waivers(self):
        w = [{'path': '/a/licenses/', 'licence': 'texts', 'reason': 'r'}, {'path': '/b/x.h', 'licence': 'l', 'reason': 'r'}]
        bad, ok = ts.judge([('/a/licenses/E.txt', ['m']), ('/b/x.h', ['m']), ('/c/y.h', ['m']), ('/a/licenses/w.whl!z', ['m'])], w)
        self.assertEqual([b[0] for b in bad], ['/c/y.h'])
        self.assertEqual(len(ok), 3)

    def test_repo_waivers_name_a_licence(self):
        for w in ts.load_waivers():
            self.assertTrue(w['licence'] and w['reason'], w['path'])


UDEV = '''# header
ACTION=="remove", GOTO="nano_reborn_permissions_end"
KERNEL=="knvmap", OWNER="root", GROUP="root", MODE="0660"
KERNEL=="nvhost*", OWNER="root", GROUP="video", MODE="0660"
KERNEL=="nvhost-dbg-gpu", OWNER="root", GROUP="debug", MODE="0660"
KERNEL=="nvhost-sched-gpu", OWNER="root", GROUP="root", MODE="0660"
KERNEL=="camera*", OWNER="root", GROUP="video", MODE="0660"
LABEL="nano_reborn_permissions_end"
'''


class Udev(unittest.TestCase):
    def test_rewrite_keeps_every_device(self):
        body, n_old, n_new = pc.udev_rewrite(UDEV)
        self.assertEqual((n_old, n_new), (5, 3))
        self.assertNotIn('# header', body)
        self.assertIn('SPDX-License-Identifier: MIT', body)
        new = pc.udev_rules(body)
        for dev, want in (('nvhost-dbg-gpu', 'debug'), ('nvhost-sched-gpu', 'root'), ('nvhost-gpu', 'video'),
                          ('camera0', 'video'), ('knvmap', 'root')):
            self.assertEqual(pc.udev_result(new, dev)[1], want, dev)


class KernelHost(unittest.TestCase):
    def test_same_length_neutral_name(self):
        for n in (1, 6, 9):
            self.assertEqual(len(pc.neutral_host(n)), n)
        self.assertNotIn(b'secret', pc.BANNER.sub(b'(root@' + pc.neutral_host(6).encode() + b') (aarch64-linux-gnu-gcc',
                                                  b'Linux version 7 (root@secret) (aarch64-linux-gnu-gcc 13)'))

class Texts(unittest.TestCase):
    def test_notice_and_pdf(self):
        for ed in ('full', 'modern'):
            n = pt.NOTICE_TEXT.format(sdk=pt.SDK[ed], gpu=pt.GPU_BUILDS[ed])
            self.assertIn('is NOT in this image', n)
            self.assertNotIn('PyTorch', pt.SDK[ed])
            pdf = pt.notice_pdf(n)
            self.assertTrue(pdf.startswith(b'%PDF-1.4') and pdf.endswith(b'%%EOF\n'))
            self.assertEqual(pdf, pt.notice_pdf(n))                     # deterministic
            self.assertNotIn(b'JetPack Nano', pdf)

    def test_the_text_files_agree_with_the_image(self):
        oem = ROOT / 'examples/oem_config'
        desk = ROOT / 'examples/graphics_desktop/gnome/edition'
        for ed, end in (('full', ''), ('modern', '-modern')):
            notice = (oem / ('Nano-Reborn-notice%s.txt' % end)).read_text()
            self.assertEqual(notice, pt.NOTICE_TEXT.format(sdk=pt.SDK[ed], gpu=pt.GPU_BUILDS[ed]))
            self.assertIn('is NOT part of the image', (oem / ('README' + end)).read_text())
            readme = (desk / ('README-nano-reborn%s.txt' % end)).read_text()
            self.assertIn('is installed after first boot with "sudo nano-reborn-sdk install"', readme)
            self.assertNotIn('original JetPack', readme)
            self.assertIn('--restore', readme)

    def test_graphics_demos_licence_is_mit(self):
        self.assertIn('Permission is hereby granted, free of charge', pt.GD_LICENSE_TEXT)
        self.assertEqual(ts.scan_bytes(pt.GD_LICENSE_TEXT.encode()), [])


class SelfTest(unittest.TestCase):
    def test_lock_selftests_name_components(self):
        import make_sdk_lock as msl
        for ed, tests in msl.SELFTEST.items():
            for t in tests:
                self.assertTrue(t.get('needs'), (ed, t))


class DesktopLaunchers(unittest.TestCase):
    """desktop-seed trusts an icon only when it equals its copy in /usr/share/jetson-desktop/Desktop"""

    def test_both_copies_of_an_icon_are_renamed(self):
        import public_cleanup
        for d in ('/etc/skel/Desktop/', '/usr/share/jetson-desktop/Desktop/'):
            self.assertIn(d, public_cleanup.LAUNCHER_DIRS)


if __name__ == '__main__':
    unittest.main()
