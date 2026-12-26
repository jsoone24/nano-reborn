# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Nano Reborn contributors
"""The first-boot growth program of the image, run against a pretend board."""
import contextlib
import io
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts/public_edition'))
sys.path.insert(0, str(ROOT / 'scripts'))
import image_content  # noqa: E402

MIB = 1 << 20
DISK, START = 32000 * MIB, 16 * MIB


class FirstBoot(unittest.TestCase):
    def boot(self, part, fail=()):
        """One run; part: the partition's bytes at boot. (marker written, record, commands)."""
        sizes = {'mmcblk0': DISK, 'mmcblk0p1': part}
        ran, wrote = [], {}

        class Out(io.StringIO):
            def fileno(self):
                return 1

        def fake_open(p, mode='r'):
            p = str(p)
            if 'w' in mode:
                wrote[p] = Out()
                return contextlib.nullcontext(wrote[p])
            name = p.split('/')[-2]
            return io.StringIO({'size': str(sizes.get(name, 0) // 512), 'start': str(START // 512), 'partition': '1',
                                'machine-id': 'a' * 32, 'printk': '4 4 1 7'}.get(p.split('/')[-1], 'ssh-ed25519 AAAA host'))

        def fake_run(a, **kw):
            ran.append(a[0])
            rc = int(a[0] in fail)
            if a[0] == 'partx' and not rc and 'sfdisk' not in fail:
                sizes['mmcblk0p1'] = DISK - START - MIB
            return SimpleNamespace(returncode=rc, stdout='256 SHA256:x host', stderr='')

        out = io.StringIO()
        with mock.patch.object(os, 'stat', return_value=SimpleNamespace(st_dev=os.makedev(179, 1))), \
                mock.patch.object(os.path, 'realpath', return_value='/sys/devices/mmcblk0/mmcblk0p1'), \
                mock.patch.object(os, 'statvfs', return_value=SimpleNamespace(f_blocks=1, f_frsize=4096)), \
                mock.patch.object(os, 'makedirs'), mock.patch.object(os, 'fsync'), \
                mock.patch('glob.glob', return_value=['/etc/ssh/ssh_host_ed25519_key.pub']), \
                mock.patch.object(subprocess, 'run', fake_run), contextlib.redirect_stdout(out):
            exec(compile(image_content.FIRSTBOOT_PY, 'firstboot.py', 'exec'), {'open': fake_open, '__name__': '__main__'})
        rec = json.loads(out.getvalue().split('JNR_FIRSTBOOT=', 1)[1].splitlines()[0])
        return '/var/lib/nano-reborn/firstboot.done' in wrote, rec, ran

    def test_grows_once(self):
        done, rec, ran = self.boot(8000 * MIB)
        self.assertTrue(done and rec['ok'])
        self.assertEqual([x for x in ran if x != 'ssh-keygen'], ['sfdisk', 'sfdisk', 'partx', 'resize2fs'])

    def test_a_failed_step_is_tried_again_at_the_next_boot(self):
        for step in ('sfdisk', 'partx', 'resize2fs'):
            with self.subTest(step):
                done, rec, _ = self.boot(8000 * MIB, fail=(step,))
                self.assertFalse(done or rec['ok'])

    def test_power_cut_after_the_partition_grew(self):
        done, rec, ran = self.boot(DISK - START - MIB)
        self.assertIn('resize2fs', ran)
        self.assertNotIn('sfdisk', ran)
        self.assertTrue(done and rec['ok'])


if __name__ == '__main__':
    unittest.main()
