#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Nano Reborn contributors
"""Compare a built image root with a reference tree, for example an unpacked published image.

    python3 scripts/compare-image.py OUT_DIR/root REFERENCE [--map MAP.tsv] [--list N] [--out FILE.tsv]

Files are compared by size, SHA-256 and capabilities (security.capability), links by target. Unpack the reference with
its extended attributes, or every file with capabilities counts as different. The report counts same, different, missing
and extra paths by group. A group is the first folder names of a path, or the group that MAP.tsv gives it (a table with
the columns path, type, mode, owner and group); with a map, modes and owners are compared too. The exit code is 0 when
nothing differs.
"""
import argparse
import collections
import hashlib
import os
import re
import stat
import struct
import sys
from pathlib import Path

STATES = ('same', 'different', 'missing', 'extra')
# folders whose name is a build id: the files of two builds are compared with each other
SAME_NAME = [(re.compile(r'/gfx-(r3[26])-[0-9a-f]{12}(?=/|$)'), r'/gfx-\1-ID')]
GROUPS = [('kernel', r'/boot/|/usr/lib/modules/|/usr/src/linux-headers'), ('nvidia-driver', r'/opt/nvidia-gfx|/usr/lib/firmware/'),
          ('kit', r'/opt/'), ('usr-local', r'/usr/local/'), ('nano-reborn', r'/(usr/lib|usr/share|etc|var/lib|usr/share/doc)/nano-reborn(/|$)'),
          ('python-compiled', r'.*\.pyc$'), ('dpkg-records', r'/var/lib/dpkg/'), ('etc', r'/etc/'), ('var', r'/var/'),
          ('documentation', r'/usr/share/(doc|man|info|help|locale)/'), ('usr', r'/usr/')]
OWNER = 'user.jnr.owner'
CAPS = 'security.capability'


def normal(path):
    for rx, new in SAME_NAME:
        path = rx.sub(new, path)
    return path


def group_of(path, known=None):
    if known and path in known:
        return known[path]
    for name, rx in GROUPS:
        if re.match(rx, path):
            return name
    return 'other'


