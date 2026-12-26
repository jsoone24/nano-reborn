# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Nano Reborn contributors
"""Scripts that download or unpack: what an interrupted run leaves is not taken for a whole result. No network."""
import contextlib
import hashlib
import importlib.util
import io
import json
import os
import socket
import subprocess
import sys
import tarfile
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'scripts'), str(ROOT / 'scripts/public_edition'), str(ROOT / 'tools')]
import git_source                                                                 # noqa: E402
import make_sdk_lock                                                              # noqa: E402
from image import packages, vendor                                                # noqa: E402
from nano_reborn_sdk import common, sources                                       # noqa: E402


def load(name):
    spec = importlib.util.spec_from_file_location(name.replace('-', '_'), ROOT / 'scripts' / (name + '.py'))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


class Interrupted(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.t = Path(td.name)

    def test_git_fetch_that_failed_is_done_again(self):
        src = self.t / 'src'
        src.mkdir()
        (src / 'f').write_text('x')
        for c in (['init', '-q'], ['add', 'f'], ['-c', 'user.name=t', '-c', 'user.email=t@example.invalid', 'commit', '-qm', 't']):
            git_source.git(src, *c)
        commit, tree = git_source.git(src, 'rev-parse', 'HEAD', 'HEAD^{tree}').decode().split()
        want = git_source.files_sha256(src)
        with self.assertRaises(SystemExit):
            git_source.checkout(self.t / 'out', str(self.t / 'offline'), commit, tree, want)
        self.assertEqual((git_source.checkout(self.t / 'out', str(src), commit, tree, want) / 'f').read_text(), 'x')

    def test_index_files_whose_check_failed_are_fetched_again(self):
        got = []

        class Enough(Exception):
            pass

        def fetch(url, dest, sha256=None, size=None):
            if self.t in Path(dest).parents and not Path(dest).exists():
                got.append(Path(dest).name)
                Path(dest).write_text('new')
            if len(got) == 3:
                raise Enough
            return dest
        for call, folder in ((lambda: sources.jetson_index('t210', 'r32.7'), 'jetson-t210-r32.7'),
                             (sources.cuda_repo_index, 'cuda-ubuntu2404-sbsa')):
            d = self.t / folder
            d.mkdir()
            for n in ('Release', 'Release.gpg', 'Packages.gz'):
                (d / n).write_text('cut short')
            got.clear()
            with mock.patch.object(sources, 'IDX', self.t), mock.patch.object(sources, 'fetch', fetch), \
                    mock.patch.object(sources, '_gpg_keyring', side_effect=SystemExit), \
                    contextlib.suppress(Enough, SystemExit):
                call()
            self.assertEqual(got, ['Release', 'Release.gpg', 'Packages.gz'])

    def test_half_unpacked_source_tree_is_refused(self):
        m = load('prepare-sources')
        arc, dest = self.t / 'a.tar', self.t / 'tree'
        with tarfile.open(arc, 'w') as t:
            for n in 'ab':
                t.addfile(tarfile.TarInfo(n), io.BytesIO())
        want = sources.sha(arc)
        dest.mkdir()
        (dest / 'a').touch()
        with contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(RuntimeError):
                m.extract(arc, dest, want)
            m.extract(arc, self.t / 'new', want)
            m.extract(arc, self.t / 'new', want)
        self.assertTrue((self.t / 'new/b').exists())

    def test_half_unpacked_runtime_package_is_not_kept(self):
        m = load('fetch-runtime-layer')
        deb = self.t / 'cache/runtime-debs/x.deb'
        deb.parent.mkdir(parents=True)
        deb.write_bytes(b'deb')
        (self.t / 'manifests').mkdir()
        (self.t / 'manifests/runtime-drm.lock.json').write_text(json.dumps({'packages': [
            {'package': 'x', 'version': '1', 'filename': 'x.deb', 'bytes': 3, 'sha256': sources.sha(deb), 'url': 'https://example.invalid/x.deb'}]}))
        real, fail = subprocess.run, [True]

        def run(cmd, **kw):
            if cmd[0] != 'dpkg-deb':
                return real(cmd, **kw)
            Path(cmd[-1], 'half' if fail[0] else 'whole').touch()
            if fail.pop():
                fail.append(False)
                raise subprocess.CalledProcessError(2, cmd)
        with mock.patch.object(m, 'ROOT', self.t), mock.patch.object(m.subprocess, 'run', run), \
                mock.patch.object(sys, 'argv', ['x', 'drm']), contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(subprocess.CalledProcessError):
                m.main()
            m.main()
        self.assertEqual([p.name for p in (self.t / '.local/runtime-layers/drm/x').iterdir()], ['whole'])

    def test_toolchain_package_that_the_archive_dropped(self):
        """The snapshot service is asked next, with a time limit; Launchpad is not needed."""
        m, asked = load('bootstrap-user-tools'), []
        rows = json.loads((ROOT / 'manifests/host-tools.lock.json').read_text())['packages']
        row = dict(next(r for r in rows if r['package'] == 'bison'), sha256=hashlib.sha256(b'deb').hexdigest())
        (self.t / 'manifests').mkdir()
        (self.t / 'manifests/host-tools.lock.json').write_text(json.dumps({'packages': [row]}))

        def urlopen(url, timeout=0):
            asked.append(url)
            self.assertGreater(timeout, 0)
            if 'snapshot.ubuntu.com' not in url:
                raise urllib.error.HTTPError(url, 404, 'gone', {}, None)
            return io.BytesIO(b'deb')
        with mock.patch.object(m, 'ROOT', self.t), mock.patch.object(m.subprocess, 'run', return_value=mock.Mock(returncode=1)), \
                mock.patch.object(urllib.request, 'urlopen', urlopen), contextlib.redirect_stdout(io.StringIO()):
            m.main()
        self.assertEqual((self.t / row['archive']).read_bytes(), b'deb')
        self.assertEqual([u.split('/')[2] for u in asked], ['archive.ubuntu.com', 'snapshot.ubuntu.com'])
        for r in rows:
            self.assertRegex(r['filename'], r'^pool/(main|universe)/.+\.deb$')


class Temp(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.tmp = Path(t.name)


class Broken(Exception):
    pass


def half_written(path, text, *a, **k):
    with open(path, 'w') as f:
        f.write(text[:len(text) // 2])
    raise Broken


class Vendor(Temp):
    def deb(self, name):
        d = self.tmp / name
        (d / 'DEBIAN').mkdir(parents=True)
        (d / 'DEBIAN/control').write_text('Package: %s\nVersion: 32.7.6-1\nArchitecture: arm64\nMaintainer: x\nDescription: x\n' % name)
        (d / 'usr').mkdir()
        (d / 'usr' / name).write_text(name * 40)
        subprocess.run(['dpkg-deb', '--root-owner-group', '-b', str(d), str(self.tmp / (name + '_32.7.6-1_arm64.deb'))], check=True, stdout=subprocess.DEVNULL)
        return self.tmp / (name + '_32.7.6-1_arm64.deb')

    def setUp(self):
        super().setUp()
        debs = [self.deb('nvidia-l4t-' + n) for n in ('core', 'multimedia')]
        with tarfile.open(self.tmp / 'driver.tbz2', 'w:bz2') as t:
            for d in debs:
                t.add(d, vendor.DRIVER_PACKAGES + d.name)
        self.cache = self.tmp / 'cache/image-vendor'
        for k, v in (('TREE', self.tmp), ('DRIVER', 'driver.tbz2'), ('CACHE', self.cache)):
            p = mock.patch.object(vendor, k, v)
            p.start()
            self.addCleanup(p.stop)

    def test_interrupted_unpacking_is_finished_later(self):
        real, seen = Path.write_bytes, []

        def cut(p, data):
            seen.append(p)
            if len(seen) == 2:
                raise Broken
            return real(p, data)
        with mock.patch.object(Path, 'write_bytes', cut), self.assertRaises(Broken):
            vendor.index()
        idx, sources = vendor.index()
        self.assertEqual(len(sources), 2)
        self.assertIn('/usr/nvidia-l4t-multimedia', [m for _, m in idx.values()])

    def test_half_written_index_is_not_used(self):
        with mock.patch.object(Path, 'write_text', half_written), self.assertRaises(Broken):
            vendor.index()
        self.assertEqual(len(vendor.index()[0]), 2)


class PackageCache(Temp):
    def test_a_file_that_the_other_edition_links_first_is_not_written_again(self):
        have, cache = self.tmp / 'have', self.tmp / 'cache'
        have.mkdir()
        (have / 'a.deb').write_bytes(b'deb')
        row = {'size': 3, 'sha256': packages.sha256(have / 'a.deb')}
        real = os.link

        def late(a, b):          # the other build made the link a moment ago
            real(a, b)
            raise FileExistsError
        with mock.patch.multiple(packages, CACHE=cache, HAVE=[str(have)], deb_name=lambda r: 'a.deb'), mock.patch('os.link', late), \
                mock.patch.object(Path, 'write_bytes', side_effect=Broken):
            packages.fetch({}, [row])
        self.assertTrue((cache / 'a.deb').samefile(have / 'a.deb'))


class SdkIndex(Temp):
    def test_half_written_index_is_not_used(self):
        f = self.tmp / 'a.tar.gz'
        with tarfile.open(f, 'w:gz') as t:
            t.add(__file__, 'x')
        a = {'url': 'https://example.invalid/a.tar.gz', 'sha256': make_sdk_lock.sha_file(f), 'size': f.stat().st_size}
        with mock.patch.object(Path, 'write_text', half_written), self.assertRaises(Broken):
            make_sdk_lock.members(a, self.tmp)
        self.assertEqual(list(make_sdk_lock.members(a, self.tmp)), ['x'])


class CutDownload(Temp):
    def test_short_file_without_a_pin_is_not_kept(self):
        body, answers = b'x' * 1000, [400, 1000]
        s = socket.create_server(('127.0.0.1', 0))
        self.addCleanup(s.close)

        def serve():
            for n in answers:
                c, _ = s.accept()
                c.recv(9999)
                c.sendall(b'HTTP/1.1 200 OK\r\nContent-Length: 1000\r\n\r\n' + body[:n])
                c.close()
        threading.Thread(target=serve, daemon=True).start()
        url, dest = 'http://127.0.0.1:%d/Packages.gz' % s.getsockname()[1], self.tmp / 'Packages.gz'
        with mock.patch.dict(os.environ, {'no_proxy': '127.0.0.1'}):
            with contextlib.suppress(SystemExit):
                common.fetch(url, dest)
            common.fetch(url, dest)
        self.assertEqual(dest.stat().st_size, 1000)


if __name__ == '__main__':
    unittest.main()
