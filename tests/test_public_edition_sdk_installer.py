# SPDX-License-Identifier: MIT
"""nano-reborn-sdk first-boot installer: synthetic lock, offline route."""
import contextlib
import errno
import hashlib
import importlib.machinery
import importlib.util
import io
import json
import os
import subprocess
import sys
import tarfile
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / 'examples/public_edition/sdk_installer/nano-reborn-sdk'


def sha(b):
    return hashlib.sha256(b).hexdigest()


def tar_bytes(files, mode='w:gz'):
    bio = io.BytesIO()
    with tarfile.open(fileobj=bio, mode=mode) as t:
        for name, data in files.items():
            ti = tarfile.TarInfo(name)
            ti.size = len(data)
            ti.mode = 0o644
            t.addfile(ti, io.BytesIO(data))
    return bio.getvalue()


class Installer(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.t = Path(self.td.name)
        self.root = self.t / 'root'
        self.src = self.t / 'usb'
        self.src.mkdir()
        (self.root / 'etc/ld.so.conf.d').mkdir(parents=True)
        (self.root / 'opt/nvidia-gfx-r36/current/lib').mkdir(parents=True)
        (self.root / 'opt/nvidia-gfx-r36/current/lib/libcuda.so.1').write_bytes(b'driver')
        (self.root / 'etc/ld.so.conf.d/00-nano-reborn-gfx-r36.conf').write_text('/opt/nvidia-gfx-r36/current/lib\n')
        lic_pre = b'CUDA EULA text\nline 2\n'
        (self.src / 'LICENSE.txt').write_bytes(lic_pre)
        self.lib = b'\x7fELF fake cudart'
        arch = tar_bytes({'cudart/lib/libcudart.so.12': self.lib, 'cudart/LICENSE': lic_pre,
                          'cudart/include/cuda.h': b'/* header */'})
        (self.src / 'cudart-12.tar.gz').write_bytes(arch)
        notice = b'NOTICE TO LICENSEE: TensorRT'
        arch2 = tar_bytes({'trt/lib/libnvinfer.so.8': b'trt', 'trt/NOTICE': notice})
        (self.src / 'trt-8.tar.gz').write_bytes(arch2)
        self.lock = {
            'schema': 'nano-reborn-sdk-lock-v1', 'edition': 'test',
            'licences': [
                {'id': 'cuda', 'title': 'CUDA EULA', 'pre': {'url': 'https://example.invalid/LICENSE.txt',
                                                             'size': len(lic_pre), 'sha256': sha(lic_pre)}},
                {'id': 'trt', 'title': 'TensorRT licence', 'current_text_url': 'https://example.invalid/sla'}],
            'components': [
                {'name': 'cudart', 'version': '12.9', 'licence': 'cuda', 'dest': '/opt/nano-reborn/sdk/test/cudart',
                 'lib_dirs': ['cudart/lib'], 'installed_bytes': len(self.lib), 'installed_bytes_all': 100,
                 'licence_member': {'archive_sha256': sha(arch), 'member': 'cudart/LICENSE', 'same_as_pre_sha256': sha(lic_pre)},
                 'archives': [{'url': 'https://example.invalid/cudart-12.tar.gz', 'size': len(arch), 'sha256': sha(arch),
                               'kind': 'tar.gz', 'members': ['cudart/lib/libcudart.so.12'],
                               'member_hashes': [{'path': 'cudart/lib/libcudart.so.12', 'sha256': sha(self.lib)}]}]},
                {'name': 'tensorrt', 'version': '8.5.2', 'licence': 'trt', 'dest': '/opt/nano-reborn/sdk/test/trt',
                 'lib_dirs': ['trt/lib'], 'installed_bytes': 3, 'installed_bytes_all': 50,
                 'licence_member': {'archive_sha256': sha(arch2), 'member': 'trt/NOTICE', 'show': True},
                 'archives': [{'url': 'https://example.invalid/trt-8.tar.gz', 'size': len(arch2), 'sha256': sha(arch2),
                               'kind': 'tar.gz', 'members': ['trt/lib/libnvinfer.so.8']}]}]}
        self.lockp = self.t / 'lock.json'
        self.lockp.write_text(json.dumps(self.lock))

    def tearDown(self):
        self.td.cleanup()

    def run_tool(self, *args, answers=''):
        env = {**os.environ, 'NANO_REBORN_SDK_ROOT': str(self.root), 'NANO_REBORN_SDK_LOCK': str(self.lockp),
               'PYTHONDONTWRITEBYTECODE': '1'}
        return subprocess.run([sys.executable, str(TOOL), *args], input=answers, capture_output=True, text=True, env=env)

    def test_refuse_installs_nothing(self):
        r = self.run_tool('install', '--from', str(self.src), answers='no\nno\n')
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn('nothing downloaded or installed', r.stdout)
        self.assertFalse((self.root / 'opt/nano-reborn').exists())
        self.assertFalse((self.root / 'etc/nano-reborn/sdk-installed').exists())
        self.assertFalse((self.root / 'var/cache/nano-reborn-sdk/quarantine').exists())

    def test_install_locked_members_only_then_remove(self):
        # cuda accepted before download; trt accepted before download and again on its in-archive notice
        r = self.run_tool('install', '--from', str(self.src), answers='accept\naccept\naccept\n')
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        d = self.root / 'opt/nano-reborn/sdk/test/cudart/cudart'
        self.assertEqual((d / 'lib/libcudart.so.12').read_bytes(), self.lib)
        self.assertFalse((d / 'include/cuda.h').exists())
        self.assertIn('NOTICE TO LICENSEE', r.stdout)
        # a licence that is only inside the files: the first question is about the download, the second about the licence
        self.assertEqual(r.stdout.count('You accept nothing yet.'), 1)
        self.assertLess(r.stdout.index('You accept nothing yet.'), r.stdout.index('NOTICE TO LICENSEE'))
        conf = (self.root / 'etc/ld.so.conf.d/01-nano-reborn-sdk.conf').read_text()
        self.assertIn('/opt/nano-reborn/sdk/test/cudart/cudart/lib', conf)
        self.assertTrue((self.root / 'etc/nano-reborn/sdk-installed').exists())
        self.assertFalse((self.root / 'var/cache/nano-reborn-sdk/quarantine').exists())
        st = json.loads((self.root / 'var/lib/nano-reborn/sdk/state.json').read_text())
        self.assertEqual([x['stage'] for x in st['licences']], ['before download', 'before download', 'archive text'])
        self.assertEqual(self.run_tool('verify').returncode, 0)
        (d / 'lib/libcudart.so.12').write_bytes(b'changed')
        self.assertEqual(self.run_tool('verify').returncode, 1)
        spec = self.root / 'etc/cdi/nano-reborn.json'
        spec.parent.mkdir(parents=True)
        spec.write_text('{}')
        self.assertEqual(self.run_tool('remove').returncode, 0)
        self.assertFalse(spec.exists())
        self.assertFalse((self.root / 'opt/nano-reborn/sdk/test/cudart').exists())
        self.assertFalse((self.root / 'etc/ld.so.conf.d/01-nano-reborn-sdk.conf').exists())
        self.assertFalse((self.root / 'etc/nano-reborn/sdk-installed').exists())
        self.assertEqual((self.root / 'opt/nvidia-gfx-r36/current/lib/libcuda.so.1').read_bytes(), b'driver')

    def test_refusing_archive_text_skips_that_component(self):
        r = self.run_tool('install', '--from', str(self.src), answers='accept\naccept\nno\n')
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue((self.root / 'opt/nano-reborn/sdk/test/cudart').exists())
        self.assertFalse((self.root / 'opt/nano-reborn/sdk/test/trt').exists())

    def test_a_text_that_was_refused_is_not_asked_again(self):
        notice = b'NOTICE TO LICENSEE: TensorRT'
        first = next(c for c in self.lock['components'] if c['name'] != 'cudart')
        first['licence_member']['sha256'] = sha(notice)
        self.lock['components'].append(dict(first, name='trt2', dest='/opt/nano-reborn/sdk/test/trt2'))
        self.lockp.write_text(json.dumps(self.lock))
        r = self.run_tool('install', '--from', str(self.src), answers='y\ny\nn\ny\n')
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(r.stdout.count('NOTICE TO LICENSEE'), 1)
        self.assertIn('skipping trt2', r.stdout)
        self.assertFalse((self.root / 'opt/nano-reborn/sdk/test/trt2').exists())

    def test_complete_downloads_are_used_again(self):
        trt = self.src / 'trt-8.tar.gz'
        data = trt.read_bytes()
        trt.unlink()
        r = self.run_tool('install', '--from', str(self.src), answers='y\ny\n')
        self.assertEqual(r.returncode, 2)
        self.assertIn('complete downloads are kept', r.stdout)
        q = self.root / 'var/cache/nano-reborn-sdk/quarantine'
        self.assertEqual([p.name for p in q.iterdir()], [sha((self.src / 'cudart-12.tar.gz').read_bytes())])
        (q / 'half').write_bytes(b'x')
        trt.write_bytes(data)
        r = self.run_tool('install', '--from', str(self.src), answers='y\ny\ny\n')
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn('cudart-12.tar.gz: already downloaded', r.stdout)
        self.assertFalse(q.exists())

    def cut_off(self):
        """An install that ends after the first archive; returns the quarantine folder and the data of the second."""
        trt = self.src / 'trt-8.tar.gz'
        data = trt.read_bytes()
        trt.unlink()
        self.assertEqual(self.run_tool('install', '--from', str(self.src), answers='y\ny\n').returncode, 2)
        trt.write_bytes(data)
        q = self.root / 'var/cache/nano-reborn-sdk/quarantine'
        self.assertEqual(len(list(q.iterdir())), 1)
        return q

    def test_another_part_or_no_answer_keeps_the_downloads(self):
        q = self.cut_off()
        before = [p.name for p in q.iterdir()]
        self.assertEqual(self.run_tool('install', '--from', str(self.src)).returncode, 0)       # no terminal
        self.assertEqual([p.name for p in q.iterdir()], before)
        other = next(c['name'] for c in self.lock['components'] if c['name'] != 'cudart')
        r = self.run_tool('install', '--from', str(self.src), '--component', other, answers='y\ny\n')
        self.assertIn('complete downloads are kept', r.stdout)
        self.assertEqual([p.name for p in q.iterdir()], before)

    def test_linked_quarantine_is_left_alone(self):
        q = self.root / 'var/cache/nano-reborn-sdk/quarantine'
        q.parent.mkdir(parents=True, exist_ok=True)
        (self.t / 'disk/photos').mkdir(parents=True)
        (self.t / 'disk/photos/1').write_text('x')
        q.symlink_to(self.t / 'disk')
        r = self.run_tool('install', '--from', str(self.src), answers='y\ny\ny\n')
        self.assertEqual(r.returncode, 2)
        self.assertIn('is a link', r.stdout + r.stderr)
        self.assertTrue((self.t / 'disk/photos/1').exists())

    def load(self, name):
        with mock.patch.dict(os.environ, NANO_REBORN_SDK_ROOT=str(self.root), NANO_REBORN_SDK_LOCK=str(self.lockp)):
            spec = importlib.util.spec_from_loader(name, importlib.machinery.SourceFileLoader(name, str(TOOL)))
            m = importlib.util.module_from_spec(spec)
            with mock.patch.object(sys, 'dont_write_bytecode', True):
                spec.loader.exec_module(m)
        return m

    def install_with(self, m, *args, free=None, answer=lambda *a: True, **patch):
        """cmd_install in this process; free() gives the free space."""
        out = io.StringIO()
        a = types.SimpleNamespace(src=self.src, component=list(args), all=False)
        with contextlib.redirect_stdout(out), mock.patch.object(m, 'ask_accept', answer), mock.patch.object(m, 'one_run', lambda: None), \
                mock.patch.multiple(m, **{'ROOT': m.ROOT, **patch}), \
                mock.patch.object(m.shutil, 'disk_usage', lambda p: types.SimpleNamespace(free=free() if free else 1 << 40)):
            try:
                m.cmd_install(json.loads(self.lockp.read_text()), a)
            except BaseException as e:
                return e, out.getvalue()
        return None, out.getvalue()

    def test_stop_while_unpacking_keeps_the_downloads(self):
        m = self.load('nrsdk_stop')

        def stop(*a, **k):
            raise KeyboardInterrupt
        e, out = self.install_with(m, unpack=stop, place_files=stop)
        self.assertIsInstance(e, KeyboardInterrupt)
        self.assertIn('complete downloads are kept', out)
        self.assertEqual(len(list(m.QUARANTINE.iterdir())), 2)

        def full(*a, **k):
            raise OSError(errno.ENOSPC, 'full')
        self.assertIsInstance(self.install_with(m, unpack=full, place_files=full)[0], OSError)
        self.assertFalse(m.QUARANTINE.exists())

    def test_free_space_with_kept_downloads(self):
        q = self.cut_off()
        m = self.load('nrsdk_free')
        kept = next(q.iterdir())
        size = kept.stat().st_size
        lock = json.loads(self.lockp.read_text())
        other = next(c['name'] for c in lock['components'] if c['name'] != 'cudart')
        need = lambda names: m.plan(lock, names, False, m.state())[3]
        # the download of this part counts; what a cut-off run left half done is removed before the space is read
        (q / 'half').write_bytes(b'x')
        e, out = self.install_with(m, 'cudart', free=lambda: need(['cudart']) - size - (q / 'half').exists())
        self.assertIsNone(e, out)
        # a download of another part does not count, and goes when the space is needed
        self.assertEqual(self.run_tool('remove').returncode, 0)
        q.mkdir(parents=True)
        (q / kept.name).write_bytes(b'x' * size)
        e, out = self.install_with(m, other, free=lambda: need([other]) - size - 1)
        self.assertIsInstance(e, m.Stop)
        self.assertTrue((q / kept.name).exists())           # it would not have been enough
        e, out = self.install_with(m, other, free=lambda: need([other]) - size + size * (not (q / kept.name).exists()))
        self.assertIsNone(e, out)
        self.assertIn('make space', out)

    def test_refused_after_a_cut_off_install(self):
        q = self.root / 'var/cache/nano-reborn-sdk/quarantine'
        self.lock['components'].reverse()                   # the part without a published licence text comes first
        self.lockp.write_text(json.dumps(self.lock))
        cud = self.src / 'cudart-12.tar.gz'
        data = cud.read_bytes()
        cud.unlink()
        self.assertEqual(self.run_tool('install', '--from', str(self.src), answers='y\ny\ny\n').returncode, 2)
        self.assertEqual(len(list(q.iterdir())), 1)
        cud.write_bytes(data)
        r = self.run_tool('install', '--from', str(self.src), answers='y\nn\n')
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertFalse(q.exists())
        self.assertNotIn('are kept', r.stdout)

    def test_text_without_a_pinned_member_is_shown(self):
        c = next(c for c in self.lock['components'] if c['name'] != 'cudart')
        data = tar_bytes({'trt/lib/libnvinfer.so.8': b'trt', 'trt/LICENSE': b'the licence of the files'})
        (self.src / 'trt-8.tar.gz').write_bytes(data)
        c['archives'][0].update(size=len(data), sha256=sha(data))
        del c['licence_member']
        self.lockp.write_text(json.dumps(self.lock))
        r = self.run_tool('install', '--from', str(self.src), '--component', c['name'], answers='y\nn\n')
        self.assertIn('the licence of the files', r.stdout)
        self.assertFalse((self.root / 'opt/nano-reborn/sdk/test/trt').exists())

    def test_the_last_answer_to_a_text_counts(self):
        text = b'NOTICE TO LICENSEE: TensorRT\nline 2\n'
        base = next(c for c in self.lock['components'] if c['name'] != 'cudart')
        comps = []
        for n, body in (('a', text), ('b', text.replace(b'\n', b'\r\n')), ('c', text)):
            data = tar_bytes({'trt/lib/lib%s.so' % n: b'trt', 'trt/NOTICE': body})
            (self.src / ('%s.tar.gz' % n)).write_bytes(data)
            c = json.loads(json.dumps(base))
            c.update(name=n, dest='/opt/nano-reborn/sdk/test/' + n)
            c['archives'][0].update(url='https://example.invalid/%s.tar.gz' % n, size=len(data), sha256=sha(data), members=['trt/lib/lib%s.so' % n])
            c['licence_member'].update(archive_sha256=sha(data), sha256=sha(body))
            comps.append(c)
        self.lock['components'] = comps
        self.lockp.write_text(json.dumps(self.lock))
        r = self.run_tool('install', '--from', str(self.src), answers='y\nn\ny\ny\n')
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual([(self.root / 'opt/nano-reborn/sdk/test' / n).exists() for n in 'abc'], [False, True, True], r.stdout)

    def test_no_licence_text_no_install(self):
        c = next(c for c in self.lock['components'] if c['name'] != 'cudart')
        data = tar_bytes({'trt/lib/libnvinfer.so.8': b'trt', 'trt/README': b'read me'})
        (self.src / 'trt-8.tar.gz').write_bytes(data)
        c['archives'][0].update(size=len(data), sha256=sha(data))
        del c['licence_member']
        self.lockp.write_text(json.dumps(self.lock))
        r = self.run_tool('install', '--from', str(self.src), '--component', c['name'], answers='y\ny\n')
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn('holds no licence text', r.stdout + r.stderr)
        self.assertFalse((self.root / 'opt/nano-reborn/sdk/test/trt').exists())

    def test_a_kept_download_that_changed_is_not_used(self):
        good = (self.src / 'cudart-12.tar.gz').read_bytes()
        q = self.root / 'var/cache/nano-reborn-sdk/quarantine'
        q.mkdir(parents=True)
        (q / sha(good)).write_bytes(b'x' * len(good))
        r = self.run_tool('install', '--from', str(self.src), answers='y\ny\ny\n')
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn('already downloaded', r.stdout)
        self.assertEqual((self.root / 'opt/nano-reborn/sdk/test/cudart/cudart/lib/libcudart.so.12').read_bytes(), self.lib)

    def test_same_name_and_size_from_a_folder(self):
        for d, x in (('a', b'other text'), ('b', b'right text')):
            (self.src / d).mkdir()
            (self.src / d / 'same.txt').write_bytes(x)
        m = importlib.machinery.SourceFileLoader('nrsdk_same', str(TOOL)).load_module()
        for x in (b'other text', b'right text'):
            m.fetch('https://example.invalid/same.txt', self.t / 'out', len(x), sha(x), self.src)
            self.assertEqual((self.t / 'out').read_bytes(), x)

    def test_verify_without_an_install(self):
        r = self.run_tool('verify')
        self.assertEqual((r.returncode, 'nothing is installed' in r.stdout), (1, True))

    def test_hash_mismatch_stops(self):
        (self.src / 'cudart-12.tar.gz').write_bytes(b'tampered')
        r = self.run_tool('install', '--from', str(self.src), answers='accept\nno\n')
        self.assertEqual(r.returncode, 2)
        self.assertIn('does not match the lock', r.stdout)
        self.assertFalse((self.root / 'opt/nano-reborn').exists())
        self.assertFalse((self.root / 'var/cache/nano-reborn-sdk/quarantine').exists())

    def test_driver_shadow_refused(self):
        lib = b'\x7fELF fake'
        arch = tar_bytes({'x/lib/libcuda.so.1': lib})
        (self.src / 'x.tar.gz').write_bytes(arch)
        self.lock['components'] = [{'name': 'x', 'version': '1', 'licence': 'cuda', 'dest': '/opt/nano-reborn/sdk/test/x',
                                    'lib_dirs': ['x/lib'], 'installed_bytes': 1, 'installed_bytes_all': 1,
                                    'archives': [{'url': 'https://example.invalid/x.tar.gz', 'size': len(arch),
                                                  'sha256': sha(arch), 'kind': 'tar.gz'}]}]
        self.lockp.write_text(json.dumps(self.lock))
        r = self.run_tool('install', '--from', str(self.src), answers='accept\n')
        self.assertEqual(r.returncode, 2)
        self.assertIn('shadow driver libraries', r.stdout)
        self.assertFalse((self.root / 'etc/ld.so.conf.d/01-nano-reborn-sdk.conf').exists())

    def test_space_check(self):
        self.lock['components'][0]['installed_bytes'] = 1 << 60
        self.lockp.write_text(json.dumps(self.lock))
        r = self.run_tool('install', '--from', str(self.src), answers='accept\n')
        self.assertEqual(r.returncode, 2)
        self.assertIn('not enough space', r.stdout)

    def place_lock(self, deb=True):
        lib = b'\x7fELF cublas' * 10
        hdr = b'/* cudnn.h */'
        files = {'./usr/local/cuda-11.8/lib/libcublas.so.11': lib, './usr/include/aarch64-linux-gnu/cudnn.h': hdr,
                 './usr/share/doc/x/copyright': b'other'}
        data = tar_bytes(files, 'w')
        if deb:
            d = self.t / 'debroot'
            for n, b in files.items():
                q = d / n[2:]
                q.parent.mkdir(parents=True, exist_ok=True)
                q.write_bytes(b)
            (d / 'DEBIAN').mkdir()
            (d / 'DEBIAN/control').write_text('Package: x\nVersion: 1\nArchitecture: arm64\nMaintainer: t\nDescription: t\n')
            subprocess.run(['dpkg-deb', '-Zgzip', '--root-owner-group', '-b', str(d), str(self.src / 'x_1_arm64.deb')],
                           check=True, capture_output=True)
            data = (self.src / 'x_1_arm64.deb').read_bytes()
            name, kind = 'x_1_arm64.deb', 'deb'
        else:
            (self.src / 'x.tar').write_bytes(data)
            name, kind = 'x.tar', 'tar'
        place = [{'member': 'usr/local/cuda-11.8/lib/libcublas.so.11', 'path': '/opt/nano-reborn/sdk/full/lib/libcublas.so.11',
                  'sha256': sha(lib), 'size': len(lib), 'mode': '0755'},
                 {'member': None, 'path': '/usr/include/aarch64-linux-gnu/cudnn.h', 'sha256': sha(hdr), 'size': len(hdr),
                  'mode': '0644'}]
        self.lock['components'] = [{'name': 'x', 'version': '1', 'licence': 'cuda', 'dest': '/', 'installed_bytes': 200,
                                    'archives': [{'url': 'https://example.invalid/' + name, 'size': len(data),
                                                  'sha256': sha(data), 'kind': kind, 'place': place}]}]
        self.lock['lib_dirs'] = ['/opt/nano-reborn/sdk/full/lib']
        self.lock['payload_links'] = {'/opt/nano-reborn/sdk/full/lib/libcublas.so': 'libcublas.so.11'}
        self.lockp.write_text(json.dumps(self.lock))
        return lib, hdr

    def test_place_mode_exact_paths_and_clean_remove(self):
        (self.root / 'usr/include').mkdir(parents=True)
        (self.root / 'usr/include/image.h').write_text('image file')
        multi = self.root / 'usr/lib/aarch64-linux-gnu'
        multi.mkdir(parents=True)
        os.symlink('image-owned-gone', multi / 'image_dangling')       # the image's own; remove leaves it
        for deb in (True, False):
            lib, hdr = self.place_lock(deb)
            # a dlopen link in the multiarch dir (make_sdk_lock.add_dlopen_links), outside lib_dirs
            self.lock['payload_links']['/usr/lib/aarch64-linux-gnu/libx_res.so.1'] = \
                '/opt/nano-reborn/sdk/full/lib/libcublas.so.11'
            self.lockp.write_text(json.dumps(self.lock))
            r = self.run_tool('install', '--from', str(self.src), answers='accept\naccept\n')
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            if deb:   # shown once; the second round has the same text already accepted
                self.assertIn('----- usr/share/doc/x/copyright -----', r.stdout)
            else:
                self.assertNotIn('----- usr/share/doc/x/copyright -----', r.stdout)
            self.assertEqual((self.root / 'opt/nano-reborn/sdk/full/lib/libcublas.so.11').read_bytes(), lib)
            self.assertEqual((self.root / 'usr/include/aarch64-linux-gnu/cudnn.h').read_bytes(), hdr)
            self.assertFalse((self.root / 'usr/share/doc/x').exists())
            self.assertTrue((self.root / 'opt/nano-reborn/sdk/full/lib/libcublas.so').is_symlink())
            self.assertIn('/opt/nano-reborn/sdk/full/lib', (self.root / 'etc/ld.so.conf.d/01-nano-reborn-sdk.conf').read_text())
            self.assertEqual(self.run_tool('verify').returncode, 0)
            # what ldconfig does on a device: a SONAME link beside the library (TensorRT's builder resource)
            os.symlink('libcublas.so.11', self.root / 'opt/nano-reborn/sdk/full/lib/do_not_link_against_x')
            # and the same beside the dlopen link in the multiarch dir
            self.assertTrue((multi / 'libx_res.so.1').is_symlink())
            os.symlink('libx_res.so.1', multi / 'do_not_link_against_x_res')
            self.assertEqual(self.run_tool('remove').returncode, 0)
            self.assertFalse(os.path.lexists(multi / 'libx_res.so.1'))
            self.assertFalse(os.path.lexists(multi / 'do_not_link_against_x_res'))
            self.assertTrue((multi / 'image_dangling').is_symlink())
            self.assertFalse((self.root / 'opt/nano-reborn').exists())
            self.assertFalse((self.root / 'usr/include/aarch64-linux-gnu').exists())
            self.assertEqual((self.root / 'usr/include/image.h').read_text(), 'image file')
            self.assertTrue((self.root / 'etc/ld.so.conf.d/00-nano-reborn-gfx-r36.conf').exists())

    def test_second_install_skips_installed(self):
        lib, hdr = self.place_lock(False)
        self.assertEqual(self.run_tool('install', '--from', str(self.src), answers='accept\naccept\n').returncode, 0)
        r = self.run_tool('install', '--from', str(self.src), answers='accept\naccept\n')
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn('Everything is already installed.', r.stdout)
        self.assertEqual(self.run_tool('verify').returncode, 0)

    def test_interrupted_install_cleaned_and_redone(self):
        lib, hdr = self.place_lock(False)
        # what a killed install leaves: one locked file placed, no record of it, the component marked in progress
        p = self.root / 'opt/nano-reborn/sdk/full/lib/libcublas.so.11'
        p.parent.mkdir(parents=True)
        p.write_bytes(lib)
        sd = self.root / 'var/lib/nano-reborn/sdk'
        sd.mkdir(parents=True, exist_ok=True)
        (sd / 'state.json').write_text(json.dumps({'components': {}, 'licences': [], 'in_progress': 'x'}))
        r = self.run_tool('install', '--from', str(self.src), answers='accept\naccept\n')
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn('cleaning up the interrupted install of x', r.stdout)
        self.assertEqual(p.read_bytes(), lib)
        st = json.loads((sd / 'state.json').read_text())
        self.assertNotIn('in_progress', st)
        self.assertIn('x', st['components'])
        self.assertEqual(self.run_tool('remove').returncode, 0)
        self.assertFalse((self.root / 'opt/nano-reborn').exists())

    def test_place_mode_never_overwrites(self):
        self.place_lock(False)
        (self.root / 'usr/include/aarch64-linux-gnu').mkdir(parents=True)
        (self.root / 'usr/include/aarch64-linux-gnu/cudnn.h').write_text('shipped by the image')
        r = self.run_tool('install', '--from', str(self.src), answers='accept\naccept\n')
        self.assertEqual(r.returncode, 2)
        self.assertIn('refusing to replace', r.stdout)
        self.assertEqual((self.root / 'usr/include/aarch64-linux-gnu/cudnn.h').read_text(), 'shipped by the image')
        self.assertFalse((self.root / 'opt/nano-reborn/sdk/full/lib/libcublas.so.11').exists())
        self.assertTrue(list((self.root / 'var/cache/nano-reborn-sdk/quarantine').iterdir()))      # the download is good

    def test_place_mode_refusing_archive_text_installs_nothing(self):
        self.place_lock(True)
        r = self.run_tool('install', '--from', str(self.src), answers='accept\nno\n')
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn('----- usr/share/doc/x/copyright -----', r.stdout)
        self.assertFalse((self.root / 'opt/nano-reborn').exists())
        self.assertFalse((self.root / 'usr/include/aarch64-linux-gnu').exists())

    def payload(self, extra_existing=None):
        """A gpu-payload tar (paths relative to /) and its activation step in the lock."""
        bio = io.BytesIO()
        with tarfile.open(fileobj=bio, mode='w') as t:
            for name, mode in (('usr/local/lib/python3.12/dist-packages/torch', 0o755),):
                ti = tarfile.TarInfo(name)
                ti.type, ti.mode = tarfile.DIRTYPE, mode
                t.addfile(ti)
            for name, data, mode in (('usr/local/lib/python3.12/dist-packages/torch/__init__.py', b'import x\n', 0o644),
                                     ('usr/local/lib/libjetson-utils.so', b'\x7fELF utils', 0o755)):
                ti = tarfile.TarInfo(name)
                ti.size, ti.mode = len(data), mode
                t.addfile(ti, io.BytesIO(data))
            ti = tarfile.TarInfo('usr/local/bin/video-viewer')
            ti.type, ti.linkname = tarfile.SYMTYPE, '../lib/video-viewer-real'
            t.addfile(ti)
        data = bio.getvalue()
        p = self.root / 'usr/share/nano-reborn/gpu-payload/full.tar'
        p.parent.mkdir(parents=True)
        p.write_bytes(data)
        (self.root / 'usr/local/lib').mkdir(parents=True)
        if extra_existing:
            q = self.root / extra_existing
            q.parent.mkdir(parents=True, exist_ok=True)
            q.write_bytes(b'image file')
        self.lock['activate'] = [{'kind': 'payload_tree', 'tar': '/usr/share/nano-reborn/gpu-payload/full.tar', 'sha256': sha(data)}]
        self.lockp.write_text(json.dumps(self.lock))

    def test_payload_tree_activate_and_remove(self):
        self.payload()
        r = self.run_tool('install', '--from', str(self.src), answers='accept\naccept\naccept\n')
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        tp = self.root / 'usr/local/lib/python3.12/dist-packages/torch'
        self.assertEqual((tp / '__init__.py').read_bytes(), b'import x\n')
        self.assertEqual(os.stat(self.root / 'usr/local/lib/libjetson-utils.so').st_mode & 0o777, 0o755)
        self.assertEqual(os.readlink(self.root / 'usr/local/bin/video-viewer'), '../lib/video-viewer-real')
        # a second install run (another component) does not trip over its own payload
        self.assertEqual(self.run_tool('install', '--from', str(self.src), answers='accept\naccept\naccept\n').returncode, 0)
        (tp / '__pycache__').mkdir()
        (tp / '__pycache__/__init__.cpython-312.pyc').write_bytes(b'pyc')
        self.assertEqual(self.run_tool('remove').returncode, 0)
        self.assertFalse((self.root / 'usr/local/lib/python3.12').exists())
        self.assertFalse((self.root / 'usr/local/lib/libjetson-utils.so').exists())
        self.assertFalse((self.root / 'usr/local/bin').exists())
        self.assertTrue((self.root / 'usr/local/lib').is_dir())
        self.assertTrue((self.root / 'usr/share/nano-reborn/gpu-payload/full.tar').is_file())

    def test_payload_tree_never_overwrites(self):
        self.payload(extra_existing='usr/local/lib/libjetson-utils.so')
        r = self.run_tool('install', '--from', str(self.src), answers='accept\naccept\naccept\n')
        self.assertNotEqual(r.returncode, 0)
        self.assertIn('exists', r.stdout + r.stderr)
        self.assertEqual((self.root / 'usr/local/lib/libjetson-utils.so').read_bytes(), b'image file')
        self.assertFalse((self.root / 'usr/local/lib/python3.12').exists())

    # --- power cuts and errors
    def test_edit_cut_off_then_installed(self):
        self.payload()
        p = 'usr/local/lib/python3.12/dist-packages/torch/__init__.py'
        self.lock['activate'].append({'kind': 'edit', 'path': '/' + p, 'before_sha256': sha(b'import x\n'),
                                      'after_sha256': sha(b'import y\n'), 'replace': [['x', 'y']]})
        self.lockp.write_text(json.dumps(self.lock))
        # the state write after the edit never happens
        code = ('import os, sys\nfrom importlib.machinery import SourceFileLoader as L\n'
                'from importlib.util import spec_from_loader as s, module_from_spec as f\nfrom pathlib import Path\n'
                'l = L("nrsdk_killed", sys.argv[1]); m = f(s(l.name, l)); l.exec_module(m)\nreal = Path.replace\n'
                'def rep(p, q):\n    edit = Path(p).read_bytes() == b"import y\\n"\n    r = real(p, q)\n'
                '    if edit: os._exit(99)\n    return r\nPath.replace = rep\nsys.exit(m.main(sys.argv[2:]))\n')
        env = {**os.environ, 'NANO_REBORN_SDK_ROOT': str(self.root), 'NANO_REBORN_SDK_LOCK': str(self.lockp)}
        r = subprocess.run([sys.executable, '-c', code, str(TOOL), 'install', '--from', str(self.src)],
                           input='accept\naccept\naccept\n', capture_output=True, text=True, env=env)
        self.assertEqual(r.returncode, 99, r.stdout + r.stderr)
        r = self.run_tool('install', '--from', str(self.src), answers='accept\naccept\naccept\n')
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual((self.root / p).read_bytes(), b'import y\n')
        self.assertEqual(self.run_tool('remove').returncode, 0)

    def test_failed_second_archive_leaves_no_unpacked_files(self):
        c = self.lock['components'][0]
        bad = b'not an archive'
        (self.src / 'bad.tar.gz').write_bytes(bad)
        c['archives'].append({'url': 'https://example.invalid/bad.tar.gz', 'size': len(bad), 'sha256': sha(bad), 'kind': 'tar.gz'})
        self.lockp.write_text(json.dumps(self.lock))
        r = self.run_tool('install', '--from', str(self.src), answers='accept\naccept\naccept\n')
        self.assertNotEqual(r.returncode, 0)
        self.assertFalse((self.root / 'opt/nano-reborn/sdk/test/cudart').exists())

    def test_status(self):
        r = self.run_tool('status', '--files')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('installed: no', r.stdout)
        self.assertIn('cudart-12.tar.gz', r.stdout)



class PlaceStreams(unittest.TestCase):
    """place_files streams members through a file instead of holding them in memory; a locked entry whose
    size differs from the member (a lock edit changes it later) is still found by its sha256."""

    def test_streams(self):
        import importlib.machinery
        import importlib.util
        p = str(Path(__file__).resolve().parent.parent / 'examples/public_edition/sdk_installer/nano-reborn-sdk')
        ld = importlib.machinery.SourceFileLoader('nrsdk_place', p)
        m = importlib.util.module_from_spec(importlib.util.spec_from_loader('nrsdk_place', ld))
        ld.exec_module(m)
        with tempfile.TemporaryDirectory() as d:
            root = Path(d) / 'root'
            root.mkdir()
            m.ROOT, m.QUARANTINE = root, root / 'q'
            big = os.urandom(3 << 20)
            small = b'small'
            tarp = Path(d) / 'a.tar'
            with tarfile.open(tarp, 'w') as tf:
                for n, b in (('big.a', big), ('small', small), ('other', b'x' * 7)):
                    ti = tarfile.TarInfo(n)
                    ti.size = len(b)
                    tf.addfile(ti, io.BytesIO(b))
            reads = []
            real = m.tarfile.TarFile.extractfile

            def spy(self, member):
                reads.append(member.name)
                return real(self, member)
            m.tarfile.TarFile.extractfile = spy
            try:
                created = {'dirs': [], 'files': []}
                m.place_files(tarp, 'tar', [
                    {'path': '/opt/x/big.a', 'sha256': hashlib.sha256(big).hexdigest(), 'size': len(big) + 9,
                     'mode': '0644'},
                    {'path': '/opt/x/small', 'sha256': hashlib.sha256(small).hexdigest(), 'size': len(small),
                     'mode': '0644'}], created)
            finally:
                m.tarfile.TarFile.extractfile = real
            self.assertEqual((root / 'opt/x/big.a').read_bytes(), big)
            self.assertEqual((root / 'opt/x/small').read_bytes(), small)
            self.assertFalse((root / 'q/.member').exists())


class SelfTest(unittest.TestCase):
    """GPU tests are skipped without a GPU device node; tests run without writing bytecode caches."""

    def test_gpu_skipped_and_no_bytecode(self):
        import importlib.machinery
        import importlib.util
        import contextlib
        p = str(Path(__file__).resolve().parent.parent / 'examples/public_edition/sdk_installer/nano-reborn-sdk')
        ld = importlib.machinery.SourceFileLoader('nrsdk_selftest', p)
        spec = importlib.util.spec_from_loader('nrsdk_selftest', ld)
        m = importlib.util.module_from_spec(spec)
        ld.exec_module(m)
        m.ROOT = Path('/')
        m.GPU_NODES = ('/nonexistent/nvhost-gpu',)
        chk = 'import os,sys; sys.exit(0 if os.environ.get("PYTHONDONTWRITEBYTECODE") == "1" else 1)'
        lock = {'selftest': [{'name': 'gpu', 'needs': [], 'gpu': True, 'argv': ['false']},
                             {'name': 'cpu', 'needs': [], 'argv': [sys.executable, '-c', chk]}]}
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = m.selftest(lock, {'components': {}})
        self.assertEqual(rc, 0, out.getvalue())
        self.assertIn('self-test gpu: skipped (no GPU device)', out.getvalue())
        self.assertIn('self-test cpu: ok', out.getvalue())


class ClosedOutput(unittest.TestCase):
    def test_only_status_ends_without_a_message(self):
        code = ("import importlib.machinery as im, importlib.util as iu, sys\n"
                "l = im.SourceFileLoader('t', sys.argv[1]); m = iu.module_from_spec(iu.spec_from_loader('t', l)); l.exec_module(m)\n"
                "def cut(*a): raise BrokenPipeError(32, 'Broken pipe')\n"
                "m.load_lock = lambda: {}; m.cmd_status = m.cmd_install = cut\n"
                "sys.exit(m.main([sys.argv[2]]))\n")
        for cmd, want, text in (('status', 141, ''), ('install', 2, 'nano-reborn-sdk: [Errno 32] Broken pipe\n')):
            r = subprocess.run([sys.executable, '-B', '-c', code, str(TOOL), cmd], capture_output=True, text=True)
            self.assertEqual((r.returncode, r.stdout, r.stderr), (want, text, ''), cmd)


class AcceptAnswers(unittest.TestCase):
    """Enter (default) and "y" accept; "n" and other answers skip; end of input never accepts."""
    def load(self):
        import importlib.machinery
        import importlib.util
        p = str(ROOT / 'examples/public_edition/sdk_installer/nano-reborn-sdk')
        spec = importlib.util.spec_from_loader('nrsdk_accept', importlib.machinery.SourceFileLoader('nrsdk_accept', p))
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
        m.pager = lambda text: None
        m.say = lambda *a, **k: None
        return m

    def test_answers(self):
        from unittest import mock
        m = self.load()
        for ans, ok in (('y', True), ('Y', True), ('yes', True), ('accept', True), (' y ', True), ('', True),
                        ('n', False), ('N', False), ('no', False), ('ye', False), ('accepted', False)):
            with mock.patch('builtins.input', return_value=ans):
                self.assertEqual(m.ask_accept('T', 'text'), ok, ans)
        with mock.patch('builtins.input', side_effect=EOFError):
            self.assertFalse(m.ask_accept('T', 'text'))


class ClockAndRetry(unittest.TestCase):
    """No RTC on the Nano: the first download waits for a usable clock; network errors are retried."""

    @classmethod
    def setUpClass(cls):
        import importlib.machinery
        import importlib.util
        loader = importlib.machinery.SourceFileLoader("nrsdk", str(TOOL))
        spec = importlib.util.spec_from_loader("nrsdk", loader)
        cls.M = importlib.util.module_from_spec(spec)
        loader.exec_module(cls.M)

    def test_clock_rules(self):
        M = self.M
        self.assertFalse(M.clock_ok(now=1546300800, synced=False))      # 2019: unset clock
        self.assertTrue(M.clock_ok(now=1546300800, synced=True))
        self.assertTrue(M.clock_ok(now=M.MIN_CLOCK + 1, synced=False))

    def test_wait_stops_with_advice_and_downloads_nothing(self):
        M = self.M
        orig = M.clock_ok
        M.clock_ok = lambda: False
        try:
            with self.assertRaises(M.Stop) as e:
                M.wait_for_clock(wait=0, sleep=lambda s: None)
            self.assertIn("timedatectl", str(e.exception))
            self.assertIn("Nothing was downloaded", str(e.exception))
        finally:
            M.clock_ok = orig

    def test_retry_then_success_and_no_retry_on_404(self):
        M = self.M
        calls = []

        def fake(req, timeout):
            calls.append(1)
            if len(calls) < 3:
                raise M.urllib.error.URLError("reset")
            return "ok"
        orig = M.urllib.request.urlopen
        M.urllib.request.urlopen = fake
        try:
            self.assertEqual(M.urlopen_retry("u", sleep=lambda s: None), "ok")
            self.assertEqual(len(calls), 3)

            def nf(req, timeout):
                calls.append(2)
                raise M.urllib.error.HTTPError("u", 404, "nf", {}, None)
            M.urllib.request.urlopen = nf
            n = len(calls)
            with self.assertRaises(M.urllib.error.HTTPError):
                M.urlopen_retry("u", sleep=lambda s: None)
            self.assertEqual(len(calls) - n, 1)
        finally:
            M.urllib.request.urlopen = orig


def load_tool(root, lock='/nonexistent'):
    import importlib.machinery
    import importlib.util
    from unittest import mock
    with mock.patch.dict(os.environ, {'NANO_REBORN_SDK_ROOT': str(root), 'NANO_REBORN_SDK_LOCK': str(lock)}):
        ld = importlib.machinery.SourceFileLoader('nrsdk_part', str(TOOL))
        m = importlib.util.module_from_spec(importlib.util.spec_from_loader('nrsdk_part', ld))
        ld.exec_module(m)
    m.say = lambda *a: None
    return m


class CutOff(Installer):
    """What a power cut, a kill or an error leaves behind is found and cleaned by the next install or remove."""

    def state(self):
        return json.loads((self.root / 'var/lib/nano-reborn/sdk/state.json').read_text())

    def killed(self, function, after):
        """Run an install that dies without any clean-up at call number AFTER of a function of the tool."""
        code = """if 1:
            import importlib.machinery, importlib.util, os, sys
            ld = importlib.machinery.SourceFileLoader('t', sys.argv[1])
            m = importlib.util.module_from_spec(importlib.util.spec_from_loader('t', ld)); ld.exec_module(m)
            obj, name = m, sys.argv[2]
            while '.' in name:
                first, name = name.split('.', 1); obj = getattr(obj, first)
            real, n = getattr(obj, name), [0]
            def f(*a, **k):
                n[0] += 1
                if n[0] == int(sys.argv[3]): os._exit(77)
                return real(*a, **k)
            setattr(obj, name, f)
            sys.exit(m.main(['install', '--from', sys.argv[4]]))
            """
        env = {**os.environ, 'NANO_REBORN_SDK_ROOT': str(self.root), 'NANO_REBORN_SDK_LOCK': str(self.lockp),
               'PYTHONDONTWRITEBYTECODE': '1'}
        r = subprocess.run([sys.executable, '-c', code, str(TOOL), function, str(after), str(self.src)],
                           input='y\ny\ny\n', capture_output=True, text=True, env=env)
        self.assertEqual(r.returncode, 77, r.stdout + r.stderr)

    def test_placed_file_cut_short(self):
        lib, hdr = self.place_lock(False)
        p = self.root / 'opt/nano-reborn/sdk/full/lib/libcublas.so.11'
        self.killed('Path.replace', 6)          # the second file; the calls before: three licence states, in_progress, one file
        self.assertEqual(self.state().get('in_progress'), 'x')
        self.assertTrue(p.exists())
        p.write_bytes(b'')                      # its data had not reached the card
        r = self.run_tool('install', '--from', str(self.src), answers='y\ny\n')
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(p.read_bytes(), lib)
        self.assertEqual(self.run_tool('verify').returncode, 0)

    def test_file_that_was_there_before_stays(self):
        self.place_lock(False)
        p = self.root / 'usr/include/aarch64-linux-gnu/cudnn.h'
        p.parent.mkdir(parents=True)
        p.write_text('mine')
        self.assertEqual(self.run_tool('install', '--from', str(self.src), answers='y\ny\n').returncode, 2)
        self.assertEqual(p.read_text(), 'mine')

    def test_remove_after_interrupted_install(self):
        self.place_lock(False)
        self.killed('Path.replace', 6)
        self.assertTrue((self.root / 'var/cache/nano-reborn-sdk/quarantine').exists())
        self.assertEqual(self.run_tool('remove').returncode, 0)
        self.assertFalse((self.root / 'opt/nano-reborn/sdk/full/lib/libcublas.so.11').exists())
        self.assertFalse((self.root / 'var/cache/nano-reborn-sdk/quarantine').exists())

    def test_payload_cut_off(self):
        for what in ('install', 'remove'):
            with self.subTest(what=what):
                self.tearDown()
                self.setUp()
                self.payload()
                self.killed('shutil.copyfileobj', 2)
                self.assertTrue((self.root / 'usr/local/lib/python3.12').exists() or (self.root / 'usr/local/lib/libjetson-utils.so').exists())
                r = self.run_tool(what, *(['--from', str(self.src)] if what == 'install' else []), answers='y\ny\ny\n')
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                there = what == 'install'
                self.assertEqual((self.root / 'usr/local/lib/libjetson-utils.so').exists(), there)
                self.assertEqual((self.root / 'usr/local/lib/python3.12').exists(), there)
                self.assertEqual(list(self.root.rglob('*.nrsdk-tmp')), [])

    def test_payload_is_recorded_when_a_later_step_fails(self):
        self.payload()
        self.lock['activate'].append({'kind': 'no such step'})
        self.lockp.write_text(json.dumps(self.lock))
        self.assertEqual(self.run_tool('install', '--from', str(self.src), answers='y\ny\ny\n').returncode, 2)
        self.assertEqual(self.run_tool('remove').returncode, 0)
        self.assertFalse((self.root / 'usr/local/lib/libjetson-utils.so').exists())

    def test_state_is_synced_after_the_files(self):
        from unittest import mock
        m = load_tool(self.root)
        m.ROOT, calls = Path('/'), []
        real = Path.replace
        with mock.patch.object(m.os, 'sync', lambda: calls.append('sync')), mock.patch.object(m.os, 'fsync', lambda fd: calls.append('fsync')), \
                mock.patch.object(m.Path, 'replace', lambda s, d: (calls.append('replace'), real(s, d))[1]):
            m.save_state({'components': {}, 'licences': []})
        self.assertEqual(calls, ['fsync', 'sync', 'replace', 'fsync'])

    def test_failed_file_leaves_no_temporary(self):
        from unittest import mock
        self.place_lock(False)
        m = load_tool(self.root, self.lockp)
        ar = self.lock['components'][0]['archives'][0]
        created = {'files': [], 'dirs': []}

        def full(src, dst):
            Path(dst).write_bytes(b'part')
            raise OSError(28, 'No space left on device')
        with mock.patch.object(m.shutil, 'copyfile', full), self.assertRaises(OSError):
            m.place_files(self.src / 'x.tar', 'tar', ar['place'], created)
        m.undo_created(created)
        self.assertEqual(list(self.root.rglob('*.nrsdk-tmp')), [])


class Runs(Installer):
    def test_two_at_once(self):
        import fcntl
        d = self.root / 'var/lib/nano-reborn/sdk'
        d.mkdir(parents=True)
        q = self.root / 'var/cache/nano-reborn-sdk/quarantine'
        q.mkdir(parents=True)
        fd = os.open(d, os.O_RDONLY)
        self.addCleanup(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX)
        for args in (['install', '--from', str(self.src)], ['remove']):
            r = self.run_tool(*args, answers='y\ny\ny\n')
            self.assertEqual(r.returncode, 2, r.stdout)
            self.assertIn('another install or remove is running', r.stdout)
        self.assertTrue(q.is_dir())

    def test_ctrl_c_in_status_keeps_the_downloads_of_an_install(self):
        q = self.root / 'var/cache/nano-reborn-sdk/quarantine'
        q.mkdir(parents=True)
        m = load_tool(self.root, self.lockp)

        def stop(lock, a):
            raise KeyboardInterrupt
        m.cmd_status = stop
        self.assertEqual(m.main(['status']), 130)
        self.assertTrue(q.is_dir())

    def test_remove_takes_no_component(self):
        self.assertEqual(self.run_tool('install', '--from', str(self.src), answers='y\ny\ny\n').returncode, 0)
        self.assertEqual(self.run_tool('remove', '--component', 'tensorrt').returncode, 2)
        self.assertEqual(self.run_tool('verify').returncode, 0)
        self.assertTrue((self.root / 'opt/nano-reborn/sdk/test/cudart').exists())

    def test_strict_umask(self):
        self.place_lock(False)
        old = os.umask(0o077)
        try:
            r = self.run_tool('install', '--from', str(self.src), answers='y\ny\n')
        finally:
            os.umask(old)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        for p in ('etc/ld.so.conf.d/01-nano-reborn-sdk.conf', 'etc/nano-reborn/sdk-installed'):
            self.assertEqual((self.root / p).stat().st_mode & 0o044, 0o044, p)
        self.assertEqual((self.root / 'opt/nano-reborn/sdk').stat().st_mode & 0o055, 0o055)

    def test_error_without_traceback(self):
        self.src.joinpath('LICENSE.txt').unlink()
        self.src.joinpath('LICENSE.txt').mkdir()
        m = load_tool(self.root, self.lockp)

        def broken(lock, a):
            raise OSError(28, 'No space left on device')
        m.cmd_install = broken
        self.assertEqual(m.main(['install']), 2)

    def test_space_counts_the_payload_and_all_downloads(self):
        m = load_tool(self.root)
        tar = self.root / 'p.tar'
        with open(tar, 'wb') as f:
            f.truncate(5 << 20)
        lock = {'components': [{'name': 'a', 'installed_bytes': 10, 'archives': [{'size': 7}, {'size': 8}]},
                               {'name': 'doc', 'documents': True, 'installed_bytes': 1, 'archives': [{'size': 1}]}],
                'activate': [{'kind': 'payload_tree', 'tar': '/p.tar'}]}
        st = {'components': {}, 'licences': []}
        self.assertEqual(m.plan(lock, ['a'], False, st)[3], 10 + (5 << 20) + m.MARGIN)
        self.assertEqual(m.plan(lock, ['doc'], False, st)[3], 2 + m.MARGIN)
        st['payload_created'] = [{'tar': '/p.tar'}]
        self.assertEqual(m.plan(lock, ['a'], False, st)[3], 18 + m.MARGIN)
        lock['components'][0]['archives'] = [{'size': 100}] * 3
        self.assertEqual(m.plan(lock, ['a'], False, st)[3], 300 + m.MARGIN)


class ForeignFolder(unittest.TestCase):
    """"python -m" and "python -c" import from the current directory first; root must not do that in the caller's folder."""

    def test_selftest(self):
        with tempfile.TemporaryDirectory() as d:
            m = load_tool('/')
            m.GPU_NODES = ()
            Path(d, 'colorsys.py').write_text('open(%r, "w")\n' % (d + '/ran'))
            old = os.getcwd()
            os.chdir(d)
            try:
                self.assertEqual(m.selftest({'selftest': [{'name': 'x', 'argv': [sys.executable, '-c', 'import colorsys']}]}), 0)
            finally:
                os.chdir(old)
            self.assertFalse(Path(d, 'ran').exists())

    def test_pip(self):
        from unittest import mock
        m = load_tool('/')
        m.save_state = lambda st: None
        with mock.patch.object(m.subprocess, 'run') as run:
            m.run_step({'kind': 'pip', 'wheelhouse': '/w', 'requirements': ['x==1']}, {})
        self.assertEqual(run.call_args.kwargs.get('cwd'), '/')

    def test_a_self_test_that_cannot_run_or_hangs_is_a_failure(self):
        from unittest import mock
        m = load_tool('/')
        self.assertEqual(m.selftest({'selftest': [{'name': 'x', 'argv': ['/no/such/program']}]}), 1)
        with mock.patch.object(m.subprocess, 'run', side_effect=m.subprocess.TimeoutExpired('x', 600)):
            self.assertEqual(m.selftest({'selftest': [{'name': 'x', 'argv': ['x']}]}), 1)


class Download(unittest.TestCase):
    def get(self, *replies, data=b'x' * 1000):
        """fetch() with one reply per connection: a list of parts, an exception as a part breaks the connection."""
        from unittest import mock
        replies, sleeps, self.read = list(replies), [], 0
        outer = self

        class Reply:
            def __init__(self, parts):
                self.parts = list(parts)

            def __enter__(self):
                return self

            def __exit__(self, *a):
                pass

            def read(self, n):
                p = self.parts.pop(0) if self.parts else b''
                if isinstance(p, Exception):
                    raise p
                outer.read += len(p)
                return p
        with tempfile.TemporaryDirectory() as d:
            m = load_tool(d)
            with mock.patch.object(m.urllib.request, 'urlopen', lambda req, timeout: Reply(replies.pop(0))), \
                    mock.patch.object(m.time, 'sleep', sleeps.append):
                try:
                    m.fetch('https://example.invalid/f', Path(d) / 'f', len(data), sha(data))
                    return Path(d, 'f').read_bytes(), sleeps
                except m.Stop as e:
                    return str(e), sleeps

    def test_connection_that_breaks_is_tried_again(self):
        import http.client
        got, sleeps = self.get([b'x' * 400, TimeoutError()], [b'x' * 10, http.client.IncompleteRead(b'')], [b'x' * 5], [b'x' * 1000])
        self.assertEqual((got, len(sleeps)), (b'x' * 1000, 3))

    def test_gives_up(self):
        got, sleeps = self.get(*[[b'x', ConnectionResetError()]] * 4)
        self.assertIn('does not match the lock', got)

    def test_wrong_content_is_not_tried_again(self):
        self.assertEqual(self.get([b'y' * 1000])[1], [])

    def test_endless_reply(self):
        got, _ = self.get([b'x' * 600] * 1000)
        self.assertIn('does not match the lock', got)
        self.assertLess(self.read, 3000)

    def test_extract_member_does_not_read_the_archive_into_memory(self):
        from unittest import mock
        with tempfile.TemporaryDirectory() as d:
            m = load_tool(d)
            p = Path(d) / ('a' * 64)
            p.write_bytes(tar_bytes({'x/LICENSE': b'text'}))
            with mock.patch.object(m.Path, 'read_bytes', side_effect=MemoryError):
                self.assertEqual(m.extract_member(p, 'x/LICENSE'), b'text')


if __name__ == '__main__':
    unittest.main()
