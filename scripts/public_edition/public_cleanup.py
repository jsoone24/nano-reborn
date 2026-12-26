#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Nano Reborn contributors
"""Clean-up steps for an image root. scripts/build-image.py runs services_ops, branding_ops, usb_readme_ops,
nvpmodel_conf_ops and residue_ops, and uses the launcher texts and udev_rewrite.

services_ops   Ubuntu services that report to Canonical or show Ubuntu Pro: units masked (enable links removed,
               packages kept so dependencies hold), autostarts, the ESM apt hook and the ubuntu-pro-esm pins moved
               aside through local dpkg diversions (suffix .disabled, which apt and the XDG autostart ignore).
thunderbird_ops  the Mozilla Team PPA Thunderbird leaves the image (files, dpkg records); a "Mail (Thunderbird)"
               launcher installs it from that PPA when the user clicks, and runs it once installed. Dock favourites
               and the mailto handler point at the launcher.

Every change goes to rep['cleanup'] = {'removed': {path: why}, 'added': {path: [why, sha256, target]},
'changed': {path: [why, sha256, target]}}, a record of what was changed and why."""
import hashlib
import os
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import nvpmodel_conf  # noqa: E402

DIVERSIONS = '/var/lib/dpkg/diversions'
OFF = '.disabled'
MASK_SYSTEM = ['ubuntu-advantage.service', 'ua-timer.timer', 'ua-timer.service', 'ua-reboot-cmds.service',
               'motd-news.timer', 'motd-news.service', 'whoopsie.path', 'whoopsie.service',
               'apport-autoreport.path', 'apport-autoreport.timer', 'apport-autoreport.service']
MASK_USER = ['ubuntu-report.path', 'ubuntu-report.service']
DIVERT_OFF = ['/etc/xdg/autostart/ubuntu-advantage-notification.desktop',
              '/etc/xdg/autostart/ubuntu-report-on-upgrade.desktop',
              '/etc/apt/apt.conf.d/20apt-esm-hook.conf',
              '/etc/apt/preferences.d/ubuntu-pro-esm-apps',
              '/etc/apt/preferences.d/ubuntu-pro-esm-infra']
UNIT_DIRS = {'system': ['/usr/lib/systemd/system', '/lib/systemd/system'],
             'user': ['/usr/lib/systemd/user', '/lib/systemd/user']}

TB_PKG = 'thunderbird'
# directories of Thunderbird alone; its maintainer scripts make empty directories under them that its .list omits
TB_ROOTS = ['/usr/lib/thunderbird', '/usr/lib/thunderbird-addons']
MAIL_DESKTOP = '/usr/share/applications/nano-reborn-mail.desktop'
MAIL_HELPER = '/usr/lib/nano-reborn/nano-reborn-mail'
SCHEMA_DIR = '/usr/share/glib-2.0/schemas'
SCHEMA_OVERRIDE = SCHEMA_DIR + '/90_nano-reborn-jetson-desktop.gschema.override'
MIMEAPPS = '/etc/xdg/mimeapps.list'

MAIL_DESKTOP_TEXT = """[Desktop Entry]
Type=Application
Name=Mail (Thunderbird)
Comment=Install Thunderbird from the Mozilla Team PPA on first use, then open it
Exec=/usr/lib/nano-reborn/nano-reborn-mail %u
Icon=mail-client
Terminal=false
Categories=Network;Email;
MimeType=x-scheme-handler/mailto;
StartupNotify=true
"""

MAIL_HELPER_TEXT = """#!/bin/sh
# Nano Reborn: Thunderbird is not preinstalled (it is the Mozilla Team PPA build, not Mozilla's own binary).
# This launcher installs it from that PPA when you ask for it, then starts it.
if command -v thunderbird >/dev/null 2>&1; then
    exec thunderbird "$@"
fi
zenity --question --title='Mail (Thunderbird)' --width=420 \\
  --text='Thunderbird is not installed.\\n\\nInstall it now from the Mozilla Team PPA (about 100 MB download)?' || exit 0
pkexec /bin/sh -c 'apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y thunderbird' 2>&1 \\
  | zenity --progress --pulsate --auto-close --no-cancel --title='Installing Thunderbird' --text='Installing...'
if command -v thunderbird >/dev/null 2>&1; then
    exec thunderbird "$@"
fi
zenity --error --title='Mail (Thunderbird)' --text='Thunderbird could not be installed. Check the network and try again.'
exit 1
"""


