# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Nano Reborn contributors
"""VPI 2.4.8: our "no PVA" library, its provenance file, and the installer's rows."""
import ctypes
import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / 'examples/nano_reborn_sdk/vpi2'
sys.path.insert(0, str(ROOT / 'scripts/public_edition'))
import make_sdk_lock as L  # noqa: E402

CODE = (SRC / 'vpi2_nopva.c').read_text()
NAMES = re.findall(r'^NO_DEVICE\((\w+)\)$', CODE, re.M)
OWN_DIR = '/opt/nano-reborn/sdk-kit/vpi2/lib'


@unittest.skipUnless(shutil.which('gcc'), 'no host compiler')
class Library(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        so = Path(cls.tmp.name) / 'libnvpvaintf.so'
        subprocess.run(['gcc', '-std=c11', '-Wall', '-Wextra', '-Werror', '-fPIC', '-fvisibility=hidden', '-shared',
                        str(SRC / 'vpi2_nopva.c'), '-o', str(so)], check=True)
        cls.lib, cls.so = ctypes.CDLL(str(so)), str(so)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_every_device_function_says_unavailable(self):
        self.assertEqual(len(NAMES), len(set(NAMES)))
        self.assertGreater(len(NAMES), 30)
        for n in NAMES:
            self.assertEqual(getattr(self.lib, n)(), 3, n)

    def test_query_succeeds_and_writes_nothing(self):
        buf = ctypes.create_string_buffer(b'\xa5' * 256, 256)
        size = ctypes.c_uint64(0xa5a5)
        self.assertEqual(self.lib.PvaGetCharacteristics(buf, ctypes.c_uint64(256), ctypes.byref(size)), 0)
        self.assertEqual((buf.raw, size.value), (b'\xa5' * 256, 0xa5a5))

    def test_egl_platform_on_a_desktop(self):
        code = 'import ctypes, sys; c = ctypes.CDLL(None); c.getenv.restype = ctypes.c_char_p; ctypes.CDLL(sys.argv[1]); print(c.getenv(b"EGL_PLATFORM"))'
        for env, want in (({}, None), ({'DISPLAY': ''}, None), ({'DISPLAY': ':0'}, b'x11'), ({'DISPLAY': 'localhost:10.0'}, b'surfaceless'),
                          ({'DISPLAY': ':0', 'EGL_PLATFORM': 'wayland'}, b'wayland')):
            r = subprocess.run([sys.executable, '-c', code, self.so], env=env, capture_output=True, text=True, check=True)
            self.assertEqual(r.stdout.strip(), repr(want), env)

    def test_nvmedia_device_does_not_exist(self):
        self.lib.NvMediaDeviceCreate.restype = ctypes.c_void_p
        self.assertIsNone(self.lib.NvMediaDeviceCreate())
        self.lib.NvMediaDeviceDestroy(None)


class Provenance(unittest.TestCase):
    def test_special_names_are_explained(self):
        text = (SRC / 'SOURCES.md').read_text()
        for n in ('PvaGetCharacteristics', 'NvMediaDeviceCreate', 'NvMediaDeviceDestroy', 'PvaQueueSubmit',
                  'PvaProgramSetDMADescriptorsV2', 'PvaProgramSetPointerValueEx',
                  'PvaGetNumberofPFSDTests', 'PvaIsVMStateOperational'):
            self.assertIn('`%s`' % n, text)
            self.assertIn(n, CODE)
        self.assertNotIn('PvaExecutableCreateforPFSD', CODE)      # no public source: SOURCES.md, "Not there on purpose"


class Installer(unittest.TestCase):
    def setUp(self):
        self.rows = {a['name']: a for a in json.loads(L.ARCHIVES.read_text())['archives']}

    def test_rows(self):
        for name, lic in (('libnvvpi2 2.4.8', 'vpi'), ('vpi2-dev 2.4.8', 'vpi'), ('cuPVA 2.3.0', 'cupva-2.3')):
            self.assertEqual(self.rows[name]['licence'], lic)
            self.assertEqual(set(self.rows[name]['editions']), {'full', 'modern'})

    def test_nvidia_pva_driver_is_not_offered(self):
        self.assertFalse([n for n, a in self.rows.items() if 'nvidia-l4t-pva' in a['url']])

    def test_loader_directories(self):
        for ed in ('full', 'modern'):
            d = L.LOADER_DIRS[ed]
            self.assertIn(OWN_DIR, d)
            self.assertIn('/opt/nvidia/vpi2/lib/aarch64-linux-gnu', d)
            self.assertIn('/opt/nvidia/cupva-2.3/lib/aarch64-linux-gnu', d)


if __name__ == '__main__':
    unittest.main()
