# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Nano Reborn contributors
"""source_archive.py: licence scan, open subsets of vendor archives, deterministic tars, kernel chain walk, patch pool,
dpkg status classification, module closure. Synthetic inputs only."""
import hashlib
import io
import json
import os
import subprocess
import sys
import tarfile
import tempfile
import unittest
import unittest.mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts/public_edition'))
import source_archive as sa  # noqa: E402
import kernel_sources as ks  # noqa: E402

# assembled at run time so this file itself never carries a marker on one line
NV_SPDX = b'/*\n * SPDX-License-Identifier: ' + b'LicenseRef-' + b'NvidiaProprietary\n */\nint x;\n'
NV_NOTICE = (b'# Copyright (c) 2019, NVIDIA CORPORATION.  All rights reserved.\n#\n# NVIDIA CORPORATION and its\n'
             b'# licensors ' + b'retain all intellectual property and proprietary rights\n')
OPEN_C = b'/* SPDX-License-Identifier: LGPL-2.1-or-later */\nint y;\n'


def sha(b):
    return hashlib.sha256(b).hexdigest()


def tar_bytes(files, mode='w:bz2', links=()):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode=mode) as tf:
        for name, data in files.items():
            ti = tarfile.TarInfo(name)
            ti.size = len(data)
            tf.addfile(ti, io.BytesIO(data))
        for name, target in links:
            ti = tarfile.TarInfo(name)
            ti.type = tarfile.SYMTYPE
            ti.linkname = target
            tf.addfile(ti)
    return buf.getvalue()


