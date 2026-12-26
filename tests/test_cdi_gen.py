"""jsdk-cdi-gen works with the edition.json that the image builder writes and the directories of nano-reborn-sdk."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TOOL = ROOT / 'examples/nano_reborn_sdk/container/jsdk-cdi-gen.py'


class CdiGen(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.root = Path(td.name)
        for f in ('opt/nvidia-gfx-r36/gfx-1/lib/libEGL_nvidia.so.0', 'opt/nvidia-gfx-r36/gfx-1/lib/libcuda.so.1',
                  'opt/nano-reborn/sdk/full/lib/libcudart.so.11.0', 'usr/bin/nvidia-cdi-hook', 'sbin/ldconfig.real',
                  'usr/lib/nano-reborn/cuda-11.8/version.json'):
            self.put(f)
        os.symlink('gfx-1', self.root / 'opt/nvidia-gfx-r36/current')
        os.symlink('/opt/nvidia-gfx-r36/current/lib/libcuda.so.1', self.root / 'opt/nano-reborn/sdk/full/lib/libcuda.so.1')
        (self.root / 'usr/local').mkdir()
        os.symlink('/usr/lib/nano-reborn/cuda-11.8', self.root / 'usr/local/cuda')
        self.put('etc/ld.so.conf.d/00-gfx.conf', '/opt/nvidia-gfx-r36/current/lib\n')
        self.put('etc/ld.so.conf.d/01-sdk.conf', '/opt/nano-reborn/sdk/full/lib\n')
        # the fields of scripts/image: no field names a directory of the SDK
        self.put('etc/nano-reborn/edition.json', json.dumps({'edition': 'full', 'build_id': '0', 'version': '24.04'}))

    def put(self, rel, text=''):
        p = self.root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)

    def go(self, *args):
        return subprocess.run([sys.executable, '-B', str(TOOL), '--root', str(self.root), *args], capture_output=True, text=True)

    def test_spec(self):
        # libcuda.so.1 is an absolute link; a file with that name lets os.path.exists follow it on the build computer
        link = self.root / 'opt/nano-reborn/sdk/full/lib/libcuda.so.1'
        link.unlink()
        link.write_text('')
        r = self.go()
        self.assertEqual(r.returncode, 0, r.stderr)
        spec = json.loads((self.root / 'etc/cdi/nano-reborn.json').read_text())['containerEdits']
        self.assertEqual([m['hostPath'] for m in spec['mounts']],
                         ['/opt/nano-reborn/sdk/full', '/opt/nvidia-gfx-r36', '/usr/lib/nano-reborn/cuda-11.8', '/usr/local/cuda'])
        self.assertIn('NANO_REBORN_LIBRARY_DIRS=/opt/nvidia-gfx-r36/gfx-1/lib:/opt/nano-reborn/sdk/full/lib', spec['env'])
        self.assertEqual(self.go('--check').returncode, 0)

    def test_toolkit_behind_the_link_folder(self):
        self.put('opt/nvidia-gfx-r36/current/lib/x')
        self.put('usr/local/cuda-11.8/bin/nvcc')
        self.put('usr/local/cuda-10.2/bin/nvcc')
        link = self.root / 'opt/nano-reborn/sdk/full/lib/libcuda.so.1'
        link.unlink()
        link.write_text('')
        d = self.root / 'usr/lib/nano-reborn/cuda-11.8'
        (d / 'bin').mkdir()
        os.symlink('/usr/local/cuda-11.8/bin/nvcc', d / 'bin/nvcc')
        os.symlink('/usr/local/cuda-11.8/include', d / 'include')
        self.put('opt/nvidia/full/npp-11.4/x')
        r = self.go()
        self.assertEqual(r.returncode, 0, r.stderr)
        spec = json.loads((self.root / 'etc/cdi/nano-reborn.json').read_text())['containerEdits']
        paths = [m['hostPath'] for m in spec['mounts']]
        self.assertIn('/usr/local/cuda-11.8', paths)
        self.assertNotIn('/usr/local/cuda-10.2', paths)
        self.assertIn('/opt/nvidia/full', paths)            # the toolkit's NPP links point into it

    def test_no_spec_without_the_sdk(self):
        (self.root / 'opt/nano-reborn/sdk/full/lib/libcudart.so.11.0').unlink()
        r = self.go()
        self.assertEqual(r.returncode, 2)
        self.assertFalse((self.root / 'etc/cdi/nano-reborn.json').exists())


if __name__ == '__main__':
    unittest.main()
