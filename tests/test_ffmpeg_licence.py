#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""OpenCV links the kit's LGPL FFmpeg, never Ubuntu's GPL build: no GPL code together with CUDA."""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'scripts'), str(ROOT / 'scripts/public_edition')]
import make_sdk_payload as payload  # noqa: E402
from nano_reborn_sdk import jetsonutils, opencv  # noqa: E402

GOOD = ['--enable-shared', '--enable-gnutls']


class FfmpegLicence(unittest.TestCase):
    def test_opencv4_edits_for_ffmpeg_9(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td) / 'modules/videoio/src'
            d.mkdir(parents=True)
            for name, edits in opencv.FFMPEG9.items():
                (d / name).write_text('\n'.join(old for old, _ in edits))
            self.assertEqual(opencv.ffmpeg9(td), ['cap_ffmpeg_hw.hpp', 'cap_ffmpeg_impl.hpp'])
            for name in opencv.FFMPEG9:
                self.assertNotRegex((d / name).read_text(), r'->(pix_fmts|supported_framerates)')
            with self.assertRaises(SystemExit):         # a changed source stops the build
                opencv.ffmpeg9(td)

    def test_ffmpeg_configuration(self):
        text = (ROOT / 'scripts/nano_reborn_sdk/ffmpeg.py').read_text()
        args = text[text.index('def configure_args'):text.index('def readelf')]
        for flag in ('--enable-gpl', '--enable-nonfree', '--enable-version3', 'x264', 'x265', 'xvid'):
            self.assertNotIn(flag, args)
        self.assertIn("PREFIX = '%s'" % opencv.KIT_FFMPEG, text)

    def test_no_ubuntu_ffmpeg_in_the_sysroot(self):
        self.assertEqual([p for p in opencv.DEV_REQUEST if p.startswith(('libav', 'libsw', 'libpostproc'))], [])

    def stage(self, args, passed=True):
        with tempfile.TemporaryDirectory() as d:
            art = Path(d) / 'art'
            lib = art / 'ffmpeg-1/ffmpeg/install' / opencv.KIT_FFMPEG.lstrip('/') / 'lib'
            lib.mkdir(parents=True)
            (lib.parent / 'include').mkdir()
            (lib / 'libavcodec.so.63.1.102').write_text('x')
            (lib / 'libavcodec.so').symlink_to('libavcodec.so.63.1.102')
            (art / 'ffmpeg-1/ffmpeg.json').write_text(json.dumps(
                {'pass': passed, 'configure': {'args': args}, 'ffmpeg': {'version': '9.0.2'}}))
            with mock.patch.object(opencv, 'ART', art):
                return opencv.stage_ffmpeg(Path(d) / 'sysroot')

    def test_only_a_passed_lgpl_build_is_taken(self):
        self.assertEqual(list(self.stage(GOOD)['libraries']), ['libavcodec.so.63.1.102'])
        for args, passed in ((GOOD + ['--enable-gpl'], True), (GOOD + ['--enable-nonfree'], True), (['--enable-shared'], True), (GOOD, False)):
            with self.assertRaises(SystemExit):
                self.stage(args, passed)

    def test_links(self):
        self.assertTrue(opencv.ffmpeg_ok({'libavcodec.so.63': True, 'libswscale.so.10': True}))
        self.assertFalse(opencv.ffmpeg_ok({'libavcodec.so.60': False}))
        self.assertFalse(opencv.ffmpeg_ok({}))

    def test_configure_without_ffmpeg_stops(self):
        opencv.video_check('--   Video I/O:\n--     FFMPEG:                      YES\n--       avcodec:                   YES (63.1.102)\n')
        with self.assertRaises(SystemExit):
            opencv.video_check('--   Video I/O:\n--     FFMPEG:                      NO\n--       avcodec:                   YES (63.1.102)\n')

    def test_payload_refuses_gpl_libraries(self):
        def answer(needed):
            text = ''.join(' 0x01 (NEEDED)             Shared library: [%s]\n' % n for n in needed)
            return mock.patch.object(payload.subprocess, 'run', return_value=mock.Mock(stdout=text))
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / 'libopencv_videoio.so.5.1.0').write_text('x')
            with answer(['libavcodec.so.60', 'libc.so.6']):
                self.assertEqual(payload.gpl_links(d), {'libopencv_videoio.so.5.1.0': ['libavcodec.so.60']})
            with answer(['libavcodec.so.63', 'libswscale.so.10', 'libc.so.6']):
                self.assertEqual(payload.gpl_links(d), {})

    def test_jetson_utils_does_not_name_gpl_encoders(self):
        """The new text of the edits: no x264enc or x265enc, and only properties that jnrh264enc has."""
        new = {}
        for f, _, text, _ in jetsonutils.PATCHES:
            new[f] = new.get(f, '') + text
        self.assertNotRegex(new['codec/gstUtility.cpp'], 'x26[45]enc')
        self.assertIn('return "jnrh264enc"', new['codec/gstUtility.cpp'])
        self.assertIn('return "jnrh265enc"', new['codec/gstUtility.cpp'])
        plugin = (ROOT / 'examples/hwenc/gstjnrhwenc.c').read_text()
        for name in ('bitrate', 'iframeinterval', 'idrinterval'):
            self.assertIn(name + '=', new['codec/gstEncoder.cpp'])
            self.assertIn('"%s", ' % name, plugin)

    def test_jetson_utils_rtmp_has_a_parser(self):
        """jnrh264enc gives a byte stream; flvmux takes only avc."""
        new = ''.join(text for f, _, text, _ in jetsonutils.PATCHES if f == 'codec/gstEncoder.cpp')
        self.assertRegex(new, r'(?s)h264parse ! .*flvmux streamable=true')

    def test_jetson_utils_check_refuses_x264(self):
        def result(encoder):
            return {'o.mp4': {'result': {'has': {'videoOutput': True}}, 'launch': ['appsrc ! %s name=encoder ! filesink' % encoder]}}
        self.assertTrue(jetsonutils.qemu_ok(result('jnrh264enc')))
        self.assertFalse(jetsonutils.qemu_ok(result('x264enc')))


if __name__ == '__main__':
    unittest.main()
