"""Checks of the kernel patches 0149 (xhci_tegra.s2idle_crs), 0150 (mt7601u.resume_failfast) and
0151 (tegra-xudc names the failed setup request), and the jnr104 localversion fragment.
They read the text of the files only; no device and no kernel tree are needed."""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BSP = ROOT / 'kernel/patches/bsp-7.2'


def patch(prefix):
    (p,) = BSP.glob(prefix + '-*.patch')
    return p.read_text()


def lines(text, path, sign):
    out, cur = [], None
    for line in text.splitlines():
        if line.startswith('+++ b/'):
            cur = line[6:]
        elif cur == path and line.startswith(sign) and not line.startswith(sign * 3):
            out.append(line[1:])
    return out


def files(text):
    return re.findall(r'^\+\+\+ b/(\S+)', text, re.M)


class Bsp0149(unittest.TestCase):
    F = 'drivers/usb/host/xhci-tegra.c'

    @classmethod
    def setUpClass(cls):
        cls.text = patch('0149')
        cls.add = '\n'.join(lines(cls.text, cls.F, '+'))

    def test_only_xhci_tegra_and_only_the_if_line_replaced(self):
        self.assertEqual(files(self.text), [self.F])
        self.assertEqual(lines(self.text, self.F, '-'), ['\tif (!is_auto_resume && tegra->suspended)'])

    def test_param_default_off_runtime_writable(self):
        self.assertIn('static bool s2idle_crs;\nmodule_param(s2idle_crs, bool, 0644);', self.add)
        self.assertNotRegex(self.add, r's2idle_crs\s*=\s*(true|1)\s*;')

    def test_only_s2idle_resume_keeps_state(self):
        self.assertIn('if (power_lost && s2idle_crs &&\n\t\t    pm_suspend_target_state == PM_SUSPEND_TO_IDLE) {\n'
                      '\t\t\tpower_lost = false;', self.add)
        # the assignment of kernel patch 0110 stays as context, ahead of the override
        diff = self.text[self.text.index('\n--- a/'):]
        self.assertLess(diff.index(' \t\tpower_lost = fw_lost && sc7_reset;'), diff.index('+\t\t\tpower_lost = false;'))

    def test_suspend_header_comes_from_0148(self):
        self.assertIn('#include <linux/suspend.h>', patch('0148'))


class Bsp0150(unittest.TestCase):
    D = 'drivers/net/wireless/mediatek/mt7601u/'

    @classmethod
    def setUpClass(cls):
        cls.text = patch('0150')

    def test_files_and_nothing_removed(self):
        self.assertEqual(sorted(files(self.text)), [self.D + f for f in ('main.c', 'mt7601u.h', 'usb.c')])
        for f in files(self.text):
            self.assertEqual(lines(self.text, f, '-'), [], f)

    def test_new_state_bit_not_initialized(self):
        self.assertIn('\tMT7601U_STATE_SLEEP_LOST,', lines(self.text, self.D + 'mt7601u.h', '+'))
        main = '\n'.join(lines(self.text, self.D + 'main.c', '+'))
        self.assertIn('test_bit(MT7601U_STATE_SLEEP_LOST, &dev->state)', main)
        self.assertNotIn('MT7601U_STATE_INITIALIZED', main)
        self.assertIn('return -ENODEV;', main)
        self.assertIn('static bool resume_failfast = true;\nmodule_param(resume_failfast, bool, 0644);', main)

    def test_set_in_suspend_before_cleanup_cleared_after_resume_init(self):
        usb = self.text[self.text.index('+++ b/' + self.D + 'usb.c'):]
        self.assertIn('+\tset_bit(MT7601U_STATE_SLEEP_LOST, &dev->state);\n \tmt7601u_cleanup(dev);', usb)
        self.assertIn(' \tset_bit(MT7601U_STATE_INITIALIZED, &dev->state);\n+\tclear_bit(MT7601U_STATE_SLEEP_LOST, &dev->state);', usb)

    def test_check_is_in_start(self):
        main = self.text[self.text.index('+++ b/' + self.D + 'main.c'):]
        hunk = main[main.index('static int mt7601u_start('):]
        self.assertLess(hunk.index('test_bit(MT7601U_STATE_SLEEP_LOST'), hunk.index('mt7601u_mac_start'))


class Bsp0151(unittest.TestCase):
    F = 'drivers/usb/gadget/udc/tegra-xudc.c'

    def test_message_only(self):
        text = patch('0151')
        self.assertEqual(files(text), [self.F])
        self.assertEqual(lines(text, self.F, '-'), ['\t\tdev_warn(xudc->dev, "setup request failed: %d\\n", ret);'])
        add = '\n'.join(lines(text, self.F, '+'))
        self.assertIn('"setup request failed: %d (bRequestType', add)
        code = [l for l in lines(text, self.F, '+') if not l.strip().startswith(('/*', '*'))]
        self.assertTrue(all('dev_warn' in l or l.strip().startswith(('"', 'ret,', 'le16_to_cpu(')) for l in code), code)


class Localversion104(unittest.TestCase):
    def test_fragment(self):
        text = (ROOT / 'kernel/configs/nano-localversion-jnr104.fragment').read_text()
        self.assertEqual([l for l in text.splitlines() if l.startswith('CONFIG_')], ['CONFIG_LOCALVERSION="-jnr104"'])


if __name__ == '__main__':
    unittest.main()
