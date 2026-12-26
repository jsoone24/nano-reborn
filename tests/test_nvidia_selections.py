"""The rules that choose NVIDIA's driver and compute libraries, on made-up package lists and on the manifests."""
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import nvidia_compute_libs as C
import nvidia_gfx_bundle as G
try:
    from nano_reborn_sdk import argus
except SystemExit:                      # it looks for the driver bundles, which a new checkout does not have
    argus = None

T36 = 'usr/lib/aarch64-linux-gnu/nvidia/'
T32 = 'usr/lib/aarch64-linux-gnu/tegra/'


class Driver(unittest.TestCase):
    def test_closure_follows_depends_and_stops_at_skipped_packages(self):
        deps = {p: [] for p in G.WANTED}
        skipped = next(iter(G.SKIP_PACKAGES['r36']))
        deps[next(iter(G.WANTED))] = ['nvidia-l4t-extra', 'libc6', skipped]
        deps['nvidia-l4t-extra'] = ['nvidia-l4t-deep']
        deps['nvidia-l4t-deep'] = []
        got = G.closure('r36', lambda p: deps[p])
        self.assertTrue({'nvidia-l4t-extra', 'nvidia-l4t-deep'} <= set(got))
        self.assertNotIn(skipped, got)
        self.assertNotIn('libc6', got)

    def test_choose_takes_whole_driver_directories(self):
        pkg = 'nvidia-l4t-core'
        names = [T36 + 'libany.so', T36 + 'libGLX_nvidia.so.0', 'usr/lib/xorg/libother.so', 'etc/ld.so.conf',
                 'usr/bin/tool']
        take, skip = G.choose('r36', pkg, names)
        self.assertEqual(set(take), {T36 + 'libany.so'})
        self.assertEqual(set(skip), {T36 + 'libGLX_nvidia.so.0', 'usr/lib/xorg/libother.so'})

    def test_libnvv4l2_of_r32_is_built_from_source(self):
        take, skip = G.choose('r32', 'nvidia-l4t-multimedia', [T32 + 'libnvv4l2.so', T32 + 'libnvos.so'])
        self.assertEqual(list(take), [T32 + 'libnvos.so'])
        self.assertIn('source', skip[T32 + 'libnvv4l2.so'])

    def test_lgpl_libraries_built_by_the_project_are_not_taken_from_packages(self):
        gst = 'usr/lib/aarch64-linux-gnu/gstreamer-1.0/'
        take, _ = G.choose('r32', 'nvidia-l4t-multimedia', [T32 + 'libnvv4lconvert.so'])
        self.assertEqual(take, {})
        take, _ = G.choose('r36', 'nvidia-l4t-gstreamer', [gst + 'libgstnvvideo4linux2.so', gst + 'libgstnvvidconv.so'])
        self.assertEqual(set(take), {gst + 'libgstnvvidconv.so'})

    @unittest.skipUnless(argus, 'the driver bundles are not built')
    def test_built_libraries_are_not_members_of_packages(self):
        self.assertFalse(set(argus.BUILT) & set(argus.MEMBERS))

    def test_packages_the_image_step_opens_are_locked_and_fetched(self):
        from unittest import mock
        lock = G.read_lock()
        self.assertEqual({r['package'] for r in lock['image_packages']}, set(G.IMAGE_PACKAGES))
        for r in lock['image_packages']:
            self.assertIn('_%s_' % G.VERSION['r36'], r['file'])
        with mock.patch.object(G, 'download', return_value='') as d, mock.patch('builtins.print'):
            G.fetch()
        urls = [c.args[0] for c in d.call_args_list]
        self.assertTrue({r['url'] for r in lock['image_packages']} <= set(urls))


