# SPDX-License-Identifier: MIT
"""The frame path of the jnr-egl-x11 platform (stream consumer, dma-buf export, DRI3 import, Present) with a mock
EGL driver and stub xcb functions: examples/multimedia_gaps2/jnr_egl_x11_consumer_test.c.

The headers come from `examples/multimedia_gaps2/inputs.py egl-x11`; without them the test is skipped.
"""
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
D = ROOT / 'examples/multimedia_gaps2'
IN = ROOT / 'artifacts/multimedia-inputs'
INCLUDE = IN / 'sysroot/usr/include'


@unittest.skipUnless(shutil.which('gcc') and (INCLUDE / 'xcb/dri3.h').is_file(), 'no gcc or no fetched headers')
class Consumer(unittest.TestCase):
    def test_every_swap_succeeds(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            for n in ('xcb', 'EGL', 'KHR', 'GLES2'):    # not the C library headers of the arm64 sysroot
                (d / n).symlink_to(INCLUDE / n)
            subprocess.run(['gcc', '-std=gnu99', '-O1', '-w', '-no-pie', '-D_GNU_SOURCE', f'-DJNR_SRC="{D}/jnr_egl_x11.c"',
                            '-I', d, '-I', IN / 'eglexternalplatform-1.2/interface', D / 'jnr_egl_x11_consumer_test.c',
                            '-o', d / 't', '-lpthread', '-Wl,--unresolved-symbols=ignore-all'], check=True, capture_output=True)
            out = subprocess.run([d / 't'], capture_output=True, text=True, timeout=60).stdout
        rows = {m[1]: dict(re.findall(r'(\w+)=(\w+)', m[2])) for m in re.finditer(r'^SCEN (\w+) (.*)$', out, re.M)}
        self.assertEqual(set(rows), {'normal', 'false_empty', 'late', 'late_timeout', 'foreign', 'acq_fail_once', 'remove',
                                     'unknown_event'})
        for name, r in rows.items():
            with self.subTest(name):
                self.assertEqual((r['swaps'], r['ok'], r['first_err'], r['foreign_destroyed']), ('8', '8', '0x0', '0'))
                self.assertEqual(r['presented'], '7' if name == 'acq_fail_once' else '8')
                self.assertEqual(r['completes'], r['presented'])


if __name__ == '__main__':
    unittest.main()