def sha_bytes(b):
    return hashlib.sha256(b).hexdigest()


def _rec(rep):
    return rep.setdefault('cleanup', {'removed': {}, 'added': {}, 'changed': {}})


def _text(work, name, data):
    p = Path(work['out']) / 'files' / 'cleanup' / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data if isinstance(data, bytes) else data.encode())
    return p


def _put(b, rep, new_files, ip, f, mode, why):
    existed = b.exists(ip)
    b.write(ip, f, mode, 0, 0, f.stat().st_size)
    new_files[ip] = f
    _rec(rep)['changed' if existed else 'added'][ip] = [why, sha_bytes(f.read_bytes()), None]


def current_diversions(tree, new_files):
    f = new_files.get(DIVERSIONS)
    if f is not None:
        return Path(f).read_text()
    hp = Path(tree) / DIVERSIONS.lstrip('/')
    return hp.read_text() if hp.exists() else ''


def services_ops(b, tree, walk, work, rep, new_files):
    tree, c = Path(tree), _rec(rep)
    masked = []
    for kind, units in (('system', MASK_SYSTEM), ('user', MASK_USER)):
        for u in units:
            if not any(d + '/' + u in walk for d in UNIT_DIRS[kind]):
                continue
            etc = '/etc/systemd/%s' % kind
            for p in sorted(walk):
                if p.startswith(etc + '/') and p.endswith('.wants/' + u) and walk[p].kind == 'link' and b.exists(p):
                    b.remove(p)
                    c['removed'][p] = 'canonical_service_masked'
            mp = '%s/%s' % (etc, u)
            if b.exists(mp):
                raise SystemExit('cleanup: %s already exists' % mp)
            b.symlink(mp, '/dev/null')
            c['added'][mp] = ['canonical_service_masked', None, '/dev/null']
            masked.append('%s:%s' % (kind, u))
    dv = current_diversions(tree, new_files)
    have = set(dv.splitlines()[0::3])
    diverted = []
    for ip in DIVERT_OFF:
        if ip not in walk:
            continue
        if ip in have:
            raise SystemExit('cleanup: %s already diverted' % ip)
        hp = tree / ip.lstrip('/')
        if walk[ip].kind != 'file':
            raise SystemExit('cleanup: %s is not a file' % ip)
        b.write(ip + OFF, hp, walk[ip].mode & 0o7777, 0, 0, hp.stat().st_size)
        new_files[ip + OFF] = hp
        c['added'][ip + OFF] = ['canonical_file_diverted', sha_bytes(hp.read_bytes()), None]
        b.remove(ip)
        c['removed'][ip] = 'canonical_file_diverted'
        dv += '%s\n%s\n:\n' % (ip, ip + OFF)
        diverted.append(ip)
    if diverted:
        f = _text(work, 'diversions', dv)
        b.write(DIVERSIONS, f, 0o644, 0, 0, f.stat().st_size)
        new_files[DIVERSIONS] = f
    return {'masked': masked, 'diverted': diverted}


def _dpkg_status_without(text, pkg):
    blocks = text.split('\n\n')
    keep = [x for x in blocks if not re.match(r'Package: %s\n' % re.escape(pkg), x)]
    if len(keep) != len(blocks) - 1:
        raise SystemExit('cleanup: package %s: %d status entries' % (pkg, len(blocks) - len(keep)))
    return '\n\n'.join(keep)


def _owned_by_others(tree, pkg):
    out = set()
    for lst in (Path(tree) / 'var/lib/dpkg/info').glob('*.list'):
        if lst.name.split(':')[0] == pkg + '.list':
            continue
        out.update(l for l in lst.read_text(errors='replace').splitlines() if l)
    return out


# a package description that names a preload which the image does not have
STATUS_SUBS = [(''' nvargus-daemon (1.0.12), the nvgstcapture-1.0 teardown guard (1.0.13, c3: the never-joined X11 event thread
 unlocking the cleared mutex), and the jnr-argus-run that preloads them (the original is diverted to
 jnr-argus-run.distrib).
''', ''' nvargus-daemon (1.0.12), and the jnr-argus-run that preloads them (the original is diverted to
 jnr-argus-run.distrib).
''')]


