# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Nano Reborn contributors
"""scripts/build-image.py and scripts/compare-image.py: the functions that need no built part."""
import fnmatch
import gzip
import importlib.util
import json
import os
import shutil
import struct
import subprocess
import sys
import tarfile
import tempfile
import types
import unittest
import unittest.mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
from image import disk, finish, kernel, packages, parts, steps, texts, vendor     # noqa: E402
from image.common import BuildError, sha256_bytes                                # noqa: E402
from image.root import Root                                                      # noqa: E402

spec = importlib.util.spec_from_file_location('compare_image', ROOT / 'scripts/compare-image.py')
compare = importlib.util.module_from_spec(spec)
spec.loader.exec_module(compare)
spec = importlib.util.spec_from_file_location('build_image', ROOT / 'scripts/build-image.py')
build_image = importlib.util.module_from_spec(spec)
spec.loader.exec_module(build_image)


class TempRoot(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=os.environ.get('JNR_TEST_TMP'))
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.root = Root(self.tmp / 'root')


class PartList(unittest.TestCase):
    def test_both_editions_load(self):
        for ed in ('full', 'modern'):
            values, plan = parts.load(ed)
            self.assertEqual(values['edition'], ed)
            self.assertEqual(plan[0]['name'], 'packages')
            for p in plan:
                if 'run' in p:
                    self.assertTrue(callable(getattr(steps, p['run'])), p['name'])
                for f in p.get('files', []):
                    if 'text' in f:
                        self.assertIsInstance(parts.constant(f['text']), (str, bytes), f['text'])
                    elif not f['from'].startswith('artifacts/'):
                        self.assertTrue((ROOT / f['from']).is_file(), f['from'])

    def test_no_image_path_is_written_twice(self):
        for ed in ('full', 'modern'):
            seen = {}
            for p in parts.load(ed)[1]:
                paths = [f['to'] for f in p.get('files', []) if ed in f.get('editions', [ed])] + list(p.get('links', {}))
                for path in paths:
                    self.assertNotIn(path, seen, p['name'])
                    seen[path] = p['name']

    def test_missing_part_is_refused_with_its_step(self):
        plan = [{'name': 'a', 'step': 'make a', 'needs': ['no/such/{edition}']}, {'name': 'b', 'step': 'make b'}]
        with self.assertRaises(BuildError) as e:
            parts.select(plan, {'edition': 'full'})
        self.assertIn('no/such/full', str(e.exception))
        self.assertIn('make a', str(e.exception))
        todo, skipped = parts.select(plan, {'edition': 'full'}, ['a'])
        self.assertEqual([p['name'] for p in todo], ['b'])
        self.assertEqual(skipped, {'a': ['no/such/full']})
        with self.assertRaises(BuildError):
            parts.select(plan, {'edition': 'full'}, ['c'])

    def test_skipper(self):
        skip = parts.skipper(['libexec', 'lib/*.a'])
        self.assertTrue(skip('x/libexec'))
        self.assertTrue(skip('lib/x.a'))
        self.assertFalse(skip('other/x.a'))
        self.assertTrue(skip('m/__pycache__'))

    def test_ffmpeg_documents_have_the_name_that_the_build_step_gives_them(self):
        part = next(p for p in parts.load('full')[1] if p['name'] == 'ffmpeg')
        folder = 'share/doc/nano-reborn-sdk-kit-ffmpeg'
        self.assertIn("'%s'" % folder, (ROOT / 'scripts/nano_reborn_sdk/ffmpeg.py').read_text())
        with tempfile.TemporaryDirectory() as d:
            src = Path(d) / part['copy'][0]['from'].replace('*', '1')
            (src / folder).mkdir(parents=True)
            (src / folder / 'x').write_text('x')
            with unittest.mock.patch.object(parts, 'find', lambda p, v, base=None: next(Path(d).glob(p), None)):
                self.assertEqual(parts.missing(part, {'edition': 'full'}), [])
                self.assertEqual([to for to, _ in parts.placed(part, {'edition': 'full'})],
                                 ['/opt/nano-reborn/sdk-kit/ffmpeg/' + folder + '/x'])

    def test_every_nvidia_package_of_the_desktop_is_needed_and_fetched(self):
        part = next(p for p in parts.load('full')[1] if p['name'] == 'desktop-graphics')
        lock = json.loads((ROOT / 'manifests/nvidia-gfx-bundles.lock.json').read_text())
        fetched = {r['file'] for r in lock['bundles']['r36']['packages'] + lock['image_packages'] if 'url' in r}
        for name, _ in steps.GRAPHICS_FILES:
            need = 'cache/nvidia-gfx-bundles/%s_36.4.4-*_arm64.deb' % name
            self.assertIn(need, part['needs'])
            self.assertTrue(fnmatch.filter(fetched, need.rsplit('/', 1)[1]), name)

    def test_bundle_files_that_are_not_nvidias_are_named(self):
        """The bundle scripts add these files; everything else in a bundle comes from the lock of NVIDIA files."""
        import nvidia_gfx_bundle as bundle
        lock = json.loads((ROOT / 'manifests/nvidia-gfx-bundles.lock.json').read_text())
        for kind in ('r36', 'r32'):
            part = next(p for p in parts.load('full')[1] if p['name'] == 'driver-' + kind)
            top = '/opt/nvidia-gfx-%s/gfx-%s-0123456789ab/' % (kind, kind)
            self.assertIn('/opt/nvidia-gfx-%s/gfx-%s-*/*' % (kind, kind), part['vendor'])
            for path in lock['bundles'][kind]['files']:
                self.assertFalse([g for g in part['not_vendor'] if fnmatch.fnmatchcase(top + path, g)], path)
            own = ['BUNDLE.json', 'MANIFEST.json', 'bin/jnr-%s-gfx' % kind, 'gst/libgstnvvideo4linux2.so']
            own += ['%s/%s' % (sub, Path(name).name) for _, name, sub in bundle.NOBLE_FILES if sub == 'gst']
            for path in own:
                self.assertTrue([g for g in part['not_vendor'] if fnmatch.fnmatchcase(top + path, g)], path)


