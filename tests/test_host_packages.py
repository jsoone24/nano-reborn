# SPDX-License-Identifier: MIT
"""The host packages: the apt line of docs/BUILD.md and manifests/host-system.json name the same ones."""
import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class HostPackages(unittest.TestCase):
    def test_build_md_and_manifest_agree(self):
        doc = (ROOT / 'docs/BUILD.md').read_text()
        line = re.search(r'sudo apt install ((?:.*\\\n)*.*)\n', doc)[1].replace('\\\n', ' ').split()
        m = json.loads((ROOT / 'manifests/host-system.json').read_text())
        rows = m['packages'] + m['check_packages']
        self.assertEqual(line, sorted(r['package'] for r in rows))
        self.assertTrue(all(r['version'] and r['use'] for r in rows))


if __name__ == '__main__':
    unittest.main()
