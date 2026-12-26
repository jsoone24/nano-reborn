# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Nano Reborn contributors
"""jsdk-visionworks-run and jsdk-vpi1-run: the EGL platform folder in /tmp belongs to the caller, and variables arrive whole.

Copies of the scripts run with another /opt and with a stand-in for the loader."""
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[1] / 'examples/nano_reborn_sdk/tools'
NAMES = {'jsdk-visionworks-run': 'jsdk-visionworks-egl-none', 'jsdk-vpi1-run': 'jsdk-vpi1-egl-none'}


class Run(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.t = Path(td.name)
        self.tmp = self.t / 'tmp'
        self.tmp.mkdir()
        opt = self.t / 'opt'
        for f in ('nano-reborn/sdk-kit/visionworks-r32/lib/libvisionworks.so.1.6', 'nvidia-gfx-r32/current/lib/libcuda.so.1',
                  'nano-reborn/sdk-kit/cudagdb10-r32/cuda-10.2/targets/aarch64-linux/lib/libcudart.so.10.2',
                  'nano-reborn/sdk-kit/vpi1-r32/lib64/libnvvpi.so.1'):
            (opt / f).parent.mkdir(parents=True, exist_ok=True)
            (opt / f).touch()
        ld = self.t / 'ld'
        ld.write_text('#!/bin/sh\nshift\nexec "$@"\n')
        ld.chmod(0o755)
        for n in NAMES:
            s = (TOOLS / n).read_text().replace('/opt/', str(opt) + '/').replace('/lib/ld-linux-aarch64.so.1', str(ld))
            (self.t / n).write_text(s)

    def run_it(self, name, *args, **env):
        return subprocess.run(['sh', str(self.t / name), *args], capture_output=True, text=True,
                              env={'PATH': '/usr/bin:/bin', 'HOME': '/', 'TMPDIR': str(self.tmp), **env})

    def test_folder_of_somebody_else_is_refused(self):
        other = self.t / 'other'
        other.mkdir()
        for name, folder in NAMES.items():
            link = self.tmp / ('%s.%d' % (folder, os.getuid()))
            link.symlink_to(other)
            r = self.run_it(name, '/bin/echo', 'ran')
            self.assertEqual((r.returncode, r.stdout), (73, ''), name)
            link.unlink()
            r = self.run_it(name, '/bin/echo', 'ran')
            self.assertEqual((r.returncode, r.stdout), (0, 'ran\n'), name + r.stderr)
            self.assertEqual(link.stat().st_mode & 0o777, 0o700)

    def test_kept_variables(self):
        for name, var in (('jsdk-visionworks-run', 'JSDK_VISIONWORKS_KEEP_ENV'), ('jsdk-vpi1-run', 'JSDK_VPI1_KEEP_ENV')):
            r = self.run_it(name, '/bin/sh', '-c', 'echo "$TITLE,$0"', 'a b', TITLE='two  words', **{var: 'TITLE,UNSET'})
            self.assertEqual(r.stdout, 'two  words,a b\n', name + r.stderr)
            r = self.run_it(name, '/bin/echo', 'ran', **{var: 'x}$(touch %s/ran)' % self.t})
            self.assertEqual(r.returncode, 65, name)
            self.assertFalse((self.t / 'ran').exists())

    def test_missing_program_is_named(self):
        for name in NAMES:
            r = self.run_it(name, 'no-such-program')
            self.assertEqual(r.returncode, 127, name)
            self.assertIn('no-such-program: not found', r.stderr)

    def test_advice_is_a_whole_command(self):
        for name in NAMES:
            for line in (TOOLS / name).read_text().splitlines():
                if 'run: sudo nano-reborn-sdk' in line:
                    self.assertIn('sudo nano-reborn-sdk install', line)


if __name__ == '__main__':
    unittest.main()