class RootFolder(TempRoot):
    def test_links_stay_inside(self):
        r = self.root
        r.mkdir('/usr/lib')
        r.link('/lib', 'usr/lib')
        r.link('/out', '/../../etc')
        r.put('/lib/a', 'x')
        self.assertEqual(r.real('/lib/a'), '/usr/lib/a')
        self.assertTrue(str(r.host('/out/b')).startswith(str(r.path)))
        self.assertEqual(r.real('/.hidden'), '/.hidden')
        for p in ('//etc/x', '///etc/x', '/../../etc/x', 'etc//x'):
            self.assertEqual(r.host(p), r.path / 'etc/x', p)

    def test_owner_and_divert(self):
        r = self.root
        r.put('/var/lib/dpkg/diversions', '')
        r.put('/usr/bin/x', 'old', 0o755, 0, 42)
        r.divert('/usr/bin/x', '/usr/lib/off/x')
        self.assertFalse(r.exists('/usr/bin/x'))
        self.assertEqual(r.owner('/usr/lib/off/x'), (0, 42))
        self.assertEqual(r.read('/var/lib/dpkg/diversions'), b'/usr/bin/x\n/usr/lib/off/x\n:\n')
        with self.assertRaises(BuildError):
            r.divert('/usr/bin/x', '/usr/lib/off/y')

    def test_origin_follows_removal(self):
        r = self.root
        r.source = 's'
        r.put('/a/b', '1')
        self.assertEqual(r.origin['/a/b'], 's')
        r.remove('/a')
        self.assertEqual(r.origin, {})


class Texts(unittest.TestCase):
    def test_start_menu(self):
        k = [dict(kernel.KERNELS[0], release='7.2.8-jnr116'), dict(kernel.KERNELS[1], release='7.2.8-jnr97')]
        t = texts.extlinux('modern', 'Modern', 'abc', 'ID', k)
        self.assertEqual(t.count('\nLABEL '), 3)
        self.assertIn('DEFAULT jnr-v1169\n', t)
        self.assertEqual(t.count('root=PARTUUID=ID '), 3)
        self.assertEqual(t.count(' quiet '), 1)
        self.assertTrue(t.endswith('jnr-oem-config=text\n'))
        for name in ('v1169-jnr116', 'v97-jnr97'):      # both kernels start with the tree that describes the CSI cameras
            self.assertIn('LINUX /boot/nano-reborn/%s/Image\n      FDT /boot/nano-reborn/%s/tegra210-p3450-0000-nvgpu-argus.dtb\n'
                          % (name, name), t)

    def test_os_release_keeps_ubuntu_id(self):
        t = texts.os_release('NAME="Ubuntu"\nVERSION_ID="24.04"\nVERSION="24.04.5 LTS (Noble)"\nID=ubuntu\nID_LIKE=debian\n')
        self.assertIn('\nID=ubuntu\n', t)
        self.assertIn('PRETTY_NAME="Nano Reborn 24.04"', t)
        self.assertIn('(Ubuntu 24.04.5 base)', t)

    def test_stubs_only_for_what_the_image_lacks(self):
        payload = ['usr/local/lib/python3.12/dist-packages/torch/__init__.py', 'usr/local/bin/torchrun', 'usr/local/bin/f2py']
        out = texts.stubs(payload, ['/usr/local/bin/f2py'])
        self.assertIn(texts.STUB_DIR + '/torch.py', out)
        self.assertIn(texts.STUB_DIR + '/bin/torchrun', out)
        self.assertNotIn(texts.STUB_DIR + '/bin/f2py', out)
        self.assertEqual(texts.stubs([], []), {})


class Kernel(unittest.TestCase):
    def test_initrd_is_fixed(self):
        a = kernel.initrd({'lib/firmware/x.bin': b'abc'})
        self.assertEqual(a, kernel.initrd({'lib/firmware/x.bin': b'abc'}))
        raw = gzip.decompress(a)
        self.assertEqual(raw[:6], b'070701')
        self.assertIn(b'lib/firmware/x.bin\0', raw)
        self.assertEqual(len(raw) % 512, 0)


class DeviceTrees(TempRoot):
    def install(self, without=()):
        """kernel.install with small stand-in files -> the device trees in the image."""
        for k in kernel.KERNELS:
            src = self.tmp / 'kernels' / k['version']
            for d in ('install/boot/dtb/nvidia', 'install/lib/modules/7-' + k['name']):
                (src / d).mkdir(parents=True)
            for f in ['install/boot/Image', 'nvgpu.ko'] + ['install/boot/dtb/nvidia/' + kernel.DTB % t for t in k['trees']]:
                if f.rsplit('/', 1)[-1] not in without:
                    (src / f).write_text(f)
        calls = []

        def fdt(tool, *args):
            calls.append((tool, Path(args[-4] if tool == 'fdtput' else args[0]).name))
            return 'okay'
        self.root.mkdir('/usr/lib/modules')
        with unittest.mock.patch.object(kernel, '_fdt', fdt):
            kernel.install(self.root, self.tmp / 'kernels', self.tmp, 'modern', 'Modern', 'abc', 'ID', b'xusb')
        return sorted(p for p in self.root.walk() if p.endswith('.dtb')), calls

    def test_alarm_1_tree_only_with_the_default_kernel(self):
        got, calls = self.install()
        a, b = '/boot/nano-reborn/v1169-jnr116/', '/boot/nano-reborn/v97-jnr97/'
        self.assertEqual(got, [a + kernel.DTB % t for t in ('-argus-oc1', '-argus', '')] + [b + kernel.DTB % t for t in ('-argus', '')])
        self.assertIn(('fdtget', 'v116.9-' + kernel.DTB % '-argus-oc1'), calls)      # the JPEG engine is checked there too
        conf = self.root.read('/boot/extlinux/extlinux.conf').decode()
        self.assertNotIn('oc1', conf)           # the board chooses it, not the image

    def test_missing_alarm_1_tree_stops_the_build(self):
        with self.assertRaises(FileNotFoundError):
            self.install(without=[kernel.DTB % '-argus-oc1'])

    def test_source_archive_names_it_for_the_kernel_that_builds_it(self):
        from public_edition import source_archive as sa
        chain = json.loads((ROOT / 'manifests/kernel-jnr116-build-chain.json').read_text())
        for k in kernel.KERNELS:
            c = chain['kernels'][k['version']]
            steps_ = chain['steps'][:c['steps']] + c.get('own_steps', [])
            series = '\n'.join('../patches/' + p['path'] for s in steps_ for p in s.get('patches', []))
            self.assertEqual(sa.OC1_DTB in sa.kernel_dtbs(series), '-argus-oc1' in k['trees'], k['version'])
            self.assertLessEqual({kernel.DTB % t for t in k['trees']}, set(sa.kernel_dtbs(series)))


