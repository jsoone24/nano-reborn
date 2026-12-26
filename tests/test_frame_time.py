# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Nano Reborn contributors
"""jnr_frame_time.h, the frame statistics of nveglglessink: known values, and calls from two threads."""
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

GAPS = Path(__file__).resolve().parents[1] / 'examples/multimedia_gaps2'


@unittest.skipUnless(shutil.which('gcc'), 'needs gcc')
class FrameTime(unittest.TestCase):
    def build(self, name, *flags):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        out = d.name + '/test'
        r = subprocess.run(['gcc', '-O2', '-Wall', '-Wextra', '-Werror', '-I', GAPS, GAPS / 'video_sink_test' / name, '-o', out,
                            *flags, '-lm', '-lpthread'], capture_output=True, text=True, timeout=120)
        return out, r

    def test_values(self):
        out, r = self.build('frame_time_test.c')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(subprocess.run([out], capture_output=True, text=True, timeout=60).stdout, 'ok\n')

    def test_restart_from_another_thread(self):
        out, r = self.build('frame_time_thread_test.c', '-g', '-fsanitize=thread')
        if r.returncode and 'tsan' in r.stderr:
            self.skipTest('no thread checker')
        self.assertEqual(r.returncode, 0, r.stderr)
        # the thread checker does not start with every setting of the address layout
        fixed = ['setarch', '-R'] if shutil.which('setarch') else []
        r = subprocess.run(fixed + [out], capture_output=True, text=True, timeout=120)
        if 'unexpected memory mapping' in r.stderr or 'failed to set personality' in r.stderr:
            self.skipTest('the thread checker does not run here')
        self.assertEqual((r.returncode, r.stdout), (0, 'ok\n'), r.stderr)


if __name__ == '__main__':
    unittest.main()
