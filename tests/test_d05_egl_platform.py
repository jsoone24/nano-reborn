"""The nveglglessink patches and their build: the sinks set EGL_PLATFORM to their window system (overwrite 0)."""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
D = ROOT / 'examples/multimedia_gaps2'
PATCH = D / 'gst-egl-wayland-egl-platform.patch'
BUILD = D / 'd05_build_nveglglessink.sh'


class D05EglPlatform(unittest.TestCase):
    def test_patch_only_adds_lines(self):
        t = PATCH.read_text()
        body = [l for l in t.splitlines() if not l.startswith(('--- ', '+++ ', '@@'))]
        self.assertFalse([l for l in body if l.startswith('-')], 'the patch removes no line')
        self.assertEqual(t.splitlines()[:2], ['--- a/gst-egl/ext/eglgles/gsteglglessink.c', '+++ b/gst-egl/ext/eglgles/gsteglglessink.c'])
        added = [l[1:] for l in body if l.startswith('+')]
        self.assertIn('#include <stdlib.h>', added)
        self.assertIn('    setenv ("EGL_PLATFORM", "wayland", 0);', added)
        self.assertIn('  if (g_strcmp0 (winsys, "wayland") == 0)', added)
        calls = [l for l in added if 'jnr_egl_platform_for_winsys (eglglessink->winsys);' in l]
        self.assertIn('  else if (g_strcmp0 (winsys, "x11") == 0 && getenv ("DISPLAY"))', added)
        self.assertIn('    setenv ("EGL_PLATFORM", "x11", 0);', added)
        # called when the property is set and when the element starts: in egl_init it would run on the streaming thread
        self.assertEqual(len(calls), 2)
        self.assertEqual(sum(1 for l in added if 'setenv (' in l), 2)
        self.assertNotIn('unsetenv', t)

    def test_hunk_context(self):
        t = PATCH.read_text()
        self.assertRegex(t, r'(?m)^ +case PROP_WINSYS:\n +eglglessink->winsys = g_strdup \(g_value_get_string\(value\)\);\n'
                            r'\+ +jnr_egl_platform_for_winsys \(eglglessink->winsys\);\n')
        self.assertRegex(t, r'(?m)^ +case GST_STATE_CHANGE_NULL_TO_READY:\n\+ +jnr_egl_platform_for_winsys ')
        self.assertNotIn('Using winsys', t)   # no egl_init hunk
        self.assertIn('stays set for the rest of the process', t)

    def test_nv3dsink_has_an_x11_window(self):
        t = (D / 'gst-nv3dsink-r36-render-thread.patch').read_text()
        self.assertIn('+  if (transition == GST_STATE_CHANGE_NULL_TO_READY && getenv ("DISPLAY"))\n'
                      '+    setenv ("EGL_PLATFORM", "x11", 0);\n', t)

    def test_build_applies_its_patches_in_order_from_its_own_dir(self):
        s = BUILD.read_text()
        p = re.findall(r'^patch -d "\$OUT/gstegl_src" -p1 --no-backup-if-mismatch < "(\S+)"$', s, re.M)
        self.assertEqual(p, ['$PATCH', '$PD/gst-egl-pool-allocator-ref.patch', '$PD/gst-egl-wayland-egl-platform.patch',
                             '$PD/gst-egl-frame-time.patch'])
        self.assertNotIn('ext/eglgles/gstegljitter.c ', s.split('for c in', 1)[1])   # NVIDIA's own licence: not compiled
        self.assertIn('PATCH=$PD/gst-egl-xdg-shell.patch', s)
        self.assertIn('PD=$(cd "$(dirname "$0")" && pwd)', s)
        self.assertNotIn('$ROOT/examples/multimedia_gaps2/', s)

    def test_inputs_are_public_and_checked(self):
        for script in (BUILD, D / 'd03/d03_build.sh', D / 'c05_build_jnr_egl_x11.sh'):
            s = script.read_text()
            self.assertIn('inputs.py" ', s)
            self.assertNotRegex(s, r'/srv/|worktrees|/home/')
        s = (D / 'inputs.py').read_text()
        self.assertNotRegex(s, r'/srv/|worktrees|/home/')
        for h in ('c7b97209f306d8e0edcdd353f7cd9dc466031c0324e4fc999e6908bfbfd09017',
                  '28dedeefb6376ee17cc46a3c1d19b08dcd8d971538f9089009d9e578b2bfec60'):
            self.assertRegex(s, r'check\(.*' + h)

    def test_no_code_of_the_cuda_runtime_library(self):
        # the sink is in the image, and the CUDA Toolkit is not: the driver API of libcuda.so.1 is enough
        self.assertNotIn('cudart', BUILD.read_text())
        self.assertNotIn('libcudart', (D / 'inputs.py').read_text())
        for name in ('gst-egl-frame-time.patch', 'gst-egl-r32-frame-time-no-cudart.patch'):
            lines = (D / name).read_text().splitlines()
            self.assertEqual(sum(l.startswith('-') and 'cudaSetDevice(' in l for l in lines), 2, name)
            self.assertIn('-#include <cuda_runtime.h>', lines, name)
            self.assertFalse([l for l in lines if l[:1] in '+ ' and re.search(r'\bcuda[A-Z]\w*\(|cudaError_t', l)], name)

    def test_nveglglessink_does_not_read_the_sdk_kit(self):
        # the kit build needs the graphics bundles and the library builds, which come first (docs/BUILD.md section 5)
        s = (D / 'inputs.py').read_text()
        body = s.split('def nveglglessink():', 1)[1].split('\ndef ', 1)[0]
        self.assertNotIn('sdk_build', body)
        self.assertIn('libgstnvegl()', body)


if __name__ == '__main__':
    unittest.main()
