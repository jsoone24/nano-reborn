# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Nano Reborn contributors
"""The checks of nv3dsink_test.sh. check.py OUTDIR"""
import os
import struct
import subprocess
import sys
import time

OUT = sys.argv[1]
W, H = 320, 240
bad = 0


def run(pipeline, *args, **env):
    for n in ('pictures', 'log'):
        if os.path.exists(OUT + '/' + n):
            os.unlink(OUT + '/' + n)
    e = dict(os.environ, SHIM_OUT=OUT + '/pictures', SHIM_LOG=OUT + '/log', **env)
    t = time.monotonic()
    r = subprocess.run([OUT + '/run', *args, pipeline], env=e, capture_output=True, text=True, timeout=120)
    log = open(OUT + '/log').read().splitlines() if os.path.exists(OUT + '/log') else []
    return r.returncode, r.stdout + r.stderr, pictures(), log, time.monotonic() - t


def pictures():
    out = []
    try:
        d = open(OUT + '/pictures', 'rb').read()
    except FileNotFoundError:
        return out
    while d:
        w, h = struct.unpack_from('ii', d)
        out.append((w, h, d[8:8 + 4 * w * h]))
        d = d[8 + 4 * w * h:]
    return out


def pixel(p, x, y):     # y counts from the top
    w, h, d = p
    i = 4 * ((h - 1 - y) * w + x)
    return tuple(d[i:i + 3])


def check(name, ok, detail=''):
    global bad
    bad += not ok
    print('STEP name=%s result=%s%s' % (name, 'PASS' if ok else 'FAIL', '' if ok else ' ' + str(detail)[-900:]), flush=True)


def near(a, b, tol):
    return all(abs(x - y) <= tol for x, y in zip(a, b))


# the picture: a colour bar pattern. Its top is seven bars: white, yellow, cyan, green, magenta, red, blue. At the bottom
# there is a white field under the yellow bar. So a swapped colour, a mirrored picture and a picture upside down are all seen.
reference = subprocess.run([OUT + '/run', 'videotestsrc num-buffers=1 ! video/x-raw,format=RGBA,width=%d,height=%d ! '
                            'filesink location=%s/reference' % (W, H, OUT)], capture_output=True)
ref = open(OUT + '/reference', 'rb').read()
POINTS = [(int(W * (i + .5) / 7), H // 4) for i in range(7)] + [(int(W * .25), H - 10)]
# a video sink draws the first frame twice: when the pipeline is ready to play, and again when it plays
FORMATS = 'RGBA BGRA ARGB ABGR RGBx BGRx xRGB xBGR AYUV Y444 I420 YV12 NV12 NV21 Y42B Y41B RGB BGR RGB16'.split()
for f in FORMATS:
    rc, text, pics, log, _ = run('videotestsrc num-buffers=3 ! video/x-raw,format=%s,width=%d,height=%d ! nv3dsink sync=false'
                                 % (f, W, H))
    diffs = []
    if pics:
        for x, y in POINTS:
            i = 4 * (y * W + x)
            if not near(pixel(pics[-1], x, y), ref[i:i + 3], 12):
                diffs.append(((x, y), pixel(pics[-1], x, y), tuple(ref[i:i + 3])))
    check('draw_' + f, rc == 0 and len(pics) == 4 and pics[0][:2] == (W, H) and not diffs, (rc, len(pics), diffs, text))
    check('no_cuda_call_' + f, not [x for x in log if x.startswith('cu')], log)

rc, text, pics, log, _ = run('videotestsrc num-buffers=2 ! video/x-raw,format=I420,width=320,height=240 ! '
                             'nv3dsink sync=false window-x=33 window-y=44 window-width=640 window-height=360')
check('window_properties', rc == 0 and 'XCreateWindow at 33,44' in log and 'XCreateWindow size 640x360' in log
      and pics and pics[0][:2] == (640, 360), (rc, log, text))
check('window_closed', [x for x in log if x.startswith('XDestroyWindow')] and log[-1].startswith('XCloseDisplay'), log)

SRC = 'videotestsrc num-buffers=5 ! video/x-raw,format=I420,width=64,height=48,framerate=30/1 ! '
rc, text, pics, log, _ = run(SRC.replace('num-buffers=5 ', '') + 'nv3dsink', '--seek')
check('play_again_after_seek', rc == 0 and 'AGAIN' in text and 'refused' not in text and len(pics) >= 30, (rc, len(pics), text))
rc, text, pics, log, _ = run(SRC + 'nv3dsink', '--restart')
check('play_again_after_null', rc == 0 and len(pics) == 12, (rc, len(pics), text))
for what in ('init', 'config', 'context', 'surface'):
    rc, text, pics, log, took = run(SRC + 'nv3dsink', SHIM_FAIL=what)
    check('error_when_%s_fails' % what, rc == 1 and 'ERROR' in text and took < 10, (rc, text, took))
print('FAILED %d' % bad if bad else 'all passed')
sys.exit(bool(bad))