class LicenceMarkers(unittest.TestCase):
    def test_hits(self):
        self.assertEqual(sa.licence_hit(NV_SPDX), 'spdx-licenceref-nv')
        self.assertEqual(sa.licence_hit(NV_NOTICE), 'nv-licensors-notice')
        self.assertEqual(sa.licence_hit(b'/*\n * NVIDIA Proprietary\n */\n'), 'nv-prop-header-line')

    def test_no_false_hits(self):
        for text in (OPEN_C, b'case VK_DRIVER_ID_NVIDIA_PROPRIETARY: return 1;\n',
                     b'    /* NOTE: buffers for nvidia proprietary plugins */\n',
                     b'libnvmpi needs NvBufSurface.cpp, which is LicenseRef-NvidiaProprietary\n'):
            self.assertIsNone(sa.licence_hit(text), text)

    def test_report_codes_do_not_match(self):
        codes = json.dumps([name for name, _ in sa.LICENCE_MARKERS]).encode()
        self.assertIsNone(sa.licence_hit(codes))

    def test_documents_are_clean(self):
        for text in (sa.README_TEXT.format(components='  x  y', nvidia_where='  w'), sa.SOURCE_TEXT):
            self.assertIsNone(sa.licence_hit(text.encode()))
            self.assertNotIn('@', text)

    def test_left_out_notes(self):
        def up(*names):
            return {'file': 'f', 'derived_from': {'left_out_nvidia_licence': [{'path': n} for n in names]}}
        self.assertEqual(sa.left_out_notes(up()), [])
        text = ' '.join(sa.left_out_notes(up('a/Makefile', 'a/x.c', 'nvbufsurface.h'), avoided=['x.c'], how='our patch does it.',
                                          reads=['nvbufsurface.h', 'cuda.h']))
        for part in ('a/Makefile, a/x.c, nvbufsurface.h', "NVIDIA's build uses x.c; ours does not: our patch does it.",
                     'No step of our build uses the other left-out files.', 'not in this archive: cuda.h, nvbufsurface.h.'):
            self.assertIn(part, text)
        with self.assertRaises(SystemExit):      # a note must not name a file that is not left out
            sa.left_out_notes(up('a/Makefile'), avoided=['x.c'])

    def test_lgpl_targets_name_files_of_the_tree(self):
        for name, t in sa.lgpl.TARGETS.items():
            self.assertIn((t['release'], t['member']), sa.lgpl.MEMBERS, name)
            for _, p in t.get('patches', []):
                self.assertIsNone(sa.licence_hit((ROOT / p).read_bytes()), p)

    def test_lgpl_builds_come_before_bundles_and_kit(self):
        s = (ROOT / 'scripts/public_edition/build_nvidia_lgpl.py').read_text()
        self.assertNotRegex(s, r"sdk_build|inputs\.nveglglessink|stage-cuda129|bundle-(h9|g5)")
        for name, t in sa.lgpl.TARGETS.items():
            self.assertLessEqual(set(t.get('headers', [])), set(sa.lgpl.HEADER_FROM), name)
        text = (ROOT / 'docs/BUILD.md').read_text()
        steps = ['fetch-ubuntu-index.py\n', 'nvidia_gfx_bundle.py fetch', 'stage modern', 'build_nvidia_lgpl.py artifacts',
                 'nvidia-gfx-r36-bundle.py build', 'nvidia-full-gfx-r32-bundle.py build', 'nano-reborn-sdk-kit.py build\n',
                 'bash examples/multimedia_gaps2/d05_build', 'bash examples/multimedia_gaps2/d03/']
        at = [text.index(x) for x in steps]
        self.assertEqual(at, sorted(at))

    def test_licence_names_follow_the_file_headers(self):
        self.assertEqual(sa.lgpl.TARGETS['libgstnvegl']['licence'], 'LGPL-2.0-only (file headers)')
        self.assertTrue(sa.lgpl.TARGETS['libnvv4lconvert-r32']['licence'].startswith('LGPL-2.1-only;'))
        comps = {c['name']: c for c in json.loads((ROOT / 'manifests/public-edition/components.json').read_text())['components']}
        self.assertEqual(comps['nveglglessink']['licence'], 'MIT')
        self.assertTrue((ROOT / comps['nveglglessink']['licence_text'].removeprefix('repo:')).is_file())
        self.assertEqual(len(comps['nveglglessink']['paths']), 3)
        self.assertFalse([p for p in comps['lgpl-media-libraries']['paths'] if 'nveglglessink' in p or 'videosinks' in p])
        self.assertEqual(comps['nv3dsink']['paths'], ['/opt/nano-reborn/sdk-kit/r36/gst/libgstnvvideosinks.so'])
        self.assertTrue(comps['nv3dsink']['licence'].startswith('LGPL-2.1-only'))
        # the names of the driver bundle folders change with their contents
        self.assertFalse([p for c in comps.values() for p in c['paths'] if '/gfx-r' in p.replace('/nvidia-gfx-r', '/')])
        self.assertEqual(len([p for p in comps['lgpl-media-libraries']['paths'] if '/current/' in p]), 6)

    def test_stated_licences_of_patches_and_project_files(self):
        notice, third = (ROOT / 'NOTICE').read_text(), (ROOT / 'THIRD_PARTY.md').read_text()
        row = [x for x in third.splitlines() if x.startswith('| `tests/qemu-models/*.patch`')][0]
        patched = {x[6:].split()[0] for p in (ROOT / 'tests/qemu-models').glob('*.patch')
                   for x in p.read_text().splitlines() if x.startswith('+++ b/')}
        self.assertEqual(patched, {'hw/usb/hcd-xhci.c'})        # LGPL-2.1-or-later in QEMU 8.2.2
        self.assertTrue(row.endswith('| LGPL-2.1-or-later |'), row)
        self.assertIn('tests/qemu-models/ is LGPL-2.1-or-later', notice)
        for path in ('scripts/public_edition/patches/', 'examples/nano_reborn_sdk/vpi2/', 'gst-nv3dsink'):
            self.assertIn(path, notice)                         # not MIT, so the last line of the list must not cover them
        for path in ('examples/nano_reborn_sdk/src/ffmpeg/patches/', 'examples/nano_reborn_sdk/src/ffmpeg/jnrhwenc.c',
                     'examples/graphics_desktop/egl_gbm/', 'examples/graphics_desktop/gbm_cursor/include/'):
            self.assertIn('| `' + path, third)
        head = (ROOT / 'examples/nano_reborn_sdk/src/ffmpeg/jnrhwenc.c').read_text().splitlines()[0]
        self.assertIn('SPDX-License-Identifier: LGPL-2.1-or-later', head)

    def test_published_tree_has_no_link(self):
        """The links of a build computer (artifacts, cache, ...) name folders of that computer: git archive leaves them out."""
        r = subprocess.run(['git', '-C', str(ROOT), 'ls-files', '-s', '-z'], capture_output=True)
        if r.returncode:
            self.skipTest('no git checkout')
        links = [x.split(b'\t', 1)[1].decode() for x in r.stdout.split(b'\0') if x.startswith(b'120000 ')]
        for n in {'.local', 'artifacts', 'cache', 'downloads', 'output', 'third_party', *links}:
            a = subprocess.run(['git', '-C', str(ROOT), 'check-attr', 'export-ignore', '--', n], capture_output=True, text=True).stdout
            self.assertTrue(a.endswith(': set\n'), a)

    def test_adapted_first_boot_files_keep_their_notices(self):
        d = ROOT / 'examples/oem_config'
        for n, spdx in (('jnr-oem-config.target', 'GPL-2.0-only'), ('jnr-oem-config.service', 'GPL-2.0-only'),
                        ('jnr-oem-config-firstboot', 'GPL-2.0-only'), ('jnr-oem-config-console', 'GPL-2.0-only'),
                        ('jnr-oem-config-dispatch', 'BSD-3-Clause'), ('jnr-oem-config-post', 'BSD-3-Clause'),
                        ('jnr-oem-config.conf', 'BSD-3-Clause'), ('jnrlicense.py', 'BSD-3-Clause')):
            text = (d / n).read_text()
            self.assertRegex(text, r'Copyright \(c\) 2019(-20\d\d)? NVIDIA CORPORATION & AFFILIATES', n)
            self.assertIn('SPDX-License-Identifier: ' + spdx, text, n)
            self.assertIn(n, (d / 'NOTICE').read_text().replace('/etc/nano-reborn/oem-config.conf', 'jnr-oem-config.conf'), n)

    def test_licence_texts_of_mit_and_bsd_code_in_project_builds(self):
        comps = {c['name']: c for c in json.loads((ROOT / 'manifests/public-edition/components.json').read_text())['components']}
        self.assertEqual(comps['egl-gbm']['paths'], ['/opt/jnr-gnome-nv/lib/libnvidia-egl-gbm.so.1'])
        self.assertTrue(comps['egl-gbm']['licence_text'].endswith('#egl-gbm-1.1.0/COPYING'))
        text = 'repo:examples/nano_reborn_sdk/LICENSE.multimedia-api'
        self.assertEqual(comps['multimedia-api-programs']['licence_text'], text)
        self.assertIn(text, comps['ffmpeg-kit']['licence_text'])        # libnvmpi compiles classes of the Multimedia API
        self.assertIn('Redistributions in binary form must reproduce', (ROOT / text.removeprefix('repo:')).read_text())
        self.assertIn('Copyright (c) 2016, NVIDIA', (ROOT / 'examples/public_camera_app/LICENSE').read_text())
        self.assertIn('Copyright (c) 2024, NVIDIA',
                      (ROOT / 'examples/nano_reborn_sdk/vpi2/LICENSES/VPI-Python-bindings.txt').read_text())

    def test_parts_by_others_in_opencv_onnxruntime_ffmpeg_and_numpy(self):
        comps = {c['name']: c for c in json.loads((ROOT / 'manifests/public-edition/components.json').read_text())['components']}
        for name in ('opencv-4.14', 'opencv-5.1'):              # both builds have NVIDIA's carotene (BSD-3-Clause, only in file headers)
            self.assertTrue([t for t in comps[name]['licence_text'] if t.startswith('notices:') and '/hal/carotene/' in t], name)
        for name in ('onnxruntime-1.20.1', 'onnxruntime-1.31.1'):
            self.assertIn('repo:LICENSES/onnxruntime-parts.txt', comps[name]['licence_text'])
        text = (ROOT / 'LICENSES/onnxruntime-parts.txt').read_text()
        for word in ('cudnn-frontend 1.7.0', 'cudnn-frontend 1.27.0', 'Yibo Cai', 'ONNX is licensed under'):
            self.assertIn(word, text)
        notice = (ROOT / 'NOTICE').read_text()
        self.assertIn('FFmpeg is based in part on the work of the Independent JPEG Group', notice)
        self.assertIn(comps['numpy-libgfortran']['source'], notice)     # corresponding source of a GPL library

    def test_kernel_drivers_and_firmware_have_their_own_texts(self):
        comps = {c['name']: c for c in json.loads((ROOT / 'manifests/public-edition/components.json').read_text())['components']}
        text = (ROOT / 'kernel/LICENSE.nvgpu').read_text()
        self.assertIn('Permission is hereby granted', text)
        self.assertIn('NVIDIA CORPORATION', text)
        self.assertEqual(comps['nvidia-nvgpu-nvmap']['licence_text'], ['repo:kernel/LICENSE.nvgpu', 'repo:LICENSES/GPL-2.0-only.txt'])
        self.assertTrue(all(p.endswith('/updates/nvgpu.ko') for p in comps['nvidia-nvgpu-nvmap']['paths']))
        steps = (ROOT / 'scripts/image/steps.py').read_text()
        names = [x.rsplit('/', 1)[1] for x in comps['jetson-linux-firmware']['licence_text'] if 'jetson-linux-firmware' in x]
        self.assertEqual(len(names), 3)
        for n in names:
            self.assertIn("'%s'" % n, steps)
        readme = (ROOT / 'kernel/README.md').read_text()
        for d in (ROOT / 'kernel/patches').iterdir():
            self.assertIn(d.name, readme.split('## Origin and licences')[1])

    def test_same_licence_of_mr97310a_everywhere(self):
        """NVIDIA's copy is LGPL-2.0-only in R32.7.6 and LGPL-2.0-or-later in R36.4.4."""
        comps = {c['name']: c for c in json.loads((ROOT / 'manifests/public-edition/components.json').read_text())['components']}
        self.assertIn('mr97310a.c is LGPL-2.0-only (R32) or LGPL-2.0-or-later (R36)', comps['lgpl-media-libraries']['licence'])
        self.assertIn('mr97310a.c LGPL-2.0-only', sa.lgpl.TARGETS['libnvv4lconvert-r32']['licence'])
        self.assertIn('mr97310a.c is LGPL-2.0-only', (ROOT / 'NOTICE').read_text())

    def test_the_math_header_is_described_as_the_projects_own(self):
        text = (ROOT / 'examples/nvidia_full_build/cuda-glibc-shim/bits/math-vector.h').read_text()
        self.assertNotIn('Free Software Foundation', text)
        comps = {c['name']: c for c in json.loads((ROOT / 'manifests/public-edition/components.json').read_text())['components']}
        self.assertEqual(comps['glibc-math-shim']['licence'], 'MIT')
        b = self.recorder()
        b.repo = ks.Repo(ROOT)
        b.small_components()
        rec = {c['id']: c for c in b.components}['glibc-math-vector-shim']
        self.assertEqual((rec['licence'], rec['upstream']), ('MIT', []))
        self.assertEqual(b.uncertain, [])

    def test_pipewire_comes_with_its_build_script(self):
        with tempfile.TemporaryDirectory() as d:
            dsc = 'pipewire_%s.dsc' % sa.PIPEWIRE[1]
            (Path(d) / 'downloads/pipewire').mkdir(parents=True)
            (Path(d) / 'downloads/pipewire' / dsc).write_text('Format: 3.0 (quilt)\n')
            b = self.recorder()
            b.repo = ks.Repo(d)
            with unittest.mock.patch.object(sa.media_inputs, 'fetch'):
                b.pipewire()
        self.assertIn('scripts/build-pipewire.py', b.components[0].get('build_scripts', []))

    @staticmethod
    def recorder():
        """A Builder that records its components and writes no file."""
        b = sa.Builder.__new__(sa.Builder)
        b.components, b.uncertain, b.not_included, b.statuses = [], [], [], {}
        b.say = lambda *a: None
        b.t = unittest.mock.Mock()
        b.t.place.side_effect = lambda *a, **k: {}
        b.put_repo_file = lambda comp, name, rel: rel
        return b

    def test_nvmap_is_unpacked_before_the_kernel_series(self):
        t = sa.README_TEXT
        self.assertLess(t.index('nvmap-staged.tar.xz'), t.index('linux/series-v116.9'))

    def test_source_text_placeholders(self):
        self.assertNotIn('<SOURCE-URL>', sa.SOURCE_TEXT)         # nothing filled it in
        self.assertIn('<SOURCE-SHA256>', sa.SOURCE_TEXT)
        self.assertIn('SOURCES.json', sa.SOURCE_TEXT)
        for text in (sa.SOURCE_TEXT, sa.README_TEXT):
            self.assertIn('nano-reborn-ubuntu-sources-*', text)
            self.assertNotIn('apt-get source', text)             # the archive deletes replaced versions
        self.assertIn('was changed for Nano\nReborn in 2026', sa.README_TEXT)     # GPL-2.0 section 2a
        low = sa.SOURCE_TEXT.lower()
        self.assertNotIn('three years', low)
        self.assertNotIn('written offer', low)