def thunderbird_ops(b, tree, walk, work, rep, new_files):
    tree, c = Path(tree), _rec(rep)
    info = tree / 'var/lib/dpkg/info'
    lst = info / (TB_PKG + '.list')
    if not lst.exists():
        return {'removed': False}
    st_path = '/var/lib/dpkg/status'
    st = (tree / st_path.lstrip('/')).read_text()
    for old, new in STATUS_SUBS:
        if st.count(old) != 1:
            raise SystemExit('cleanup: dpkg status text not found once: %r' % old[:60])
        st = st.replace(old, new)
    if re.search(r'^(Pre-)?Depends: .*\b%s\b' % TB_PKG, st, re.M):
        raise SystemExit('cleanup: another package depends on %s' % TB_PKG)
    others = _owned_by_others(tree, TB_PKG)
    paths = [l for l in lst.read_text().splitlines() if l and l != '/.']
    files = [p for p in paths if p in walk and walk[p].kind != 'dir']
    dirs = sorted((p for p in paths if p in walk and walk[p].kind == 'dir' and p not in others),
                  key=lambda p: -p.count('/'))
    n = 0
    for p in files:
        if b.exists(p):
            b.remove(p)
            c['removed'][p] = 'thunderbird_not_preinstalled'
            n += 1
    for d in dirs:
        if b.exists(d) and not any(q.startswith(d + '/') for q in b.tree):
            b.remove(d)
            c['removed'][d] = 'thunderbird_not_preinstalled'
    for root in TB_ROOTS:
        if root in others or not b.exists(root):
            continue
        sub = [q for q in list(b.tree) if q == root or q.startswith(root + '/')]
        if any(b.tree[q].kind != 'dir' or q in others for q in sub):
            raise SystemExit('cleanup: %s keeps files after removing %s' % (root, TB_PKG))
        for q in sorted(sub, key=lambda q: -q.count('/')):
            if b.exists(q):
                b.remove(q)
    for q, e in walk.items():
        if e.kind == 'dir' and any(q == r or q.startswith(r + '/') for r in TB_ROOTS) and not b.exists(q):
            c['removed'].setdefault(q, 'thunderbird_not_preinstalled')
    for f in sorted(info.glob(TB_PKG + '.*')):
        ip = '/var/lib/dpkg/info/' + f.name
        b.remove(ip)
        c['removed'][ip] = 'thunderbird_not_preinstalled'
    f = _text(work, 'dpkg-status', _dpkg_status_without(st, TB_PKG))
    _put(b, rep, new_files, st_path, f, 0o644, 'thunderbird_not_preinstalled')
    # the click-to-install launcher, dock favourite and mailto handler
    _put(b, rep, new_files, MAIL_HELPER, _text(work, 'nano-reborn-mail', MAIL_HELPER_TEXT), 0o755, 'mail_launcher')
    _put(b, rep, new_files, MAIL_DESKTOP, _text(work, 'nano-reborn-mail.desktop', MAIL_DESKTOP_TEXT), 0o644,
         'mail_launcher')
    for ip, old, new in ((SCHEMA_OVERRIDE, "'thunderbird.desktop'", "'nano-reborn-mail.desktop'"),
                         (MIMEAPPS, 'x-scheme-handler/mailto=thunderbird.desktop;',
                          'x-scheme-handler/mailto=nano-reborn-mail.desktop;thunderbird.desktop;')):
        t = (tree / ip.lstrip('/')).read_text()
        if old not in t:
            raise SystemExit('cleanup: %s has no %s' % (ip, old))
        t = t.replace(old, new).replace('mail: Thunderbird.', 'mail: Thunderbird, installed on first use.')
        _put(b, rep, new_files, ip, _text(work, os.path.basename(ip), t), 0o644, 'mail_launcher')
    # compiled schemas from the image's schema directory with the new override (glib-compile-schemas of the host,
    # same GLib 2.80 format)
    sd = Path(work['out']) / 'files' / 'cleanup' / 'schemas'
    sd.mkdir(parents=True, exist_ok=True)
    for x in (tree / SCHEMA_DIR.lstrip('/')).iterdir():
        if x.name.endswith('.xml') or x.name.endswith('.override'):
            (sd / x.name).write_bytes(x.read_bytes())
    (sd / os.path.basename(SCHEMA_OVERRIDE)).write_bytes(new_files[SCHEMA_OVERRIDE].read_bytes())
    subprocess.run(['glib-compile-schemas', '--strict', str(sd)], check=True)
    _put(b, rep, new_files, SCHEMA_DIR + '/gschemas.compiled', sd / 'gschemas.compiled', 0o644, 'mail_launcher')
    return {'removed': True, 'files': n, 'launcher': MAIL_DESKTOP}


