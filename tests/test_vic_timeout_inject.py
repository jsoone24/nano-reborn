"""Checks the text of kernel patch 0167, the VIC timeout reset. No device is needed."""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PATCHES = ROOT / 'kernel/patches/bsp-7.2'


class V111Toggles(unittest.TestCase):
    def test_0167_dt_and_order(self):
        p = next(PATCHES.glob('0167-*.patch')).read_text()
        self.assertIn('+\t\t\tresets = <&tegra_car 178>, <&mc TEGRA210_MC_RESET_VIC>;', p)
        self.assertIn('+\t\t\treset-names = "vic", "mc";', p)
        body = p[p.index('+static int vic_reset_mc_flushed'):]
        body = body[:body.index(' static void vic_channel_timeout')]
        # The success path; the drain-failure branch deasserts mc early and returns -EBUSY.
        order = [body.index('reset_control_assert(vic->rst_mc)'), body.index('reset_control_assert(vic->rst_timeout)'),
                 body.index('reset_control_deassert(vic->rst_timeout)'), body.rindex('reset_control_deassert(vic->rst_mc)')]
        self.assertEqual(order, sorted(order))
        fail = body[body.index('MC flush of vic failed'):body.index('udelay(10);')]
        self.assertIn('*undrained = true;', fail)
        self.assertIn('if (undrained)', p)
        self.assertNotIn('err == -EBUSY', p)
        self.assertIn('acquire of the mc reset failed', p)
        self.assertIn('acquire of the vic reset failed', p)
        self.assertNotIn('rst_timeout)', fail.replace('reset_control_release(vic->rst_timeout)', ''))
        self.assertFalse((ROOT / 'kernel/patches/drafts/0167-drm-tegra-vic-mc-flush-around-timeout-reset.patch').exists())


if __name__ == '__main__':
    unittest.main()
