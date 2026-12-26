#!/usr/bin/python3
# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Nano Reborn contributors
"""Choose the device tree of the default start entry from the part number of the Nano module.

Later modules have over-current alarm 1, older ones do not. The part number in the module EEPROM says which one this is.
The program writes the FDT line of one entry in /boot/extlinux/extlinux.conf, for the next start. It does not restart the
board. When anything is not as expected it changes nothing and says why.

When the next start of the board uses another device tree, for example because the user had to choose the fallback entry, the
old tree is put back and stays.

Off switch: create /etc/nano-reborn/oc1-select.off. The start menu then stays as it is.
"""
import argparse
import collections
import json
import os
import re
import stat
import struct
import sys
import time

STOCK = 'tegra210-p3450-0000-nvgpu-argus.dtb'
OC1 = 'tegra210-p3450-0000-nvgpu-argus-oc1.dtb'
# Lowest version of each SKU of board 3448 that has alarm 1: fragment 13 of tegra210-porg-plugin-manager.dtsi, R32.7.6.
FIRST = {'0000': '300', '0002': '300', '0003': '400'}

DEVICE = 'sys/bus/i2c/devices/2-0050'
CONF = 'boot/extlinux/extlinux.conf'
BACKUP = CONF + '.oc1-select-backup'
JETSON_IO_BACKUP = CONF + '.jetson-io-backup'
STATE = 'var/lib/nano-reborn/oc1-select.json'
OFF = 'etc/nano-reborn/oc1-select.off'
RUNNING = 'proc/device-tree/thermal-sensor@700e2000/throttle-cfgs'
BOOT_ID = 'proc/sys/kernel/random/boot_id'
TRIES = 3

PART = re.compile(r'699-[18]3448-(\d{4})-([0-9A-Za-z]{3}) [A-Z]\.\d')
LINUX = re.compile(r'(/boot/nano-reborn/[A-Za-z0-9._-]+)/Image')
MERGED = re.compile(r'/boot/[^/]+-user-custom\.dtb')
# the words that U-Boot takes as part of an entry; any other word ends it (parse_label in cmd/pxe_utils.c)
IN_ENTRY = {'menu', 'kernel', 'linux', 'localboot', 'append', 'initrd', 'devicetree', 'fdt', 'devicetreedir', 'fdtdir',
            'fdtoverlays', 'ipappend'}

Line = collections.namedtuple('Line', 'number value')


class Doubt(Exception):
    """Something is not as expected: change nothing."""


# -- module EEPROM ----------------------------------------------------------------------------------------------------
def crc8(data):
    """CRC-8 with the constant 0x8C, lowest bit first, start value 0."""
    crc = 0
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = crc >> 1 ^ (0x8C if crc & 1 else 0)
    return crc


def part_number(data):
    """(whole text, SKU, version) of the part number in the 256 bytes of a module EEPROM."""
    if len(data) != 256:
        raise Doubt('the module EEPROM has %d bytes, not 256' % len(data))
    if crc8(data[:255]) != data[255]:
        raise Doubt('the checksum of the module EEPROM is wrong')
    if data[0] != 1 or data[1] != 0:
        raise Doubt('the module EEPROM has layout %d.%d, not 1.0' % (data[0], data[1]))
    length = struct.unpack_from('<H', data, 2)[0]
    if not 50 <= 4 + length <= 256:
        raise Doubt('the module EEPROM gives a data length of %d' % length)
    raw = data[20:50].rstrip(b'\0\xff')
    text = raw.decode('ascii', 'replace')
    m = PART.fullmatch(text)
    if not m:
        raise Doubt('the module EEPROM has no part number of a Nano module: %s' % ascii(text))
    return text, m[1], m[2]


def has_alarm(sku, version):
    """Compare versions as the R32 kernel does: digit by digit, letters after 9, no difference between a and A."""
    if sku not in FIRST:
        raise Doubt('no rule for SKU %s' % sku)
    return [int(c, 36) for c in version] >= [int(c, 36) for c in FIRST[sku]]


