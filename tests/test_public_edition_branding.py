# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Nano Reborn contributors
"""Public desktop kit branding: project artwork in, NVIDIA artwork references out."""
import importlib.util
import os
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def load():
    spec = importlib.util.spec_from_file_location('jdk', ROOT / 'scripts/jetson-desktop-kit.py')
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


class Branding(unittest.TestCase):
    def test_public_branding(self):
        m = load()
        with tempfile.TemporaryDirectory() as d:
            pl = Path(d)
            m.copy_tree(m.PAYLOAD, pl)
            r = m.public_branding(pl)
            for k in m.PUBLIC_ADD:
                self.assertTrue((pl / k).is_file(), k)
                self.assertIn(b'Nano Reborn contributors', (pl / k).read_bytes())
            ov = (pl / 'usr/share/glib-2.0/schemas/90_nano-reborn-jetson-desktop.gschema.override').read_text()
            self.assertNotIn('NVIDIA_', ov)
            self.assertIn("logo='/usr/share/backgrounds/nano-reborn/nano-reborn-logo.svg'", ov)
            self.assertIn('nano-reborn-indicator.svg', (pl / 'usr/share/jetson-desktop/nvpmodel_indicator.py').read_text())
            idx = (pl / 'usr/share/doc/nano-reborn/L4T-README/INDEX.txt').read_text()
            self.assertNotIn('original-L4T', idx)
            self.assertIn('README-nano-reborn.txt', idx)
            self.assertNotIn('original-L4T', (pl / 'usr/share/doc/nano-reborn/L4T-README/README-nano-reborn.txt').read_text())
            self.assertEqual(set(r['artwork']), set(m.PUBLIC_ADD))
            # no NVIDIA artwork file and no reference to one is left
            for p in pl.rglob('*'):
                self.assertNotIn('NVIDIA_', p.name)
                if p.is_file():
                    self.assertNotIn(b'/usr/share/backgrounds/NVIDIA_', p.read_bytes(), p)
            # modes kept
            self.assertTrue(os.access(pl / 'usr/libexec/jetson-desktop/l4t-readme', os.X_OK))


if __name__ == '__main__':
    unittest.main()
