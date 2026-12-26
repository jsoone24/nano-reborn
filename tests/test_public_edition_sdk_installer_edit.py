# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Nano Reborn contributors
"""nano-reborn-sdk activation step 'edit' (NVIDIA files that the installer changes): synthetic lock, offline route."""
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
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / 'examples/public_edition/sdk_installer/nano-reborn-sdk'

ORIG = b'# Copyright (c) 2016, NVIDIA CORPORATION.\n# All common dependent libraries\nLDFLAGS += -lnvbufsurface\n'
NEW = ORIG.replace(b'# All common dependent libraries\n',
                   b'# All common dependent libraries\n# Nano Reborn: RUNPATH\nLDFLAGS += -Wl,-rpath,/opt/x/lib\n')
REPL = [['# All common dependent libraries\n', '# All common dependent libraries\n# Nano Reborn: RUNPATH\n'
         'LDFLAGS += -Wl,-rpath,/opt/x/lib\n']]


def sha(b):
    return hashlib.sha256(b).hexdigest()


def tar_bytes(files):
    bio = io.BytesIO()
    with tarfile.open(fileobj=bio, mode='w:gz') as t:
        for name, data in files.items():
            ti = tarfile.TarInfo(name)
            ti.size = len(data)
            ti.mode = 0o644
            t.addfile(ti, io.BytesIO(data))
    return bio.getvalue()