# ---------------------------------------------------------------------------------------------- branding
# Ubuntu Pro / Canonical lines of the login message (run-parts skips names with a dot, so .disabled turns them off)
# 50-motd-news stays: it only prints news that motd-news.service fetched, and that service is masked (MASK_SYSTEM)
MOTD_OFF = ['/etc/update-motd.d/10-help-text',
            '/etc/update-motd.d/91-contract-ua-esm-status']
# session names (ubuntu-session package): rewritten through diversions, originals kept as *.ubuntu
SESSION_NAMES = {
    '/usr/share/xsessions/ubuntu.desktop': [('Name=Ubuntu\n', 'Name=GNOME\n'),
                                            ('Comment=This session logs you into Ubuntu', 'Comment=GNOME desktop')],
    '/usr/share/xsessions/ubuntu-xorg.desktop': [('Name=Ubuntu on Xorg\n', 'Name=GNOME on Xorg\n')],
    '/usr/share/wayland-sessions/ubuntu.desktop': [('Name=Ubuntu\n', 'Name=GNOME\n')],
    '/usr/share/wayland-sessions/ubuntu-wayland.desktop': [('Name=Ubuntu on Wayland\n', 'Name=GNOME on Wayland\n')],
}
# the Ubuntu logo of the plymouth spinner/bgrt themes: a transparent image instead
WATERMARK = '/usr/share/plymouth/themes/spinner/watermark.png'
# Other places where the image would show the Ubuntu logo: path -> what takes its place. Canonical's policy
# (canonical.com/legal/intellectual-property-policy, section 3) asks modified versions to replace its marks.
# 'logo' and 'logo-svg' are the project's artwork, 'blank' is a transparent image, a path is another file of the image.
_YARU = '/usr/share/icons/Yaru/'
UBUNTU_LOGOS = {
    # "About" page of the GNOME settings
    '/usr/share/pixmaps/ubuntu-logo-text.png': 'logo',
    '/usr/share/pixmaps/ubuntu-logo-text-dark.png': 'logo',
    '/usr/share/pixmaps/ubuntu-logo.svg': 'logo-svg',
    # "Show Apps" button of the dock (view-app-grid-ubuntu-symbolic.svg is a link to this file)
    _YARU + 'scalable/places/start-here-symbolic.svg': _YARU + 'scalable/actions/view-app-grid-symbolic.svg',
    '/usr/share/plymouth/ubuntu-logo.png': 'blank',
    '/usr/share/ubiquity/pixmaps/ubuntu/logo.png': 'blank',
    '/usr/share/help/C/gnome-help/figures/ubuntu-logo.png': 'blank',
}
UBUNTU_LOGOS.update({'%s%dx%d%s/places/start-here.png' % (_YARU, n, n, x): '%s%dx%d%s/actions/view-app-grid.png' % (_YARU, n, n, x)
                     for n in (16, 22, 24, 32, 48, 256) for x in ('', '@2x')})
# Yaru has no distributor-logo, so programs get the one of Humanity, a link to start-here.svg there
UBUNTU_LOGOS.update({'/usr/share/icons/%s/places/%d/start-here.svg' % (t, n): 'logo-svg'
                     for t in ('Humanity', 'Humanity-Dark') for n in (16, 22, 24, 48, 64)})
UBUNTU_LOGOS.update({'/usr/share/icons/ubuntu-mono-%s/apps/%s.svg' % (t, n): 'logo-svg'
                     for t in ('dark', 'light') for n in ('16/distributor-logo', '22/distributor-logo', '22/start-here')})
UBUNTU_LOGOS.update({'/usr/share/software-properties/ubuntu-pro-logo%s.svg' % x: 'logo-svg' for x in ('', '-dark')})
UBUNTU_LOGOS['/usr/share/icons/Humanity/places/48/folder-ubuntu.svg'] = '/usr/share/icons/Humanity/places/48/folder.svg'
ARTWORK = Path(__file__).resolve().parents[2] / 'examples/public_edition/artwork'
# project launchers: NVIDIA's name off the app names (the tools keep NVIDIA's command names; web-page launchers
# name the NVIDIA site they open)
LAUNCHER_NAMES = [('Name=NVIDIA Camera\n', 'Name=Camera\n'), ('Name=NVIDIA Graphics Demos\n', 'Name=Graphics Demos\n'),
                  ('Name=NVIDIA Video Player\n', 'Name=Video Player\n'),
                  ('Name=NVIDIA Jetson Community Projects\n', 'Name=Jetson Community Projects (NVIDIA website)\n'),
                  ('Name=L4T-README\n', 'Name=Nano Reborn README\n')]
