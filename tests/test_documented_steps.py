# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Nano Reborn contributors
"""The steps of docs/BUILD.md: which scripts they load, and that their downloads are pinned."""
import ast
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'scripts'
FOLDERS = [SCRIPTS, SCRIPTS / 'public_edition']
sys.path[:0] = [str(p) for p in FOLDERS]
import git_source                                                                 # noqa: E402
import gpio_cleanup_fix                                                           # noqa: E402
import image_content                                                              # noqa: E402
from nano_reborn_sdk import common, opencv, sources                               # noqa: E402

try:
    from nano_reborn_sdk import opencv5, ort
except SystemExit:                      # these modules look for the driver bundles, which a new checkout does not have
    opencv5 = ort = None

# an older image builder, which is not in this tree; scripts/build-image.py is the builder
OLD = re.compile(r'(^|[/.])release_images([/.]|$)|(^|/)(build-edition-image|public_image|public_parity|public_rehearsal)(\.py)?$')
HEX = re.compile(r'[0-9a-f]{64}')


def module_files(name, here):
    parts = name.split('.')
    for d in [here] + FOLDERS:
        for f in (d.joinpath(*parts).with_suffix('.py'), d.joinpath(*parts, '__init__.py')):
            if f.is_file():
                return [f]
    return []


def references(path):
    """(names, files) that one script loads or runs."""
    text, names, files = path.read_text(errors='replace'), set(), set()
    if path.suffix != '.py':
        names = {w for line in text.splitlines() if not line.lstrip().startswith('#') for w in re.findall(r'[\w./-]+\.(?:py|sh)\b', line)}
    else:
        for n in ast.walk(ast.parse(text)):
            if isinstance(n, (ast.Import, ast.ImportFrom)):
                base = getattr(n, 'module', None)
                mods = [a.name for a in n.names]
                mods = [base] + ['%s.%s' % (base, m) for m in mods] if base else mods
                names |= set(mods)
                files |= {f for m in mods for f in module_files(m, path.parent)}
            elif isinstance(n, ast.Constant) and isinstance(n.value, str) and len(n.value) < 200:
                names |= set(re.findall(r'[\w./-]+\.(?:py|sh|json|c)\b', n.value))
    for w in names:
        files |= {(d / w).resolve() for d in (ROOT, SCRIPTS, path.parent) if w.endswith(('.py', '.sh')) and (d / w).is_file()}
    return names, files


class OldBuilder(unittest.TestCase):
    def test_no_documented_step_uses_it(self):
        doc = (ROOT / 'docs/BUILD.md').read_text()
        todo = {(ROOT / w).resolve() for w in re.findall(r'(?:scripts|examples)/[\w./-]+\.(?:py|sh)', doc) if (ROOT / w).is_file() and not OLD.search(w)}
        self.assertGreater(len(todo), 30)
        seen, found = set(), {}
        while todo:
            p = todo.pop()
            seen.add(p)
            rel = p.relative_to(ROOT).as_posix()
            names, files = references(p)
            old = sorted(n for n in names if OLD.search(n))
            if old:
                found[rel] = old
            todo |= {f for f in files if f not in seen and f.is_relative_to(ROOT) and not OLD.search(f.relative_to(ROOT).as_posix())}
        self.assertEqual(found, {})

    def test_manifests_do_not_name_it(self):
        for name in ('image-parts.json', 'image-setup.json'):
            self.assertNotIn('release_images', (ROOT / 'manifests' / name).read_text())

    def test_sdk_payload_loads_without_a_git_repository(self):
        with tempfile.TemporaryDirectory() as d:
            for n in ('scripts', 'manifests', 'examples'):
                (Path(d) / n).symlink_to(ROOT / n)
            # git cannot be found at all: any call of it at import time fails
            code = ('import sys; sys.path.insert(0, "scripts/public_edition"); import make_sdk_payload; '
                    'print([m for m in sys.modules if m.startswith(("public_image", "release_images"))])')
            r = subprocess.run([sys.executable, '-B', '-c', code], cwd=d, capture_output=True, text=True, env={'PATH': '/nonexistent'})
            self.assertEqual((r.returncode, r.stdout.strip()), (0, '[]'), r.stderr)


class Setup(unittest.TestCase):
    def test_first_boot_files(self):
        s = json.loads((ROOT / 'manifests/image-setup.json').read_text())
        for ed in image_content.EDITIONS:
            for row in s['first_boot']['files']:
                row = image_content.edition_row(row, ed)
                self.assertTrue((ROOT / s['first_boot']['files_dir'] / row['src']).is_file(), row)
                int(row['mode'], 8)
        for v in s['containers'].values():
            self.assertTrue(v['install'].startswith('/etc/') and v['content'].endswith('\n'), v)

    def test_gpio_patch_refuses_another_file(self):
        with self.assertRaises(gpio_cleanup_fix.FixError):
            gpio_cleanup_fix.patch_gpio(b'def cleanup():\n    pass\n')