class OpenSubset(unittest.TestCase):
    def test_split(self):
        nested = tar_bytes({'h/x.h': NV_SPDX})
        nested_ok = tar_bytes({'h/y.h': OPEN_C})
        member = tar_bytes({'src/a.c': OPEN_C, 'src/Makefile': NV_NOTICE, 'src/3rd.tbz2': nested,
                            'src/ok.tbz2': nested_ok, 'other/b.c': OPEN_C}, links=[('src/l.c', 'a.c')])
        rows, removed = sa.open_subset(member)
        names = sorted(r['name'] for r in rows)
        self.assertEqual(names, ['other/b.c', 'src/a.c', 'src/l.c', 'src/ok.tbz2'])
        self.assertEqual([r['path'] for r in removed], ['src/3rd.tbz2', 'src/Makefile'])
        self.assertEqual(removed[1]['sha256'], sha(NV_NOTICE))
        rows, removed = sa.open_subset(member, prefixes=['src/'])
        self.assertEqual(sorted(r['name'] for r in rows), ['src/a.c', 'src/l.c', 'src/ok.tbz2'])

    def test_sha1_table(self):
        t = sa.sha1_table(b'0123abcd *gstegl_src.tbz2\nbeef *kernel_src.tbz2\n')
        self.assertEqual(t, {'gstegl_src.tbz2': '0123abcd', 'kernel_src.tbz2': 'beef'})