# desktop-seed trusts an icon only when it equals its copy in /usr/share/jetson-desktop/Desktop: rename both
LAUNCHER_DIRS = ['/usr/share/applications/', '/etc/skel/Desktop/', '/usr/share/jetson-desktop/Desktop/',
                 '/etc/xdg/autostart/']


def transparent_png():
    import struct
    import zlib

    def chunk(k, d):
        return struct.pack('>I', len(d)) + k + d + struct.pack('>I', zlib.crc32(k + d) & 0xffffffff)
    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', 1, 1, 8, 6, 0, 0, 0)) +
            chunk(b'IDAT', zlib.compress(b'\x00\x00\x00\x00\x00')) + chunk(b'IEND', b''))


def _divert_rewrite(b, tree, walk, work, rep, new_files, ip, data, why):
    """dpkg-divert --rename style: the package file moves to ip.ubuntu, the project's version takes ip."""
    c = _rec(rep)
    dv = current_diversions(tree, new_files)
    if ip in set(dv.splitlines()[0::3]):
        raise SystemExit('cleanup: %s already diverted' % ip)
    hp = Path(tree) / ip.lstrip('/')
    keep = ip + '.ubuntu'
    b.write(keep, hp, walk[ip].mode & 0o7777, 0, 0, hp.stat().st_size)
    new_files[keep] = hp
    c['added'][keep] = [why, sha_bytes(hp.read_bytes()), None]
    f = _text(work, why + ip.replace('/', '_'), data)
    _put(b, rep, new_files, ip, f, walk[ip].mode & 0o7777, why)
    dv += '%s\n%s\n:\n' % (ip, keep)
    f = _text(work, 'diversions', dv)
    b.write(DIVERSIONS, f, 0o644, 0, 0, f.stat().st_size)
    new_files[DIVERSIONS] = f


def branding_ops(b, tree, walk, work, rep, new_files):
    tree, c = Path(tree), _rec(rep)
    out = {'motd_off': [], 'sessions': [], 'launchers': []}
    dv = current_diversions(tree, new_files)
    for ip in MOTD_OFF:
        if ip not in walk:
            continue
        hp = tree / ip.lstrip('/')
        b.write(ip + OFF, hp, walk[ip].mode & 0o7777, 0, 0, hp.stat().st_size)
        new_files[ip + OFF] = hp
        c['added'][ip + OFF] = ['canonical_file_diverted', sha_bytes(hp.read_bytes()), None]
        b.remove(ip)
        c['removed'][ip] = 'canonical_file_diverted'
        dv += '%s\n%s\n:\n' % (ip, ip + OFF)
        out['motd_off'].append(ip)
    f = _text(work, 'diversions', dv)
    b.write(DIVERSIONS, f, 0o644, 0, 0, f.stat().st_size)
    new_files[DIVERSIONS] = f
    for ip, subs in SESSION_NAMES.items():
        if ip not in walk:
            continue
        s = (tree / ip.lstrip('/')).read_text()
        for o, n in subs:
            if s.count(o) != 1:
                raise SystemExit('cleanup: %s: %r' % (ip, o))
            s = s.replace(o, n)
        s = re.sub(r'^(Name|Comment)\[[^]]+\]=.*\n', '', s, flags=re.M)      # localized Ubuntu names
        _divert_rewrite(b, tree, walk, work, rep, new_files, ip, s, 'ubuntu_marks_session')
        out['sessions'].append(ip)
    if WATERMARK in walk:
        _divert_rewrite(b, tree, walk, work, rep, new_files, WATERMARK, transparent_png(), 'ubuntu_marks_plymouth')
        out['plymouth'] = WATERMARK
    missing = [p for p in UBUNTU_LOGOS if p not in walk or walk[p].kind != 'file']
    if missing:
        raise SystemExit('cleanup: Ubuntu keeps its logo somewhere else now; not found: %s' % ', '.join(missing))
    # read first: one replacement is a file of the image
    art = {'logo': (ARTWORK / 'nano-reborn-logo.png').read_bytes(), 'logo-svg': (ARTWORK / 'nano-reborn-logo.svg').read_bytes(),
           'blank': transparent_png()}
    logos = {p: art[r] if r in art else (tree / r.lstrip('/')).read_bytes() for p, r in UBUNTU_LOGOS.items()}
    for ip, data in sorted(logos.items()):
        _divert_rewrite(b, tree, walk, work, rep, new_files, ip, data, 'ubuntu_marks_logo')
    out['logos'] = sorted(logos)
    owned = None
    for ip in sorted(p for p in walk if any(p.startswith(d) for d in LAUNCHER_DIRS) and p.endswith('.desktop')
                     and walk[p].kind == 'file'):
        s = (tree / ip.lstrip('/')).read_text(errors='replace')
        n = s
        for o, w in LAUNCHER_NAMES:
            n = n.replace(o, w)
        if n == s:
            continue
        if owned is None:
            owned = _owned_by_others(tree, '')
        if ip in owned:
            raise SystemExit('cleanup: %s is a package file' % ip)
        _put(b, rep, new_files, ip, _text(work, 'launcher' + ip.replace('/', '_'), n), walk[ip].mode & 0o7777,
             'nvidia_name_off_launcher')
        out['launchers'].append(ip)
    return out