class Compute(unittest.TestCase):
    def test_choose(self):
        f = {'member': 'x', 'size': 1, 'sha256': '0'}
        files, links, out = C.choose(
            {'a': {'liba.so.1.2': f, 'liba.so.1': {'link': 'liba.so.1.2'},
                   'libcusolverMg.so.1': {'link': 'libcusolverMg.so.1.2'}, 'libcusolverMg.so.1.2': f}},
            {'a-dev': {'liba.so': {'link': 'liba.so.1'}, 'libcusolverMg.so': {'link': 'libcusolverMg.so.1'}}})
        self.assertEqual(set(files), {'liba.so.1.2'})
        self.assertEqual(links, {'liba.so.1': 'liba.so.1.2', 'liba.so': 'liba.so.1'})
        self.assertEqual(set(out), {'libcusolverMg.so.1', 'libcusolverMg.so.1.2'})

    def test_link_without_a_file_stops(self):
        with self.assertRaises(SystemExit):
            C.choose({'a': {'liba.so.1': {'link': 'liba.so.1.2'}}}, {})

    def test_the_two_manifests_agree(self):
        libs, members = (json.loads(p.read_text()) for p in (C.LIBS, C.MEMBERS))
        for ed in ('full', 'modern'):
            e = libs['editions'][ed]
            m = {Path(x['path']).name: x for x in members[ed]['members']}
            self.assertEqual(set(m), {f['file'] for f in e['files']} | {x['link'] for x in e['links']})
            for f in e['files']:
                if f['source']['kind'] != 'built-from-source':
                    self.assertEqual(m[f['file']]['sha256'], f['sha256'])
            for x in e['links']:
                self.assertIn(x['target'], m)

    def test_every_file_comes_from_a_locked_archive_of_the_rule(self):
        libs = json.loads(C.LIBS.read_text())
        for ed in ('full', 'modern'):
            have = {a['sha256']: n for n, a in C.inputs(ed).items()}
            for f in libs['editions'][ed]['files']:
                s = f['source']
                if s['kind'] != 'built-from-source':
                    self.assertIn(have.get(s.get('deb_sha256') or s.get('archive_sha256')), C.PACKAGES[ed], f['file'])


    def test_nvjitlink_is_at_least_as_new_as_its_inputs(self):
        have = {c: {'sha256': c, 'version': '12.9.79'} for c in C.CUDA}
        have['libnvjitlink-12-2'] = {'version': '12.2.140-1'}
        index = {c: {'version': '12.9.86', 'linux-aarch64': {'sha256': c}} for c in (*C.CUDA, 'cuda_nvcc', 'libnvjitlink')}
        self.assertIs(C.linker(index, have), index['libnvjitlink'])
        for v in ('12.6.85', '13.0.39'):
            with self.assertRaisesRegex(SystemExit, 'does not fit'):
                C.linker({**index, 'libnvjitlink': {'version': v}}, have)
        with self.assertRaisesRegex(SystemExit, 'not of the release'):
            C.linker(index, {**have, 'cuda_cupti': {'sha256': 'other'}})

    def test_cupti_is_the_toolkits_own(self):
        libs = json.loads(C.LIBS.read_text())
        self.assertNotIn('cupti', libs)
        for ed in ('full', 'modern'):
            got = {f['source']['version'] for f in libs['editions'][ed]['files'] if f['file'].startswith('libcupti.so.')}
            self.assertEqual(got, {C.inputs(ed)['cuda_cupti']['version']})

    def test_dla_compiler_is_of_the_driver_release(self):
        self.assertEqual(C.inputs('full')[C.DLA]['version'], G.VERSION['r36'])


class PyTorchWheels(unittest.TestCase):
    def test_missing_wheel_set_names_the_command(self):
        from unittest import mock
        import tempfile
        from nano_reborn_sdk import pyext
        with tempfile.TemporaryDirectory() as d, mock.patch.object(pyext, 'SRC', Path(d)):
            for ed in ('full', 'modern'):
                with self.assertRaisesRegex(SystemExit, 'nvidia-pytorch-inputs.py wheelhouse ' + ed):
                    pyext.edition_wheels(ed, Path(d))


if __name__ == '__main__':
    unittest.main()