class Vendor(unittest.TestCase):
    ALLOW = {'allow': [{'prefix': '/opt/ok/'}], 'allow_members': [{'member_regex': r'^/usr/share/doc/'}]}
    INDEX = {'h1': ('p.deb', '/usr/lib/libnv.so'), 'h2': ('p.deb', '/usr/share/doc/x')}

    def test_violations(self):
        rows = [('/opt/ok/a', 'h1', 100), ('/usr/lib/a', 'h1', 100), ('/usr/lib/b', 'h2', 100), ('/c', 'h9', 100), ('/d', 'h1', 5)]
        self.assertEqual(vendor.violations(rows, self.INDEX, self.ALLOW), [('/usr/lib/a', 'p.deb', '/usr/lib/libnv.so')])

    def test_modified(self):
        rows = [('/opt/ok/a', 'h1', 100), ('/opt/ok/b', 'h9', 100), ('/x', 'h9', 100)]
        self.assertEqual(vendor.modified(rows, self.INDEX, ['/opt/ok/*']), ['/opt/ok/b'])

    def test_allowlist_loads(self):
        self.assertTrue(vendor.allowlist()['allow'])

    def test_permission_rules(self):
        src = '# c\nACTION=="remove" GOTO="nvidia_end"\nKERNEL=="nvmap" OWNER="root" GROUP="video" MODE="0660"\n' \
              'KERNEL=="camera.pcl", RUN+="/usr/sbin/x"\nLABEL="nvidia_end"\n'
        self.assertEqual(steps.permission_rules(src, {'video'}), 'KERNEL=="nvmap", OWNER="root", GROUP="video", MODE="0660"\n')
        with self.assertRaises(BuildError):
            steps.permission_rules(src, set())
        with self.assertRaises(BuildError):
            steps.permission_rules('KERNEL=="a" MODE="0666"\n', {'video'})

    def test_modified_leaves_out_named_files(self):
        rows = [('/b/lib/nv', 'h9', 100), ('/b/lib/own', 'h9', 100)]
        self.assertEqual(vendor.modified(rows, self.INDEX, ['/b/*'], ['/b/lib/own']), ['/b/lib/nv'])

    def test_unmatched(self):
        self.assertEqual(vendor.unmatched([('/a/x', 'h', 1)], ['/a/*', '/b/*']), ['/b/*'])


class Disk(unittest.TestCase):
    def test_sizes(self):
        for ed, size in (('full', 18121490432), ('modern', 17584619520)):
            self.assertEqual(disk.disk_sectors(parts.load(ed)[0]['fs_blocks']) * 512, size)

    def test_boot_loader_can_read_the_file_system(self):
        for f in ('64bit', 'metadata_csum', 'orphan_file'):
            self.assertNotIn(f, disk.FEATURES.split(','))

    V = {'fs_blocks': 256, 'disk_guid': '11111111-2222-4333-8444-555555555555', 'partuuid': '11111111-2222-4333-8444-666666666666'}

    @unittest.skipUnless(shutil.which('sgdisk'), 'no sgdisk')
    def make(self, spoil):
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        fs, out = tmp / 'fs', tmp / 'disk'
        fs.write_bytes(b'\1' * (256 * 4096))
        real = subprocess.run

        def run(cmd, **k):
            r = real(cmd, **k)
            if cmd[0] == 'dd' and spoil:
                with open(out, 'r+b') as f:
                    f.seek(1024 + 8)
                    f.write(b'\xff')
            return r
        with unittest.mock.patch.object(disk.subprocess, 'run', run):
            disk.make_disk(out, fs, self.V)

    def test_good_table(self):
        self.make(False)

    def test_bad_partition_table_is_refused(self):
        with self.assertRaises(BuildError):
            self.make(True)


class Lock(unittest.TestCase):
    def test_rows(self):
        lock = json.loads(packages.LOCK.read_text())
        for ed in ('full', 'modern'):
            rows = packages.rows_for(lock, ed)
            self.assertGreater(len(rows), 1500)
            for r in rows:
                self.assertRegex(r['sha256'], '^[0-9a-f]{64}$')
                self.assertTrue(packages.deb_url(lock, r).startswith(('http://', 'https://')))

    def test_paragraphs(self):
        text = 'Package: a\nStatus: install ok installed\nVersion: 1\nDescription: x\n more: y\n\nPackage: b\nVersion: 2\n'
        self.assertEqual([p['Package'] for p in finish.paragraphs(text)], ['a', 'b'])

    def test_every_package_is_installed_again(self):
        """Ubuntu Base leaves out manual pages; a package that is only taken from it has none."""
        self.assertEqual(json.loads(packages.LOCK.read_text())['base_only'], {})


