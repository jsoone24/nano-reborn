# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Nano Reborn contributors
"""The project textures of the rebuilt graphics demos."""
import hashlib
import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts/public_edition'))
sys.path.insert(0, str(ROOT / 'scripts'))


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


TX = load('gd_textures', ROOT / 'examples/public_edition/artwork/graphics_demos_textures.py')


class Textures(unittest.TestCase):
    def test_ctree_tga_shape(self):
        t = TX.ctree_tga()
        self.assertEqual(len(t), 18 + 128 * 64 * 4 + 26)
        self.assertEqual(t[:18], bytes([0, 0, 2, 0, 0, 0, 0, 0, 0, 0, 0, 0, 128, 0, 64, 0, 32, 8]))
        self.assertTrue(t.endswith(b'TRUEVISION-XFILE.\x00'))
        self.assertEqual(t, TX.ctree_tga())

    def test_eglstreamcube_rgb_shape(self):
        d = TX.eglstreamcube_rgb()
        self.assertEqual(len(d), 420 * 420 * 3)
        self.assertEqual(hashlib.sha256(d).hexdigest(), hashlib.sha256(TX.eglstreamcube_rgb()).hexdigest())

    def test_headers_written(self):
        with tempfile.TemporaryDirectory() as tmp:
            for d in ('ctree', 'eglstreamcube'):
                (Path(tmp) / d).mkdir()
            TX.write(tmp)
            h = (Path(tmp) / 'eglstreamcube/nvidia.h').read_text()
            self.assertNotIn('NVIDIA', h)
            body = ''.join(line[1:-1] for line in h.splitlines() if line.startswith('"'))
            self.assertEqual(len(body) // 4, 420 * 420 * 3)
            c = (Path(tmp) / 'ctree/NVidiaLogo_img.h').read_text()
            self.assertIn('static unsigned char NVidiaLogo_img[] = {', c)
            self.assertEqual(c.count('0x'), 18 + 128 * 64 * 4 + 26)


if __name__ == '__main__':
    unittest.main()
