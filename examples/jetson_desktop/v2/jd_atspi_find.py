#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Nano Reborn: search the AT-SPI tree of the applications with the given PIDs for a text marker (names and
# Text interface contents), including their child processes (WebKit's web process registers its own accessible
# tree).  WebKit exposes page content through its web process, so the marker is only found when the page was really
# rendered by WebKit.  Also counts document/paragraph/heading/link nodes (a content measure for any page) and lists
# the desktop's applications.  Prints one JSON line; exit 0 when found.
#   jd_atspi_find.py [--content] MARK PID...
# With --content the marker counts only inside a "document web" subtree
# (WebKit's page), never in the window/header-bar chrome, so a page title that is also the window title is a real
# WebKit text control.  "found_anywhere" counts the marker in any part of the window.  The walk does not stop at the
# first match, and "dump" lists role, name[:80] and text[:80] of up to 200 content-role nodes (empty, partial or different text).
import json
import sys

import gi
gi.require_version('Atspi', '2.0')
from gi.repository import Atspi  # noqa: E402

args = sys.argv[1:]
content_only = bool(args) and args[0] == '--content'
if content_only:
    args = args[1:]
mark, pids = args[0], {int(p) for p in args[1:]}
out = {'mark': mark, 'content_only': content_only, 'found': False, 'found_anywhere': False, 'found_in_content': False,
       'role': None, 'nodes': 0, 'apps': [], 'content_roles': {}, 'desktop_apps': [], 'dump': []}
DUMP_MAX = 200
CONTENT = ('document web', 'paragraph', 'heading', 'link', 'section', 'static', 'text')


def ppid(pid):
    try:
        return int(open('/proc/%d/stat' % pid).read().rsplit(')', 1)[1].split()[1])
    except (OSError, ValueError, IndexError):
        return 0


def related(pid):
    """the given processes and their descendants (WebKit's web processes are children of the application)"""
    seen, p = 0, pid
    while p > 1 and seen < 8:
        if p in pids:
            return True
        p, seen = ppid(p), seen + 1
    return False


def text_of(acc):
    try:
        t = acc.get_text_iface()
        if t is None:
            return ''
        return t.get_text(0, min(t.get_character_count(), 4000)) or ''
    except Exception:  # noqa: BLE001
        return ''


def walk(acc, depth, in_doc=False):
    if depth > 40 or out['nodes'] > 6000:
        return
    out['nodes'] += 1
    try:
        name = acc.get_name() or ''
    except Exception:  # noqa: BLE001
        name = ''
    try:
        role = acc.get_role_name() or ''
    except Exception:  # noqa: BLE001
        role = ''
    if role == 'document web':
        in_doc = True
    text = text_of(acc)
    if role in CONTENT:
        out['content_roles'][role] = out['content_roles'].get(role, 0) + 1
        if len(out['dump']) < DUMP_MAX:
            out['dump'].append({'role': role, 'name': name[:80], 'text': text[:80], 'in_doc': in_doc})
    if mark in name or mark in text:
        out['found_anywhere'] = True
        if in_doc:
            out['found_in_content'] = True
        if out['role'] is None or in_doc:
            out['role'] = role
    try:
        n = acc.get_child_count()
    except Exception:  # noqa: BLE001
        return
    for i in range(min(n, 500)):
        try:
            c = acc.get_child_at_index(i)
        except Exception:  # noqa: BLE001
            continue
        if c is not None:
            walk(c, depth + 1, in_doc)


desktop = Atspi.get_desktop(0)
for i in range(desktop.get_child_count()):
    app = desktop.get_child_at_index(i)
    try:
        if app is None:
            continue
        pid = app.get_process_id()
        out['desktop_apps'].append('%s:%d' % (app.get_name(), pid))
        if not related(pid):
            continue
    except Exception:  # noqa: BLE001
        continue
    out['apps'].append('%s:%d' % (app.get_name(), pid))
    walk(app, 0)
out['found'] = out['found_in_content'] if content_only else out['found_anywhere']
print(json.dumps(out))
sys.exit(0 if out['found'] else 1)