class Finish(unittest.TestCase):
    def test_password_dates(self):
        self.assertEqual(finish.fixed_password_dates('root:*:20000:0\ngdm:!:99999::\n', 86400 * 20734), 'root:*:20000:0\ngdm:!:20734::\n')

    def test_program_that_does_not_start(self):
        plan = [{'name': 'a', 'start': [['/bin/good'], ['/bin/bad']]}, {'name': 'b'}]

        class Guest:
            def __init__(self, code, text):
                self.answer = types.SimpleNamespace(returncode=code, stdout='', stderr=text)

            def run(self, cmd, **_):
                return self.answer if cmd == ['/bin/bad'] else types.SimpleNamespace(returncode=0, stdout='1.0', stderr='')
        finish.start_programs(Guest(0, 'usage'), plan)
        for code, text in ((127, 'bad: error while loading shared libraries: libx.so.1: cannot open shared object file'),
                           (0, "bad: /lib/libc.so.6: version `GLIBC_9' not found (required by bad)"), (-11, '')):
            with self.assertRaises(BuildError) as e:
                finish.start_programs(Guest(code, text), plan)
            self.assertIn('part a: /bin/bad', str(e.exception))
            self.assertNotIn('/bin/good', str(e.exception))


class DriverFiles(TempRoot):
    """finish.check on a small root with a driver bundle."""
    PART = {'name': 'd', 'vendor': ['/opt/nvidia-gfx-r36/gfx-r36-*/*'], 'not_vendor': ['/opt/nvidia-gfx-r36/gfx-r36-*/MANIFEST.json']}
    TOP = '/opt/nvidia-gfx-r36/gfx-r36-0123456789ab/'

    def check(self, part=PART):
        r = self.root
        r.put('/var/lib/dpkg/status', '')
        r.put('/var/lib/dpkg/diversions', '')
        r.mkdir('/var/lib/dpkg/info')
        index = {sha256_bytes(b'n' * 100): ('p.deb', '/usr/lib/libnv.so')}
        return finish.check(r, [part], index, {'allow': [{'prefix': '/opt/nvidia-gfx-r36/'}]})[1]

    def test_changed_library_of_a_bundle_is_found(self):
        self.root.put(self.TOP + 'lib/libnv.so', b'n' * 100)
        self.root.put(self.TOP + 'MANIFEST.json', '{}')
        self.assertEqual(self.check(), [])
        self.root.put(self.TOP + 'lib/libnv.so', b'n' * 99 + b'x')
        self.assertEqual(len(self.check()), 1)
        self.assertIn(self.TOP + 'lib/libnv.so should be an unmodified NVIDIA file', self.check()[0])

    def test_pattern_without_a_file_is_an_error(self):
        self.root.put(self.TOP + 'lib/libnv.so', b'n' * 100)
        self.assertIn('MANIFEST.json', self.check()[0])
        self.root.put(self.TOP + 'MANIFEST.json', '{}')
        bad = self.check(dict(self.PART, vendor=self.PART['vendor'] + ['/opt/gone/*']))
        self.assertEqual(len(bad), 1)
        self.assertIn('/opt/gone/*', bad[0])


class DesktopGraphics(TempRoot):
    def run_step(self, without=None):
        have = {'libGLX_nvidia.so.0': 'nvidia-l4t-3d-core', 'libnvidia-glcore.so.540.4.0': 'nvidia-l4t-3d-core', 'libnvidia-tls.so.540.4.0': 'nvidia-l4t-core',
                'libnvidia-allocator.so.1': 'nvidia-l4t-gbm', 'libnvidia-egl-wayland.so.1.1.11': 'nvidia-l4t-wayland'}

        def members(deb, want):
            names = ['/usr/lib/' + n for n, p in have.items() if deb.name.startswith(p + '_') and n != without]
            return {n: (n.encode(), 0o644) for n in names if want(n)}
        tree = self.tmp / 'tree'
        gbm = tree / 'artifacts/graphics-desktop/egl-gbm/libnvidia-egl-gbm.so.1'
        gbm.parent.mkdir(parents=True, exist_ok=True)
        gbm.write_text('gbm')
        (self.tmp / 'gbm-cursor').mkdir(exist_ok=True)
        (self.tmp / 'gbm-cursor/jnr-cursor_gbm.so').write_text('c')
        b = types.SimpleNamespace(root=self.root, values={}, work=self.tmp)
        with unittest.mock.patch.multiple(steps, TREE=tree, find=lambda p, v: Path(p.replace('*', '1')), subprocess=unittest.mock.Mock()), \
                unittest.mock.patch.object(vendor, 'members', members):
            steps.desktop_graphics(b)

    def test_all_files(self):
        self.run_step()
        self.assertEqual(sorted(os.listdir(self.root.host('/opt/jnr-gnome-nv/lib'))),
                         ['libGLX_nvidia.so.0', 'libnvidia-allocator.so.1', 'libnvidia-egl-gbm.so.1', 'libnvidia-egl-wayland.so.1',
                          'libnvidia-glcore.so.540.4.0', 'libnvidia-tls.so.540.4.0'])

    def test_each_missing_file_stops_the_build(self):
        for name in ('libGLX_nvidia.so.0', 'libnvidia-glcore.so.540.4.0', 'libnvidia-tls.so.540.4.0', 'libnvidia-allocator.so.1',
                     'libnvidia-egl-wayland.so.1.1.11'):
            with self.assertRaises(BuildError, msg=name):
                self.run_step(without=name)


