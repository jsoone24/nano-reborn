# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Nano Reborn contributors
"""The EXIF block of photos and the frame time output, built for this computer. The tests with NVIDIA's published sources are
examples/camera_exif/test/{jpeg,camera}_test.sh and examples/multimedia_gaps2/video_sink_test/*_test.sh."""
import ast
import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'scripts'), str(ROOT / 'scripts/public_edition')]
import build_nvidia_lgpl as lgpl  # noqa: E402

EXIF = ROOT / 'examples/camera_exif/test'
GAPS = ROOT / 'examples/multimedia_gaps2'
PC = ['pkg-config', '--cflags', '--libs', 'gstreamer-1.0', 'gstreamer-base-1.0', 'gstreamer-video-1.0']


def run(*a):
    r = subprocess.run([str(x) for x in a], capture_output=True, text=True, timeout=120)
    if r.returncode:
        raise AssertionError('%s: exit %d\n%s%s' % (a[0], r.returncode, r.stdout, r.stderr))
    return r.stdout


class Psnr(unittest.TestCase):
    def test_known_values_without_numpy(self):
        """docs/BUILD.md does not list numpy, so the check of the FFmpeg step works without it. The module itself needs the
        driver bundles, so only this function and the plain imports are taken from it."""
        code = ast.parse((ROOT / 'scripts/nano_reborn_sdk/ffmpeg.py').read_text())
        code.body = [n for n in code.body if isinstance(n, ast.Import) or getattr(n, 'name', '') == 'psnr']
        names = {}
        a = bytes(range(256)) * 4
        with mock.patch.dict(sys.modules, {'numpy': None}):
            exec(compile(code, 'ffmpeg.py', 'exec'), names)
            psnr = names['psnr']
            self.assertEqual(psnr(a, a), 99.0)
            self.assertEqual(psnr(a, bytes(x ^ 1 for x in a)), 48.131)      # every byte differs by 1
            self.assertEqual(psnr(bytes(100), b'\xff' * 100), 0.0)
            self.assertIsNone(psnr(a, a[1:]))
            self.assertIsNone(psnr(b'', b''))


@unittest.skipUnless(shutil.which('gcc'), 'no gcc')
class MediaFeatures(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir)

    def test_frame_time(self):
        exe = self.dir / 'frame_time_test'
        run('gcc', '-O2', '-Wall', '-Wextra', '-Werror', '-I%s' % GAPS, GAPS / 'video_sink_test/frame_time_test.c', '-o', exe, '-lm')
        self.assertEqual(run(exe), 'ok\n')

    def test_exif_block(self):
        if not shutil.which('pkg-config') or subprocess.run(PC, capture_output=True).returncode:
            self.skipTest('no GStreamer development files')
        exe, jpg = self.dir / 'exif_test', self.dir / 'block.jpg'
        run('gcc', '-O1', '-Wall', '-Wextra', '-Werror', EXIF / 'exif_test.c', '-o', exe, *run(*PC).split())
        run(exe, 'block', jpg)
        exif = json.loads(run(sys.executable, '-I', EXIF / 'exif_dump.py', jpg))['exif']
        self.assertEqual((exif['ExifVersion'], exif['Orientation'], exif['ResolutionUnit']), ('0231', 1, 2))
        self.assertRegex(exif['DateTimeOriginal'], r'^\d{4}:\d\d:\d\d \d\d:\d\d:\d\d$')


class CameraSource(unittest.TestCase):
    """The target nvarguscamerasrc-r32: two patches on one published source."""
    target = lgpl.TARGETS['nvarguscamerasrc-r32']

    def test_patches_and_files_of_the_target(self):
        self.assertEqual([p for _, p in self.target['patches']], [
            'examples/public_camera_source/0001-nvarguscamerasrc-end-with-an-error-when-the-service-stops.patch',
            'examples/camera_exif/gst-nvarguscamera-r32-capture-data.patch'])
        self.assertIn('gst-nvarguscamera/gstnvarguscamera_service.cpp', self.target['sources'])
        for p in [p for _, p in self.target['patches']] + self.target['project_headers']:
            self.assertTrue((ROOT / p).is_file(), p)

    @unittest.skipUnless((ROOT / lgpl.OUTER['r32'][0]).is_file(), 'needs scripts/fetch-sources.py')
    def test_patches_apply_in_order_without_fuzz(self):
        with tempfile.TemporaryDirectory() as td:
            src = Path(td)
            lgpl.unpack(lgpl.members('r32', [self.target['member']])[self.target['member']], src)
            for folder, p in self.target['patches']:
                out = run('patch', '--batch', '--fuzz=0', '-p1', '-d', src / folder, '-i', ROOT / p)
                self.assertNotRegex(out, r'fuzz|offset|FAILED', p)
            for name in self.target['sources']:
                self.assertTrue((src / name).is_file(), name)
            text = (src / 'gst-nvarguscamera/gstnvarguscamerasrc.cpp').read_text()
            for call in ('nvargus_service_open ?\\(', 'jnr_capture_meta_set ?\\(', 'setMetadataEnable\\(true\\)'):
                self.assertEqual(len(re.findall(call, text)), 1, call)


if __name__ == '__main__':
    unittest.main()
