"""Checks of kernel patch 0147: PMIC power-off ahead of PSCI SYSTEM_OFF.
They read the text of the patch only; no device and no kernel tree are needed."""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PATCH = ROOT / 'kernel/patches/bsp-7.2/0147-max77620-t210-pmic-power-off-ahead-of-psci.patch'


def added(text, path):
    """'+' lines of the hunk(s) for one file."""
    out, cur = [], None
    for line in text.splitlines():
        if line.startswith('+++ b/'):
            cur = line[6:]
        elif cur == path and line.startswith('+') and not line.startswith('+++'):
            out.append(line[1:])
    return out


class Bsp0147(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = PATCH.read_text()
        cls.c = added(cls.text, 'drivers/mfd/max77620.c')
        cls.dts = added(cls.text, 'arch/arm64/boot/dts/nvidia/tegra210-p3450-0000.dts')

    def test_touches_only_max77620_and_p3450_dts(self):
        files = re.findall(r'^\+\+\+ b/(\S+)', self.text, re.M)
        self.assertEqual(files, ['arch/arm64/boot/dts/nvidia/tegra210-p3450-0000.dts', 'drivers/mfd/max77620.c'])

    def test_dt_marks_pmic_system_power_controller(self):
        self.assertIn('\t\t\tsystem-power-controller;', self.dts)

    def test_handler_runs_before_legacy_psci_wrapper(self):
        body = '\n'.join(self.c)
        self.assertIn('SYS_OFF_PRIO_HIGH', body)
        self.assertNotIn('SYS_OFF_MODE_RESTART', body)  # reboot path untouched
        removed = [l for l in self.text.splitlines() if l.startswith('-') and 'SYS_OFF_PRIO_DEFAULT' in l]
        self.assertEqual(len(removed), 1)

    def test_r32_order_clear_sft_rst_wk_then_sft_rst(self):
        body = '\n'.join(self.c)
        wk = body.index('MAX77620_ONOFFCNFG2_SFT_RST_WK, 0')
        rst = body.index('MAX77620_ONOFFCNFG1_SFT_RST,\n')
        self.assertLess(body.index('MAX77620_REG_ONOFFIRQ'), wk)
        self.assertLess(wk, rst)
        self.assertEqual(body.count('regmap_write_bits('), 2)

    def test_runtime_toggle_default_on_and_visible_fallthrough(self):
        body = '\n'.join(self.c)
        self.assertIn('static bool pmic_power_off = true;', body)
        self.assertIn('module_param(pmic_power_off, bool, 0644);', body)
        self.assertIn('if (!pmic_power_off)\n\t\treturn NOTIFY_DONE;', body)
        self.assertIn('PMIC did not power off, falling through', body)
        self.assertIn('#include <linux/delay.h>', body)


if __name__ == '__main__':
    unittest.main()