class BuildId(TempRoot):
    def test_content_decides(self):
        tree = self.tmp / 'tree'
        for name in build_image.OWN:
            f = tree / (name + '/image' if name.islower() else name)
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(name)
        for f, text in (('kit-1/lib/a', 'a'), ('kit-1/lib/b', 'b'), ('debs/x_1.deb', 'x'), ('debs/y_1.deb', 'y')):
            (self.tmp / f).parent.mkdir(parents=True, exist_ok=True)
            (self.tmp / f).write_text(text)
        (self.tmp / 'kit-1/lib/l').symlink_to('a')
        part = {'name': 'p', 'needs': [str(self.tmp / 'debs/*.deb')], 'copy': [{'from': str(self.tmp / 'kit-*/lib'), 'to': '/opt/kit'}]}
        values = {'edition': 'full'}

        def ident():
            return build_image.build_id([part], {}, values, tree)
        first = ident()
        self.assertRegex(first, '^[0-9a-f]{12}$')
        (self.tmp / 'kit-1').rename(self.tmp / 'kit-2')          # the time in a folder name does not count
        self.assertEqual(ident(), first)
        seen = {first}
        for f in ('kit-2/lib/a', 'debs/x_1.deb', 'debs/y_1.deb', 'tree/scripts/image'):
            (self.tmp / f).write_text('changed')
            self.assertNotIn(ident(), seen, f)
            seen.add(ident())
        (self.tmp / 'kit-2/lib/l').unlink()
        (self.tmp / 'kit-2/lib/l').symlink_to('b')
        self.assertNotIn(ident(), seen)


class OldParts(TempRoot):
    def test_changed_script_is_named(self):
        t = self.tmp
        for d in ('scripts', 'manifests'):
            (t / d).mkdir()
        (t / 'scripts/make.py').write_text('A = 1\n')
        rows = [{'name': 'make', 'run': [['python3', 'scripts/make.py']]}, {'name': 'other', 'run': [['true']]},
                {'name': 'image-check-full', 'after': ['make'], 'run': [['true']]}]
        (t / 'manifests/build-steps.json').write_text(json.dumps({'schema': 'nano-reborn-build-steps-v1', 'steps': rows}))
        self.assertIsNone(build_image.old_parts('full', t))
        rec = t / 'artifacts/build-all/make/record.json'
        rec.parent.mkdir(parents=True)
        self.assertEqual([n for n, _ in build_image.old_parts('full', t)], ['make'])
        rec.write_text(json.dumps({'state': 'done', 'inputs': {'command': [[['python3', 'scripts/make.py']], {}], 'steps': {},
                                   'files': {'scripts/make.py': sha256_bytes(b'A = 1\n')}}}))
        self.assertEqual(build_image.old_parts('full', t), [])
        (t / 'scripts/make.py').write_text('A = 2\n')
        self.assertEqual(build_image.old_parts('full', t), [('make', 'changed since: scripts/make.py')])


class HostPaths(TempRoot):
    def test_files_and_links_are_found_and_nvidia_files_are_not_read(self):
        r = self.root
        r.put('/a', b'\0/srv/x/tree/scripts\0')
        r.put('/b', '/srv/x/treehouse')
        r.put('/nv', '/srv/x/tree/')
        r.link('/l', '/srv/x/tree/z')
        rows = [(p, 'link:' + os.readlink(r.host(p)) if e.kind == 'link' else 'h' + p, 'src') for p, e in r.walk().items()]
        got = finish.host_paths(r, rows, {'h/nv': 1}, [Path('/srv/x/tree'), Path('/root')])
        self.assertEqual(got, [('/a', 'src', '/srv/x/tree'), ('/l', 'src', '/srv/x/tree')])
        self.assertEqual(finish.host_paths(r, rows, {}, [Path('/root')]), [])

    def test_umask_of_the_caller_does_not_reach_the_image(self):
        class Enough(Exception):
            pass

        def look(*a):
            seen.append(os.umask(0))
            raise Enough
        seen = []
        self.addCleanup(os.umask, os.umask(0o077))
        with unittest.mock.patch.object(build_image.parts, 'select', look), self.assertRaises(Enough):
            build_image.main(['full', str(self.tmp / 'out')])
        self.assertEqual(seen, [0o022])

    def test_release_and_allow_missing_exclude_each_other(self):
        r = subprocess.run([sys.executable, '-B', 'scripts/build-image.py', 'full', str(self.tmp / 'out'), '--release', '--allow-missing', 'x'],
                           cwd=ROOT, capture_output=True, text=True)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn('do not go together', r.stderr)


