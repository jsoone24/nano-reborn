"""The kernel module policy (kernel/module-updates/policy-4) loads jnr_t210_disp_ptsa before tegra_drm with one declared
soft dependency."""
import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
POL4_REL = 'kernel/module-updates/policy-4/spec.json'
POL4 = json.loads((ROOT / POL4_REL).read_text())
EARLY = '/etc/modprobe.d/jnr-disp-ptsa-early.conf'
SOFTDEP = 'softdep tegra_drm pre: jnr_t210_disp_ptsa'


class Policy(unittest.TestCase):
    def test_the_only_live_line_is_the_softdep(self):
        early = {f['path']: f for f in POL4['files']}[EARLY]
        self.assertTrue(early['conffile'])
        self.assertEqual([l for l in early['content'].splitlines() if l.split('#', 1)[0].strip()], [SOFTDEP])
        self.assertEqual(POL4['softdeps'], [{'module': 'tegra_drm', 'pre': ['jnr_t210_disp_ptsa'], 'file': EARLY}])


if __name__ == '__main__':
    unittest.main()
