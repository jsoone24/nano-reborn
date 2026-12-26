# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Nano Reborn contributors
"""sdk-archives.json, make_sdk_lock.make and make_sdk_payload.py with small stand-in archives and wheels."""
import collections
import hashlib
import json
import re
import sys
import tarfile
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts/public_edition'))
import make_sdk_lock as L  # noqa: E402
import make_sdk_payload as P  # noqa: E402


class Archives(unittest.TestCase):
    def setUp(self):
        self.man = json.loads(L.ARCHIVES.read_text())

    def test_every_row_is_pinned_and_from_nvidia(self):
        seen = set()
        for a in self.man['archives']:
            self.assertRegex(a['sha256'], r'^[0-9a-f]{64}$')
            self.assertGreater(a['size'], 0)
            self.assertRegex(a['url'], r'^https://(developer\.download|repo\.download)\.nvidia\.com/')
            self.assertLessEqual(set(a.get('place', {})), set(a['editions']))
            self.assertNotIn(a['sha256'], seen)
            seen.add(a['sha256'])

    def test_licences_exist(self):
        have = {l['id'] for l in json.loads(L.LICENCES.read_text())['licences']}
        self.assertLessEqual({a['licence'] for a in self.man['archives']}, have)

    def test_compute_libraries_come_from_the_archives(self):
        for ed in ('full', 'modern'):
            sel, c1 = L.archives(ed), L.load_c1(ed)
            gone = L.c1_not_placed(ed, c1, json.loads(L.PIPE_JSON.read_text()))['replaced']
            for f in c1['files']:
                src = f['source']
                if f['file'] not in gone and src.get('kind') not in L.C1_DRIVER_KINDS | {'built-from-source'}:
                    self.assertIn(src.get('deb_sha256') or src.get('archive_sha256'), set(sel), f['file'])

    def test_selftests_name_components(self):
        for ed, tests in L.SELFTEST.items():
            names = [a['name'] for a in L.archives(ed).values()]
            for n in (n for t in tests for n in t['needs']):
                self.assertTrue(any(x.startswith(n) for x in names), n)


class Rules(unittest.TestCase):
    MEM = {'a/include/x.h': {'size': 1, 'mode': '0644', 'sha256': '1' * 64, 'link': None},
           'a/include/y.h': {'size': 0, 'mode': '0777', 'sha256': None, 'link': 'x.h'},
           'a/includes/z.h': {'size': 1, 'mode': '0644', 'sha256': '2' * 64, 'link': None}}

    def place(self, rules):
        place, links = collections.defaultdict(list), {}
        L.place_rules('full', {'s': {'name': 'n', 'place': {'full': rules}}}, {'s': self.MEM}, place, links)
        return {e['path']: e['sha256'][0] for e in place['s']}, links

    def test_a_folder_rule_stops_at_the_folder(self):
        self.assertEqual(self.place([['a/include', '/i']]), ({'/i/x.h': '1'}, {'/i/y.h': 'x.h'}))

    def test_a_rule_without_a_member_stops(self):
        with self.assertRaises(SystemExit):
            self.place([['a/lib', '/l']])

    def test_licence_member(self):
        m = {'t/sub/LICENSE': 1, 't/LICENSE': 1, 'usr/share/doc/p/copyright': 1}
        m = {k: {'size': 5, 'mode': '0644', 'sha256': k[0] * 64, 'link': None} for k in m}
        a = {'sha256': 'f' * 64, 'url': 'https://x/p_1_arm64.deb'}
        self.assertEqual(L.licence_member(a, m)['member'], 't/LICENSE')
        del m['t/LICENSE']
        self.assertEqual(L.licence_member(a, m)['member'], 'usr/share/doc/p/copyright')


