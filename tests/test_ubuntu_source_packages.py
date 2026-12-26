# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Nano Reborn contributors
"""ubuntu_source_packages.py, and the Ubuntu logos that public_cleanup.branding_ops replaces. Synthetic inputs only."""
import sys
import tarfile
import tempfile
import time
import types
import unittest
import unittest.mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
sys.path.insert(0, str(ROOT / 'scripts/public_edition'))
import public_cleanup as pc  # noqa: E402
import ubuntu_source_packages as usp  # noqa: E402
from image import steps  # noqa: E402
from image.common import BuildError  # noqa: E402

STATUS = '''Package: libc6
Status: install ok installed
Maintainer: Ubuntu Developers <x@example.org>
Source: glibc (2.39-0ubuntu8)
Version: 2.39-0ubuntu8.1

Package: bind9-libs
Status: install ok installed
Maintainer: Ubuntu Developers <x@example.org>
Source: bind9
Version: 1:9.18.39-0ubuntu0.24.04.7

Package: firefox
Status: install ok installed
Maintainer: Mozilla <x@example.org>
Version: 162.0.2~build1

Package: chromium
Status: install ok installed
Maintainer: XtraDeb Team <x@example.org>
Version: 156.0.1-1xtradeb1.2404.1

Package: pipewire
Status: install ok installed
Maintainer: Ubuntu Developers <x@example.org>
Version: 1.0.5-1ubuntu3.3+jnr1
'''


class SourceList(unittest.TestCase):
    def test_table(self):
        text = usp.table('full', STATUS)
        rows = [l.split('\t') for l in text.splitlines() if not l.startswith('#')]
        self.assertEqual([r[0] for r in rows], ['bind9', 'chromium', 'firefox', 'glibc'])       # pipewire is the project's
        self.assertEqual(rows[0][3], 'https://launchpad.net/ubuntu/+source/bind9/1:9.18.39-0ubuntu0.24.04.7')
        self.assertTrue(rows[1][3].endswith('/+files/chromium_156.0.1-1xtradeb1.2404.1.dsc'))
        self.assertTrue(rows[2][3].endswith('/releases/162.0.2/source/'))
        self.assertEqual(rows[3][1], '2.39-0ubuntu8')                   # the source version, not the binary one
        with tempfile.TemporaryDirectory() as d:
            for n in 'ab':
                (Path(d) / n).write_text(text)
            self.assertEqual(len(usp.read_tables([Path(d) / 'a', Path(d) / 'b'])), 4)

    def test_parts_of_other_source_packages(self):
        status = STATUS + """
Package: busybox-static
Status: install ok installed
Maintainer: Ubuntu Developers <x@example.org>
Source: busybox
Version: 1:1.36.1-6ubuntu3.1
Built-Using: glibc (= 2.39-0ubuntu8.2),
 glibc (= 2.39-0ubuntu8)

Package: removed
Status: deinstall ok config-files
Version: 1
Built-Using: gone (= 1)
"""
        rows = [l.split('\t') for l in usp.table('full', status).splitlines() if not l.startswith('#')]
        self.assertEqual([r[1] for r in rows if r[0] == 'glibc'], ['2.39-0ubuntu8', '2.39-0ubuntu8.2'])
        self.assertNotIn('gone', [r[0] for r in rows])
        with self.assertRaises(SystemExit):
            usp.built_using('Package: a\nStatus: install ok installed\nBuilt-Using: b\n')

    def test_fetch_takes_versions_of_one_source_one_by_one(self):
        busy, overlaps = set(), []

        def fetch(url, dest, sha256):
            if dest in busy:
                overlaps.append(dest)
            busy.add(dest)
            time.sleep(0.05)
            busy.discard(dest)
        index = {('a', v): ('pool/main/a/a', [('a.orig.tar.xz', '0' * 64)]) for v in '123'}
        with tempfile.TemporaryDirectory() as d, unittest.mock.patch.object(usp, 'snapshot_index', return_value=index), \
                unittest.mock.patch.object(usp.ubuntu_debs, 'fetch', fetch):
            (Path(d) / 'list').write_text(''.join('a\t%s\t%s\tx\n' % (v, usp.UBUNTU) for v in '123'))
            usp.fetch(Path(d) / 'out', [Path(d) / 'list'], jobs=3)
        self.assertEqual(overlaps, [])

    def test_unknown_publisher_stops(self):
        with self.assertRaises(SystemExit):
            usp.address('x', '1', 'somewhere')

    def test_index_and_dsc(self):
        h = 'a' * 64
        para = 'Package: x\nVersion: 1:2-3\nDirectory: pool/main/x/x\nChecksums-Sha256:\n %s 10 x_2-3.dsc\n %s 9 x_2.orig.tar.xz\nHomepage: y\n' % (h, h)
        self.assertEqual(usp.sources_index(para), {('x', '1:2-3'): ('pool/main/x/x', [('x_2-3.dsc', h), ('x_2.orig.tar.xz', h)])})
        self.assertEqual(usp.dsc_name('x', '1:2-3'), 'x_2-3.dsc')
        with self.assertRaises(SystemExit):
            usp.checksums('Checksums-Sha256:\n %s 1 ../x\n' % h)
        with self.assertRaises(SystemExit):
            usp.checksums('<html>')

    def test_pack_splits_and_repeats(self):
        with tempfile.TemporaryDirectory() as d:
            top = Path(d) / 'in/files'
            for n in ('a', 'b', 'c'):
                (top / n).mkdir(parents=True)
                (top / n / (n + '.dsc')).write_bytes(n.encode() * 3000)
            for out in ('o1', 'o2'):
                usp.pack(Path(d) / 'in', Path(d) / out, limit=11000)
            self.assertEqual((Path(d) / 'o1/SHA256SUMS').read_text(), (Path(d) / 'o2/SHA256SUMS').read_text())
            names = []
            for t in sorted((Path(d) / 'o1').glob('*.tar')):
                with tarfile.open(t) as tf:
                    names.append(tf.getnames())
            self.assertEqual(names, [['a/a.dsc', 'b/b.dsc'], ['c/c.dsc']])
        with self.assertRaises(SystemExit):
            usp.volumes([('big', 100)], 50)

    def test_the_image_gets_no_placeholder(self):
        with tempfile.TemporaryDirectory() as d:
            src = Path(d) / 'artifacts/public-edition/sources'
            src.mkdir(parents=True)
            (src / 'SHA256SUMS').write_text('x')
            root = unittest.mock.Mock()
            root.read.return_value = STATUS.encode()
            b = types.SimpleNamespace(root=root, edition='full')
            with unittest.mock.patch.object(steps, 'TREE', Path(d)):
                (src / 'SOURCE.txt').write_text('sum <SOURCE-SHA256>\n')
                steps.source_archive(b)
                put = {c.args[0]: c.args[1] for c in root.put.call_args_list}
                self.assertNotIn('<SOURCE', put[steps.DOC + '/SOURCE'])
                self.assertIn('glibc\t', put[usp.LIST])
                (src / 'SOURCE.txt').write_text('at <SOURCE-URL>\n')
                with self.assertRaises(BuildError):
                    steps.source_archive(b)


