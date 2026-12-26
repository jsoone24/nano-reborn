# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Nano Reborn contributors
"""make_sdk_lock.py: the SDK kit's installer rows are placed from the archives."""
import importlib.util
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts/public_edition'))
SPEC = importlib.util.spec_from_file_location('make_sdk_lock', ROOT / 'scripts/public_edition/make_sdk_lock.py')
L = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(L)
MANIFEST = ROOT / 'manifests/public-edition/kit211-installer-rows.tsv'

H1, H2, H3, H4 = ('1' * 64, '2' * 64, '3' * 64, '4' * 64)
ARC_A, ARC_B = 'a' * 64, 'b' * 64


def row(comp, ed, kind, dest, val, origin, mode='644'):
    return {'component': comp, 'edition': ed, 'kind': kind, 'dest': dest, 'mode': mode, 'sha256_or_target': val,
            'origin': origin}


def explain(h):
    return f'no member for {h[:4]}'


class KitRows(unittest.TestCase):
    def setUp(self):
        self.idx = {H1: [(ARC_A, 'usr/lib/x/libfoo.so.1', 100, '0644'), (ARC_B, 'other/name', 100, None)],
                    H2: [(ARC_B, 'opt/nvidia/vpi3/include/vpi.h', 7, '0644')]}

    def test_file_matched_by_sha_and_link_placed(self):
        place, plinks = {}, {}
        rows = [row('vpi', 'common', 'file', '/opt/k/libfoo.so.1', H1, 'nvidia', '755'),
                row('vpi', 'common', 'link', '/opt/k/libfoo.so', 'libfoo.so.1', 'link', '777')]
        rep = L.add_kit_rows('full', rows, self.idx, explain, place, plinks)
        # same member choice as for image files: the member with the same file name first
        self.assertEqual(place, {ARC_A: [{'member': 'usr/lib/x/libfoo.so.1', 'path': '/opt/k/libfoo.so.1', 'sha256': H1,
                                          'size': 100, 'mode': '0755'}]})
        self.assertEqual(plinks, {'/opt/k/libfoo.so': 'libfoo.so.1'})
        self.assertEqual((rep['files_placed'], rep['links_placed'], rep['placed_bytes']), (1, 1, 100))
        self.assertEqual(rep['archives'], {ARC_A: 1})
        self.assertEqual(rep['links_to_unplaced'], [])

    def test_edition_filter(self):
        rows = [row('npp-12.3', 'modern', 'file', '/opt/n/vpi.h', H2, 'nvidia'),
                row('cuda-dev', 'full', 'file', '/opt/f/libfoo.so.1', H1, 'nvidia')]
        place = {}
        rep = L.add_kit_rows('modern', rows, self.idx, explain, place, {})
        self.assertEqual(rep['rows'], 1)
        self.assertEqual([e['path'] for v in place.values() for e in v], ['/opt/n/vpi.h'])

    def test_no_member_is_reported_never_guessed(self):
        rows = [row('vpi', 'common', 'file', '/opt/k/libbar.so', H3, 'nvidia'),
                row('vpi2', 'common', 'file', '/opt/k/src/x.c', H4, 'own'),
                row('mmapi', 'common', 'file', '/usr/src/m/Rules.mk', '5' * 64, 'nvidia-patched'),
                row('cudagdb10', 'common', 'file', '/opt/k/compat/libncurses.so.5.9', '6' * 64, 'ubuntu')]
        place, plinks = {}, {}
        rep = L.add_kit_rows('full', rows, self.idx, explain, place, plinks)
        self.assertEqual(place, {})
        self.assertEqual(rep['unresolved'], [{'component': 'vpi', 'path': '/opt/k/libbar.so', 'sha256': H3,
                                              'why': 'no member for 3333'}])
        self.assertEqual(sorted(rep['not_nvidia']), ['nvidia-patched', 'own', 'ubuntu'])
        self.assertEqual(rep['not_nvidia']['own'][0]['path'], '/opt/k/src/x.c')

    def test_own_file_with_nvidia_bytes_is_placed(self):
        # origin is the kit's view; an archive member with the same sha256 is the same bytes
        rep = L.add_kit_rows('full', [row('vpi', 'common', 'file', '/etc/ld.so.conf.d/x.conf', H2, 'own')],
                             self.idx, explain, place := {}, {})
        self.assertEqual(rep['files_placed'], 1)
        self.assertIn(ARC_B, place)

    def test_already_in_lock_and_conflicts_keep_the_lock(self):
        place = {ARC_A: [{'member': 'm', 'path': '/opt/k/libfoo.so.1', 'sha256': H1, 'size': 100, 'mode': '0644'}]}
        plinks = {'/opt/k/libfoo.so': 'libfoo.so.1', '/opt/k/libx.so': 'libx.so.2'}
        rows = [row('vpi', 'common', 'file', '/opt/k/libfoo.so.1', H1, 'nvidia'),
                row('vpi', 'common', 'link', '/opt/k/libfoo.so', 'libfoo.so.1', 'link'),
                row('vpi', 'common', 'link', '/opt/k/libx.so', 'libx.so.3', 'link'),
                row('vpi', 'common', 'file', '/opt/k/libfoo.so', H2, 'nvidia')]
        rep = L.add_kit_rows('full', rows, self.idx, explain, place, plinks)
        self.assertEqual((rep['files_already_in_lock'], rep['links_already_in_lock']), (1, 1))
        self.assertEqual([c['path'] for c in rep['conflicts']], ['/opt/k/libx.so', '/opt/k/libfoo.so'])
        self.assertEqual(plinks['/opt/k/libx.so'], 'libx.so.2')
        self.assertEqual(len(place[ARC_A]), 1)
        self.assertNotIn(ARC_B, place)

    def test_relink_and_links_to_unplaced(self):
        rows = [row('cuda-dev', 'full', 'link', '/usr/local/cuda/lib/libcublas.so', '/opt/nvidia/full/c1-x/lib/libcublas.so.11',
                    'link'),
                row('cudagdb10', 'common', 'link', '/opt/k/compat/libtinfo.so.5', 'libtinfo.so.5.9', 'link'),
                row('vpi1-default', 'common', 'link', '/opt/nvidia/vpi1', '/opt/k/vpi1-r32', 'link'),
                row('vpi1-default', 'common', 'link', '/usr/bin/vpi1_install', '/opt/nvidia/vpi1/bin/install.sh', 'link')]
        place = {ARC_A: [{'member': 'm', 'path': '/opt/nano-reborn/sdk/full/lib/libcublas.so.11', 'sha256': H1, 'size': 1,
                          'mode': '0755'},
                         {'member': 'n', 'path': '/opt/k/vpi1-r32/bin/install.sh', 'sha256': H2, 'size': 1, 'mode': '0755'}]}
        plinks = {}

        def relink(t):
            return '/opt/nano-reborn/sdk/full/lib/' + Path(t).name if t.startswith('/opt/nvidia/full/c1-x/') else t
        rep = L.add_kit_rows('full', rows, {}, explain, place, plinks, relink)
        self.assertEqual(plinks['/usr/local/cuda/lib/libcublas.so'], '/opt/nano-reborn/sdk/full/lib/libcublas.so.11')
        # through the /opt/nvidia/vpi1 link to a placed file: fine; the compat link points at an unplaced Ubuntu file
        self.assertEqual(rep['links_to_unplaced'], [{'path': '/opt/k/compat/libtinfo.so.5',
                                                      'resolved': '/opt/k/compat/libtinfo.so.5.9'}])