def capabilities(raw):
    """The capabilities in a security.capability attribute as text. Version 3 differs from version 2 only by the number of
    the user who set it, here the one of the build computer; it is left out."""
    if len(raw) not in (12, 20, 24):
        return raw.hex()
    word = struct.unpack('<%dI' % (len(raw) // 4), raw)
    permitted, inheritable = word[1], word[2]
    if len(raw) > 12:
        permitted, inheritable = permitted | word[3] << 32, inheritable | word[4] << 32
    return 'permitted %x, inheritable %x%s' % (permitted, inheritable, ', effective' if word[0] & 1 else '')


def attribute(host, name):
    try:
        return os.getxattr(host, name)
    except OSError:
        return b''


def scan(root):
    """{comparable path: (kind, host path, size or link target, mode, owner, capabilities)}"""
    out = {}
    root = str(root)
    for d, dirs, files in os.walk(root):
        for n in dirs + files:
            h = os.path.join(d, n)
            p = h[len(root):]
            st = os.lstat(h)
            if stat.S_ISLNK(st.st_mode):
                out[normal(p)] = ('link', h, normal(os.readlink(h)), None, None, '')
                continue
            owner, caps = attribute(h, OWNER).decode() or '0:0', attribute(h, CAPS)
            kind = 'dir' if stat.S_ISDIR(st.st_mode) else 'file' if stat.S_ISREG(st.st_mode) else 'other'
            out[normal(p)] = (kind, h, st.st_size if kind == 'file' else None, stat.S_IMODE(st.st_mode), owner,
                              capabilities(caps) if caps else '')
    return out


def digest(host):
    with open(host, 'rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def compare(mine, ref):
    """[(path, state, reason)] of two scans."""
    out = []
    for p in sorted(set(mine) | set(ref)):
        a, b = mine.get(p), ref.get(p)
        if a is None:
            out.append((p, 'missing', b[0]))
        elif b is None:
            out.append((p, 'extra', a[0]))
        elif a[0] != b[0]:
            out.append((p, 'different', '%s, reference %s' % (a[0], b[0])))
        elif a[0] == 'link' and a[2] != b[2]:
            out.append((p, 'different', 'link to %s, reference %s' % (a[2], b[2])))
        elif a[0] == 'file' and a[2] != b[2]:
            out.append((p, 'different', 'size %d, reference %d' % (a[2], b[2])))
        elif a[0] == 'file' and digest(a[1]) != digest(b[1]):
            out.append((p, 'different', 'same size, other content'))
        elif a[5] != b[5]:
            out.append((p, 'different', 'capabilities: %s, reference: %s' % (a[5] or 'none', b[5] or 'none')))
        else:
            out.append((p, 'same', ''))
    return out


def read_map(path):
    """({path: group}, {path: (mode, owner)}) of a table with a header line."""
    groups, attrs = {}, {}
    with open(path) as f:
        head = f.readline().rstrip('\n').split('\t')
        at = {n: head.index(n) for n in ('path', 'type', 'mode', 'owner', 'group')}
        for line in f:
            v = line.rstrip('\n').split('\t')
            p = normal(v[at['path']])
            groups[p] = v[at['group']]
            if v[at['type']] != 'link':
                attrs[p] = (int(v[at['mode']], 8), v[at['owner']])
    return groups, attrs


def attribute_changes(mine, attrs):
    """[(path, reason)] for paths of both sides with another mode or owner."""
    out = []
    for p, want in sorted(attrs.items()):
        have = mine.get(p)
        if have and have[0] != 'link' and (have[3], have[4]) != want:
            out.append((p, '%04o %s, reference %04o %s' % (have[3], have[4], want[0], want[1])))
    return out


def summary(rows, known=None):
    """{group: Counter of states}"""
    out = collections.defaultdict(collections.Counter)
    for p, state, _ in rows:
        out[group_of(p, known)][state] += 1
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('root', type=Path)
    ap.add_argument('reference', type=Path)
    ap.add_argument('--map', type=Path, help='table with the group, mode and owner of each reference path')
    ap.add_argument('--list', type=int, default=0, metavar='N', help='print up to N paths of each group that are not the same')
    ap.add_argument('--out', type=Path, help='write every path that is not the same to this table')
    a = ap.parse_args(argv)
    for d in (a.root, a.reference):
        if not d.is_dir():
            ap.error('no folder ' + str(d))
    mine, ref = scan(a.root.resolve()), scan(a.reference.resolve())
    known, attrs = read_map(a.map) if a.map else ({}, {})
    rows = compare(mine, ref)
    table = summary(rows, known)
    print('%-26s' % 'group' + ''.join('%11s' % s for s in STATES))
    for g in sorted(table):
        print('%-26s' % g + ''.join('%11d' % table[g][s] for s in STATES))
    total = collections.Counter(s for _, s, _ in rows)
    print('%-26s' % 'all' + ''.join('%11d' % total[s] for s in STATES))
    changed = attribute_changes(mine, attrs)
    if a.map:
        print('mode or owner differs: %d' % len(changed))
    if a.list:
        for g in sorted(table):
            shown = [(p, s, why) for p, s, why in rows if s != 'same' and group_of(p, known) == g]
            if shown:
                print('\n%s' % g)
            for p, s, why in shown[:a.list]:
                print('  %-9s %s (%s)' % (s, p, why))
        for p, why in changed[:a.list]:
            print('  attribute %s (%s)' % (p, why))
    if a.out:
        with open(a.out, 'w') as f:
            f.write('path\tstate\tgroup\treason\n')
            for p, s, why in rows + [(p, 'attribute', why) for p, why in changed]:
                if s != 'same':
                    f.write('%s\t%s\t%s\t%s\n' % (p, s, group_of(p, known), why))
    return 0 if total['same'] == len(rows) and not changed else 1


if __name__ == '__main__':
    sys.exit(main())