class Components(TempRoot):
    def test_paths_through_the_bundle_link(self):
        r = self.root
        r.put('/opt/nvidia-gfx-r32/gfx-r32-0123456789ab/lib/libnvv4l2.so', 'x')
        r.link('/opt/nvidia-gfx-r32/current', 'gfx-r32-0123456789ab')
        c = {'name': 'c', 'paths': ['/opt/nvidia-gfx-r32/current/lib/libnvv4l2.so', '/usr/share/x/']}
        self.assertEqual(steps.component_paths(r, c, r.snapshot()),
                         ('/opt/nvidia-gfx-r32/gfx-r32-0123456789ab/lib/libnvv4l2.so', '/usr/share/x/'))
        c['paths'][0] += 'x'
        with self.assertRaises(BuildError):
            steps.component_paths(r, c, r.snapshot())

    def test_firmware_licences(self):
        base = '/usr/share/doc/nvidia-tegra/'
        got = {base + n + '.gz': (gzip.compress(n.encode()), 0o644) for n in steps.FIRMWARE_LICENCES[1:]}
        got[base + 'LICENSE.adsp'] = (b'adsp', 0o644)
        got[base + 'LICENSE.nvdla.gz'] = (gzip.compress(b'not in the image'), 0o644)
        deb = types.SimpleNamespace(name='firmware.deb')
        with unittest.mock.patch.object(steps.vendor, 'members', lambda d, want: got):
            steps.firmware_licences(self.root, deb)
            folder = steps.DOC + '/licenses/jetson-linux-firmware/'
            self.assertEqual(self.root.read(folder + 'LICENSE.adsp'), b'adsp')
            self.assertEqual(self.root.read(folder + 'LICENSE.cypress_wifibt'), b'LICENSE.cypress_wifibt')
            self.assertFalse(self.root.exists(folder + 'LICENSE.nvdla'))
            del got[base + 'LICENSE.adsp']
            with self.assertRaises(BuildError):
                steps.firmware_licences(self.root, deb)

    def run_licences(self, components, payload=()):
        """steps.licences with a component list of its own -> the index in the image."""
        tree = self.tmp / 'tree'
        (tree / 'manifests/public-edition').mkdir(parents=True, exist_ok=True)
        (tree / 'manifests/public-edition/components.json').write_text(json.dumps({'components': components}))
        (tree / 'LICENSES').mkdir(exist_ok=True)
        for n in ('LICENSE', 'NOTICE', 'LICENSES/GPL-2.0-only.txt'):
            (tree / n).write_text(n)
        with tarfile.open(tree / 'app-1.tar.gz', 'w:gz') as tf:
            tf.add(tree / 'LICENSE', 'app-1/LICENSE')
        self.root.put('/var/lib/dpkg/status', '')
        self.root.put('/usr/bin/x', 'x')
        b = types.SimpleNamespace(root=self.root, edition='full', payload=list(payload))
        with unittest.mock.patch.object(steps, 'TREE', tree):
            steps.licences(b)
        return json.loads(self.root.read(steps.DOC + '/licenses/index.json'))

    def test_component_that_is_only_in_the_payload(self):
        app = {'name': 'app', 'status': 'ship', 'licence': 'MIT', 'paths': ['/usr/local/bin/app'], 'licence_text': 'archive:app-1.tar.gz#app-1/LICENSE'}
        self.assertEqual(self.run_licences([app]), {})
        text = steps.DOC + '/licenses/app/app-1-LICENSE'
        self.assertEqual(self.run_licences([app], ['/usr/local/bin/app']), {'app': {'licence': 'MIT', 'texts': [text]}})
        self.assertTrue(self.root.is_file(text))
        app['licence_text'] = 'payload:/opt/app/COPYING'
        self.assertIn('app', self.run_licences([app], ['/usr/local/bin/app', '/opt/app/COPYING']))

    def test_component_without_a_text_stops_the_build(self):
        for ref in (None, [], 'payload:/opt/app/COPYING', 'image:/opt/app/COPYING', 'header:/opt/app/x.py', 'sdk-licences:unknown'):
            app = {'name': 'app', 'status': 'ship', 'licence': 'MIT', 'paths': ['/usr/bin/x'], 'licence_text': ref}
            with self.assertRaises(BuildError, msg=ref):
                self.run_licences([app])

    def test_source_archive(self):
        tree = self.tmp / 'tree'
        src = tree / 'artifacts/public-edition/sources'
        src.mkdir(parents=True)
        (src / 'SOURCES.json').write_text('{}')
        (src / 'SHA256SUMS').write_text('sums')
        (src / 'SOURCE.txt').write_text('see <SOURCE-URL>')
        self.root.put('/var/lib/dpkg/status', 'Package: libacl1\nStatus: install ok installed\nSource: acl (2.3.2-1build1)\n'
                      'Version: 2.3.2-1build1.1\nMaintainer: Ubuntu Developers <x@lists.ubuntu.com>\n')
        b = types.SimpleNamespace(root=self.root, edition='full')
        with unittest.mock.patch.object(steps, 'TREE', tree):
            with self.assertRaises(BuildError):
                steps.source_archive(b)
            (src / 'SOURCE.txt').write_text('SHA256SUMS has <SOURCE-SHA256>')
            steps.source_archive(b)
        self.assertEqual(self.root.read(steps.DOC + '/SOURCE').decode(), 'SHA256SUMS has ' + sha256_bytes(b'sums'))
        self.assertIn('acl\t2.3.2-1build1', self.root.read(steps.DOC + '/UBUNTU-SOURCES.tsv').decode())

    def test_two_texts_with_one_name(self):
        tree = self.tmp / 'tree/third_party/sources/lib-1'
        for n in ('LICENSE', 'a/b/LICENSE'):
            (tree / n).parent.mkdir(parents=True, exist_ok=True)
            (tree / n).write_text(n)
        app = {'name': 'app', 'status': 'ship', 'licence': 'MIT', 'paths': ['/usr/bin/x'],
               'licence_text': ['archive:lib-1#LICENSE', 'archive:lib-1#a/b/LICENSE']}
        rows = self.run_licences([app])['app']['texts']
        self.assertEqual([self.root.read(p) for p in rows], [b'LICENSE', b'a/b/LICENSE'])

    def test_notices_in_source_files(self):
        grant = '/*\n * Copyright (c) 2020 %s\n *\n * Permission is hereby granted, free of charge, to any person\n */\n'
        tree = self.tmp / 'tree'
        tree.mkdir()
        with tarfile.open(tree / 'lib-1.tar.gz', 'w:gz') as tf:
            for n, data in (('src/a.c', '/* ours */\nint a;\n' + grant % 'A'), ('src/b.h', grant % 'A'), ('src/tests/t.c', grant % 'T'),
                            ('src/c.cpp', '// Redistribution and use in source\n// and binary forms\nint c;\n'), ('other/o.c', grant % 'O')):
                (self.tmp / 'f').write_text(data)
                tf.add(self.tmp / 'f', 'lib-1/' + n)
        with unittest.mock.patch.object(steps, 'TREE', tree):
            text = steps.source_notices('lib-1.tar.gz', ('lib-1/src/',)).decode()
            for name, prefix in (('lib-1.tar.gz', 'lib-1/none/'), ('lib-2.tar.gz', '')):
                with self.assertRaises(BuildError):
                    steps.source_notices(name, (prefix,))
        self.assertIn('Files: lib-1/src/a.c\n       lib-1/src/b.h\n', text)
        self.assertEqual(text.count('Copyright (c) 2020 A'), 1)
        self.assertIn('// and binary forms', text)
        for gone in ('2020 T', '2020 O', 'ours', 'int '):
            self.assertNotIn(gone, text)

    def test_python_package_without_a_text_stops_the_build(self):
        site = '/usr/local/lib/python3.12/dist-packages/'
        b = types.SimpleNamespace(root=self.root)
        good = {site + 'a_b-1.dist-info/licenses/LICENSE', site + 'a_b-1.dist-info/METADATA', site + 'c-2.dist-info/COPYING',
                '/usr/lib/python3/dist-packages/ubuntu-1.dist-info/METADATA'}
        got = steps.python_licences(b, {}, (), good)
        self.assertEqual({v['name'] for v in got.values()}, {'a-b', 'c'})
        bad = good | {site + 'My_Pkg-1.dist-info/METADATA'}
        for have, payload in ((bad, ()), ((), bad)):
            with self.assertRaisesRegex(BuildError, 'My_Pkg-1.dist-info'):
                steps.python_licences(b, {}, have, payload)
        self.root.put('/usr/share/common-licenses/Apache-2.0', 'x')
        row = {'my-pkg': {'licence_text': 'image:/usr/share/common-licenses/Apache-2.0'}}
        self.assertEqual(steps.python_licences(b, row, (), bad)[site + 'My_Pkg-1.dist-info']['texts'], ['/usr/share/common-licenses/Apache-2.0'])
        with self.assertRaises(BuildError):
            steps.python_licences(b, {'my-pkg': {'licence_text': 'payload:/gone'}}, (), bad)