class Round5(unittest.TestCase):
    """driver-layer members for listed paths, edits of patched NVIDIA files, payload-extra and loader-conf rows"""

    def test_driver_member_only_for_its_path_and_sha(self):
        drv = {'/opt/k/pva-real/lib/libnvpvaumd.so': [('c' * 64, 'usr/lib/nvidia/libnvpvaumd.so', 5, '0644', H3)]}
        rows = [row('vpi', 'common', 'file', '/opt/k/pva-real/lib/libnvpvaumd.so', H3, 'nvidia'),
                row('vpi', 'common', 'file', '/opt/k/other/libnvpvaumd.so', H3, 'nvidia')]
        place = {}
        rep = L.add_kit_rows('full', rows, {}, explain, place, {}, path_idx=drv)
        self.assertEqual([e['path'] for e in place['c' * 64]], ['/opt/k/pva-real/lib/libnvpvaumd.so'])
        self.assertEqual(rep['driver_members'][0]['member'], 'usr/lib/nvidia/libnvpvaumd.so')
        self.assertEqual([u['path'] for u in rep['unresolved']], ['/opt/k/other/libnvpvaumd.so'])

    def test_patched_row_places_the_original_and_an_edit(self):
        e = {'path': '/usr/src/m/Rules.mk', 'before_sha256': H2, 'after_sha256': H4, 'replace': [['a\n', 'b\n']]}
        rows = [row('mmapi', 'common', 'file', '/usr/src/m/Rules.mk', H4, 'nvidia-patched')]
        place = {}
        rep = L.add_kit_rows('full', rows, self.idx(), explain, place, {}, edits={e['path']: e})
        self.assertEqual(place[ARC_B][0]['sha256'], H2)            # NVIDIA's bytes; the edit runs after install
        self.assertEqual(rep['edits'], [{'kind': 'edit', 'archive_sha256': ARC_B, 'path': '/usr/src/m/Rules.mk',
                                         'before_sha256': H2, 'after_sha256': H4, 'replace': [['a\n', 'b\n']]}])
        # an edit whose result is not the kit file is a conflict, and nothing is placed
        e2 = dict(e, after_sha256=H1)
        rep = L.add_kit_rows('full', rows, self.idx(), explain, place2 := {}, {}, edits={e['path']: e2})
        self.assertEqual((place2, len(rep['conflicts'])), ({}, 1))

    def test_payload_extra_and_conf_rows_are_covered(self):
        rows = [row('vpi2', 'common', 'file', '/opt/k/src/x.c', H3, 'own'),
                row('vpi2', 'common', 'file', '/etc/ld.so.conf.d/zz-vpi2.conf', H4, 'own'),
                row('vpi2', 'common', 'file', '/opt/k/src/y.c', H1, 'own')]
        rep = L.add_kit_rows('full', rows, {}, explain, {}, {}, extra={'/opt/k/src/x.c': H3, '/opt/k/src/y.c': H2},
                             conf_dirs={'/etc/ld.so.conf.d/zz-vpi2.conf': ['/opt/a']})
        self.assertEqual(rep['payload_extra'], 1)
        self.assertEqual(rep['lib_dirs_confs'], [{'path': '/etc/ld.so.conf.d/zz-vpi2.conf', 'dirs': ['/opt/a']}])
        self.assertEqual([c['path'] for c in rep['conflicts']], ['/opt/k/src/y.c'])

    def idx(self):
        return {H1: [(ARC_A, 'usr/lib/x/libfoo.so.1', 100, '0644')], H2: [(ARC_B, 'usr/src/m/Rules.mk', 7, '0644')]}

    def test_c1_dev_links_to_driver_point_at_h6(self):
        c1 = {'files': [{'file': 'libcuda.so.1.1', 'source': {'kind': 'l4t-deb-extraction'}},
                        {'file': 'libcudla.so.1.0.0', 'source': {'kind': 'built-from-source'}, 'sha256': H1, 'size': 3}],
              'links': [{'link': 'libcuda.so', 'target': 'libcuda.so.1'}, {'link': 'libcuda.so.1', 'target': 'libcuda.so.1.1'},
                        {'link': 'libcudla.so.1', 'target': 'libcudla.so.1.0.0'}]}
        with mock.patch.object(L, 'h6_names', return_value={'libcuda.so.1', 'libcuda.so.1.1'}):       # the names in the driver bundle
            out, links, notes = L.c1_place('full', c1, {}, {}, {})
        self.assertEqual(out, [])
        # the SONAME link too: jsdk-cdi-gen needs libcuda.so.1 in the compute directory
        self.assertEqual(links, {'/opt/nano-reborn/sdk/full/lib/libcuda.so': '/opt/nvidia-gfx-r36/current/lib/libcuda.so.1',
                                 '/opt/nano-reborn/sdk/full/lib/libcuda.so.1': '/opt/nvidia-gfx-r36/current/lib/libcuda.so.1.1',
                                 '/opt/nano-reborn/sdk/full/lib/libcudla.so.1': 'libcudla.so.1.0.0'})
        self.assertIn('libcudla.so.1.0.0: project build', notes[0])
        self.assertEqual(L.c1_not_placed('full', c1, {})['own'], ['libcudla.so.1.0.0'])

    def test_npp_tree_moves_under_the_compute_prefix(self):
        place = {ARC_A: [{'path': '/opt/nvidia/full/npp-11.4.0.287/lib/libnppc.so.11.4.0.287'},
                         {'path': '/opt/nano-reborn/sdk/full/lib/libcudart.so.11.8.89'}]}
        plinks = {'/opt/nvidia/full/npp-11.4.0.287/lib/libnppc.so.11': 'libnppc.so.11.4.0.287',
                  '/usr/local/cuda-11.8/targets/aarch64-linux/lib/libnppc.so': '/opt/nvidia/full/npp-11.4.0.287/lib/libnppc.so.11'}
        moved = L.relocate_prefix_trees('full', place, plinks)
        self.assertEqual(moved, {'/opt/nvidia/full/npp-11.4.0.287': '/opt/nano-reborn/sdk/full/npp-11.4.0.287'})
        self.assertEqual([e['path'] for e in place[ARC_A]], ['/opt/nano-reborn/sdk/full/npp-11.4.0.287/lib/libnppc.so.11.4.0.287',
                                                            '/opt/nano-reborn/sdk/full/lib/libcudart.so.11.8.89'])
        self.assertEqual(plinks, {'/opt/nano-reborn/sdk/full/npp-11.4.0.287/lib/libnppc.so.11': 'libnppc.so.11.4.0.287',
                                  '/usr/local/cuda-11.8/targets/aarch64-linux/lib/libnppc.so': '/opt/nvidia/full/npp-11.4.0.287/lib/libnppc.so.11',
                                  '/opt/nvidia/full/npp-11.4.0.287': '../../nano-reborn/sdk/full/npp-11.4.0.287'})
        with self.assertRaises(SystemExit):
            L.relocate_prefix_trees('full', {ARC_A: [{'path': '/opt/nvidia/full/lib/x.so'}]}, {})

    def test_replacements_are_minimal_and_reproduce(self):
        import kit_installer_extras as kx
        orig = 'a\nb\nx\nc\nx\nd\n'
        new = 'a\nb\nx\nNEW\nc\nx\nd\n'
        repl = kx.make_replacements(orig, new)
        self.assertEqual(kx.apply_replacements(orig.encode(), repl), new.encode())
        self.assertEqual(len(repl), 1)
        self.assertEqual(orig.count(repl[0][0]), 1)

    def test_pinned_edits(self):
        import json
        doc = json.loads((ROOT / 'manifests/public-edition/kit211-installer-edits.json').read_text())
        self.assertEqual(doc['kit_tar_sha256'], '6e4a12ed3788894ca9684db0742f2e9761168e2428fb19c45bdf75f5044bd88b')
        self.assertEqual(len(doc['edits']), 2)
        _, rows = L.read_kit_rows(MANIFEST)
        patched = {r['dest']: r['sha256_or_target'] for r in rows if r['origin'] == 'nvidia-patched'}
        self.assertEqual({e['path']: e['after_sha256'] for e in doc['edits']}, patched)
        for e in doc['edits']:
            self.assertTrue(all(o.count('\n') <= 12 for o, _ in e['replace']))
            self.assertNotRegex(json.dumps(e['replace']), r'(?i)jetpack|/home/')


