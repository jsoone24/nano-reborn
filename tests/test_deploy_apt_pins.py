import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class AptPins(unittest.TestCase):
    """deploy/apt pin file: apt upgrade must not replace the kernel, boot path or NVIDIA bundles."""

    def test_pins(self):
        t = (ROOT / 'deploy/apt/99-nano-reborn.pref').read_text()
        stanzas = [s for s in t.split('\n\n') if 'Package:' in s]
        self.assertEqual(len(stanzas), 3)
        for s in stanzas:
            self.assertIn('Pin: release *', s)
            self.assertIn('Pin-Priority: -1', s)
        for pkg in ('linux-image*', 'linux-generic*', 'flash-kernel', 'u-boot*', 'nvidia-l4t-*',
                    'libcudnn*', 'libnvinfer*', 'cuda-*'):
            self.assertIn(pkg, t)