class NvidiaTexts(TempRoot):
    def run_step(self, firmware):
        tree = self.tmp / 'tree'
        texts_ = tree / 'artifacts/public-edition/licence-texts'
        texts_.mkdir(parents=True, exist_ok=True)
        (tree / 'manifests/public-edition').mkdir(parents=True, exist_ok=True)
        rows = []
        for ident in steps.NVIDIA_TEXTS:
            (texts_ / (ident + '.txt')).write_text('text of ' + ident)
            rows.append({'id': ident, 'pre': {'sha256': sha256_bytes(b'text of ' + ident.encode())}})
        (tree / 'manifests/public-edition/sdk-licences.json').write_text(json.dumps({'licences': rows}))
        # as in NVIDIA's package: the short text is plain, the others are compressed
        got = {'/usr/share/doc/nvidia-tegra/' + (n if n == 'LICENSE.adsp' else n + '.gz'):
               (n.encode() if n == 'LICENSE.adsp' else gzip.compress(n.encode()), 0o644) for n in firmware}
        with unittest.mock.patch.object(steps, 'TREE', tree), \
                unittest.mock.patch.object(vendor, 'driver_package', return_value=Path('p.deb')), \
                unittest.mock.patch.object(vendor, 'members', return_value=got), \
                unittest.mock.patch.object(vendor, 'driver_texts', side_effect=lambda names: {n: n.encode() for n in names}):
            steps.nvidia_licences(types.SimpleNamespace(root=self.root))

    def test_notices_of_others_are_beside_the_licence(self):
        self.run_step(steps.FIRMWARE_NOTICES)
        r32, r36 = (steps.DOC + '/licenses/jetson-linux-%s/' % k for k in ('r32', 'r36'))
        for n in ('LICENSE.txt', 'LICENSE.adsp', 'LICENSE.cypress_wifibt', 'LICENSE.realtek_8822ce_wifibt', 'LICENSE.nvdla',
                  'LICENSE.libnvscf', 'LICENSE.libtegrav4l2'):
            self.assertTrue(self.root.is_file(r32 + n), n)
            if n != 'LICENSE.txt':
                self.assertEqual(self.root.read(r32 + n), n.encode())
        for n in ('LICENSE.txt', 'LICENSE.nvdla', 'LICENSE.libtegrav4l2'):
            self.assertTrue(self.root.is_file(r36 + n), n)

    def test_missing_notice_stops_the_build(self):
        with self.assertRaisesRegex(BuildError, 'LICENSE.adsp'):
            self.run_step([n for n in steps.FIRMWARE_NOTICES if n != 'LICENSE.adsp'])

    def test_texts_that_the_driver_package_carries_itself(self):
        (self.tmp / 'downloads').mkdir()
        with tarfile.open(self.tmp / vendor.DRIVER, 'w:bz2') as tf:
            for n in ('LICENSE', 'LICENSE.libnvscf'):
                (self.tmp / n).write_text(n)
                tf.add(self.tmp / n, vendor.DRIVER_TEXTS + n)
        with unittest.mock.patch.object(vendor, 'TREE', self.tmp), unittest.mock.patch.object(vendor, 'CACHE', self.tmp / 'cache'):
            for _ in range(2):
                self.assertEqual(vendor.driver_texts(['LICENSE.libnvscf']), {'LICENSE.libnvscf': b'LICENSE.libnvscf'})
            with self.assertRaises(BuildError):
                vendor.driver_texts(['LICENSE.gone'])

    def test_the_cuda_runtime_inside_programs_has_its_licence(self):
        rows = {c['name']: c for c in json.loads((ROOT / 'manifests/public-edition/components.json').read_text())['components']}
        c = rows['cuda-static-runtime']
        self.assertEqual((c['status'], c['licence_text']), ('ship', 'sdk-licences:cuda'))
        self.assertIn(steps.DOC + '/licenses/%s/LICENSE.txt' % c['name'], steps.NVIDIA_TEXTS['cuda'])
        step = next(p for p in json.loads((ROOT / 'manifests/image-parts.json').read_text())['parts'] if p['name'] == 'nvidia-licences')
        self.assertEqual({Path(n).stem for n in step['needs'] if '/licence-texts/' in n}, set(steps.NVIDIA_TEXTS))
        self.assertIn(vendor.DRIVER, step['needs'])