class Manifest(unittest.TestCase):
    def test_read_and_reject(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / 'm.tsv'
            p.write_text(f'# kit commit d73b0725\n# kit tar k.tar sha256 {H1}\n'
                         f'vpi\tcommon\tfile\t/opt/a\t644\t{H2}\tnvidia\nvpi\tcommon\tlink\t/opt/b\t777\ta\tlink\n')
            hdr, rows = L.read_kit_rows(p)
            self.assertEqual(hdr, {'kit_commit': 'd73b0725', 'kit_tar': 'k.tar', 'kit_tar_sha256': H1})
            self.assertEqual([r['kind'] for r in rows], ['file', 'link'])
            for bad in (f'vpi\tcommon\tfile\t/opt/a\t644\tnothex\tnvidia\n', f'vpi\tcommon\tfile\t/opt/a\t644\t{H2}\tlink\n',
                        f'vpi\tcommon\tfile\topt/a\t644\t{H2}\tnvidia\n', f'vpi\tcommon\tfile\t/opt/a\t644\t{H2}\n',
                        f'vpi\tcommon\tdir\t/opt/a\t755\t{H2}\tnvidia\n', f'vpi\tcommon\tlink\t/opt/a\t777\tx\town\n'):
                p.write_text(bad)
                with self.assertRaises(SystemExit):
                    L.read_kit_rows(p)

    def test_pinned_kit211_manifest(self):
        hdr, rows = L.read_kit_rows(MANIFEST)
        self.assertEqual(hdr['kit_commit'], 'd73b0725')
        self.assertEqual(hdr['kit_tar_sha256'], '6e4a12ed3788894ca9684db0742f2e9761168e2428fb19c45bdf75f5044bd88b')
        text = MANIFEST.read_text()
        self.assertTrue(text.startswith('# SPDX-License-Identifier: MIT\n'))
        self.assertEqual(len(rows), 1879)
        self.assertEqual(len({r['dest'] for r in rows}), len(rows))
        self.assertIsNone(re.search(r'(?i)jetpack|/home/', text))
        for r in rows:
            self.assertTrue(r['dest'].startswith(('/opt/', '/usr/', '/etc/ld.so.conf.d/')), r['dest'])
        origins = {}
        for r in rows:
            origins[r['origin']] = origins.get(r['origin'], 0) + 1
        self.assertEqual(origins, {'nvidia': 1804, 'link': 60, 'ubuntu': 2, 'own': 11, 'nvidia-patched': 2})



class DlopenLinks(unittest.TestCase):
    def test_builder_resource_gets_a_default_dir_link(self):
        place = {'a': [{'path': '/opt/nano-reborn/sdk/full/lib/libnvinfer_builder_resource.so.8.5.2'},
                       {'path': '/opt/nano-reborn/sdk/full/lib/libnvinfer.so.8.5.2'}]}
        plinks = {}
        L.add_dlopen_links(place, plinks)
        self.assertEqual(plinks, {'/usr/lib/aarch64-linux-gnu/libnvinfer_builder_resource.so.8.5.2':
                                  '/opt/nano-reborn/sdk/full/lib/libnvinfer_builder_resource.so.8.5.2'})

    def test_existing_link_kept(self):
        plinks = {'/usr/lib/aarch64-linux-gnu/libnvinfer_builder_resource.so.8.5.2': '/x'}
        L.add_dlopen_links({'a': [{'path': '/opt/y/libnvinfer_builder_resource.so.8.5.2'}]}, plinks)
        self.assertEqual(plinks['/usr/lib/aarch64-linux-gnu/libnvinfer_builder_resource.so.8.5.2'], '/x')

if __name__ == '__main__':
    unittest.main()


class SearchPath(unittest.TestCase):
    """kit_installer_extras: one of our own programs with a private library search path is refused"""

    def setUp(self):
        import shutil
        if not shutil.which('gcc'):
            self.skipTest('gcc not installed')
        import kit_installer_extras as kx
        self.kx = kx
        self.td = tempfile.TemporaryDirectory()
        self.addCleanup(self.td.cleanup)

    def program(self, *flags):
        import subprocess
        c, exe = Path(self.td.name) / 'p.c', Path(self.td.name) / 'p'
        c.write_text('int main(void) { return 0; }\n')
        subprocess.run(['gcc', str(c), '-o', str(exe), *flags], check=True)
        return exe.read_bytes()

    def test_private_path_is_refused(self):
        for d in ('/home/someone/lib', '/opt/' + 'jet' + 'pack-sdk/lib'):
            for tags in ('--enable-new-dtags', '--disable-new-dtags'):
                with self.assertRaises(SystemExit):
                    self.kx.check_search_path('/x/prog', self.program('-Wl,%s,-rpath,%s' % (tags, d)))

    def test_public_path_no_path_and_other_files_pass(self):
        data = self.program('-Wl,--enable-new-dtags,-rpath,$ORIGIN/../lib')
        self.assertEqual(self.kx.elf_search_paths(data), [(29, '$ORIGIN/../lib')])
        for d in (data, self.program(), b'text', b''):
            self.kx.check_search_path('/x/prog', d)


class PayloadExtraKitSha(unittest.TestCase):
    def test_eighth_column_is_the_kit_sha_and_defaults_to_sha256(self):
        import kit_installer_extras as kx
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / 'x.tsv'
            p.write_text(f'/opt/a\tcommon\tfile\t0755\t{H1}\th/a\tkit x (own)\t{H2}\n'
                         f'/opt/b\tcommon\tfile\t0644\t{H3}\th/b\tkit x (own)\n')
            _h, rows = kx.read_payload_extra(p)
            self.assertEqual([(r['sha256'], r['kit_sha256']) for r in rows], [(H1, H2), (H3, H3)])
            p.write_text(f'/opt/a\tcommon\tfile\t0755\t{H1}\th/a\tkit x (own)\tnothex\n')
            with self.assertRaises(SystemExit):
                kx.read_payload_extra(p)

    def test_pinned_manifest_ships_no_private_search_path(self):
        import kit_installer_extras as kx
        m = ROOT / 'manifests/public-edition/kit211-payload-extra.tsv'
        self.assertIsNone(re.search(r'(?i)jetpack|/home/', m.read_text()))
        _h, rows = kx.read_payload_extra(m)
        fixed = {r['dest'] for r in rows if r['kit_sha256'] != r['sha256'] and '/src/' not in r['dest']
                 and not r['host'].startswith('examples/')}
        self.assertEqual(sorted(fixed), [])
        _k, krows = L.read_kit_rows(MANIFEST)
        kit = {r['dest']: r['sha256_or_target'] for r in krows}
        for r in rows:
            if r['dest'] in kit:
                self.assertEqual(r['kit_sha256'], kit[r['dest']], r['dest'])
            hp = ROOT / r['host']
            if r['host'].startswith('examples/'):      # the project's source file in this tree, not the kit's copy
                self.assertEqual(L.sha_file(hp), r['sha256'], r['dest'])
            if r['kind'] == 'file' and hp.is_file():
                for _t, v in kx.elf_search_paths(hp.read_bytes()):
                    self.assertNotRegex(v, r'(?i)jetpack|/home/', r['dest'])
