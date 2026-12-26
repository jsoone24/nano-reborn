# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Nano Reborn contributors
"""The list of the SDK kit's own files that ship in the gpu-payload."""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts/public_edition'))
sys.path.insert(0, str(ROOT / 'scripts'))
import make_sdk_lock as L  # noqa: E402

PINNED = ROOT / 'manifests/public-edition/kit211-payload-extra.tsv'


class PayloadExtra(unittest.TestCase):
    def test_pinned_manifest_host_files(self):
        import kit_installer_extras as kx
        hdr, rows = kx.read_payload_extra(PINNED)
        self.assertEqual(hdr['kit_tar_sha256'], '6e4a12ed3788894ca9684db0742f2e9761168e2428fb19c45bdf75f5044bd88b')
        self.assertEqual(hdr['lib_dirs'], {})
        self.assertEqual(len(rows), 15)
        self.assertEqual(sum('ubuntu-deb' in r['source'] for r in rows), 4)
        for r in rows:
            # a build artifact of the kit, or the project's source file in this tree
            self.assertTrue(r['host'].startswith(('artifacts/public-edition/payload-extra/6e4a12ed/files/', 'examples/nano_reborn_sdk/')), r['host'])
            self.assertFalse(r['dest'].startswith('/etc/'))
            hp = ROOT / r['host']
            if hp.exists():                      # host files are build artifacts, not in git
                self.assertEqual(L.sha_file(hp), r['sha256'])


if __name__ == '__main__':
    unittest.main()
