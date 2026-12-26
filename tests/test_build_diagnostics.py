import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
from build_diagnostics import kbuild_failures


class BuildDiagnostics(unittest.TestCase):
    def test_parallel_fatal_and_ordinary_errors_are_both_retained(self):
        text = '''os/linux/soc.c:14:10: fatal error: soc/tegra/chip-id.h: No such file
os/linux/module.c:926:15: error: implicit declaration of function
make[3]: *** [/kernel/scripts/Makefile.build:289: os/linux/soc.o] Error 1
make[3]: *** [/kernel/scripts/Makefile.build:289: os/linux/module.o] Error 1
make[3]: *** [/kernel/scripts/Makefile.build:289: os/linux/soc.o] Error 1
make[2]: *** [/kernel/Makefile:2198: .] Error 2
'''
        result = kbuild_failures(text)
        self.assertEqual(result['failed_objects'], ['os/linux/module.o', 'os/linux/soc.o'])
        self.assertEqual(len(result['diagnostics']), 2)
        self.assertIn('fatal error:', result['diagnostics'][0])
