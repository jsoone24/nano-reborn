#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Nano Reborn: WebKitGTK 6.0 rendering probe (GTK 4 + WebKit 6.0).  Unlike webkit2gtk-4.1 (yelp), the 6.0
# API always runs the web process in WebKit's bubblewrap sandbox; its installed users here are GNOME Shell's portal
# helper (gir1.2-webkit-6.0), gnome-initial-setup and the evolution-data-server UI (gnome-calendar).  Same checks as
# jd_webkit.py: load-finished, JavaScript marker read-back, a web-process snapshot, then a WebGL page.
import json
import sys

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('WebKit', '6.0')
gi.require_version('GdkPixbuf', '2.0')
from gi.repository import GdkPixbuf, GLib, Gtk, WebKit  # noqa: E402

MARK = 'JNR-WEBKIT6-CONTENT-4711'
PLAIN = ('<!doctype html><html><head><title>%s</title></head><body style="margin:0;background:#00ff00">'
         '<div id="m" style="font:20px sans-serif">%s</div></body></html>' % (MARK, MARK))
WEBGL = ('<!doctype html><html><body><canvas id="c" width="64" height="64"></canvas><script>'
         'var g=document.getElementById("c").getContext("webgl");document.title=g?"webgl-ok":"webgl-null";'
         '</script></body></html>')
res = {'mark': MARK, 'crashed': None, 'load_finished': False, 'js': None, 'green_fraction': None,
       'snapshot': None, 'webgl': None, 'timeout': False, 'api': 'webkitgtk-6.0'}
want_webgl = '--webgl' in sys.argv
stage = ['plain']
loop = GLib.MainLoop()


def done(*_):
    loop.quit()
    return False


def green(texture):
    loader = GdkPixbuf.PixbufLoader.new_with_type('png')
    loader.write(texture.save_to_png_bytes().get_data())
    loader.close()
    pb = loader.get_pixbuf()
    w, h, st, nc = pb.get_width(), pb.get_height(), pb.get_rowstride(), pb.get_n_channels()
    data = pb.get_pixels()
    n = g = 0
    for y in range(0, h, 4):
        for x in range(0, w, 4):
            o = y * st + nc * x
            r_, g_, b_ = data[o], data[o + 1], data[o + 2]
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
        res['js'] = view.evaluate_javascript_finish(result).to_string()
    except Exception as e:  # noqa: BLE001
        res['js'] = 'error: %s' % e
    view.get_snapshot(WebKit.SnapshotRegion.VISIBLE, WebKit.SnapshotOptions.NONE, None, on_snapshot)


def after_load(view):
    if stage[0] == 'plain':
        view.evaluate_javascript('document.getElementById("m").textContent', -1, None, None, None, on_js)
    else:
        res['webgl'] = view.get_title()
        done()
    return False


def on_load(view, ev):
    if ev == WebKit.LoadEvent.FINISHED:
        if stage[0] == 'plain':
            res['load_finished'] = True
        GLib.timeout_add(1500, after_load, view)


def on_crash(view, reason):
    res['crashed' if stage[0] == 'plain' else 'webgl'] = 'web_process_terminated_' + reason.value_nick
    done()


Gtk.init()
win = Gtk.Window(title='jd-webkit6')
win.set_default_size(200, 150)
view = WebKit.WebView()
view.connect('load-changed', on_load)
view.connect('web-process-terminated', on_crash)
win.set_child(view)
win.present()
res['webkit'] = '%d.%d.%d' % (WebKit.get_major_version(), WebKit.get_minor_version(), WebKit.get_micro_version())
view.load_html(PLAIN, 'file:///jd-webkit6/')


def on_timeout():
    res['timeout'] = True
    return done()


GLib.timeout_add_seconds(int(sys.argv[1]) if len(sys.argv) > 1 and sys.argv[1].isdigit() else 40, on_timeout)
loop.run()
res['renders'] = bool(not res['crashed'] and res['load_finished'] and res['js'] == MARK and
                      (res['green_fraction'] or 0) > 0.5)
print(json.dumps(res))