class Pins(unittest.TestCase):
    def test_manifest_and_signer(self):
        self.assertRegex(sources.CUDNN_REDIST['manifest_sha256'], HEX)
        self.assertNotIn('manifest_ref', sources.CUDNN_REDIST)
        line = '[GNUPG:] VALIDSIG %s 2025-01-01 1 0 4 0 1 10 00 %s\n'
        key = sources.CUDA_KEY_FPR
        self.assertEqual(sources.signer(line % (key, key)), key)
        self.assertEqual(sources.signer(line % (key, 'A' * 40)), 'A' * 40)
        self.assertIsNone(sources.signer(''))
        self.assertIsNone(sources.signer(line % (key, key) * 2))

    def test_changed_cudnn_manifest_is_refused(self):
        with tempfile.TemporaryDirectory() as d:
            other = Path(d) / 'other.json'
            other.write_text('{}')
            with mock.patch.object(sources, 'IDX', Path(d) / 'index'), \
                    mock.patch.dict(sources.CUDNN_REDIST, manifest=other.as_uri()), self.assertRaisesRegex(SystemExit, 'sha256'):
                sources.cudnn_headers()

    def test_bandwidth_test_files(self):
        for blob, digest in sources.BANDWIDTH_V128['files'].values():
            self.assertRegex(digest, HEX)

    @unittest.skipUnless(ort, 'the driver bundles are not built')
    def test_onnxruntime_pins(self):
        for url, sha1, digest in ort.PROTOC.values():
            self.assertRegex(digest, HEX)
        rows = json.loads(ort.DEPS.read_text())
        self.assertEqual(set(rows), {v['version'] for v in ort.VERSIONS.values()})
        for r in [r for v in rows.values() for r in v]:
            self.assertRegex(r['sha256'], HEX)
            self.assertTrue(r['url'].startswith('https://') and r['size'] > 0, r)

    @unittest.skipUnless(ort, 'the driver bundles are not built')
    def test_onnxruntime_archives(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            (d / 'arc').write_bytes(b'archive')
            row = {'name': 'a', 'url': 'https://example.org/a.zip', 'sha1': '0' * 40, 'sha256': common.sha(d / 'arc'), 'size': 7}
            (d / 'pins.json').write_text(json.dumps({'1': [row]}))
            deps = d / 'src/cmake/deps.txt'
            deps.parent.mkdir(parents=True)
            text = '#c\na;https://example.org/a.zip;%s\nb;https://example.org/b.zip;%s\n' % ('0' * 40, '1' * 40)
            deps.write_text(text)
            with mock.patch.object(ort, 'DEPS', d / 'pins.json'), mock.patch.object(ort, 'fetch', return_value=d / 'arc') as f:
                ort.dependencies('1', d / 'src')
                self.assertEqual(f.call_args.args[2:], (row['sha256'], 7))
                self.assertEqual((d / 'src/mirror/example.org/a.zip').read_bytes(), b'archive')
                self.assertIn('b;file:///not-pinned/b;', deps.read_text())
                self.assertIn('a;https://example.org/a.zip;', deps.read_text())
                deps.write_text(text.replace('0' * 40, '2' * 40))
                with self.assertRaises(SystemExit):
                    ort.dependencies('1', d / 'src')

    def test_opencv_cache(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            (d / 'arc').write_bytes(b'archive')
            pins = {'k.tgz': ('https://example.org/k.tgz', common.sha(d / 'arc'), 7, 'k', 'f' * 32)}
            with mock.patch.object(opencv, 'fetch', return_value=d / 'arc'):
                opencv.seed_cache(d / 'src', pins)
            self.assertEqual(list(opencv.downloads(d / 'src', pins)), ['k.tgz'])
            (d / 'src/.cache/k' / ('e' * 32 + '-x.zip')).write_bytes(b'')
            with self.assertRaisesRegex(SystemExit, 'not a pinned download'):
                opencv.downloads(d / 'src', pins)
        for r in [*opencv.DOWNLOADS.values(), *(opencv5.DOWNLOADS.values() if opencv5 else [])]:
            self.assertRegex(r[1], HEX)

    def test_opencv_build_text(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'modules/core/version_string.inc'
            p.parent.mkdir(parents=True)
            p.write_text('"%s/x/gcc -ffile-prefix-map=/o/out=/opencv-build -L/o/out/lib"' % common.ROOT)
            (Path(d) / 'opencv_data_config.hpp').write_text('#define OPENCV_BUILD_DIR "/o/out/build"\n')
            opencv.neutral_build_info(d, '/o/out')
            self.assertEqual((Path(d) / 'opencv_data_config.hpp').read_text(), '#define OPENCV_BUILD_DIR "/opencv-build/build"\n')
            self.assertEqual(p.read_text(), '"/nano-reborn/x/gcc -ffile-prefix-map=/opencv-build=/opencv-build -L/opencv-build/lib"')


class GitSource(unittest.TestCase):
    def test_checkout(self):
        env = dict(os.environ, GIT_CONFIG_GLOBAL='/dev/null', GIT_CONFIG_SYSTEM='/dev/null', GIT_AUTHOR_NAME='t', GIT_AUTHOR_EMAIL='t@example.org',
                   GIT_COMMITTER_NAME='t', GIT_COMMITTER_EMAIL='t@example.org')
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, env):
            src = Path(d) / 'src'
            src.mkdir()
            (src / 'a').write_text('1')
            (src / 'l').symlink_to('a')
            for c in (['init', '-q'], ['add', '.'], ['commit', '-q', '-m', 'x']):
                git_source.git(src, *c)
            commit, tree = git_source.git(src, 'rev-parse', 'HEAD', 'HEAD^{tree}').decode().split()
            want = git_source.files_sha256(src)
            out = Path(d) / 'out'
            for _ in range(2):                                      # fetched, then checked again
                git_source.checkout(out, str(src), commit, tree, want)
            with self.assertRaisesRegex(SystemExit, 'SHA-256'):
                git_source.checkout(out, str(src), commit, tree, '0' * 64)
            (out / 'a').write_text('2')
            self.assertNotEqual(git_source.files_sha256(out), want)
            with self.assertRaisesRegex(SystemExit, 'not the clean files'):
                git_source.checkout(out, str(src), commit, tree, want)


if __name__ == '__main__':
    unittest.main()