# ---------------------------------------------------------------------------------------------- udev permissions
# Jetson Linux's 99-tegra-devices.rules has NVIDIA's proprietary header. The image gets a project file with the same
# device permissions in its own layout: one line per
# (owner, group, mode), alternatives joined with |. udev applies the rules in order and a later GROUP= wins, so the
# order of the groups is chosen to keep every device's result; equivalent() checks that.
UDEV_RULES = '/etc/udev/rules.d/99-nano-reborn-tegra-permissions.rules'
UDEV_HEADER = """# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Nano Reborn contributors
#
# Device node permissions for the Tegra X1 drivers: graphics, video and camera nodes for group video, GPU
# debug and profiling nodes for group debug, the rest root only.
"""
_RULE = re.compile(r'^KERNEL=="([^"]+)", OWNER="([^"]+)", GROUP="([^"]+)", MODE="([0-7]+)"$')


def udev_rules(text):
    rules = []
    for line in text.splitlines():
        m = _RULE.match(line.strip())
        if m:
            rules.append(m.groups())
    return rules


def udev_result(rules, dev):
    import fnmatch
    out = None
    for pats, owner, group, mode in rules:
        if any(fnmatch.fnmatchcase(dev, x) for x in pats.split('|')):
            out = (owner, group, mode)
    return out


def udev_rewrite(text):
    old = udev_rules(text)
    if not old:
        raise SystemExit('udev rules: nothing parsed')
    order = []
    groups = {}
    for pat, owner, group, mode in old:
        k = (owner, group, mode)
        if k not in groups:
            groups[k] = []
            order.append(k)
        groups[k].append(pat)
    # a group that decides a device must come after every other group that also matches it
    import fnmatch
    after = {k: set() for k in groups}
    for pat, *_ in old:
        dev = pat.replace('*', 'x0')
        final = udev_result(old, dev)
        for k, pats in groups.items():
            if k != final and any(fnmatch.fnmatchcase(dev, x) for x in pats):
                after[final].add(k)
    sorted_ = []
    while order:
        k = next((k for k in order if after[k] <= set(sorted_)), None)
        if k is None:
            raise SystemExit('udev rules: no order keeps every device')
        sorted_.append(k)
        order.remove(k)
    new = [('|'.join(groups[k]),) + k for k in sorted_]
    for pat, *_ in old:
        dev = pat.replace('*', 'x0')
        if udev_result(old, dev) != udev_result(new, dev):
            raise SystemExit('udev rules: %s differs after the rewrite' % dev)
    body = UDEV_HEADER + '\nACTION=="remove", GOTO="nano_reborn_permissions_end"\n\n'
    for pat, owner, group, mode in new:
        body += 'KERNEL=="%s", OWNER="%s", GROUP="%s", MODE="%s"\n' % (pat, owner, group, mode)
    return body + '\nLABEL="nano_reborn_permissions_end"\n', len(old), len(new)


def udev_ops(b, tree, walk, work, rep, new_files):
    if UDEV_RULES not in walk:
        return None
    src = (Path(tree) / UDEV_RULES.lstrip('/')).read_text()
    body, n_old, n_new = udev_rewrite(src)
    _put(b, rep, new_files, UDEV_RULES, _text(work, 'udev-permissions', body), walk[UDEV_RULES].mode & 0o7777,
         'project_udev_rules')
    return {'path': UDEV_RULES, 'rules_before': n_old, 'lines_after': n_new}