class Edit(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.t = Path(self.td.name)
        self.root, self.src = self.t / 'root', self.t / 'usb'
        self.src.mkdir()
        (self.root / 'etc/ld.so.conf.d').mkdir(parents=True)
        lic = b'MMAPI licence\n'
        (self.src / 'LICENSE.txt').write_bytes(lic)
        arch = tar_bytes({'usr/src/mmapi/samples/Rules.mk': ORIG})
        (self.src / 'mmapi.tar.gz').write_bytes(arch)
        self.path = '/usr/src/mmapi/samples/Rules.mk'
        self.step = {'kind': 'edit', 'component': 'mmapi', 'path': self.path, 'before_sha256': sha(ORIG),
                     'after_sha256': sha(NEW), 'replace': REPL}
        self.lock = {
            'schema': 'nano-reborn-sdk-lock-v1', 'edition': 'test', 'lib_dirs': [],
            'licences': [{'id': 'l4t', 'title': 'Jetson Linux licence',
                          'pre': {'url': 'https://example.invalid/LICENSE.txt', 'size': len(lic), 'sha256': sha(lic)}}],
            'components': [{'name': 'mmapi', 'version': '36.4.4', 'licence': 'l4t', 'dest': '/', 'installed_bytes': len(ORIG),
                            'licence_member': None,
                            'archives': [{'url': 'https://example.invalid/mmapi.tar.gz', 'size': len(arch), 'sha256': sha(arch),
                                          'kind': 'tar.gz', 'place': [{'member': 'usr/src/mmapi/samples/Rules.mk',
                                                                       'path': self.path, 'sha256': sha(ORIG),
                                                                       'size': len(ORIG), 'mode': '0644'}]}]}],
            'activate': [self.step]}
        self.lockp = self.t / 'lock.json'
        self.write_lock()

    def write_lock(self):
        self.lockp.write_text(json.dumps(self.lock))

    def tearDown(self):
        self.td.cleanup()

    def env(self):
        return {**os.environ, 'NANO_REBORN_SDK_ROOT': str(self.root), 'NANO_REBORN_SDK_LOCK': str(self.lockp),
                'PYTHONDONTWRITEBYTECODE': '1'}

    def run_tool(self, *args, answers=''):
        return subprocess.run([sys.executable, str(TOOL), *args], input=answers, capture_output=True, text=True,
                              env=self.env())

    def tool_module(self):
        old = dict(os.environ)
        os.environ.update(self.env())
        try:
            loader = importlib.machinery.SourceFileLoader('nano_reborn_sdk_t', str(TOOL))
            spec = importlib.util.spec_from_loader('nano_reborn_sdk_t', loader)
            m = importlib.util.module_from_spec(spec)
            loader.exec_module(m)
            return m
        finally:
            os.environ.clear()
            os.environ.update(old)

    def target(self):
        return self.root / self.path.lstrip('/')

    def test_edit_applies_verifies_and_remove_restores(self):
        r = self.run_tool('install', '--from', str(self.src), answers='accept\n')
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.target().read_bytes(), NEW)
        self.assertEqual(self.target().stat().st_mode & 0o777, 0o644)
        st = json.loads((self.root / 'var/lib/nano-reborn/sdk/state.json').read_text())
        self.assertEqual([e['path'] for e in st['edits']], [self.path])
        self.assertEqual((self.root / 'var/lib/nano-reborn/sdk/edits' / sha(ORIG)).read_bytes(), ORIG)
        # verify expects the edited bytes for an edited file, and still sees any other change
        self.assertEqual(self.run_tool('verify').returncode, 0, self.run_tool('verify').stdout)
        # a second install pass over the same state does not edit twice
        m = self.tool_module()
        m.edit_file(self.step, m.state())
        self.assertEqual(self.target().read_bytes(), NEW)
        # remove first puts NVIDIA's original back (checked here through the same function), then deletes it
        st = m.state()
        m.restore_edits(st)
        self.assertEqual(self.target().read_bytes(), ORIG)
        self.assertFalse((self.root / 'var/lib/nano-reborn/sdk/edits').exists())
        m.save_state(st)
        r = self.run_tool('remove')
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertFalse(self.target().exists())
        self.assertFalse((self.root / 'var/lib/nano-reborn/sdk/edits').exists())

    def test_wrong_before_sha_changes_nothing(self):
        self.step['before_sha256'] = sha(b'other')
        self.write_lock()
        r = self.run_tool('install', '--from', str(self.src), answers='accept\n')
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn('not the file the lock expects before the edit', r.stdout)
        self.assertEqual(self.target().read_bytes(), ORIG)

    def test_wrong_after_sha_or_ambiguous_context_changes_nothing(self):
        for change in ({'after_sha256': sha(b'x')}, {'replace': [['LDFLAGS', 'X']] * 2},
                       {'replace': [['#', '%']]}):
            with self.subTest(change=change):
                self.tearDown()
                self.setUp()
                self.step.update(change)
                self.write_lock()
                r = self.run_tool('install', '--from', str(self.src), answers='accept\n')
                self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
                self.assertEqual(self.target().read_bytes(), ORIG)
                self.assertFalse((self.root / 'var/lib/nano-reborn/sdk/edits').exists())

    def test_remove_refuses_without_the_saved_original(self):
        self.assertEqual(self.run_tool('install', '--from', str(self.src), answers='accept\n').returncode, 0)
        (self.root / 'var/lib/nano-reborn/sdk/edits' / sha(ORIG)).write_bytes(b'lost')
        r = self.run_tool('remove')
        self.assertEqual(r.returncode, 2)
        self.assertIn('saved original is missing or changed', r.stdout)
        self.assertEqual(self.target().read_bytes(), NEW)

    def test_power_cut_between_the_edit_and_its_record(self):
        self.assertEqual(self.run_tool('install', '--from', str(self.src), answers='accept\n').returncode, 0)
        for cut in ('save_state', 'write_synced'):
            with self.subTest(cut=cut):
                m = self.tool_module()
                st = m.state()
                m.restore_edits(st)
                m.save_state(st)
                real, seen = Path.replace, []

                def die(p, target):
                    if Path(target) == self.target():
                        seen.append([e['path'] for e in m.state().get('edits', [])])
                        if cut == 'write_synced':
                            raise SystemExit          # cut before the edited file is there
                    return real(p, target)
                with mock.patch.object(Path, 'replace', die):
                    try:
                        m.edit_file(self.step, st)
                    except SystemExit:
                        pass
                self.assertEqual(seen, [[self.path]])          # the record on disk comes first
                m = self.tool_module()
                st = m.state()
                m.edit_file(self.step, st)
                self.assertEqual(self.target().read_bytes(), NEW)
                self.assertEqual(len(m.state()['edits']), 1)

    def test_record_of_a_cut_off_edit_follows_a_newer_lock(self):
        self.assertEqual(self.run_tool('install', '--from', str(self.src), answers='accept\n').returncode, 0)
        m = self.tool_module()
        st = m.state()
        m.restore_edits(st)
        old = {'path': self.path, 'before_sha256': self.step['before_sha256'], 'after_sha256': '0' * 64, 'backup': self.step['before_sha256']}
        st['edits'] = [old]                                    # the record was written, the file was not changed
        m.save_state(st)
        m.edit_file(self.step, st)
        self.assertEqual([e['after_sha256'] for e in m.state()['edits']], [self.step['after_sha256']])
        m.restore_edits(st)
        self.assertNotEqual(self.target().read_bytes(), NEW)

    def test_cli_remove_restores_before_deleting(self):
        self.assertEqual(self.run_tool('install', '--from', str(self.src), answers='accept\n').returncode, 0)
        m = self.tool_module()
        seen = []
        real = m.undo_created

        def spy(created):
            if str(self.target()) in created.get('files', []):
                seen.append(self.target().read_bytes())
            real(created)
        m.undo_created = spy
        self.assertEqual(m.cmd_remove(m.load_lock(), None), 0)
        self.assertEqual(seen, [ORIG])
        self.assertFalse(self.target().exists())


