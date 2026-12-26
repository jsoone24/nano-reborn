# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Nano Reborn contributors
"""The end of the first-boot setup, cut off between its two file removals (power): the next boot must offer a login."""
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / 'examples/oem_config'


class PowerCut(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.t = Path(td.name)
        for d in ('etc', 'var', 'run', 'd', 'bin'):
            (self.t / d).mkdir()
        for n in ('jnr-oem-config-complete', 'jnr-oem-config-console'):
            s = (SRC / n).read_text()
            for a, b in (('/etc/systemd/system', 'etc'), ('/var/lib/nano-reborn', 'var'), ('/run/nano-reborn', 'run'),
                         ('/usr/lib/nano-reborn/oem-config', 'd'), ('/dev/kmsg', 'kmsg'), ('/bin/systemctl', 'bin/systemctl')):
                s = s.replace(a, str(self.t / b))
            self.script(self.t / 'd' / n, s)
        self.script(self.t / 'bin/systemctl', '#!/bin/sh\necho "$@" >> %s/calls\n' % self.t)
        self.script(self.t / 'bin/getent', '#!/bin/sh\n[ "$1" = group ] && echo sudo:x:27:owner || echo owner:x:1000:1000::/:/bin/sh\n')
        self.pending = self.t / 'var/oem-config.pending'
        self.link = self.t / 'etc/default.target'
        self.pending.touch()
        self.link.symlink_to(self.t / 'etc/jnr-oem-config.target')
        self.env = {**os.environ, 'PATH': '%s/bin:%s' % (self.t, os.environ['PATH'])}

    @staticmethod
    def script(p, text):
        p.write_text(text)
        p.chmod(0o755)

    def console(self):
        return subprocess.run([str(self.t / 'd/jnr-oem-config-console'), 'ttyS0', 'echo', 'LOGIN'], env=self.env, timeout=20,
                              stdin=subprocess.DEVNULL, capture_output=True, text=True)

    def test_cut_after_the_first_removal(self):
        rm = self.t / 'bin/rm'
        self.script(rm, '#!/bin/sh\n/bin/rm "$@"\nkill -9 $PPID\n')
        subprocess.run([str(self.t / 'd/jnr-oem-config-complete')], env=self.env, timeout=20)
        rm.unlink()
        self.assertTrue(self.pending.exists(), 'jnr-oem-config.target stays the default without the marker: no login')
        self.assertFalse(os.path.lexists(self.link))
        r = self.console()                                      # the next boot
        self.assertIn('LOGIN', r.stdout, r.stderr)
        self.assertFalse(self.pending.exists())

    def test_whole_completion(self):
        r = subprocess.run([str(self.t / 'd/jnr-oem-config-complete')], env=self.env, timeout=20)
        self.assertEqual(r.returncode, 0)
        self.assertFalse(self.pending.exists() or os.path.lexists(self.link))
        self.assertIn('start graphical.target', (self.t / 'calls').read_text())

    def test_no_administrator_changes_nothing(self):
        self.script(self.t / 'bin/getent', '#!/bin/sh\n[ "$1" = group ] && echo sudo:x:27:\n')
        r = subprocess.run([str(self.t / 'd/jnr-oem-config-complete')], env=self.env, timeout=20)
        self.assertEqual(r.returncode, 1)
        self.assertTrue(self.pending.exists() and os.path.lexists(self.link))


if __name__ == '__main__':
    unittest.main()