class DeterministicTar(unittest.TestCase):
    def test_same_bytes_any_order(self):
        e = [{'name': 'b/z.c', 'data': b'z'}, {'name': 'a.c', 'data': b'a', 'mode': 0o755},
             {'name': 'b/l', 'data': None, 'link': 'z.c'}]
        with tempfile.TemporaryDirectory() as td:
            p1 = ks.write_tar_xz(Path(td) / '1.tar.xz', e)
            p2 = ks.write_tar_xz(Path(td) / '2.tar.xz', list(reversed(e)))
            self.assertEqual(p1.read_bytes(), p2.read_bytes())
            self.assertEqual(int(p1.stat().st_mtime), ks.SOURCE_DATE_EPOCH)
            with tarfile.open(p1) as tf:
                ms = tf.getmembers()
            self.assertEqual([m.name for m in ms], ['a.c', 'b/l', 'b/z.c'])
            self.assertTrue(all(m.mtime == ks.SOURCE_DATE_EPOCH and m.uid == 0 and m.uname == '' for m in ms))
            self.assertEqual(ms[0].mode, 0o755)

    def test_duplicate_member_refused(self):
        with tempfile.TemporaryDirectory() as td, self.assertRaises(SystemExit):
            ks.write_tar_xz(Path(td) / 'd.tar.xz', [{'name': 'a', 'data': b''}, {'name': 'a', 'data': b'x'}])


class TreeChecks(unittest.TestCase):
    def test_licence_check_recurses(self):
        with tempfile.TemporaryDirectory() as td:
            out = Path(td)
            (out / 'c').mkdir()
            (out / 'c/a.c').write_bytes(OPEN_C)
            inner = tar_bytes({'x/Makefile': NV_NOTICE})
            (out / 'c/up.tar.gz').write_bytes(tar_bytes({'pkg/inner.tbz2': inner, 'pkg/a.c': OPEN_C}, mode='w:gz'))
            hits = sa.licence_check(out)
            self.assertEqual(hits, [{'file': 'c/up.tar.gz!pkg/inner.tbz2!x/Makefile', 'marker': 'nv-licensors-notice'}])
            (out / 'c/up.tar.gz').unlink()
            self.assertEqual(sa.licence_check(out), [])

    def test_place_and_sums(self):
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            src = td / 'up.tar.xz'
            src.write_bytes(b'upstream')
            t = sa.Tree(td / 'out')
            with self.assertRaises(SystemExit):
                t.place('c/up.tar.xz', src, sha(b'other'))
            rec = t.place('c/up.tar.xz', src, sha(b'upstream'))
            self.assertEqual(rec['sha256'], sha(b'upstream'))
            t.write('c/series', 'patches/a.patch\n', project=True)
            with self.assertRaises(SystemExit):
                t.write('c/series', 'again')
            b = sa.Builder.__new__(sa.Builder)
            b.t = t
            b.checksums()
            self.assertEqual(sa.verify_sums(td / 'out'), [])
            (td / 'out/c/series').write_text('changed\n')
            self.assertEqual(sa.verify_sums(td / 'out'), ['c/series'])

    def test_privacy_check(self):
        allow = sa.Allow({'dev@kernel.org'})
        with tempfile.TemporaryDirectory() as td:
            out = Path(td)
            (out / 'p.patch').write_bytes(b'From: A <someone@gm' b'ail.com>\n+x = "/home/someone/x"\n')
            (out / 'q.patch').write_bytes(b'Signed-off-by: K <dev@kernel.org>\n+getty@tty1.service\n')
            (out / 'up.tar.gz').write_bytes(tar_bytes({'a': b'x@gm' b'ail.com'}, mode='w:gz'))
            (out / 'mine.tar.gz').write_bytes(tar_bytes({'b': b'C:\\Users\\someone\\x'}, mode='w:gz'))
            rows = sa.privacy_check(out, {'up.tar.gz'}, allow)
            self.assertEqual(rows, [{'file': 'mine.tar.gz!b', 'personal_emails': 0, 'host_paths': 1},
                                    {'file': 'p.patch', 'personal_emails': 1, 'host_paths': 1}])


