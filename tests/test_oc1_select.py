# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Nano Reborn contributors
"""examples/oc1_select: the choice of the device tree with over-current alarm 1, with simulated EEPROMs and start menus."""
import contextlib
import importlib.machinery
import importlib.util
import io
import json
import os
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
from image import kernel, texts                                                  # noqa: E402

SRC = ROOT / 'examples/oc1_select/oc1-select.py'
UNIT = ROOT / 'examples/oc1_select/nano-reborn-oc1-select.service'
spec = importlib.util.spec_from_file_location('oc1_select', SRC)
oc1 = importlib.util.module_from_spec(spec)
spec.loader.exec_module(oc1)

NEW, OLD = '699-13448-0000-400 F.0', '699-13448-0002-200 B.0'
FOLDER = '/boot/nano-reborn/v1169-jnr116'
JIO_DEB = ROOT / ('third_party/sources/nvidia-bsp-r32.7.6/Linux_for_Tegra/nv_tegra/l4t_deb_packages/'
                  'nvidia-l4t-jetson-io_32.7.6-20241104234540_arm64.deb')
JIO_PATCH = ROOT / 'examples/jetson_desktop/jetson-io/0001-jetson-io-linux-7.2.8.patch'


def eeprom(part, fix=True, **change):
    """256 bytes in the public layout; CHANGE: {'b2': 0x10} sets byte 2 before the checksum is made."""
    d = bytearray(256)
    d[0:4] = b'\1\0' + struct.pack('<H', 252)
    d[20:20 + len(part)] = part.encode('latin-1')
    d[50:68] = b'\xff' * 18
    d[150:158] = b'NVCB' + struct.pack('<H', 28) + b'M1'
    for k, v in change.items():
        d[int(k[1:])] = v
    if fix:
        d[255] = oc1.crc8(d[:255])
    return bytes(d)


def tree(size=64):
    return struct.pack('>II', 0xD00DFEED, size) + b'\0' * (size - 8)


def menu_text():
    k = [dict(x, release='7.2.8-' + x['name'].split('-')[1]) for x in kernel.KERNELS]
    return texts.extlinux('modern', 'Modern', 'abc', 'ID', k)


class Crash(BaseException):
    """The power goes away."""


