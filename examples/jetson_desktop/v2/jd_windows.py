#!/usr/bin/python3
# SPDX-License-Identifier: MIT
# Nano Reborn: list the top-level windows owned by the given PIDs on the GNOME Wayland session.
#   jd_windows.py PID [PID...]  -> one JSON line {"atspi": [...], "x11": [...], "ok": bool}
# Wayland-native windows are read from the accessibility tree (AT-SPI: application PID -> frames); X11 clients
# (through Xwayland) from the X tree (_NET_WM_PID).  Run inside the user's session (session bus, DISPLAY).
import json
import os
import re
import subprocess
import sys

pids = {int(p) for p in sys.argv[1:] if p.isdigit()}
out = {'pids': sorted(pids), 'atspi': [], 'x11': [], 'errors': []}
try:
    import gi
    gi.require_version('Atspi', '2.0')
    from gi.repository import Atspi
    desk = Atspi.get_desktop(0)
    for i in range(desk.get_child_count()):
        app = desk.get_child_at_index(i)
        if app is None:
            continue
        try:
            pid = app.get_process_id()
        except Exception:  # noqa: BLE001 - stale accessible
            continue
        if pid not in pids:
            continue
        for j in range(app.get_child_count()):
            w = app.get_child_at_index(j)
            if w is None:
                continue
            try:
                out['atspi'].append({'pid': pid, 'app': app.get_name(), 'role': w.get_role_name(),
                                     'name': w.get_name(),
                                     'showing': w.get_state_set().contains(Atspi.StateType.SHOWING)})
            except Exception as e:  # noqa: BLE001
                out['errors'].append('atspi child: %s' % e)
except Exception as e:  # noqa: BLE001
    out['errors'].append('atspi: %s' % e)
if os.environ.get('DISPLAY'):
    try:
        tree = subprocess.run(['xwininfo', '-root', '-tree'], capture_output=True, text=True, timeout=10).stdout
        for wid, name in re.findall(r'^\s*(0x[0-9a-f]+) "([^"]*)":', tree, re.M):
            p = subprocess.run(['xprop', '-id', wid, '_NET_WM_PID'], capture_output=True, text=True, timeout=5).stdout
            m = re.search(r'= (\d+)', p)
            if m and int(m.group(1)) in pids and name:
                out['x11'].append({'pid': int(m.group(1)), 'window': wid, 'name': name})
    except Exception as e:  # noqa: BLE001
        out['errors'].append('x11: %s' % e)
out['ok'] = any(w['role'] in ('frame', 'window', 'dialog', 'alert', 'file chooser') for w in out['atspi']) or bool(out['x11'])
print(json.dumps(out))
