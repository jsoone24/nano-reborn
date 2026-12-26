# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Nano Reborn contributors
"""The GBM backend with a CPU-writable cursor, run in the libgbm of this computer.

The normal backend and the display driver are stand-ins, so this shows that the code follows the public interface. It
does not show that NVIDIA's backend accepts it; that needs the board.
"""
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
HERE = ROOT / 'examples/graphics_desktop/gbm_cursor'
WARNINGS = ['-std=gnu11', '-Wall', '-Wextra', '-Werror', '-I', str(HERE / 'include')]


def libgbm():
    for name in ('/usr/lib/x86_64-linux-gnu/libgbm.so.1', '/usr/lib/aarch64-linux-gnu/libgbm.so.1'):
        if os.path.exists(name):
            return name
    return None


@unittest.skipUnless(shutil.which('gcc') and libgbm(), 'needs gcc and libgbm.so.1')
class CursorBackendTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = Path(tempfile.mkdtemp())
        cls.addClassCleanup(shutil.rmtree, cls.dir)
        cls.backends = cls.dir / 'gbm'
        cls.backends.mkdir()
        san = ['-g', '-fsanitize=undefined', '-fno-sanitize-recover=all']
        for source, out, extra in (
                (HERE / 'jnr-cursor-gbm.c', cls.backends / 'jnr-cursor_gbm.so',
                 ['-shared', '-fPIC', '-fvisibility=hidden', '-pthread']),
                (HERE / 'test/fake_tegra_gbm.c', cls.backends / 'tegra_gbm.so', ['-shared', '-fPIC']),
                (HERE / 'test/test_cursor.c', cls.dir / 'test_cursor', ['-rdynamic', libgbm()])):
            subprocess.run(['gcc'] + WARNINGS + san + ['-o', str(out), str(source)] + extra, check=True)

    def run_test(self, **environment):
        return subprocess.run([str(self.dir / 'test_cursor')], capture_output=True, text=True, timeout=60,
                              env=dict({'PATH': '/usr/bin:/bin', 'GBM_BACKENDS_PATH': str(self.backends)}, **environment))

    def test_cursor_through_libgbm(self):
        r = self.run_test(GBM_BACKEND='jnr-cursor', JNR_CURSOR_DEBUG='1')
        self.assertEqual((r.returncode, r.stdout), (0, 'all checks passed\n'), r.stderr)
        self.assertIn("jnr-cursor: in use in front of the 'nvidia' backend\n", r.stderr)
        self.assertIn('jnr-cursor: cursor buffer 64x64, 256 bytes a line, RGBA8888\n', r.stderr)

    def test_the_test_fails_without_the_backend(self):
        r = self.run_test()
        self.assertEqual(r.returncode, 1)
        self.assertIn('gbm_device_is_format_supported', r.stdout)

    def test_missing_normal_backend(self):
        alone = self.dir / 'alone'
        alone.mkdir()
        shutil.copy(self.backends / 'jnr-cursor_gbm.so', alone)
        r = self.run_test(GBM_BACKEND='jnr-cursor', GBM_BACKENDS_PATH=str(alone))
        self.assertEqual((r.returncode, r.stdout), (2, 'no device\n'))      # no crash; libgbm finds no backend at all

    def test_only_the_backend_entry_is_exported(self):
        r = subprocess.run(['nm', '-D', '--defined-only', str(self.backends / 'jnr-cursor_gbm.so')],
                           capture_output=True, text=True, check=True)
        self.assertEqual([line.split()[-1] for line in r.stdout.splitlines()], ['gbmint_get_backend'])

    def test_only_the_shell_uses_it(self):
        t = (HERE / '50-jnr-cursor.conf').read_text()
        self.assertEqual(re.findall(r'^[^#].*$', t, re.M), ['[Service]', 'Environment=GBM_BACKEND=jnr-cursor'])

    def test_a_backend_that_cannot_be_used_is_skipped(self):
        """libgbm then does what it does without GBM_BACKEND: the normal backend, and no hardware cursor."""
        without = self.run_test()
        self.assertEqual(without.returncode, 1)
        good = (self.backends / 'jnr-cursor_gbm.so').read_bytes()
        other_machine = bytearray(good)
        other_machine[18:20] = b'\xf3\x00'         # e_machine: RISC-V (elf.h)
        # A file that is cut short is not in this list: it kills the program (see LoginScreenTest).
        bad = {'missing': None, 'empty': b'', 'not a library': b'x' * 4096,
               'for another machine': bytes(other_machine),
               'no entry': 'int nothing;', 'missing symbol': 'extern int not_there(void); int (*p)(void) = not_there;',
               'missing library': 'int nothing;'}
        for name, content in bad.items():
            with self.subTest(name):
                d = Path(tempfile.mkdtemp(dir=self.dir))
                shutil.copy(self.backends / 'tegra_gbm.so', d)
                out = d / 'jnr-cursor_gbm.so'
                if isinstance(content, bytes):
                    out.write_bytes(content)
                elif content:
                    (d / 'bad.c').write_text(content)
                    extra = []
                    if name == 'missing library':
                        subprocess.run(['gcc', '-shared', '-fPIC', '-Wl,-soname,libgone.so',
                                        '-o', str(d / 'libgone.so'), str(d / 'bad.c')], check=True)
                        extra = ['-Wl,--no-as-needed', str(d / 'libgone.so')]
                    subprocess.run(['gcc', '-shared', '-fPIC', '-o', str(out), str(d / 'bad.c')] + extra, check=True)
                    (d / 'libgone.so').unlink(missing_ok=True)
                r = self.run_test(GBM_BACKEND='jnr-cursor', GBM_BACKENDS_PATH=str(d))
                self.assertEqual((r.returncode, r.stdout), (without.returncode, without.stdout), r.stderr)


