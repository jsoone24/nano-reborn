# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Nano Reborn contributors
"""prepare_swaps.py: the camera application is built from the pinned public source with patches that apply."""
import io
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts/public_edition'))
import prepare_swaps  # noqa: E402


class CameraApp(unittest.TestCase):
    def test_other_source_is_refused(self):
        with tempfile.TemporaryDirectory() as td:
            outer = Path(td) / 'outer.tbz2'
            for name in (prepare_swaps.NVGST_MEMBER, 'other'):
                with tarfile.open(outer, 'w:bz2') as tf:
                    ti = tarfile.TarInfo(name)
                    ti.size = 3
                    tf.addfile(ti, io.BytesIO(b'abc'))
                with self.assertRaises(SystemExit):
                    prepare_swaps.source_member(outer, Path(td) / 'x')
            with self.assertRaises(SystemExit):
                prepare_swaps.source_member(Path(td) / 'missing', Path(td) / 'x')

    @unittest.skipUnless(prepare_swaps.R32_SOURCES.is_file(), 'needs scripts/fetch-sources.py')
    def test_patches_apply(self):
        with tempfile.TemporaryDirectory() as td:
            t = prepare_swaps.source_member(prepare_swaps.R32_SOURCES, Path(td) / 'src.tbz2')
            subprocess.run(['tar', 'xjf', str(t), '-C', td], check=True)
            for p in sorted((ROOT / 'examples/public_camera_app').glob('0*.patch')):
                subprocess.run(['patch', '--batch', '--fuzz=0', '-s', '-p1', '-d', td + '/nvgstapps_src', '-i', str(p)], check=True)


if __name__ == '__main__':
    unittest.main()