def read_eeprom(root, wait):
    """Read the module EEPROM. Its driver is a module, so the file may come a little later than this program."""
    device = os.path.join(root, DEVICE)
    end = time.monotonic() + wait
    while not os.path.exists(device + '/eeprom'):
        if time.monotonic() >= end:
            raise Doubt('there is no module EEPROM at I2C bus 2, address 0x50')
        time.sleep(0.25)
    try:
        with open(device + '/of_node/label', 'rb') as f:
            label = f.read(64).rstrip(b'\0')
        if label != b'module':
            raise Doubt('the EEPROM at I2C bus 2, address 0x50 is not labelled as the one of the module')
        with open(device + '/eeprom', 'rb') as f:
            return f.read(257)
    except OSError as e:
        raise Doubt('cannot read the module EEPROM: %s' % e)


# -- start menu -------------------------------------------------------------------------------------------------------
class Menu:
    """The lines of an extlinux.conf that matter here, read as U-Boot reads them."""

    def __init__(self, data):
        try:
            text = data.decode('utf-8')
        except UnicodeDecodeError:
            raise Doubt('the start menu is not a text file')
        if '\r' in text or '\0' in text:
            raise Doubt('the start menu has characters that do not belong there')
        self.lines = text.split('\n')
        self.default = None
        self.entries = {}
        entry = None
        for number, line in enumerate(self.lines):
            words = line.split(None, 1)
            if not words or words[0].startswith('#'):
                continue
            key, value = words[0].lower(), words[1].strip() if len(words) > 1 else ''
            if key in ('include', 'ontimeout') or key == 'menu' and value.lower().split()[:1] in (['include'], ['default']):
                raise Doubt('the start menu uses %s' % ' '.join(line.split()[:2]))
            if key == 'default':
                if self.default is not None:
                    raise Doubt('the start menu names two default entries')
                self.default = value
            if key == 'label':
                if value in self.entries:
                    raise Doubt('the start menu has two entries %s' % ascii(value))
                entry = self.entries[value] = {}
            elif key not in IN_ENTRY:
                entry = None
            elif entry is not None:
                entry.setdefault(key, []).append(Line(number, value))
        if self.default not in self.entries:
            raise Doubt('the start menu has no default entry')

    def one(self, name, key):
        found = self.entries[name].get(key, [])
        if len(found) != 1:
            raise Doubt('entry %s has %d %s lines' % (name, len(found), key.upper()))
        return found[0]

    def with_fdt(self, name, path):
        """The bytes of the file with another path in the FDT line of one entry. Nothing else changes."""
        line = self.one(name, 'fdt')
        lines = list(self.lines)
        head, tail = lines[line.number].rsplit(line.value, 1)
        lines[line.number] = head + path + tail
        return '\n'.join(lines).encode()


def pick_entry(menu, saved):
    """(name, folder, file name) of the entry to look after. SAVED gives the bytes of Jetson-IO's copy of the menu.

    After Jetson-IO has run, the default entry is its own one. That one stays as it is. The entry it was made from is
    looked after, because the next run of Jetson-IO starts from the device tree of that entry."""
    name = menu.default
    if name == 'JetsonIO' and MERGED.fullmatch(menu.one(name, 'fdt').value):
        name = Menu(saved()).default
        if name == 'JetsonIO' or name not in menu.entries:
            raise Doubt('the entry that Jetson-IO started from is gone')
    for key in ('kernel', 'devicetree', 'fdtdir', 'devicetreedir', 'fdtoverlays', 'localboot'):
        if key in menu.entries[name]:
            raise Doubt('entry %s was changed: it has a %s line' % (name, key.upper()))
    kernel, fdt = LINUX.fullmatch(menu.one(name, 'linux').value), menu.one(name, 'fdt').value
    if not kernel:
        raise Doubt('entry %s does not start a kernel of the image' % name)
    folder, _, tree = fdt.rpartition('/')
    if folder != kernel[1] or tree not in (STOCK, OC1):
        raise Doubt('entry %s has a device tree of its own: %s' % (name, ascii(fdt)))
    return name, folder, tree


