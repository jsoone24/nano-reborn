# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Nano Reborn contributors
"""l4t_version.sh: each source of the release, their order, use as a program and with '.'."""
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / 'examples/l4t_version/l4t_version.sh'
NAMES = 'L4T_VERSION L4T_RELEASE L4T_REVISION L4T_REVISION_MAJOR L4T_REVISION_MINOR'.split()
BUNDLE = {'id': 'x', 'generation': 'L4T R36.4.4 (libcuda 36.4.4, CUDA 12.6 driver API; GL 540.4.0)', 'layout': 'y'}


class L4tVersion(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir)
        self.put('/var/lib/dpkg/status', '')

    def put(self, path, text):
        p = self.dir / path.lstrip('/')
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)

    def run_tool(self, want=0):
        r = subprocess.run(['sh', str(TOOL)], env=dict(os.environ, L4T_ROOT=str(self.dir)), capture_output=True, text=True)
        self.assertEqual(r.returncode, want, r.stderr)
        return dict(l.split('=', 1) for l in r.stdout.splitlines()), r.stderr

    def values(self, want):
        v, _ = self.run_tool()
        self.assertEqual([v[n] for n in NAMES], want)
        return v['L4T_VERSION_SOURCE'], v['L4T_VERSION_STRING']

    def bundle(self):
        self.put('/opt/nvidia-gfx-r36/current/BUNDLE.json', json.dumps(BUNDLE, indent=1) + '\n')

    def package(self, version, state='installed'):
        self.put('/var/lib/dpkg/status', 'Package: nvidia-l4t-core\nStatus: install ok %s\nArchitecture: arm64\nMaintainer: x\n'
                 'Description: x\nVersion: %s\n\n' % (state, version))

    def test_image(self):
        self.bundle()
        self.assertEqual(self.values(['36.4.4', '36', '4.4', '4', '4']), ('/opt/nvidia-gfx-r36/current/BUNDLE.json', BUNDLE['generation']))

    def test_package_comes_before_the_bundle(self):
        self.bundle()
        self.package('32.7.6-20241104234540')
        self.assertEqual(self.values(['32.7.6', '32', '7.6', '7', '6']), ('package nvidia-l4t-core', '32.7.6-20241104234540'))

    def test_removed_package_does_not_count(self):
        self.bundle()
        self.package('32.7.6-20241104234540', 'config-files')
        self.assertEqual(self.values(['36.4.4', '36', '4.4', '4', '4'])[0], '/opt/nvidia-gfx-r36/current/BUNDLE.json')

    def test_release_file_comes_first(self):
        self.bundle()
        self.package('36.4.4-20250616085344')
        self.put('/etc/nv_tegra_release', '# R32 (release), REVISION: 7.1, GCID: 1, BOARD: t210ref, EABI: aarch64\n# more\n')
        self.assertEqual(self.values(['32.7.1', '32', '7.1', '7', '1'])[0], '/etc/nv_tegra_release')

    def test_nothing(self):
        v, err = self.run_tool(1)
        self.assertEqual(v, {})
        self.assertIn('no Jetson Linux release found', err)

    def test_sourced(self):
        self.bundle()
        for shell in ('sh', 'bash'):
            r = subprocess.run([shell, '-euc', '. "$1"; echo "$L4T_VERSION/$L4T_RELEASE"; env | grep -c "^L4T_REVISION"', shell, str(TOOL)],
                               env=dict(os.environ, L4T_ROOT=str(self.dir)), capture_output=True, text=True)
            self.assertEqual((r.returncode, r.stdout), (0, '36.4.4/36\n3\n'), r.stderr)

    def test_in_the_image(self):
        parts = json.loads((ROOT / 'manifests/image-parts.json').read_text())['parts']
        rows = [c for p in parts for c in p.get('files', []) if c['to'] == '/usr/bin/l4t_version.sh']
        self.assertEqual(rows, [{'from': 'examples/l4t_version/l4t_version.sh', 'to': '/usr/bin/l4t_version.sh', 'mode': '0755'}])


if __name__ == '__main__':
    unittest.main()