class Board(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=os.environ.get('JNR_TEST_TMP'))
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.conf = self.root / oc1.CONF
        self.backup = self.root / oc1.BACKUP
        self.state = self.root / oc1.STATE
        self.conf.parent.mkdir(parents=True)
        self.menu = menu_text()
        self.conf.write_text(self.menu)
        for k in kernel.KERNELS:
            for t in k['trees']:
                p = self.root / ('boot/nano-reborn/%s/' % k['name'] + kernel.DTB % t)
                p.parent.mkdir(exist_ok=True, parents=True)
                p.write_bytes(tree())
        self.module(NEW)
        for name in ('sync', 'fsync'):          # the whole PC would wait; the tests look at the order of the calls
            p = mock.patch.object(oc1.os, name)
            p.start()
            self.addCleanup(p.stop)

    def module(self, part, **kw):
        self.raw(eeprom(part, **kw))

    def raw(self, data, label=b'module\0'):
        d = self.root / oc1.DEVICE
        (d / 'of_node').mkdir(parents=True, exist_ok=True)
        (d / 'eeprom').write_bytes(data)
        (d / 'of_node/label').write_bytes(label)

    def run_it(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            self.rc = oc1.main(['--root', str(self.root), *args])
        text = out.getvalue() + err.getvalue()
        self.assertEqual(text.count('\n'), 1, text)             # one line for the log, always
        return text

    def changed(self, menu=None):
        """The menu after a change: one FDT line, nothing else."""
        return (menu or self.menu).replace('%s/%s' % (FOLDER, oc1.STOCK), '%s/%s' % (FOLDER, oc1.OC1), 1)

    def untouched(self, why, text=None):
        before = self.conf.read_bytes()
        names = sorted(os.listdir(self.conf.parent))
        out = self.run_it()
        self.assertEqual(self.rc, 0, out)
        self.assertIn('nothing changed', out)
        self.assertIn(why, out)
        self.assertEqual(self.conf.read_bytes(), before)
        self.assertEqual(sorted(os.listdir(self.conf.parent)), names)


class Eeprom(Board):
    def test_checksum(self):
        # 0xA1 is the published check value of this CRC (CRC-8/MAXIM-DOW) for "123456789"
        self.assertEqual(oc1.crc8(b'123456789'), 0xA1)
        self.assertEqual(oc1.crc8(b''), 0)

    def test_versions(self):
        for sku, first in oc1.FIRST.items():
            below = str(int(first) - 1)
            self.assertFalse(oc1.has_alarm(sku, below), sku)
            for v in (first, str(int(first) + 1), '9ZZ', 'A00', 'a00'):
                self.assertTrue(oc1.has_alarm(sku, v), (sku, v))
        self.assertFalse(oc1.has_alarm('0000', '2Z9'))
        self.assertEqual(oc1.has_alarm('0000', '3a0'), oc1.has_alarm('0000', '3A0'))
        with self.assertRaises(oc1.Doubt):
            oc1.has_alarm('0004', '400')

    def test_part_numbers(self):
        for part in (NEW, OLD, '699-83448-0002-000 C.0'):
            for fill in (0, 255):
                d = eeprom(part, **{'b%d' % i: fill for i in range(20 + len(part), 50)})
                self.assertEqual(oc1.part_number(d), (part, part[10:14], part[15:18]))

    def test_every_damaged_byte_is_found(self):
        good = eeprom(NEW)
        for i in range(256):
            for bit in (1, 0x80):
                d = bytearray(good)
                d[i] ^= bit
                with self.assertRaises(oc1.Doubt, msg=i):
                    oc1.part_number(bytes(d))

    def test_doubtful_eeproms(self):
        for data, why in (
                (b'', '0 bytes'), (eeprom(NEW)[:255], '255 bytes'), (eeprom(NEW) + b'\0', '257 bytes'),
                (b'\0' * 256, 'layout 0.0'), (b'\xff' * 256, 'checksum'), (eeprom(NEW, fix=False), 'checksum'),
                (eeprom(NEW, b0=2), 'layout 2.0'), (eeprom(NEW, b1=1), 'layout 1.1'),
                (eeprom(NEW, b2=0), 'data length of 0'), (eeprom(NEW, b2=45), 'data length of 45'),
                (eeprom(NEW, b2=253), 'data length of 253'), (eeprom(NEW, b3=1), 'data length of 508'),
                (eeprom(''), 'no part number'), (eeprom('699-13449-0000-400 D.0'), 'no part number'),
                (eeprom('699-13448-0000-400'), 'no part number'), (eeprom('699-13448-0000-4 0 F.0'), 'no part number'),
                (eeprom('x' + NEW), 'no part number'), (eeprom(NEW + ' x'), 'no part number'),
                (eeprom('699-13448-0000-\xb2\xb2\xb2 F.0'), 'no part number'), (eeprom('699-13448-0000\0-400 F.0'), 'no part number'),
                (eeprom('699-13448-0004-400 F.0'), 'SKU 0004')):
            with self.subTest(why=why):
                self.raw(data)
                self.untouched(why)
        self.assertFalse(self.state.exists())

    def test_other_eeprom_or_none(self):
        self.raw(eeprom(NEW), label=b'system\0')
        self.untouched('not labelled')
        os.unlink(self.root / oc1.DEVICE / 'of_node/label')
        self.untouched('cannot read')
        os.unlink(self.root / oc1.DEVICE / 'eeprom')
        self.untouched('no module EEPROM')

    def test_waits_for_the_driver_but_not_for_ever(self):
        now, path = [0.0], self.root / oc1.DEVICE / 'eeprom'
        data = path.read_bytes()
        path.unlink()

        def sleep(s):
            now[0] += s
            if now[0] == 2:
                path.write_bytes(data)
        with mock.patch.object(oc1.time, 'monotonic', lambda: now[0]), mock.patch.object(oc1.time, 'sleep', sleep):
            self.assertEqual(oc1.read_eeprom(str(self.root), 10), data)
            path.unlink()
            with self.assertRaises(oc1.Doubt):
                oc1.read_eeprom(str(self.root), 10)
        self.assertLess(now[0], 13)


class Choice(Board):
    def test_later_module(self):
        os.chmod(self.conf, 0o640)
        out = self.run_it()
        self.assertEqual(self.rc, 0)
        self.assertIn('module %s has over-current alarm 1, entry jnr-v1169 changed' % NEW, out)
        text = self.conf.read_text()
        self.assertEqual(text, self.changed())
        self.assertEqual(text.count(oc1.OC1), 1)        # the fallback entries keep the tree without the alarm
        self.assertEqual(self.backup.read_text(), self.menu)
        self.assertEqual(self.conf.stat().st_mode & 0o777, 0o640)
        self.assertEqual(sorted(os.listdir(self.conf.parent)), ['extlinux.conf', 'extlinux.conf.oc1-select-backup'])
        ino = self.conf.stat().st_ino
        self.assertIn('already has', self.run_it())
        self.assertEqual(self.conf.stat().st_ino, ino)          # not written again

    def test_older_module(self):
        self.module(OLD)
        self.untouched('does not have over-current alarm 1, entry jnr-v1169 already has')

    def test_module_is_changed(self):
        self.run_it()
        self.module(OLD)
        self.assertIn('changed from', self.run_it())
        self.assertEqual(self.conf.read_text(), self.menu)
        self.assertEqual(self.backup.read_text(), self.changed())
        self.module(NEW)
        self.assertIn('changed from', self.run_it())
        self.assertEqual(self.conf.read_text(), self.changed())

    def test_later_choice_of_the_user_stays(self):
        self.run_it()
        self.conf.write_text(self.menu)
        for _ in range(3):
            self.untouched('by hand')

    def test_tree_that_the_user_chose_on_an_older_module_stays(self):
        self.conf.write_text(self.changed())            # even before the first start
        self.module(OLD)
        self.untouched('by hand')
        self.conf.write_text(self.menu)
        self.run_it()
        self.conf.write_text(self.changed())
        self.untouched('by hand')
        self.module('699-13448-0000-100 A.0')
        self.untouched('by hand')

    def start(self, number, alarm):
        """The board starts: a new mark, and a device tree in use with or without alarm 1."""
        boot = self.root / oc1.BOOT_ID
        boot.parent.mkdir(parents=True, exist_ok=True)
        boot.write_text('start-%d\n' % number)
        node = self.root / oc1.RUNNING / 'oc1'
        node.parent.mkdir(parents=True, exist_ok=True)
        node.mkdir(exist_ok=True) if alarm else node.exists() and node.rmdir()

    def test_start_with_the_new_tree_is_seen(self):
        self.start(1, False)
        self.run_it()
        self.untouched('already has')                   # a second run before the restart decides nothing
        self.assertEqual(json.loads(self.state.read_text())['trial'], 'start-1')
        self.start(2, True)
        self.untouched('already has')
        self.assertNotIn('trial', json.loads(self.state.read_text()))
        self.start(3, False)                            # the fallback entry, chosen later: the default one works, so it stays
        self.untouched('already has')
        self.assertEqual(self.conf.read_text(), self.changed())

    def test_back_when_the_board_did_not_start_with_the_new_tree(self):
        self.start(1, False)
        self.run_it()
        self.start(2, False)                            # the user had to choose the fallback entry
        self.assertIn('would go back', self.run_it('--dry-run'))
        self.assertEqual(self.conf.read_text(), self.changed())
        self.assertIn('went back to', self.run_it())
        self.assertEqual(self.conf.read_text(), self.menu)
        for number in (3, 4):
            self.start(number, False)
            self.untouched('was not started with it')
        self.state.unlink()                             # as the message says
        self.assertIn('changed from', self.run_it())

    def test_nothing_goes_back_when_the_running_tree_is_unknown(self):
        self.start(1, False)
        self.run_it()
        (self.root / oc1.BOOT_ID).write_text('start-2\n')
        (self.root / oc1.RUNNING).rmdir()
        self.untouched('already has')
        self.assertIn('trial', json.loads(self.state.read_text()))

    def test_nothing_goes_back_while_jetson_io_has_the_default_entry(self):
        self.start(1, False)
        self.run_it()
        old = self.conf.read_text()
        (self.root / oc1.JETSON_IO_BACKUP).write_text(old)
        self.conf.write_text(old.replace('DEFAULT jnr-v1169', 'DEFAULT JetsonIO') + JetsonIo.ENTRY % (FOLDER, oc1.OC1[:-4]))
        self.start(2, False)
        self.untouched('already has')

    def test_dry_run_writes_nothing(self):
        out = self.run_it('--dry-run')
        self.assertIn('would change', out)
        self.assertEqual(self.conf.read_text(), self.menu)
        self.assertFalse(self.backup.exists() or self.state.exists())

    def test_off_switch(self):
        off = self.root / oc1.OFF
        off.parent.mkdir(parents=True)
        off.symlink_to('nowhere')                       # a broken link counts too
        self.untouched('switched off')

    def test_tree_must_be_whole(self):
        path = self.root / (FOLDER[1:] + '/' + oc1.OC1)
        for data in (tree()[:40], tree() + b'\0', b'\0' * 64, b''):
            path.write_bytes(data)
            self.untouched('not a whole device tree')
        path.unlink()
        self.untouched('cannot read the device tree')

    def test_damaged_state(self):
        self.state.parent.mkdir(parents=True)
        for text in ('', '{', '[]', '{"tries": "x"}', '\xff'):
            self.state.write_bytes(text.encode('latin-1'))
            self.untouched('is damaged')


class Menus(Board):
    def test_menus_that_stay_as_they_are(self):
        m, fdt = self.menu, '      FDT %s/%s\n' % (FOLDER, oc1.STOCK)
        plain = fdt.replace(oc1.STOCK, 'tegra210-p3450-0000-nvgpu.dtb')
        first = 'LINUX %s/Image\n' % FOLDER
        for text, why in (
                (m.replace(fdt, plain, 1), 'device tree of its own'),
                (m.replace(fdt, '      FDT /boot/my.dtb\n', 1), 'device tree of its own'),
                (m.replace(fdt, fdt.replace('v1169-jnr116', 'v97-jnr97'), 1), 'device tree of its own'),
                (m.replace(fdt, fdt.replace('FDT ', 'FDT ../..'), 1), 'device tree of its own'),
                (m.replace(fdt, '', 1), '0 FDT lines'), (m.replace(fdt, fdt * 2, 1), '2 FDT lines'),
                (m.replace(fdt, fdt + '      FDTOVERLAYS /boot/x.dtbo\n', 1), 'FDTOVERLAYS'),
                (m.replace(fdt, fdt + '      fdtdir /boot/dtb\n', 1), 'FDTDIR'),
                (m.replace(fdt, fdt + '      DEVICETREE /boot/x.dtb\n', 1), 'DEVICETREE'),
                (m.replace(first, 'LINUX /boot/Image\n', 1), 'kernel of the image'),
                (m.replace(first, first + '      KERNEL /boot/Image\n', 1), 'KERNEL'),
                (m.replace('DEFAULT jnr-v1169', 'DEFAULT gone'), 'no default entry'), (m.replace('DEFAULT', '#DEFAULT'), 'no default entry'),
                (m.replace('TIMEOUT', 'DEFAULT jnr-v97\nTIMEOUT'), 'two default entries'), (m + 'DEFAULT jnr-v97\n', 'two default entries'),
                (m + 'ONTIMEOUT jnr-v97\n', 'ONTIMEOUT'), (m + 'INCLUDE /boot/x\n', 'INCLUDE'), (m + 'menu include /boot/x\n', 'include'),
                (m.replace(fdt, fdt + '      MENU DEFAULT\n', 1), 'DEFAULT'),
                (m + '\nLABEL jnr-v1169\n', 'two entries'), (m.replace('\n', '\r\n'), 'characters'), (m + '\0', 'characters'), ('', 'no default entry')):
            with self.subTest(why=why):
                self.assertNotEqual(text, m)
                self.conf.write_bytes(text.encode())
                self.untouched(why)
        self.conf.write_bytes(m.encode() + b'\xff')
        self.untouched('not a text file')

    def test_an_entry_of_the_user_is_left_alone(self):
        mine = '\nLABEL mine\n      LINUX /boot/Image\n      FDT /boot/mine.dtb\n'
        self.conf.write_text(self.menu.replace('DEFAULT jnr-v1169', 'DEFAULT mine') + mine)
        self.untouched('entry mine')
        self.conf.write_text(self.menu + mine)          # not the default one: the entry of the image is chosen as before
        self.run_it()
        self.assertEqual(self.conf.read_text(), self.changed() + mine)

    def test_fallback_kernel_as_default(self):
        self.conf.write_text(self.menu.replace('DEFAULT jnr-v1169', 'DEFAULT jnr-v97'))
        self.untouched('cannot read the device tree')           # it has no such tree

    def test_spelling_that_the_boot_loader_takes_too(self):
        m = '# a note\ndefault  a b\nlabel a b\n\tmenu label x FDT y\n\tLinux %s/Image\n\tfdt   %s/%s  \n\n  # FDT x\n\tAPPEND FDT=1' % (
            FOLDER, FOLDER, oc1.STOCK)
        self.conf.write_text(m)
        self.assertIn('changed from', self.run_it())
        self.assertEqual(self.conf.read_text(), self.changed(m))

    def test_a_word_of_the_top_level_ends_an_entry(self):
        m = oc1.Menu(b'DEFAULT a\nLABEL a\nFDT x\nPROMPT 0\nFDT y\n')
        self.assertEqual(m.one('a', 'fdt').value, 'x')

    def test_link_folder_or_signed(self):
        sig = self.root / (oc1.CONF + '.sig')
        sig.write_text('')
        self.untouched('signed')
        sig.unlink()
        real = self.conf.with_name('real')
        self.conf.rename(real)
        self.conf.symlink_to('real')
        self.untouched('not a plain file')


class PowerLoss(Board):
    CALLS = ('open', 'fsync', 'fchmod', 'fchown', 'link', 'replace', 'unlink', 'sync', 'makedirs')

    def broken(self, stop, error, after):
        """Run with the system call number STOP failing with ERROR, before or after its effect. True: it was reached."""
        count = [0]

        def wrap(real):
            def call(*a, **kw):
                count[0] += 1
                if count[0] != stop:
                    return real(*a, **kw)
                if after:
                    real(*a, **kw)
                raise error
            return call
        with contextlib.ExitStack() as s:
            for n in self.CALLS:
                s.enter_context(mock.patch.object(oc1.os, n, wrap(getattr(os, n))))
            with contextlib.suppress(Crash):
                self.run_it()
        return count[0] >= stop

    def every_stop(self, error):
        for after in (False, True):
            stop = 1
            while True:
                for p in list(self.conf.parent.iterdir()) + [self.state, Path(str(self.state) + '.new')]:
                    p.unlink(missing_ok=True)
                self.conf.write_text(self.menu)
                if not self.broken(stop, error, after):
                    break
                yield stop, after
                stop += 1
            self.assertGreater(stop, 15)

    def test_the_menu_is_whole_after_a_power_loss_at_any_call(self):
        # after a crash Python still runs the clean-up code; that only takes temporary files away, so files that a real
        # power loss leaves behind are put there by the next test
        for stop, after in self.every_stop(Crash()):
            with self.subTest(stop=stop, after=after):
                self.assertIn(self.conf.read_text(), (self.menu, self.changed()))
                self.run_it()
                self.assertEqual(self.rc, 0)
                self.assertEqual(self.conf.read_text(), self.changed())
                self.assertTrue(json.loads(self.state.read_text())['done'])

    def test_a_write_error_changes_nothing_or_everything(self):
        for stop, after in self.every_stop(OSError(28, 'No space left on device')):
            with self.subTest(stop=stop, after=after):
                self.assertIn(self.conf.read_text(), (self.menu, self.changed()))
                self.run_it()
                self.assertEqual(self.conf.read_text(), self.changed())

    def test_edit_by_hand_after_a_try_that_did_not_end(self):
        """The menu was changed, the power went away before the note about it, and the user put the old line back."""
        real, count = oc1.save_state, [0]

        def save(*a):
            count[0] += 1
            if count[0] == 2:
                raise Crash()
            real(*a)
        with mock.patch.object(oc1, 'save_state', save), contextlib.suppress(Crash):
            self.run_it()
        self.assertEqual(self.conf.read_text(), self.changed())
        self.conf.write_text(self.menu)
        for _ in range(3):
            self.untouched('by hand')

    def test_leftovers_of_a_power_loss(self):
        (self.conf.parent / 'extlinux.conf.oc1-select-new').write_text('half a fi')
        os.link(self.conf, str(self.conf) + '.oc1-select-link')
        os.link(self.conf, self.backup)                 # stopped after the backup was made: one file with two names
        self.run_it()
        self.assertEqual(self.conf.read_text(), self.changed())
        self.assertEqual(self.backup.read_text(), self.menu)
        self.assertEqual(sorted(os.listdir(self.conf.parent)), ['extlinux.conf', 'extlinux.conf.oc1-select-backup'])

    def test_order_of_the_writes(self):
        """The new file is synced before the name moves, the old file keeps a name, and the end is synced again."""
        log = []

        def note(name, real):
            def call(*a, **kw):
                log.append((name, *(os.path.basename(str(x)) for x in a if isinstance(x, str))))
                return real(*a, **kw)
            return call
        ino = self.conf.stat().st_ino
        with mock.patch.object(oc1.os, 'sync', note('sync', os.sync)), mock.patch.object(oc1.os, 'replace', note('replace', os.replace)), \
                mock.patch.object(oc1.os, 'link', note('link', os.link)):
            self.run_it()
        c = 'extlinux.conf'
        self.assertEqual([x for x in log if 'oc1-select.json' not in x], [
            ('link', c, c + '.oc1-select-link'), ('replace', c + '.oc1-select-link', c + '.oc1-select-backup'), ('sync',),
            ('replace', c + '.oc1-select-new', c), ('sync',)])
        self.assertEqual(self.backup.stat().st_ino, ino)        # the same blocks on the card, not a copy

    def test_change_by_someone_else_at_the_same_time(self):
        def edit():
            self.conf.write_text(self.menu + '# edited\n')
        with mock.patch.object(oc1.os, 'sync', edit):
            self.assertIn('changed while this program worked', self.run_it())
        self.assertEqual(self.conf.read_text(), self.menu + '# edited\n')

    def test_it_gives_up_after_three_tries(self):
        with mock.patch.object(oc1, 'replace_menu', side_effect=OSError(30, 'Read-only file system')) as m:
            for _ in range(oc1.TRIES):
                self.run_it()
                self.assertEqual(self.rc, 1)
            self.untouched('could not be changed 3 times')
            self.assertEqual(m.call_count, 3)

    def test_no_change_when_the_note_cannot_be_written(self):
        with mock.patch.object(oc1, 'save_state', side_effect=OSError(28, 'No space left on device')):
            self.run_it()
        self.assertEqual(self.rc, 1)
        self.assertEqual(self.conf.read_text(), self.menu)


class JetsonIo(Board):
    ENTRY = ('\nLABEL JetsonIO\n\tMENU LABEL Custom Header Config: <HDR40 User Custom>\n\tLINUX %s/Image\n'
             '\tFDT /boot/%s-user-custom.dtb\n\tINITRD /boot/nano-reborn/initrd-xusb-fw.img\n\tAPPEND root=x\n')

    def after_jetson_io(self, made_from):
        """The files as Jetson-IO leaves them."""
        old = self.conf.read_text()
        (self.root / oc1.JETSON_IO_BACKUP).write_text(old)
        self.conf.write_text(old.replace('DEFAULT jnr-v1169', 'DEFAULT JetsonIO') + self.ENTRY % (FOLDER, made_from[:-4]))
        return self.conf.read_text()

    def test_entry_of_jetson_io_stays(self):
        self.run_it()
        self.after_jetson_io(oc1.OC1)
        self.untouched('already has')
        self.assertNotIn('run Jetson-IO again', self.run_it())

    def test_base_entry_follows_the_module(self):
        for part, start, want in ((NEW, self.menu, self.changed()), (OLD, self.changed(), self.menu)):
            with self.subTest(part=part):
                self.conf.write_text(self.menu)
                self.module(NEW if part == OLD else OLD)
                self.run_it()                                   # the module that was there before
                self.assertEqual(self.conf.read_text(), start)
                text = self.after_jetson_io(oc1.STOCK if part == NEW else oc1.OC1)
                self.module(part)
                out = self.run_it()
                self.assertIn('entry jnr-v1169 changed', out)
                self.assertIn('run Jetson-IO again', out)
                tail = text[len(start) - len('jnr-v1169') + len('JetsonIO'):]
                self.assertTrue(tail.startswith('\nLABEL JetsonIO\n'))
                self.assertEqual(self.conf.read_text(), want.replace('DEFAULT jnr-v1169', 'DEFAULT JetsonIO') + tail)
                self.assertIn('run Jetson-IO again', self.run_it())
                self.state.unlink()

    def test_doubts(self):
        text = self.after_jetson_io(oc1.STOCK)
        saved = self.root / oc1.JETSON_IO_BACKUP
        good = saved.read_text()
        saved.write_text(good.replace('jnr-v1169', 'other'))
        self.untouched('is gone')
        saved.write_text(text)
        self.untouched('is gone')
        saved.write_text(good)
        self.conf.write_text(text.replace('/boot/tegra210-p3450-0000-nvgpu-argus-user-custom.dtb', '/boot/mine/x.dtb'))
        self.untouched('device tree of its own')
        self.conf.write_text(text)
        saved.unlink()
        self.untouched('there is no ')

    @unittest.skipUnless(JIO_DEB.exists() and (ROOT / '.local/toolchain/usr/bin/fdtoverlay').exists(),
                         'needs the R32.7.6 packages and the user tools')
    def test_merge_with_the_real_jetson_io_keeps_the_alarm(self):
        """Jetson-IO's own functions choose the tree, merge an overlay and add the entry, on small device trees."""
        jio = self.root / 'jio'
        subprocess.run(['dpkg-deb', '-x', str(JIO_DEB), str(jio)], check=True)
        jio /= 'opt/nvidia/jetson-io'
        subprocess.run(['patch', '-s', '-p1', '--fuzz=0', '-d', str(jio), '-i', str(JIO_PATCH)], check=True)
        env = str(ROOT / 'tools/with-env')
        base = ('/dts-v1/;\n/ {\n\tcompatible = "nvidia,p3450-0000";\n\tmodel = "m";\n\tt: thermal-sensor@700e2000 {\n\t\tthrottle-cfgs {\n'
                '\t\t\theavy { };\n%s\t\t};\n\t};\n\tpinmux: pinmux@700008d4 { };\n};\n')

        def dtc(text, path):
            subprocess.run([env, 'dtc', '-q', '-@', '-O', 'dtb', '-o', str(path)], input=text, text=True, check=True)
        folder = self.root / FOLDER[1:]
        dtc(base % '', folder / oc1.STOCK)
        dtc(base % '\t\t\toc1 { nvidia,priority = <50>; };\n', folder / oc1.OC1)
        dtc('/dts-v1/;\n/plugin/;\n&pinmux { header { x; }; };\n', self.root / 'boot/h.dtbo')
        # the boot loader's paths begin with /boot, the test's with the test folder
        code = '''
import os, sys
sys.path.insert(0, sys.argv[1]); root = sys.argv[2]
from Jetson import board
from Linux import extlinux
real = board._board_read_fdts
board._board_read_fdts = lambda conf: (lambda d, f: (d, {k: root + v for k, v in f.items()}))(*real(conf))
conf = root + '/boot/extlinux/extlinux.conf'
b = object.__new__(board.Board); b.appdir = None; b.bootdir = root + '/boot'
b.dtb = board._board_get_default_fdt(conf, 'nvidia,p3450-0000', 'm')
out = b.gen_dtb_filename('user-custom', b.bootdir)
board.dtc.overlay(b.dtb, out, [root + '/boot/h.dtbo'])
extlinux.add_entry(conf, 'JetsonIO', 'x', out[len(root):], True)
print(out)
'''

        def jetson_io():
            r = subprocess.run([env, sys.executable, '-B', '-c', code, str(jio), str(self.root)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            out = r.stdout.split()[-1]
            nodes = subprocess.run([env, 'fdtget', '-l', out, '/thermal-sensor@700e2000/throttle-cfgs'],
                                   capture_output=True, text=True, check=True).stdout.split()
            self.assertIn('header', subprocess.run([env, 'fdtget', '-l', out, '/pinmux@700008d4'], capture_output=True, text=True).stdout)
            return os.path.basename(out), nodes

        self.module(OLD)
        self.run_it()
        self.assertEqual(jetson_io(), (oc1.STOCK[:-4] + '-user-custom.dtb', ['heavy']))
        self.module(NEW)                # the card moves to a later module, then Jetson-IO runs again
        self.assertIn('run Jetson-IO again', self.run_it())
        name, nodes = jetson_io()
        self.assertEqual((name, sorted(nodes)), (oc1.OC1[:-4] + '-user-custom.dtb', ['heavy', 'oc1']))
        self.assertIn('DEFAULT JetsonIO\n', self.conf.read_text())
        self.assertEqual(self.conf.read_text().count('LABEL JetsonIO'), 1)
        self.untouched('already has')
        self.module(OLD)                # and back
        self.assertIn('run Jetson-IO again', self.run_it())
        self.assertEqual(jetson_io(), (oc1.STOCK[:-4] + '-user-custom.dtb', ['heavy']))


class Installed(unittest.TestCase):
    def test_names_and_versions_of_the_kernel_patch(self):
        patch = next((ROOT / 'kernel/patches/bsp-7.2').glob('0206-*')).read_text()
        self.assertIn('+++ b/arch/arm64/boot/dts/nvidia/' + oc1.OC1[:-4] + '.dts', patch)
        self.assertIn('#include "%s"' % oc1.STOCK.replace('.dtb', '.dts'), patch)
        for sku, first in oc1.FIRST.items():
            self.assertIn('3448-%s-%s' % (sku, first), patch)
        self.assertEqual(kernel.KERNELS[0]['dtb'], oc1.STOCK)

    def test_unit(self):
        doc = json.loads((ROOT / 'manifests/image-parts.json').read_text())
        part = next(p for p in doc['parts'] if p['name'] == 'kernels')
        files = {f['to']: f for f in part['files']}
        unit = UNIT.read_text()
        program = next(l for l in unit.splitlines() if l.startswith('ExecStart=')).split()[2]
        self.assertEqual(files[program]['from'], str(SRC.relative_to(ROOT)))
        self.assertIn('/usr/lib/systemd/system/' + UNIT.name, files)
        self.assertEqual(list(part['links'].values()), ['/usr/lib/systemd/system/' + UNIT.name])
        self.assertIn('ConditionPathExists=!/%s\n' % oc1.OFF, unit)
        self.assertIn('ConditionFirmware=device-tree-compatible(nvidia,p3450-0000)\n', unit)
        for word in ('Type=oneshot', 'RemainAfterExit=yes', 'Restart=no'):
            self.assertIn(word + '\n', unit)

    def test_it_starts_no_program(self):
        text = SRC.read_text()
        for word in ('subprocess', 'os.system', 'reboot', 'exec'):
            self.assertNotIn(word, text)


if __name__ == '__main__':
    unittest.main()