class DriverShadow(Edit):
    """activate(): a lock directory may link to the driver copy in /opt/nvidia-gfx-r36 (libcuda.so.1 for jsdk-cdi-gen), never
    hold another copy; the graphics conf is found under its desktop (00-) or headless name."""

    def activate(self, conf_name, entry):
        gfx = self.root / 'opt/nvidia-gfx-r36/current/lib'
        gfx.mkdir(parents=True)
        (gfx / 'libcuda.so.1.1').write_bytes(b'driver')
        (self.root / 'etc/ld.so.conf.d' / conf_name).write_text('# R36 graphics\n/opt/nvidia-gfx-r36/current/lib\n')
        lib = self.root / 'opt/nano-reborn/sdk/test/lib'
        lib.mkdir(parents=True)
        entry(lib / 'libcuda.so.1.1')
        m = self.tool_module()
        lock = dict(self.lock, lib_dirs=['/opt/nano-reborn/sdk/test/lib'], components=[])
        st = {'components': {}, 'links': []}
        m.save_state = lambda st: None
        return m, lock, st

    def test_link_into_h6_is_not_a_shadow(self):
        for conf in ('00-nano-reborn-gfx-r36.conf', 'nano-reborn-gfx-r36.conf'):
            with self.subTest(conf=conf):
                self.tearDown()
                self.setUp()
                m, lock, st = self.activate(conf, lambda p: os.symlink('/opt/nvidia-gfx-r36/current/lib/libcuda.so.1.1', p))
                # absolute links resolve on the Nano; under the test root the link must point into it
                p = self.root / 'opt/nano-reborn/sdk/test/lib/libcuda.so.1.1'
                p.unlink()
                os.symlink(self.root / 'opt/nvidia-gfx-r36/current/lib/libcuda.so.1.1', p)
                m.activate(lock, st)
                self.assertIn('/opt/nano-reborn/sdk/test/lib', (self.root / 'etc/ld.so.conf.d/01-nano-reborn-sdk.conf').read_text())

    def test_copy_of_a_driver_library_is_refused(self):
        for conf in ('00-nano-reborn-gfx-r36.conf', 'nano-reborn-gfx-r36.conf'):
            with self.subTest(conf=conf):
                self.tearDown()
                self.setUp()
                m, lock, st = self.activate(conf, lambda p: p.write_bytes(b'other copy'))
                with self.assertRaises(m.Stop):
                    m.activate(lock, st)


if __name__ == '__main__':
    unittest.main()