class Logos(unittest.TestCase):
    def test_logos_are_replaced_and_diverted(self):
        class Batch:
            def __init__(self, top):
                self.top = top

            def exists(self, p):
                return (self.top / p[1:]).exists()

            def write(self, p, host, mode, uid, gid, size):
                f = self.top / p[1:]
                f.parent.mkdir(parents=True, exist_ok=True)
                f.write_bytes(Path(host).read_bytes())
        with tempfile.TemporaryDirectory() as d:
            top, work = Path(d) / 'root', Path(d) / 'work'
            files = set(pc.UBUNTU_LOGOS) | {r for r in pc.UBUNTU_LOGOS.values() if r.startswith('/')}
            for p in files:
                (top / p[1:]).parent.mkdir(parents=True, exist_ok=True)
                (top / p[1:]).write_text('ubuntu' if p in pc.UBUNTU_LOGOS else 'grid')
            walk = {p: types.SimpleNamespace(mode=0o100644, kind='file') for p in files}
            pc.branding_ops(Batch(top), top, walk, {'out': work}, {}, {})
            diverted = (top / pc.DIVERSIONS[1:]).read_text().splitlines()[0::3]
            for p in pc.UBUNTU_LOGOS:
                self.assertNotEqual((top / p[1:]).read_bytes(), b'ubuntu', p)
                self.assertEqual((top / (p[1:] + '.ubuntu')).read_bytes(), b'ubuntu', p)
                self.assertIn(p, diverted)
            del walk['/usr/share/pixmaps/ubuntu-logo.svg']
            with self.assertRaises(SystemExit):
                pc.branding_ops(Batch(top), top, walk, {'out': work}, {}, {})


if __name__ == '__main__':
    unittest.main()
