#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Nano Reborn: WebKitGTK rendering probe (GTK 3 + WebKit2 4.1, the engine yelp and other GNOME apps use).
# Loads a local page, waits for load-finished, reads a marker with JavaScript and takes a snapshot that the web
# process paints, then (optionally) a WebGL page.  Prints one JSON line.  The environment chooses the variant
# (sandbox, compositing, Skia CPU rendering, EGL vendor list); this script never disables the sandbox itself.
import json
import sys

import gi
gi.require_version('Gtk', '3.0')
gi.require_version('WebKit2', '4.1')
from gi.repository import GLib, Gtk, WebKit2  # noqa: E402

MARK = 'JNR-WEBKIT-CONTENT-4711'
PLAIN = ('<!doctype html><html><head><title>%s</title></head><body style="margin:0;background:#00ff00">'
         '<div id="m" style="font:20px sans-serif">%s</div></body></html>' % (MARK, MARK))
WEBGL = ('<!doctype html><html><body><canvas id="c" width="64" height="64"></canvas><script>'
         'var g=document.getElementById("c").getContext("webgl");document.title=g?"webgl-ok":"webgl-null";'
         '</script></body></html>')
res = {'mark': MARK, 'crashed': None, 'load_finished': False, 'js': None, 'green_fraction': None,
       'snapshot': None, 'webgl': None, 'timeout': False}
want_webgl = '--webgl' in sys.argv
stage = ['plain']


def done(*_):
    Gtk.main_quit()
    return False


def green(surface):
    import cairo
    if not isinstance(surface, cairo.ImageSurface):
        img = cairo.ImageSurface(cairo.FORMAT_ARGB32, 200, 150)
        cr = cairo.Context(img)
        cr.set_source_surface(surface, 0, 0)
        cr.paint()
        surface = img
    surface.flush()
    w, h, st = surface.get_width(), surface.get_height(), surface.get_stride()
    data = bytes(surface.get_data())
    n = g = 0
    for y in range(0, h, 4):
        for x in range(0, w, 4):
            b_, g_, r_ = data[y * st + 4 * x], data[y * st + 4 * x + 1], data[y * st + 4 * x + 2]
            n += 1
            g += g_ > 200 and r_ < 80 and b_ < 80
    return round(g / max(n, 1), 3), '%dx%d' % (w, h)


def on_snapshot(view, result):
    try:
        res['green_fraction'], res['snapshot'] = green(view.get_snapshot_finish(result))
    except Exception as e:  # noqa: BLE001
        res['snapshot'] = 'error: %s' % e
    if want_webgl:
        stage[0] = 'webgl'
        view.load_html(WEBGL, 'file:///jd-webgl/')
    else:
        done()


def on_js(view, result):
    try:
        v = view.evaluate_javascript_finish(result)
        res['js'] = v.to_string()
    except Exception as e:  # noqa: BLE001
        res['js'] = 'error: %s' % e
    view.get_snapshot(WebKit2.SnapshotRegion.VISIBLE, WebKit2.SnapshotOptions.NONE, None, on_snapshot)


def after_load(view):
    if stage[0] == 'plain':
        view.evaluate_javascript('document.getElementById("m").textContent', -1, None, None, None, on_js)
    else:
        res['webgl'] = view.get_title()
        done()
    return False


def on_load(view, ev):
    if ev == WebKit2.LoadEvent.FINISHED:
        if stage[0] == 'plain':
            res['load_finished'] = True
        GLib.timeout_add(1500, after_load, view)


def on_crash(view, reason):
    key = 'crashed' if stage[0] == 'plain' else 'webgl'
    res[key] = 'web_process_terminated_' + reason.value_nick
    done()


win = Gtk.Window(title='jd-webkit')
win.set_default_size(200, 150)
view = WebKit2.WebView()
view.connect('load-changed', on_load)
view.connect('web-process-terminated', on_crash)
win.add(view)
win.show_all()
ctx = view.get_context()
res['sandbox_enabled'] = ctx.get_sandbox_enabled() if hasattr(ctx, 'get_sandbox_enabled') else None
res['webkit'] = '%d.%d.%d' % (WebKit2.get_major_version(), WebKit2.get_minor_version(), WebKit2.get_micro_version())
view.load_html(PLAIN, 'file:///jd-webkit/')


def on_timeout():
    res['timeout'] = True
    return done()


GLib.timeout_add_seconds(int(sys.argv[1]) if len(sys.argv) > 1 and sys.argv[1].isdigit() else 40, on_timeout)
Gtk.main()
res['renders'] = bool(not res['crashed'] and res['load_finished'] and res['js'] == MARK and
                      (res['green_fraction'] or 0) > 0.5)
print(json.dumps(res))
