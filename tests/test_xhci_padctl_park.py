"""Checks of kernel patch 0148: park the xhci-tegra padctl IRQ while system-suspended
(s2idle USB-wake resume hang in max77620_i2c_resume). They read the text of the patch only;
no device and no kernel tree are needed."""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PATCH = ROOT / 'kernel/patches/bsp-7.2/0148-usb-xhci-tegra-park-padctl-irq-while-suspended.patch'
FILE = 'drivers/usb/host/xhci-tegra.c'


def added(text, path):
    """'+' lines of the hunk(s) for one file."""
    out, cur = [], None
    for line in text.splitlines():
        if line.startswith('+++ b/'):
            cur = line[6:]
        elif cur == path and line.startswith('+') and not line.startswith('+++'):
            out.append(line[1:])
    return out


class Bsp0148(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = PATCH.read_text()
        cls.body = '\n'.join(added(cls.text, FILE))

    def test_touches_only_xhci_tegra_and_removes_nothing(self):
        self.assertEqual(re.findall(r'^\+\+\+ b/(\S+)', self.text, re.M), [FILE])
        diff = self.text[self.text.index('\n--- a/') + 1:]
        removed = [l for l in diff.splitlines() if l.startswith('-') and not l.startswith('---')]
        self.assertEqual(removed, [])

    def test_handler_parks_line_once_while_suspended(self):
        b = self.body
        self.assertIn('bool padctl_irq_parked;', b)
        self.assertIn('if (!tegra->padctl_irq_parked) {\n\t\t\ttegra->padctl_irq_parked = true;\n'
                      '\t\t\tdisable_irq_nosync(irq);', b)
        # never the synchronous variant from inside its own threaded handler
        self.assertNotRegex(b, r'(?m)^\s+disable_irq\(')

    def test_suspend_window_event_aborts_suspend(self):
        self.assertIn('#include <linux/suspend.h>', self.body)
        self.assertIn('if (device_may_wakeup(tegra->dev))\n\t\t\tpm_system_wakeup();', self.body)

    def test_resume_unparks_after_exit_elpg_under_lock(self):
        # context: the unpark hunk follows "tegra->suspended = false;" in tegra_xusb_resume
        hunk = self.text[self.text.index('BSP 0148: the wake events are clear now'):]
        self.assertIn('tegra->padctl_irq_parked = false;\n+\t\tenable_irq(tegra->padctl_irq);', hunk)
        before = self.text[:self.text.index('BSP 0148: the wake events are clear now')]
        self.assertIn(' \ttegra->suspended = false;\n+\n+\t/*', before[-200:])
        self.assertLess(hunk.index('enable_irq('), hunk.index(' \tmutex_unlock(&tegra->lock);'))


if __name__ == '__main__':
    unittest.main()