# ---------------------------------------------------------------------------------------------- build residue
# Files the image build leaves that name the build machine or would be the same secret on every card: logs of the
# image build, the build host's resolver configuration, /run (a tmpfs at boot; the image copy is build residue), the
# apt package cache, debconf backups, and the BrlAPI key (brltty's postinst made it at build time; a first-boot unit
# makes one per card instead).
RESIDUE_FILES = ['/etc/.resolv.conf.systemd-resolved.bak', '/var/log/alternatives.log', '/var/log/apt/eipp.log.xz',
                 '/var/log/apt/history.log', '/var/log/apt/term.log', '/var/log/bootstrap.log', '/var/log/dpkg.log',
                 '/var/cache/apt/pkgcache.bin', '/var/cache/apt/srcpkgcache.bin',
                 '/var/cache/debconf/config.dat-old', '/var/cache/debconf/templates.dat-old', '/etc/brlapi.key']
RESIDUE_TREES = ['/run/', '/var/cache/apt/archives/']
BRLAPI_UNIT = '/etc/systemd/system/nano-reborn-brlapi-key.service'
BRLAPI_WANTS = '/etc/systemd/system/sysinit.target.wants/nano-reborn-brlapi-key.service'
BRLAPI_UNIT_TEXT = """# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Nano Reborn contributors
# A BrlAPI key of this card's own (brltty makes the same on install; the image ships none).
[Unit]
Description=Create the BrlAPI key
DefaultDependencies=no
After=local-fs.target
Before=brltty.service brltty-udev.service sysinit.target
ConditionPathExists=!/etc/brlapi.key

[Service]
Type=oneshot
ExecStart=/bin/sh -c 'umask 077 && mcookie > /etc/brlapi.key.new && chmod 0640 /etc/brlapi.key.new && mv /etc/brlapi.key.new /etc/brlapi.key'

[Install]
WantedBy=sysinit.target
"""


def residue_ops(b, tree, walk, work, rep, new_files):
    c = _rec(rep)
    gone = []
    for ip in RESIDUE_FILES:
        if ip in b.tree:
            b.remove(ip)
            c['removed'][ip] = 'build_residue'
            gone.append(ip)
    for d in RESIDUE_TREES:
        for ip in sorted(p for p, e in list(b.tree.items()) if p.startswith(d) and e.kind != 'dir'):
            b.remove(ip)
            c['removed'][ip] = 'build_residue'
            gone.append(ip)
    if '/etc/brlapi.key' in gone:
        for ip in (BRLAPI_UNIT, BRLAPI_WANTS):
            if ip in b.tree:
                raise SystemExit('residue: %s exists' % ip)
        _put(b, rep, new_files, BRLAPI_UNIT, _text(work, 'brlapi-unit', BRLAPI_UNIT_TEXT), 0o644, 'brlapi_key_at_first_boot')
        b.mkdir(os.path.dirname(BRLAPI_WANTS))
        b.symlink(BRLAPI_WANTS, '../nano-reborn-brlapi-key.service')
        c['added'][BRLAPI_WANTS] = ['brlapi_key_at_first_boot', None, '../nano-reborn-brlapi-key.service']
    return {'removed': len(gone), 'paths': gone[:40]}


# ---------------------------------------------------------------------------------------------- kernel banner
# The kernel Images and the generated compile.h of the header packages name the machine the kernels were built on.
# The name is replaced in place by a neutral one of the same length (the Image has no checksum; the banner is text).
BANNER = re.compile(rb'\(root@([A-Za-z0-9._-]{1,63})\) \(aarch64-linux-gnu-gcc')
COMPILE_HOST = re.compile(r'^#define LINUX_COMPILE_HOST\t"([^"]+)"$', re.M)


def neutral_host(n):
    return ('nrhost' + '-' * 64)[:n]