class Compare(TempRoot):
    def test_states(self):
        a, b = self.root, Root(self.tmp / 'ref')
        for r in (a, b):
            r.put('/usr/same', '1')
            r.put('/etc/x', 'a' if r is a else 'b')
        a.put('/opt/nvidia-gfx-r36/gfx-r36-0123456789ab/lib/l', '1')
        b.put('/opt/nvidia-gfx-r36/gfx-r36-ba9876543210/lib/l', '1')
        a.put('/extra', '')
        b.link('/gone', 'x')
        rows = {p: s for p, s, _ in compare.compare(compare.scan(a.path), compare.scan(b.path))}
        self.assertEqual(rows['/usr/same'], 'same')
        self.assertEqual(rows['/etc/x'], 'different')
        self.assertEqual(rows['/extra'], 'extra')
        self.assertEqual(rows['/gone'], 'missing')
        self.assertEqual(rows['/opt/nvidia-gfx-r36/gfx-r36-ID/lib/l'], 'same')

    def test_groups(self):
        self.assertEqual(compare.group_of('/boot/x'), 'kernel')
        self.assertEqual(compare.group_of('/usr/lib/python3/a.pyc'), 'python-compiled')
        self.assertEqual(compare.group_of('/x', {'/x': 'mine'}), 'mine')

    def test_capabilities(self):
        v2 = struct.pack('<5I', 0x02000001, 1 << 13, 0, 0, 0)
        v3 = struct.pack('<6I', 0x03000001, 1 << 13, 0, 0, 0, 1000)
        self.assertEqual(compare.capabilities(v2), compare.capabilities(v3))
        self.assertNotEqual(compare.capabilities(v2), compare.capabilities(struct.pack('<5I', 0x02000000, 1 << 13, 0, 0, 0)))
        r = self.root
        r.put('/usr/bin/ping', 'p')
        attrs = {'a': v2, 'b': v3, 'c': b''}

        def scan(which):
            real = compare.attribute
            with unittest.mock.patch.object(compare, 'attribute', lambda h, n: attrs[which] if n == compare.CAPS and h.endswith('ping') else real(h, n)):
                return compare.scan(r.path)
        same = {p: s for p, s, _ in compare.compare(scan('a'), scan('b'))}
        self.assertEqual(same['/usr/bin/ping'], 'same')
        gone = {p: (s, why) for p, s, why in compare.compare(scan('a'), scan('c'))}
        self.assertEqual(gone['/usr/bin/ping'][0], 'different')
        self.assertIn('permitted 2000', gone['/usr/bin/ping'][1])


class SourceChecks(unittest.TestCase):
    def test_placed_lists_what_place_copies(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            for n in ('src/a', 'src/sub/b', 'src/sub/c.md', 'src/__pycache__/x.pyc', 'one'):
                (d / n).parent.mkdir(parents=True, exist_ok=True)
                (d / n).write_text(n)
            part = {'name': 't', 'copy': [{'from': str(d / 'src'), 'to': '/opt/x/', 'skip': ['*.md']}],
                    'files': [{'from': str(d / 'one'), 'to': '/etc/one'},
                              {'from': str(d / 'one'), 'to': '/etc/full', 'editions': ['full']}]}
            got = {to for to, _ in parts.placed(part, {'edition': 'modern'})}
            self.assertEqual(got, {'/opt/x/a', '/opt/x/sub/b', '/etc/one'})
            r = Root(d / 'root')
            parts.place(r, part, {'edition': 'modern'})
            self.assertEqual(got, {p for p, e in r.walk().items() if e.kind == 'file'})

    def test_recorded_compile_calls(self):
        from image import compile_python
        with tempfile.TemporaryDirectory() as d:
            tool = Path(d) / 'tool'
            tool.write_text('import sys\ndef main():\n    c = py_compile(None, 0, 1)\n    next(c)\n'
                            '    for a in sys.argv[1:]:\n        c.send(a)\n')
            argv = sys.argv
            try:
                self.assertEqual(compile_python.chosen(str(tool), ['b\ta\t\n', 'a\t\n']), ['a', 'b'])
            finally:
                sys.argv = argv
            self.assertEqual([p.name for p in Path(d).iterdir()], ['tool'])

    def test_compile_python_files(self):
        import marshal
        from image import compile_python
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            r = Root(d / 'root')
            r.put('/usr/bin/python3.12', b'')
            r.put('/usr/lib/python3/a.py', b"A = {'x', 'y'}\nB = 1 in {1, 2, 'z'}\n", 0o644)
            r.put('/usr/lib/python3/bad.py', b'print "2"\n')
            r.put('/usr/share/real.py', b'C = 1\n')
            r.link('/usr/lib/python3/linked.py', '/usr/share/real.py')     # must not lead out of the root
            names = ['/usr/lib/python3/%s.py' % n for n in ('a', 'bad', 'linked', 'a')]
            bad = compile_python.compile_all(r, names, d)
            self.assertEqual([b.split(':')[0] for b in bad], ['/usr/lib/python3/bad.py'])
            cache = r.host('/usr/lib/python3/__pycache__')
            self.assertEqual(sorted(p.name for p in cache.iterdir()), ['a.cpython-312.pyc', 'linked.cpython-312.pyc'])
            data = (cache / 'a.cpython-312.pyc').read_bytes()
            self.assertEqual(data[4:8], bytes(4))                          # checked by time, not by hash
            self.assertEqual(int.from_bytes(data[8:12], 'little'), int(r.host('/usr/lib/python3/a.py').stat().st_mtime))
            self.assertEqual(marshal.loads(data[16:]).co_filename, '/usr/lib/python3/a.py')


if __name__ == '__main__':
    unittest.main()
