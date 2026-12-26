# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Nano Reborn contributors
"""CSI cameras on the fallback kernel v97: what its own patches may touch and what the result has to contain."""
import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import kernel_series
from kernel_series import CHAIN, ROOT

ARGUS_C = 'drivers/staging/media/tegra-video/argus.c'
ARGUS_DTS = 'arch/arm64/boot/dts/nvidia/tegra210-p3450-0000-nvgpu-argus.dts'
# source folders whose objects are modules in the kernel configuration, and one header with a new prototype
MODULES = ('drivers/staging/media/tegra-video/', 'drivers/gpu/drm/tegra/', 'drivers/media/v4l2-core/', 'include/media/')


class FallbackCamera(unittest.TestCase):
    def setUp(self):
        self.own = CHAIN['kernels']['v97']['own_steps']

    def test_own_patches_change_modules_only(self):
        self.assertTrue(self.own)
        for s in self.own:
            self.assertEqual(s['fragments'], [])            # the configuration stays the same
            for r in s['patches']:
                for old, new, _ in kernel_series.sections((ROOT / r['path']).read_text()):
                    self.assertTrue(new.startswith(MODULES), (r['path'], new))
                    self.assertNotEqual(old, '/dev/null', r['path'])

    def test_later_fixes_are_those_of_the_default_kernel(self):
        """Except for the two files of its own folder, every patch is one that the default kernel applies as well."""
        default = {r['path']: r['sha256'] for s in CHAIN['steps'] for r in s['patches']}
        for s in self.own:
            for r in s['patches']:
                if '/fallback-7.2/' not in r['path']:
                    self.assertEqual(default.get(r['path']), r['sha256'], r['path'])

    def test_argus_driver(self):
        t = kernel_series.created(ARGUS_C, kernel='v97')
        for line in ('static unsigned int argus_wedge_repair = 1;', 'static bool argus_vi_syncpt_nostall = true;',
                     '\t\t.exclusive = true,', 'static bool argus_rename_exposure = true;'):
            self.assertIn(line + '\n', t)
        self.assertNotIn('tegra_argus_ranges_by_mode', t)
        self.assertNotIn('argus_vi_timeout_reset', t)       # needs the host1x timeout recovery of the default kernel
        start = t[t.index('int tegra_argus_start_streaming('):]
        start = start[:start.index('\n}\n')]
        order = [start.index(x) for x in ('pm_runtime_resume_and_get(vi->dev)', 'VI_CFG_VI_INCR_SYNCPT_CNTRL);',
                                          'tegra_argus_sensor_precheck(ac, "precheck"', 'tegra_argus_set_sensor_mode(ac)',
                                          'video, s_stream, true)')]
        self.assertEqual(order, sorted(order))

    def test_device_tree_of_both_kernels(self):
        """The camera trees differ only in the VI reset that the timeout recovery of the default kernel uses."""
        strip = lambda t: [l for l in re.sub(r'/\*.*?\*/', '', t, flags=re.S).split('\n') if l.strip()]  # noqa: E731
        old, new = (strip(kernel_series.created(ARGUS_DTS, kernel=k)) for k in ('v97', 'v116.9'))
        more = [l.strip() for l in new if l not in old]
        self.assertEqual([l for l in old if l not in new], [])
        self.assertEqual(more, ['&{/host1x@50000000/vi@54080000} {', 'resets = <&tegra_car 20>;', 'reset-names = "vi";'])
        for text in ('devname = "imx219 7-0010";', 'devname = "imx219 8-0010";', 'num_csi_lanes = <4>;'):
            self.assertTrue(any(text in l for l in old), text)


if __name__ == '__main__':
    unittest.main()
