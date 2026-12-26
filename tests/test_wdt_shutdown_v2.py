"""Tests of the system-shutdown hook that re-arms the watchdog.
No device, no root and no watchdog access are needed."""
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HOOK = ROOT / 'examples/watchdog/jnr-watchdog-rearm.shutdown'


class RearmHook(unittest.TestCase):
    def run_hook(self, verb, env_extra):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)
        dev, km = Path(d, 'watchdog0'), Path(d, 'kmsg')
        dev.write_bytes(b'')
        env = {'PATH': os.environ['PATH'], 'JNR_REARM_KMSG': str(km), 'JNR_REARM_ALLOW_FILE': '1',
               'WATCHDOG_DEVICE': str(dev)}
        env.update(env_extra)
        r = subprocess.run([str(HOOK)] + ([verb] if verb is not None else []), env=env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0)
        return dev.read_bytes(), km.read_text() if km.exists() else ''

    def test_reboot_with_watchdog_writes_one_non_magic_byte(self):
        data, log = self.run_hook('reboot', {'WATCHDOG_USEC': '128000000'})
        self.assertEqual(data, b'1')
        self.assertNotIn(b'V', data)
        self.assertIn('<3>jnr-watchdog-rearm: re-armed', log)

    def test_no_rearm_for_poweroff_halt_kexec_or_zero(self):
        for verb, usec in (('poweroff', '128000000'), ('halt', '128000000'), ('kexec', '128000000'),
                           ('reboot', '0'), ('reboot', ''), ('reboot', 'x'), (None, '128000000')):
            data, _ = self.run_hook(verb, {'WATCHDOG_USEC': usec})
            self.assertEqual(data, b'', (verb, usec))
        data, _ = self.run_hook('reboot', {})
        self.assertEqual(data, b'')

    def test_opt_out(self):
        data, log = self.run_hook('reboot', {'WATCHDOG_USEC': '128000000', 'JNR_WATCHDOG_REARM': '0'})
        self.assertEqual(data, b'')
        self.assertIn('disabled', log)

    def test_unwritable_device_is_reported_not_fatal(self):
        data, log = self.run_hook('reboot', {'WATCHDOG_USEC': '1', 'WATCHDOG_DEVICE': '/nonexistent/dir/wd'})
        self.assertIn('NOT guarded', log)

    def test_regular_file_is_refused_without_test_override(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)
        dev, km = Path(d, 'wd'), Path(d, 'kmsg')
        dev.write_bytes(b'')
        env = {'PATH': os.environ['PATH'], 'JNR_REARM_KMSG': str(km), 'WATCHDOG_DEVICE': str(dev),
               'WATCHDOG_USEC': '128000000'}
        subprocess.run([str(HOOK), 'reboot'], env=env, check=True)
        self.assertEqual(dev.read_bytes(), b'')
        self.assertIn('not a character device', km.read_text())


class ShellLint(unittest.TestCase):
    def test_syntax_and_shellcheck(self):
        subprocess.run(['sh', '-n', str(HOOK)], check=True)
        if not shutil.which('shellcheck'):
            self.skipTest('shellcheck not installed')
        subprocess.run(['shellcheck', str(HOOK)], check=True)


if __name__ == '__main__':
    unittest.main()