PATCH = (b'From: Some One <some.one@gm' b'ail.com>\n'
         b'Date: Mon, 26 Oct 2026 12:00:00 +0900\n'
         b'Subject: [PATCH] gpu: fix\n\n'
         b'Backport of upstream commit 123.\n\n'
         b'Signed-off-by: Upstream Dev <dev@kernel.org>\n'
         b'Signed-off-by: Some One <some.one@gm' b'ail.com>\n'
         b'Co-Authored-By: Helper <helper@example.com>\n'
         b'Built in /home/someone/tree.\n'
         b'---\n'
         b'diff --git a/f.c b/f.c\n'
         b'--- a/f.c\n'
         b'+++ b/f.c\n'
         b'@@ -1,2 +1,2 @@\n'
         b' MODULE_AUTHOR("Upstream Dev <dev@kernel.org>");\n'
         b'-int a;\n'
         b'+int b;\n')


class Scrub(unittest.TestCase):
    def setUp(self):
        self.allow = sa.Allow({'dev@kernel.org', 'maint@vendor.com', 'other@gm' 'ail.com'})

    def test_allow_rules(self):
        a = self.allow
        self.assertTrue(a.upstream('Dev@Kernel.org'))
        self.assertFalse(a.personal('dev@kernel.org'))
        self.assertFalse(a.personal('new@vendor.com'))       # vendor domain seen upstream
        self.assertTrue(a.personal('some.one@gm' 'ail.com'))    # free-mail domain never counts as upstream
        self.assertFalse(a.personal('other@gm' 'ail.com'))      # ... unless that exact address is upstream
        self.assertTrue(a.personal('x@unknown.org'))
        self.assertFalse(a.personal('getty@tty1.service'))

    def test_patch(self):
        new, ch = sa.scrub_bytes('linux/patches/x.patch', PATCH, self.allow)
        k = sa.patch_header_end(PATCH)
        self.assertEqual(new[sa.patch_header_end(new):], PATCH[k:])     # diff part byte-identical
        lines = new.decode().splitlines()
        self.assertEqual(lines[0], 'From: Nano Reborn contributors <nano-reborn@invalid>')
        self.assertIn('Signed-off-by: Upstream Dev <dev@kernel.org>', lines)
        self.assertIn('Signed-off-by: Nano Reborn contributors <nano-reborn@invalid>', lines)
        self.assertIn('Co-Authored-By: Nano Reborn contributors <nano-reborn@invalid>', lines)
        self.assertIn('Built in $NR_BUILD_ROOT/tree.', lines)
        self.assertEqual(ch, {'patch-authorship-line': 3, 'host-path': 1})
        self.assertNotIn(b'gmail', new)
        again, ch2 = sa.scrub_bytes('linux/patches/x.patch', new, self.allow)
        self.assertEqual((again, ch2), (new, {}))

    def test_hunks_untouched(self):
        p = b'--- a/f.c\n+++ b/f.c\n@@ -1 +1 @@\n-/* x@gm' b'ail.com /home/u/ */\n+y\n'
        self.assertEqual(sa.scrub_bytes('a.patch', p, self.allow), (p, {}))

    def test_text(self):
        t = (b'root = "/home/someone/repo/"\nmaint = "Some One <some.one@gm' b'ail.com>"\nkey = "bare@unknown.org"\n'
             b'win = r"C:\\Users\\someone\\x"\nwsl = "/mnt/c/Users/someone/x"\nok = "maint@vendor.com getty@tty1.service"\n')
        new, ch = sa.scrub_bytes('build/x.py', t, self.allow)
        self.assertEqual(new, b'root = "$NR_BUILD_ROOT/repo/"\nmaint = "Nano Reborn contributors <nano-reborn@invalid>"\n'
                              b'key = "nano-reborn@invalid"\nwin = r"$NR_BUILD_ROOT/x"\nwsl = "$NR_BUILD_ROOT/x"\n'
                              b'ok = "maint@vendor.com getty@tty1.service"\n')
        self.assertEqual(ch, {'personal-email': 2, 'host-path': 3})
        self.assertEqual(sa.privacy_counts(new, self.allow), (0, 0))

    def test_archive_addresses(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / 'u.tar.gz'
            p.write_bytes(tar_bytes({'a/MAINTAINERS': b'M: Dev <Dev@Kernel.org>\n', 'a/in.tbz2': tar_bytes({'x': b'v@vendor.com'})},
                                    mode='w:gz'))
            self.assertEqual(sa.archive_addresses(p), {'dev@kernel.org', 'v@vendor.com'})

    @unittest.skipUnless(subprocess.run(['which', 'patch'], capture_output=True).returncode == 0, 'patch missing')
    def test_apply_series(self):
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            tree = td / 'tree'
            tree.mkdir()
            (tree / 'f.c').write_text('int a;\n')
            comp = td / 'linux'
            (comp / 'patches').mkdir(parents=True)
            body = b'--- a/f.c\n+++ b/f.c\n@@ -1 +1 @@\n-int a;\n+int b;\n'
            pinned = b'From: Some One <some.one@gm' b'ail.com>\nSubject: x\n\n' + body
            new, _ = sa.scrub_bytes('linux/patches/1.patch', pinned, self.allow)
            (comp / 'patches/1.patch').write_bytes(new)
            rec = sa.apply_series(tree, comp, ['patches/1.patch'], {'linux/patches/1.patch': pinned}, td)
            self.assertEqual((rec['applied'], rec['scrubbed_compared'], rec['failures']), (1, 1, []))
            self.assertEqual((tree / 'f.c').read_text(), 'int b;\n')
            rec = sa.apply_series(tree, comp, ['patches/1.patch'], {}, td)      # already applied: fails
            self.assertEqual(rec['applied'], 0)
            self.assertEqual(rec['failures'][0]['why'], 'does not apply')


class KernelChain(unittest.TestCase):
    def test_steps(self):
        p = lambda n: {'path': f'kernel/patches/x/{n}', 'sha256': sha(n.encode())}  # noqa: E731
        m = {'kernels': {'new': {'steps': 2, 'patch_count': 3}, 'old': {'steps': 1, 'patch_count': 1}},
             'steps': [{'step': 0, 'patches': [p('1')], 'fragments': []}, {'step': 1, 'patches': [p('2'), p('3')], 'fragments': []}]}
        self.assertEqual([len(s['patches']) for s in ks.chain_steps(m, 'new')], [1, 2])
        self.assertEqual(len(ks.chain_steps(m, 'old')), 1)
        m['kernels']['old'] = {'steps': 1, 'patch_count': 2, 'own_steps': [{'step': 0, 'patches': [p('4')], 'fragments': []}]}
        self.assertEqual([s['patches'][0]['path'][-1] for s in ks.chain_steps(m, 'old')], ['1', '4'])
        self.assertEqual(len(ks.chain_steps(m, 'new')), 2)
        m['kernels']['old']['own_steps'] = []
        m['kernels']['old']['patch_count'] = 2
        with self.assertRaises(SystemExit):
            ks.chain_steps(m, 'old')

    def test_manifest_files(self):
        """Every file the release chain names is in the tree with the recorded sha256."""
        root = Path(__file__).resolve().parents[1]
        m = json.loads((root / ks.KERNEL_CHAIN).read_text())
        steps = m['steps'] + [s for k in m['kernels'].values() for s in k.get('own_steps', [])]
        rows = [r for s in steps for r in s['patches'] + s['fragments']] + m['nvmap_patches']
        rows += [r for k in m['kernels'].values() for r in k['nvgpu_patches']]
        for label in ks.KERNELS:
            ks.chain_steps(m, label)
        for r in rows:
            self.assertEqual(sha((root / r['path']).read_bytes()), r['sha256'], r['path'])

    def test_header_overlays(self):
        got = sa.header_overlays(ks.Repo(ROOT))
        self.assertIn('kernel/dt/jetson-io/fe-pi-audio.dtso', got)
        self.assertIn('kernel/dt/jetson-io/respeaker-ac108.dtsi', got)

    def test_kernel_input_folder(self):
        """The files of the kernel build input: every series entry is there, and v97 is the first part of v116.9 plus
        its own patches."""
        files, counts = ks.linux_files(ks.Repo(ROOT))
        lines = {n: [l for l in files[n].decode().splitlines() if not l.startswith('#')] for n in files
                 if n.startswith(('series-', 'fragments-'))}
        for names in lines.values():
            self.assertLessEqual(set(names), set(files))
        self.assertEqual({k: len(lines['series-' + k]) for k in ks.KERNELS}, counts)
        chain = json.loads((ROOT / ks.KERNEL_CHAIN).read_text())
        for kind, key in (('series-', 'patches'), ('fragments-', 'fragments')):
            own = sum(len(s[key]) for s in chain['kernels']['v97']['own_steps'])
            shared = lines[kind + 'v97'][:len(lines[kind + 'v97']) - own]
            self.assertEqual(lines[kind + 'v116.9'][:len(shared)], shared)

    def test_pool(self):
        self.assertEqual(ks.pool_name('kernel/patches/../../../wt/x/kernel/patches/bsp-7.2/0195-a.patch', 'patch'),
                         'patches/bsp-7.2/0195-a.patch')
        self.assertEqual(ks.pool_name('kernel/configs/nano.fragment', 'fragment'), 'config/fragments/nano.fragment')
        pool = ks.Pool()
        a = pool.add('config/fragments/r.fragment', 'aa' * 32, b'1')
        b = pool.add('config/fragments/r.fragment', 'aa' * 32, b'1')
        c = pool.add('config/fragments/r.fragment', 'bb' * 32, b'2')
        self.assertEqual((a, b), ('config/fragments/r.fragment',) * 2)
        self.assertEqual(c, 'config/fragments/r.bbbbbbbb.fragment')
        self.assertEqual(sorted(pool.files), ['config/fragments/r.bbbbbbbb.fragment', 'config/fragments/r.fragment'])


STATUS = """Package: libfoo1
Status: install ok installed
Maintainer: Ubuntu Developers <ubuntu-devel-discuss@lists.ubuntu.com>
Source: foo (1.2-3)
Version: 1.2-3build1
Description: foo
 long text

Package: gone
Status: deinstall ok config-files
Version: 1
Maintainer: Ubuntu Developers <x@y.z>

Package: pipewire
Status: install ok installed
Maintainer: Ubuntu Developers <x@y.z>
Version: 1.0.5-1ubuntu3.3+jnr1

Package: chromium
Status: install ok installed
Maintainer: XtraDeb Team <t@x.net>
Version: 154.0-1xtradeb1

Package: thunderbird
Status: install ok installed
Maintainer: Ubuntu Mozilla Team <m@l.u.com>
Version: 1:140.16.0+build1-0ubuntu0.24.04.1~mt1

Package: firefox
Status: install ok installed
Maintainer: Mozilla <release@mozilla.com>
Version: 157.0.1~build1

Package: libnvidia-container1
Status: install ok installed
Maintainer: NVIDIA CORPORATION <x@n.com>
Source: libnvidia-container
Version: 1.16.2-1
"""


class DpkgStatus(unittest.TestCase):
    def test_parse(self):
        pk = {p['package']: p for p in sa.parse_dpkg_status(STATUS)}
        self.assertNotIn('gone', pk)
        self.assertEqual((pk['libfoo1']['source'], pk['libfoo1']['source_version']), ('foo', '1.2-3'))
        self.assertEqual(pk['pipewire']['source_version'], '1.0.5-1ubuntu3.3+jnr1')

    def test_sources(self):
        rows = sa.ubuntu_sources({'full': STATUS, 'modern': STATUS.split('\n\nPackage: chromium')[0]})
        self.assertEqual(rows['ubuntu-archive'], [{'source': 'foo', 'version': '1.2-3', 'editions': ['full', 'modern'],
                                                   'binary_packages': ['libfoo1']}])
        self.assertEqual([r['source'] for r in rows['project']], ['pipewire'])
        self.assertEqual([r['source'] for r in rows['XtraDeb PPA (Launchpad)']], ['chromium'])
        self.assertEqual(rows['XtraDeb PPA (Launchpad)'][0]['editions'], ['full'])
        self.assertEqual([r['source'] for r in rows['Mozilla Team PPA (Launchpad)']], ['thunderbird'])
        self.assertEqual([r['source'] for r in rows['Mozilla APT repository']], ['firefox'])
        self.assertEqual([r['source'] for r in rows['NVIDIA container toolkit repository']], ['libnvidia-container'])


FFPY = """FFMPEG = {'url': 'https://ffmpeg.org/releases/ffmpeg-9.0.2.tar.xz', 'file': 'ffmpeg-9.0.2.tar.xz',
          'sha256': '%s', 'size': 12,
          'sig': 'https://ffmpeg.org/releases/ffmpeg-9.0.2.tar.xz.asc', 'version': '9.0.2', 'dir': 'ffmpeg-9.0.2'}
GIT = {
    'jetson-ffmpeg': {'repo': 'https://example.org/jetson-ffmpeg', 'tag': 'v1',
                      'commit': 'c1', 'tree': 't1', 'license': 'MIT'},
    'jetson-nvmpi': {'repo': 'https://example.org/jetson-nvmpi', 'tag': 'v2',
                     'commit': 'c2', 'tree': 't2', 'license': 'MIT'},
}
NVMPI_PATCHES = [('a.patch', '%s'),
                 ('b.patch', '%s')]
AVCODEC_PATCHES = [('c.patch', '%s')]
""" % ('1' * 64, '2' * 64, '3' * 64, '4' * 64)


class RepoInputs(unittest.TestCase):
    def test_parse_pins(self):
        p = sa.parse_py_pins(FFPY)
        self.assertEqual(p['ffmpeg']['sha256'], '1' * 64)
        self.assertEqual(p['ffmpeg']['size'], 12)
        self.assertEqual(p['jetson-nvmpi']['tree'], 't2')
        self.assertEqual(p['NVMPI_PATCHES'], [('a.patch', '2' * 64), ('b.patch', '3' * 64)])
        self.assertEqual(p['AVCODEC_PATCHES'], [('c.patch', '4' * 64)])

    def test_pinned_and_closure(self):
        with tempfile.TemporaryDirectory() as td:
            r = Path(td)
            pkg = r / 'scripts/pkg'
            pkg.mkdir(parents=True)
            (pkg / '__init__.py').write_text('')
            (pkg / 'a.py').write_text('from . import b as B\nfrom .c import x\nimport os\n')
            (pkg / 'b.py').write_text('from .c import y\n')
            (pkg / 'c.py').write_text('x = y = 1\n')
            (pkg / 'unused.py').write_text('')
            repo = ks.Repo(r)
            self.assertEqual(repo.pinned('scripts/pkg/b.py', sha(b'from .c import y\n')), b'from .c import y\n')
            for rel in ('scripts/pkg/b.py', 'gone'):
                with self.assertRaises(SystemExit):
                    repo.pinned(rel, sha(b'other'))
            got = sa.py_closure(repo, 'scripts/pkg/a.py', 'scripts/pkg')
            self.assertEqual(sorted(got), ['scripts/pkg/__init__.py', 'scripts/pkg/a.py', 'scripts/pkg/b.py', 'scripts/pkg/c.py'])

    def test_checkout_holds_what_the_build_scripts_read(self):
        """Every module and lock file of the build scripts, and the files that they open by name."""
        files = sa.checkout_files(ROOT)
        for rel in ('scripts/build-pipewire.py', 'scripts/image/root.py', 'scripts/ubuntu_debs.py', 'scripts/nvidia_gfx_bundle.py',
                    'scripts/nano_reborn_sdk/ffmpeg.py', 'scripts/git_source.py', 'scripts/kernel_sources.py',
                    'scripts/graphics-desktop-kit.py', 'manifests/host-tools.lock.json', 'manifests/runtime-gst-dev.lock.json',
                    'rootfs/recipe.json', 'scripts/image/owner_shim.c', 'tools/with-env', 'LICENSE'):
            self.assertIn(rel, files)
        for rel in files:
            self.assertIsNone(sa.licence_hit((ROOT / rel).read_bytes()), rel)
            if rel.endswith('.py'):
                self.assertLessEqual(sa.project_imports(ROOT, rel), set(files), rel)

    def test_checkout_has_the_project_files_of_the_components(self):
        """The build scripts read the patches at their paths in the repository."""
        with tempfile.TemporaryDirectory() as d:
            b = sa.Builder(ks.Repo(ROOT), d, {})
            b.lgpl_target('gstjpeg-r32', 'nvjpeg-r32')
            b.checkout()
            top = Path(d) / 'build-tools/checkout'
            patch = 'examples/camera_exif/gst-jpeg-r32-exif.patch'
            self.assertEqual((top / patch).read_bytes(), (ROOT / patch).read_bytes())
            self.assertTrue(os.access(top / 'scripts/build-release-kernel.sh', os.X_OK))
            env = {k: v for k, v in os.environ.items() if k != 'PYTHONPATH'}
            run = subprocess.run([sys.executable, '-B', '-c', 'import build_nvidia_lgpl, build_libnvv4l2_r32, '
                                  'build_gstnvvideo4linux2_r32, prepare_swaps; '
                                  'from image import kernel'],
                                 env=dict(env, PYTHONPATH='scripts/public_edition:scripts:examples/multimedia_gaps2'),
                                 cwd=top, capture_output=True, text=True)
            self.assertEqual(run.returncode, 0, run.stderr)

    def test_linux_component(self):
        """The add-on board overlays are in the component, and it names as many device trees as the image step installs."""
        from image import kernel
        with tempfile.TemporaryDirectory() as d:
            for label, k in ks.KERNELS.items():
                conf = Path(d) / 'kernels' / label / 'build/.config'
                conf.parent.mkdir(parents=True)
                conf.write_text('CONFIG_LOCALVERSION="-%s"\n' % k['release'].split('-', 1)[1])
            b = sa.Builder(ks.Repo(ROOT), Path(d) / 'out', {}, Path(d) / 'kernels')
            with unittest.mock.patch.object(b.t, 'place', return_value={}):
                b.linux()
        comp = b.components[0]
        self.assertEqual({Path(c['file']).name for c in comp['configs'] if 'jetson-io' in c['file']},
                         {p.name for p in (ROOT / 'kernel/dt/jetson-io').glob('*.dts*')})
        for k in kernel.KERNELS:
            self.assertIn('%s, %d DTBs)' % (k['label'], len(k['trees'])), comp['corresponds_to'][0])

    def test_nvmap_tree(self):
        d = ks.NVMAP_DIR
        member = tar_bytes({d + 'nvmap_dev.c': b'int a;\n', d + 'Makefile': b'x\n', d + 'nv2/n.c': b'n\n', 'kernel/x.c': b'x\n'})
        rows = ks.nvmap_tree(member, [b'--- a/nvmap_dev.c\n+++ b/nvmap_dev.c\n@@ -1 +1 @@\n-int a;\n+int b;\n'], ['nvmap_dev.o'])
        got = {r['name']: r['data'] for r in rows}
        self.assertEqual(sorted(got), ['nvmap/Makefile', 'nvmap/nvmap_dev.c'])
        self.assertEqual(got['nvmap/nvmap_dev.c'], b'int b;\n')
        self.assertIn(b'obj-y += nvmap_dev.o\n', got['nvmap/Makefile'])
        with self.assertRaises(SystemExit):
            ks.nvmap_tree(member, [b'--- a/nvmap_dev.c\n+++ b/nvmap_dev.c\n@@ -1 +1 @@\n-int z;\n+int b;\n'], [])

    def test_the_tree_supplies_the_inputs(self):
        """The names the builder reads from project files are there."""
        sh = (ROOT / 'examples/multimedia_gaps2/d05_build_nveglglessink.sh').read_text()
        self.assertIn('gst-egl-xdg-shell.patch', sh)
        p = sa.parse_py_pins((ROOT / 'scripts/nano_reborn_sdk/ffmpeg.py').read_text())
        named = {n for n, _ in p['NVMPI_PATCHES'] + p['AVCODEC_PATCHES']}
        self.assertEqual(named, {f.name for f in (ROOT / 'examples/nano_reborn_sdk/src/ffmpeg/patches').glob('*.patch')})
        for name, want in p['NVMPI_PATCHES'] + p['AVCODEC_PATCHES']:
            ks.Repo(ROOT).pinned('examples/nano_reborn_sdk/src/ffmpeg/patches/' + name, want)


if __name__ == '__main__':
    unittest.main()