class LoginScreenTest(unittest.TestCase):
    """The start of the login screen's gnome-shell, with stand-ins for the files it uses."""
    CONF = '/usr/lib/systemd/user/org.gnome.Shell@wayland.service.d/50-jnr-cursor.conf'
    LIBRARY = '/usr/lib/aarch64-linux-gnu/gbm/jnr-cursor_gbm.so'
    SHELL = '/usr/bin/gnome-shell'

    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root)
        self.text = (ROOT / 'examples/graphics_desktop/gnome/edition/jnr-gdm-shell').read_text()
        self.script = self.root / 'jnr-gdm-shell'
        text = self.text
        for name in (self.CONF, self.LIBRARY, self.SHELL):
            text = text.replace(name, str(self.root) + name)
            (self.root / name[1:]).parent.mkdir(parents=True, exist_ok=True)
            (self.root / name[1:]).write_text('')
        self.script.write_text(text)
        shell = self.root / self.SHELL[1:]
        shell.write_text('#!/bin/sh\necho "pid $$"\necho "arguments $*"\nenv\n')
        shell.chmod(0o755)

    def start(self, mode, **environment):
        env = dict({'PATH': '/usr/bin:/bin'}, **environment)
        if mode:
            env['GNOME_SHELL_SESSION_MODE'] = mode
        p = subprocess.Popen(['sh', str(self.script), 'one', 'two words'], stdout=subprocess.PIPE, text=True, env=env)
        lines = p.communicate(timeout=30)[0].splitlines()
        self.assertEqual((p.returncode, lines[0]), (0, 'pid %d' % p.pid))
        added = dict(x.split('=', 1) for x in lines[2:])
        for name in ('PWD', 'SHLVL', '_', 'OLDPWD'):
            added.pop(name, None)
        return lines[1], {k: v for k, v in added.items() if env.get(k) != v}

    def test_login_screen_gets_the_backend_and_nothing_else(self):
        self.assertEqual(self.start('gdm'), ('arguments --no-x11 one two words', {'GBM_BACKEND': 'jnr-cursor'}))

    def test_it_starts_without_the_files(self):
        for name in (self.LIBRARY, self.CONF):
            (self.root / name[1:]).unlink()
            self.assertEqual(self.start('gdm'), ('arguments --no-x11 one two words', {}), name)

    def test_dangling_link_counts_as_missing(self):
        library = self.root / self.LIBRARY[1:]
        library.unlink()
        library.symlink_to('gone')
        self.assertEqual(self.start('gdm')[1], {})

    @unittest.skipUnless(shutil.which('gcc'), 'needs gcc')
    def test_library_that_is_cut_short(self):
        library = self.root / self.LIBRARY[1:]
        subprocess.run(['gcc'] + WARNINGS + ['-shared', '-fPIC', '-pthread', '-o', str(library),
                                             str(HERE / 'jnr-cursor-gbm.c')], check=True)
        self.assertEqual(self.start('gdm')[1], {'GBM_BACKEND': 'jnr-cursor'})
        library.write_bytes(library.read_bytes()[:2000])
        r = subprocess.run(['/usr/bin/true'], env={'LD_PRELOAD': str(library)}, stderr=subprocess.DEVNULL)
        self.assertLess(r.returncode, 0)            # loading it is fatal, so libgbm would never get to the next backend
        self.assertEqual(self.start('gdm'), ('arguments --no-x11 one two words', {}))

    def test_other_modes_do_not_get_it(self):
        for mode in ('initial-setup', 'ubuntu', None):
            arguments, added = self.start(mode)
            self.assertEqual((arguments, list(added)), ('arguments one two words', ['PATH']), mode)

    def test_paths_are_those_of_the_image(self):
        from scripts.image import parts, steps
        for edition in ('full', 'modern'):
            files = {f['to']: f for p in parts.load(edition)[1] for f in p.get('files', [])}
            self.assertEqual(files[self.CONF]['from'], 'examples/graphics_desktop/gbm_cursor/50-jnr-cursor.conf')
            self.assertEqual(files['/usr/libexec/jnr-gdm-shell']['mode'], '0755')
            entry = files['/usr/share/gdm/greeter/applications/org.gnome.Shell.desktop']['from']
            self.assertIn('\nExec=/usr/libexec/jnr-gdm-shell\n', (ROOT / entry).read_text())
        self.assertEqual(self.LIBRARY, steps.MULTIARCH + '/gbm/jnr-cursor_gbm.so')
        for name in (self.CONF, self.LIBRARY, self.SHELL):
            self.assertIn(name, self.text)


if __name__ == '__main__':
    unittest.main()