def kernel_host_ops(b, tree, walk, work, rep, new_files):
    out = {}
    hosts = set()
    for ip in sorted(p for p in walk if re.match(r'/boot/nano-reborn/[^/]+/Image$', p) and walk[p].kind == 'file'):
        base = (Path(tree) / ip.lstrip('/')).read_bytes()
        data = Path(new_files[ip]).read_bytes() if ip in new_files else base
        names = set(BANNER.findall(data))
        if not names:
            continue
        hosts |= names
        new = data
        for h in names:
            new = new.replace(b'(root@' + h + b')', b'(root@' + neutral_host(len(h)).encode() + b')')
        if len(new) != len(data):
            raise SystemExit('kernel banner: length changed')
        f = Path(work['out']) / 'files' / 'kernel-banner' / ip.lstrip('/')
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(new)
        _put(b, rep, new_files, ip, f, walk[ip].mode & 0o7777, 'kernel_build_host_neutral')
        out[ip] = [sha_bytes(base), sha_bytes(new)]
        if ip in rep.get('rebuilds', {}):
            rep['rebuilds'][ip]['new_sha256'] = sha_bytes(new)
    for ip in sorted(p for p in walk if re.match(r'/usr/src/linux-headers-[^/]+/include/generated/compile\.h$', p)):
        s = (Path(tree) / ip.lstrip('/')).read_text()
        m = COMPILE_HOST.search(s)
        if not m:
            continue
        hosts.add(m.group(1).encode())
        s = COMPILE_HOST.sub('#define LINUX_COMPILE_HOST\t"%s"' % neutral_host(len(m.group(1))), s)
        _put(b, rep, new_files, ip, _text(work, 'compile-h' + ip.replace('/', '_'), s), walk[ip].mode & 0o7777,
             'kernel_build_host_neutral')
        out[ip] = None
    if len(hosts) > 1:
        raise SystemExit('kernel banner: several build hosts')
    return out


# ---------------------------------------------------------------------------------------------- USB README drive
# The read-only drive USB device mode shows a host PC: label L4T-README (NVIDIA's product name) and a README that
# lists CUDA, cuDNN and TensorRT as installed. The public image gets label NR-README and the SDK pointer instead; the
# macOS adapter name follows the gadget's product string, which scripts/image/steps.py sets to "Jetson Nano".
USB_README_IMG = '/usr/lib/nano-reborn/usb-device-mode-readme.img'
USB_README_SUBS = [(re.compile(r'macOS a "Linux for Tegra" adapter'), 'macOS a "Jetson Nano" adapter'),
                   (re.compile(r'^Software: .*$', re.M),
                    'Software:  Ubuntu 24.04 LTS, maintained Linux kernel, NVIDIA R36.4.4 graphics driver\r\n'
                    'GPU software (CUDA, cuDNN and the rest) is installed from NVIDIA on the Nano with\r\n'
                    '           "sudo nano-reborn-sdk install".')]


def usb_readme_ops(b, tree, walk, work, rep, new_files):
    import fat16_readme
    if USB_README_IMG not in walk:
        return None
    fs = fat16_readme.Fat16((Path(tree) / USB_README_IMG.lstrip('/')).read_bytes())
    name = b'README  TXT'
    text = fs.read(name).decode('latin-1')
    for rx, new in USB_README_SUBS:
        text, n = rx.subn(lambda m: new, text)
        if n != 1:
            raise SystemExit('usb readme: %s matched %d times' % (rx.pattern, n))
    fs.write(name, text.encode('latin-1'))
    fs.label('NR-README')
    _put(b, rep, new_files, USB_README_IMG, _text(work, 'usb-readme.img', bytes(fs.d)), walk[USB_README_IMG].mode & 0o7777,
         'usb_readme_drive')
    return {'label': 'NR-README', 'readme_bytes': len(text)}


# ------------------------------------------------------------------------------------------ nvpmodel conf
# The public image has the power modes of scripts/nvpmodel_conf.py, written from public sources only. A kit built from
# this repository already carries them; an image with an older desktop kit gets them here.
NVPM_CONF = '/etc/nvpmodel/nvpmodel_t210_jetson-nano-jnr.conf'


def nvpmodel_conf_ops(b, tree, walk, work, rep, new_files):
    if NVPM_CONF not in walk:
        raise SystemExit('nvpmodel conf: %s not in the image' % NVPM_CONF)
    old = (Path(tree) / NVPM_CONF.lstrip('/')).read_bytes()
    new = nvpmodel_conf.render().encode()
    if old == new:
        return {'old': sha_bytes(old), 'new': sha_bytes(new)}
    _put(b, rep, new_files, NVPM_CONF, _text(work, 'nvpmodel.conf', new), walk[NVPM_CONF].mode & 0o7777,
         'nvpmodel_conf_rewritten')
    return {'old': sha_bytes(old), 'new': sha_bytes(new)}