def check_tree(path):
    """The device tree must be a whole one: a start with a missing or cut file would fail."""
    try:
        with open(path, 'rb') as f:
            size, head = os.fstat(f.fileno()).st_size, f.read(8)
    except OSError as e:
        raise Doubt('cannot read the device tree: %s' % e)
    if len(head) != 8 or struct.unpack('>II', head) != (0xD00DFEED, size):
        raise Doubt('%s is not a whole device tree' % path)


# -- files ------------------------------------------------------------------------------------------------------------
def read_plain(path):
    """The bytes of a regular file; a link could lead to a file that something else looks after."""
    if not os.path.lexists(path):
        raise Doubt('there is no %s' % path)
    if not stat.S_ISREG(os.lstat(path).st_mode):
        raise Doubt('%s is not a plain file' % path)
    with open(path, 'rb') as f:
        return f.read()


def remove(path):
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass


def write_new(path, data, like=None):
    """Write DATA to a new file and wait until it is on the card."""
    remove(path)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with open(fd, 'wb') as f:
        f.write(data)
        f.flush()
        if like:
            os.fchown(fd, like.st_uid, like.st_gid)
        os.fchmod(fd, stat.S_IMODE(like.st_mode) if like else 0o644)
        os.fsync(fd)


def sync_folder(path):
    fd = os.open(os.path.dirname(path), os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def replace_menu(path, backup, old, new):
    """Put NEW in the place of the start menu; the file before stays as BACKUP.

    U-Boot reads the card without the ext4 journal. So a journal entry is not enough, the blocks in their final place
    count. The new file is there (first sync) before the name points to it (second sync), and the old file is never
    freed, because the backup is a second name of it. A power loss at any point leaves the old menu or the new one."""
    temp, link = path + '.oc1-select-new', path + '.oc1-select-link'
    before = os.lstat(path)
    try:
        write_new(temp, new, before)
        remove(link)
        os.link(path, link)
        os.replace(link, backup)
        remove(link)                    # rename leaves both names when they already were the same file
        os.sync()
        now = os.lstat(path)
        if now.st_ino != before.st_ino or read_plain(path) != old or read_plain(temp) != new:
            raise Doubt('the start menu changed while this program worked')
        os.replace(temp, path)
        sync_folder(path)
        os.sync()
    finally:
        remove(temp)
        remove(link)


def load_state(path):
    if not os.path.lexists(path):
        return {}
    try:
        data = json.loads(read_plain(path))
    except ValueError:
        data = None
    if not isinstance(data, dict) or not isinstance(data.get('tries', 0), int):
        raise Doubt('%s is damaged; delete it to start again' % path)
    return data


def save_state(path, state):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    temp = path + '.new'
    write_new(temp, (json.dumps(state, sort_keys=True) + '\n').encode())
    os.replace(temp, path)
    sync_folder(path)


def this_start(root):
    """(mark of this start of the board, True when its device tree has alarm 1), or (None, None) when that is unknown."""
    try:
        with open(os.path.join(root, BOOT_ID)) as f:
            boot = f.read().strip()
        return (boot, 'oc1' in os.listdir(os.path.join(root, RUNNING))) if boot else (None, None)
    except OSError:
        return None, None


# -- main -------------------------------------------------------------------------------------------------------------
def select(root, wait=0, dry_run=False):
    """Do the work and return the line for the log."""
    at = lambda p: os.path.join(root, p)
    if os.path.lexists(at(OFF)):
        return 'switched off by /%s, nothing changed' % OFF
    part, sku, version = part_number(read_eeprom(root, wait))
    alarm = has_alarm(sku, version)
    tree = OC1 if alarm else STOCK
    old = read_plain(at(CONF))
    menu = Menu(old)
    name, folder, current = pick_entry(menu, lambda: read_plain(at(JETSON_IO_BACKUP)))
    if os.path.lexists(at(CONF + '.sig')):
        raise Doubt('the start menu is signed')
    about = 'module %s %s over-current alarm 1' % (part, 'has' if alarm else 'does not have')
    note = ''
    if name != menu.default:
        merged = menu.one(menu.default, 'fdt').value
        if merged.endswith('-argus-oc1-user-custom.dtb') != alarm:
            note = '. The default entry %s is from Jetson-IO and still has the other device tree: run Jetson-IO again' % menu.default
    # A choice is made once for each module and entry. When the line is different later, somebody changed it on purpose.
    state = load_state(at(STATE))
    key = {'part': part, 'entry': name, 'folder': folder, 'tree': tree}
    known = {k: state.get(k) for k in key} == key
    done, tries = known and state.get('done') is True, state.get('tries', 0) if known else 0
    inode = os.lstat(at(CONF)).st_ino
    if current != tree and tries and not done and state.get('inode') != inode:
        done = True         # the menu was written after the last try began: a tree without the alarm is then a choice by hand
    boot, running = this_start(root)
    trial = state.get('trial') if known and current == tree == OC1 and name == menu.default else None
    if trial and boot and boot != trial:
        # the first start after the change: did the board really use the tree with the alarm?
        if running:
            if not dry_run:
                save_state(at(STATE), dict(key, done=True, tries=tries))
        else:
            check_tree(at(folder[1:] + '/' + STOCK))
            about = '%s, but the board was not started with it after the change' % about
            if dry_run:
                return '%s, entry %s would go back to %s' % (about, name, STOCK)
            replace_menu(at(CONF), at(BACKUP), old, menu.with_fdt(name, folder + '/' + STOCK))
            save_state(at(STATE), dict(key, done=True, tries=tries, back=True))
            return '%s, entry %s went back to %s, delete /%s to try again' % (about, name, STOCK, STATE)
    if current == tree:
        if not done and not dry_run:
            save_state(at(STATE), dict(key, done=True, tries=tries, **({'trial': state['trial']} if trial else {})))
        return '%s, entry %s already has %s, nothing changed%s' % (about, name, tree, note)
    # The image starts with the tree without the alarm. The other one is taken back only when this program put it there.
    if current == OC1 and not known and (state.get('tree'), state.get('entry'), state.get('folder')) != (OC1, name, folder):
        done = True
    if done and state.get('back') is True:
        return '%s, but the board was not started with it, nothing changed, delete /%s to try again' % (about, STATE)
    if done:
        return '%s, but entry %s was set to %s by hand, nothing changed' % (about, name, current)
    if tries >= TRIES:
        return '%s, but entry %s could not be changed %d times, nothing changed' % (about, name, tries)
    check_tree(at(folder[1:] + '/' + tree))
    if dry_run:
        return '%s, entry %s would change from %s to %s%s' % (about, name, current, tree, note)
    extra = {'trial': boot} if tree == OC1 and name == menu.default and boot else {}
    save_state(at(STATE), dict(key, done=False, tries=tries + 1, inode=inode, **extra))
    replace_menu(at(CONF), at(BACKUP), old, menu.with_fdt(name, folder + '/' + tree))
    save_state(at(STATE), dict(key, done=True, tries=tries + 1, **extra))
    return '%s, entry %s changed from %s to %s for the next start, old menu in /%s%s' % (about, name, current, tree, BACKUP, note)


def main(argv=None):
    p = argparse.ArgumentParser(description='Choose the device tree of the default start entry from the part number of the module.')
    p.add_argument('--dry-run', action='store_true', help='only say what would be done')
    p.add_argument('--wait', type=float, default=0, metavar='SECONDS', help='wait so long for the EEPROM driver')
    p.add_argument('--root', default='/', help=argparse.SUPPRESS)
    a = p.parse_args(argv)
    try:
        print('oc1-select: ' + select(a.root, a.wait, a.dry_run), flush=True)
    except Doubt as e:
        print('oc1-select: nothing changed: %s' % e, flush=True)
    except OSError as e:
        print('oc1-select: error: %s' % e, file=sys.stderr, flush=True)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