def wheel(path, files, name='demo', version='1.0'):
    info = '%s-%s.dist-info' % (name, version)
    files = dict(files, **{info + '/METADATA': 'Name: %s\nVersion: %s\n' % (name, version), info + '/WHEEL': ''})
    files[info + '/RECORD'] = ''.join('%s,,\n' % n for n in files) + info + '/RECORD,,\n'
    with zipfile.ZipFile(path, 'w') as z:
        for n, d in files.items():
            z.writestr(n, d)
    return path


class Wheel(unittest.TestCase):
    def test_layout_and_record(self):
        with tempfile.TemporaryDirectory() as td:
            pay = P.Payload()
            P.add_wheel(pay, wheel(Path(td) / 'demo-1.0-py3-none-any.whl', {
                'demo/__init__.py': 'x = 1\n', 'demo-1.0.data/purelib/extra.py': 'y = 1\n',
                'demo-1.0.data/scripts/tool': '#!python\nprint(1)\n', 'demo-1.0.data/data/share/d.txt': 'd',
                'demo-1.0.dist-info/entry_points.txt': '[console_scripts]\ndemo = demo.cli:main\n'}))
        self.assertIn(P.SITE + 'extra.py', pay.files)
        self.assertEqual(pay.read('/usr/local/bin/tool').splitlines()[0], b'#!/usr/bin/python3')
        self.assertIn(b'from demo.cli import main', pay.read('/usr/local/bin/demo'))
        self.assertEqual(pay.files['/usr/local/bin/demo'][2], 0o755)
        rec = pay.read(P.SITE + 'demo-1.0.dist-info/RECORD').decode()
        for n in ('extra.py,', '../../../bin/demo,sha256=', '../../../bin/tool,sha256=', '../../../share/d.txt,sha256=',
                  'demo-1.0.dist-info/INSTALLER,sha256='):
            self.assertEqual(len(re.findall('^' + re.escape(n), rec, re.M)), 1, n)
        self.assertNotIn('.data/', rec)

    def test_two_inputs_with_one_path_stop(self):
        pay = P.Payload()
        pay.data('/a', 'x')
        with self.assertRaises(SystemExit):
            pay.link('/a', 'b')


class Notices(unittest.TestCase):
    def lock(self, ed):
        inc = '/usr/local/cuda-%s/targets/aarch64-linux/include/cuda_fp16.h' % P.CUDA[ed]
        return {'components': [{'archives': [{'place': [{'path': inc}, {'path': '/placed'}]}]}]}

    def payload(self):
        pay = P.Payload()
        for p in (P.SITE + 'cupy/_core/include/cupy/_cuda/cuda-12/cuda_fp16.h', '/placed', '/kept',
                  '/usr/local/include/jetson-utils/nvbuf_utils.h'):
            pay.data(p, 'x')
        return pay

    def test_cuda_12_headers_link_to_the_toolkit_only_in_modern(self):
        h = P.SITE + 'cupy/_core/include/cupy/_cuda/cuda-12/cuda_fp16.h'
        pay = self.payload()
        P.notices(pay, 'modern', self.lock('modern'))
        self.assertEqual(pay.files[h][:2], ('link', '/usr/local/cuda-12.9/targets/aarch64-linux/include/cuda_fp16.h'))
        self.assertEqual(sorted(pay.files), sorted([h, '/kept']))
        pay = self.payload()
        P.notices(pay, 'full', self.lock('full'))
        self.assertEqual(sorted(pay.files), ['/kept'])


class HelperMath(unittest.TestCase):
    OLD = (b'/**\n * Copyright 1993-2013 NVIDIA Corporation.  All rights reserved.\n *\n'
           b' * Please refer to the NVIDIA end user license agreement (EULA) associated\n'
           b' * with this source code for terms and conditions. Any use outside the terms of the EULA\n'
           b' * is strictly prohibited.\n *\n */\n')
    PATH = '/usr/local/include/jetson-utils/cudaMath.h'

    def test_the_header_gets_the_bsd_notice(self):
        pay = P.Payload()
        pay.data(self.PATH, self.OLD + b'\n/* code */\nint x;\n')
        P.notices(pay, 'full', {'components': []})
        text = pay.read(self.PATH)
        self.assertNotIn(b'strictly prohibited', text)
        self.assertIn(b' * Redistribution and use in source and binary forms', text)
        self.assertTrue(text.endswith(b' */\n\n/* code */\nint x;\n'))
        self.assertEqual(text.count(b'*/'), 2)
        self.assertEqual(P.public_textscan.scan_bytes(text), [])

    def test_an_unknown_notice_stops_the_build(self):
        for data in (b'int x;\n', self.OLD * 2, self.OLD.replace(b'EULA', b'terms')):
            with self.assertRaises(SystemExit):
                P.helper_math_notice(data, 'x')


