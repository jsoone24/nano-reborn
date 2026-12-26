# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Nano Reborn contributors
"""Last work on a root: caches, removal of build traces, records, checks and the origin list."""
import json
import os
import re
from pathlib import Path

import image_content as content
import public_cleanup

from . import compile_python, vendor
from .common import BuildError, sha256
from .guest import PRELOAD, SHIM_IN_ROOT

# made anew on each board at first boot, or worthless outside this build
REMOVE = [r'/etc/ssh/ssh_host_.*', r'/etc/ssl/private/ssl-cert-snakeoil\.key', r'/etc/ssl/certs/ssl-cert-snakeoil\.pem',
          r'/var/lib/systemd/random-seed', r'/var/lib/dbus/machine-id\.bak', r'/var/cache/ldconfig/aux-cache', r'/etc/[^/]*-',
          r'/var/lib/dpkg/[^/]*-old', r'/var/lib/apt/lists/.*', r'/var/cache/apt/.*\.(deb|bin)', r'/var/log/.*\.log',
          r'/var/log/(apt|dpkg)/.*', r'/root/\.cache/.*', r'/root/\.wget-hsts']
LOADER_ERROR = re.compile(r'error while loading shared libraries|symbol lookup error|undefined symbol|version `[^\n]*not found')
CACHES = '''
glib-compile-schemas /usr/share/glib-2.0/schemas
update-desktop-database -q /usr/share/applications
gtk-update-icon-cache -q -f -t /usr/share/icons/hicolor
systemd-hwdb update --usr
fc-cache -s
appstreamcli refresh-cache --force
ldconfig
'''


def caches(root, guest, releases, epoch, work):
    """Rebuild the caches that packages and copied files share, then compile the added Python packages."""
    before = root.snapshot()
    root.set_times(epoch)           # font and icon caches record the times of their folders
    for line in CACHES.strip().splitlines():
        guest.run(line.split(), env={'JNR_FIXED_INODES': '1'})
    for rel in releases:
        guest.run(['depmod', '-a', rel])
    site = '/usr/local/lib/python3.12/dist-packages'
    if root.exists(site):
        compile_python.compile_all(root, [p for p, e in root.walk().items() if p.startswith(site + '/')
                                          and p.endswith('.py') and e.kind != 'dir'], work)
    root.note_new(before, 'cache made by scripts/image/finish.py')


def start_programs(guest, parts):
    """Start the programs that the parts name under "start". A missing library or symbol shows only when a program runs."""
    bad = []
    for part in parts:
        for cmd in part.get('start', []):
            r = guest.run(cmd, check=False, capture=True, env={'HOME': '/tmp', 'PYTHONDONTWRITEBYTECODE': '1'})
            text = r.stdout + r.stderr
            if r.returncode or LOADER_ERROR.search(text):
                bad.append('  part %s: %s: exit code %d\n%s' % (part['name'], ' '.join(cmd), r.returncode, text.strip()[-600:]))
    if bad:
        raise BuildError('programs of the image do not start:\n' + '\n'.join(bad))


def kernel_lists(root, names):
    """/boot/nano-reborn/NAME/INSTALLED: every file of that kernel. NAMES: {folder: release}."""
    tree = root.walk()
    for name, rel in names.items():
        boot, mods = '/boot/nano-reborn/%s/' % name, '/usr/lib/modules/%s/' % rel
        files = sorted(p for p, e in tree.items() if e.kind == 'file' and p.startswith(boot) and not p.endswith('/INSTALLED'))
        files += sorted(p.removeprefix('/usr') for p, e in tree.items() if e.kind == 'file' and p.startswith(mods))
        root.source = 'list of the files of this kernel'
        root.put(boot + 'INSTALLED', ''.join(p[1:] + '\n' for p in files))