class Tar(unittest.TestCase):
    def test_same_input_same_tar(self):
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / 'f'
            src.write_bytes(b'data')
            sums = []
            for n in ('1', '2'):
                pay = P.Payload()
                pay.host('/usr/lib/f', src, 0o644)
                pay.link('/usr/lib/g', 'f')
                pay.data('/usr/bin/h', 'h', 0o755)
                P.write_tar(pay, Path(td) / n)
                sums.append(hashlib.sha256((Path(td) / n).read_bytes()).hexdigest())
            self.assertEqual(*sums)
            with tarfile.open(Path(td) / '1') as t:
                self.assertEqual([m.name for m in t], ['usr', 'usr/bin', 'usr/lib', 'usr/bin/h', 'usr/lib/f', 'usr/lib/g'])
                self.assertEqual({(m.uid, m.gid, m.mtime) for m in t}, {(0, 0, P.EPOCH)})

    def test_home_path_is_found(self):
        with tempfile.TemporaryDirectory() as td:
            pay = P.Payload()
            pay.data('/usr/lib/a', 'x /build/someone/src/a.c')
            pay.data('/usr/lib/b', 'x /build/someones/src/a.c')
            P.write_tar(pay, Path(td) / 't')
            self.assertEqual(P.with_home_path(Path(td) / 't', Path('/build/someone')), ['/usr/lib/a'])

    def test_torch_byte_code(self):
        pay = P.Payload()
        pay.data(P.SITE + 'torch/a.py', 'x = 1\n')
        pay.data(P.SITE + 'torch/template.py', 'not python $\n')
        pay.data(P.SITE + 'other/b.py', 'x = 1\n')
        with mock.patch.object(sys, 'version_info', (3, 12)):
            P.compile_torch(pay)
        self.assertEqual([p for p in pay.files if p.endswith('.pyc')], [P.SITE + 'torch/__pycache__/a.cpython-312.pyc'])


class Commands(unittest.TestCase):
    def test_commands_that_the_texts_name_without_a_folder_are_on_the_path(self):
        pay = P.Payload()
        P.own_files(pay, 'modern', collections.defaultdict(lambda: None))
        for f in ('README.md', 'README.ko.md', 'examples/nano_reborn_sdk/README.md', 'examples/oem_config/README',
                  'examples/oem_config/README-modern'):
            for name in set(re.findall(r'(?<![\w/.-])(?:jsdk-(?:vpi1|visionworks)-[a-z]+|jnr-samples)\b', (ROOT / f).read_text())):
                self.assertEqual(pay.files.get('/usr/local/bin/' + name, (None, None))[1], '%s/bin/%s' % (P.KITDIR, name), f)


class Missing(unittest.TestCase):
    def test_the_command_of_each_missing_input_is_named(self):
        with tempfile.TemporaryDirectory() as td, mock.patch.object(P, 'ROOT', Path(td)):
            with self.assertRaises(SystemExit) as e:
                P.inputs('full', ['torch'])
        text = str(e.exception)
        self.assertNotIn('torch:', text)
        for w in ('torchvision: python3 scripts/nano-reborn-sdk-kit.py pyext', 'tensorrt: ', 'coloredlogs: python3 scripts/fetch'):
            self.assertIn(w, text)
        self.assertNotIn('numba', text)


if __name__ == '__main__':
    unittest.main()