def fixed_password_dates(text, epoch):
    """/etc/shadow with the day of the build replaced by the day of EPOCH."""
    rows = [l.split(':') for l in text.splitlines()]
    for r in rows:
        if len(r) > 2 and r[2].isdigit() and int(r[2]) > epoch // 86400:
            r[2] = str(epoch // 86400)
    return ''.join(':'.join(r) + '\n' for r in rows)


def remove_traces(root, cleanup, epoch):
    """Files that differ from build to build or must be unique on each board."""
    rx = re.compile('(?:%s)' % '|'.join(REMOVE))
    tree = root.walk()
    for p, e in tree.items():
        if e.kind != 'dir' and rx.fullmatch(p):
            root.remove(p)
        elif e.kind == 'link' and p.startswith('/etc/ssl/certs/') and os.readlink(root.host(p)) == 'ssl-cert-snakeoil.pem':
            root.remove(p)
    root.source = 'scripts/public_edition/public_cleanup.py:residue_ops'
    cleanup(public_cleanup.residue_ops)
    uid, gid = root.owner('/etc/shadow')
    root.put('/etc/shadow', fixed_password_dates(root.read('/etc/shadow').decode(), epoch), root.mode('/etc/shadow'), uid, gid)
    # a running system makes this link; build tools in the root replaced it
    root.source = 'systemd-resolved'
    root.link('/etc/resolv.conf', '../run/systemd/resolve/stub-resolv.conf')


def records(root, edition, build, constraints):
    """/etc/nano-reborn: what this image is, its packages, the pip constraints and the list of protected files."""
    root.source = 'scripts/image/finish.py:records'
    root.put('/etc/nano-reborn/edition.json', json.dumps(build, indent=1, sort_keys=True) + '\n')
    status = root.read('/var/lib/dpkg/status').decode()
    root.put(content.PACKAGES_AT_BUILD_PATH, content.packages_at_build(status, paragraphs))
    root.put(content.PIP_CONSTRAINTS_PATH, content.pip_constraints(constraints))
    rows = {}
    for p, e in root.walk().items():
        if e.kind == 'file' and p.startswith(content.PROTECTED_PREFIXES + ('/usr/pip.conf',)):
            rows[p] = {'type': 'file', 'sha256': sha256(root.host(p))}
        elif e.kind == 'link':
            rows[p] = {'type': 'link', 'target': os.readlink(root.host(p))}
    owned = content.dpkg_owned(t for _, t in package_lists(root))
    root.put(content.PROTECTED_LIST_PATH, content.protected_tsv(content.protected_entries(rows, owned)))


def paragraphs(text):
    """The dpkg status records as dictionaries of their one-line fields."""
    out = []
    for p in text.split('\n\n'):
        f = dict(l.split(': ', 1) for l in p.splitlines() if ': ' in l and l[0] not in ' \t')
        if 'Package' in f:
            out.append(f)
    return out


def distributions(root, extra=()):
    """{name: version} of the Python packages in /usr/local, and of EXTRA (paths of a payload that adds more)."""
    out = {}
    site = root.host('/usr/local/lib/python3.12/dist-packages', follow=True)
    for meta in sorted(site.glob('*.dist-info/METADATA')) if site.is_dir() else []:
        head = meta.read_text(errors='replace')
        out[re.search(r'^Name: (.+)$', head, re.M)[1]] = re.search(r'^Version: (.+)$', head, re.M)[1]
    known = {n.lower().replace('-', '_') for n in out}
    for p in extra:
        m = re.search(r'/dist-packages/([^/]+)-([^/-]+)\.dist-info/METADATA$', p)
        if m and m[1].lower() not in known:
            out[m[1].replace('_', '-')] = m[2]
    return out


def package_lists(root):
    """(package, text of its file list) of every installed package."""
    for f in sorted(root.host('/var/lib/dpkg/info').glob('*.list')):
        yield f.name[:-5].split(':')[0], f.read_text()


def drop_shim(root):
    """The owner library of the build must not reach the image."""
    for p in (PRELOAD, SHIM_IN_ROOT):
        if root.exists(p):
            root.remove(p)
    d = root.host(os.path.dirname(SHIM_IN_ROOT))
    if d.is_dir():
        d.rmdir()


def owners(root):
    """{path: 'package version'} from dpkg's records, diverted files under their new name."""
    status = {f['Package']: f.get('Version', '') for f in paragraphs(root.read('/var/lib/dpkg/status').decode())}
    lines = root.read('/var/lib/dpkg/diversions').decode().splitlines()
    moved = {a: (to, who) for a, to, who in zip(lines[0::3], lines[1::3], lines[2::3])}
    out = {}
    for name, listing in package_lists(root):
        for p in listing.splitlines():
            to, who = moved.get(p, (p, None))
            if who == name:
                to = p
            if to.startswith(('/lib/', '/bin/', '/sbin/', '/lib64/')):
                to = '/usr' + to
            out[to] = '%s %s' % (name, status.get(name, ''))
    return out


def check(root, parts, index, allow):
    """Hash every file. Returns the rows of the origin list and the problems: NVIDIA files that may not be there, and files
    that should be NVIDIA's but differ from them."""
    owned = owners(root)
    entries, rows, bad = [], [], []
    for p, e in root.walk().items():
        if e.kind == 'other':
            raise BuildError('device node or socket in the root: ' + p)
        if e.kind == 'file':
            h = sha256(root.host(p))
            entries.append((p, h, e.size))
            src = root.origin.get(p)
            if h in index and e.size >= vendor.MIN_SIZE:
                src = '%s:%s' % tuple(index[h])
            rows.append((p, h, src or owned.get(p) or 'made while the packages were installed'))
        elif e.kind == 'link':
            rows.append((p, 'link:' + os.readlink(root.host(p)), root.origin.get(p) or owned.get(p) or 'made while the packages were installed'))
    outside = vendor.violations(entries, index, allow)
    globs, others = ([g for part in parts for g in part.get(k, [])] for k in ('vendor', 'not_vendor'))
    changed = vendor.modified(entries, index, globs, others)
    bad += ['  %s is %s:%s, which the allowlist does not name' % v for v in outside]
    bad += ['  %s should be an unmodified NVIDIA file, but no NVIDIA package holds it' % p for p in changed]
    bad += ['  %s: manifests/image-parts.json expects files there, but the image has none' % g
            for g in vendor.unmatched(entries, globs + others)]
    return rows, bad


def host_paths(root, rows, index, folders):
    """Files and links of the image that name one of FOLDERS of the build computer. ROWS come from check().

    Unmodified files of NVIDIA packages (INDEX) are not read: this build did not write them."""
    names = [str(f).rstrip('/').encode() for f in folders if len(Path(f).parts) > 2]       # /root or /srv name nothing
    if not names:
        return []
    want = re.compile(b'(?:' + b'|'.join(map(re.escape, names)) + rb')(?![A-Za-z0-9_.-])')
    out = []
    for path, h, source in rows:
        if h.startswith('link:'):
            data = h[5:].encode()
        elif h in index:
            continue
        else:
            data = root.host(path).read_bytes()
        m = want.search(data)
        if m:
            out.append((path, source, m.group().decode()))
    return out


def write_origin(path, rows):
    with open(path, 'w') as f:
        f.write('path\tsha256\tsource\n')
        for row in rows:
            f.write('\t'.join(x.replace('\t', ' ').replace('\n', ' ') for x in row) + '\n')


def attributes(root):
    """Paths whose owner is no user or group of the image."""
    users = {int(l.split(':')[2]) for l in root.read('/etc/passwd').decode().splitlines()}
    groups = {int(l.split(':')[2]) for l in root.read('/etc/group').decode().splitlines()}
    return sorted('%s %d:%d' % (p, e.uid, e.gid) for p, e in root.walk().items() if e.uid not in users or e.gid not in groups)
