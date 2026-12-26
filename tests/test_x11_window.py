# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Nano Reborn contributors
"""jnr_x11_window.c, the window of nv3dsink, built for this computer with stand-ins for the two LGPL headers it reads.
examples/multimedia_gaps2/video_sink_test/nv3dsink_test.sh tests it with the published sources."""
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

GAPS = Path(__file__).resolve().parents[1] / 'examples/multimedia_gaps2'
PC = ['pkg-config', '--cflags', '--libs', 'gstreamer-1.0', 'x11']
# only what jnr_x11_window.c and the test use, with the names of the published headers
WINDOW_H = '''#pragma once
#include <gst/gst.h>
typedef GstObject GstNvVideoDisplay;
typedef struct { GstObject parent; GstNvVideoDisplay *display; } GstNvVideoWindow;
typedef struct {
  GstObjectClass parent_class;
  guintptr (*get_handle)(GstNvVideoWindow *);
  gboolean (*set_handle)(GstNvVideoWindow *, guintptr);
  gboolean (*create_window)(GstNvVideoWindow *, gint, gint, gint, gint);
  gboolean (*draw)(GstNvVideoWindow *, GstBuffer *);
} GstNvVideoWindowClass;
GType gst_nv_video_window_get_type(void);
#define GST_TYPE_NV_VIDEO_WINDOW (gst_nv_video_window_get_type())
#define GST_NV_VIDEO_WINDOW(o) (G_TYPE_CHECK_INSTANCE_CAST((o), GST_TYPE_NV_VIDEO_WINDOW, GstNvVideoWindow))
#define GST_NV_VIDEO_WINDOW_CLASS(k) (G_TYPE_CHECK_CLASS_CAST((k), GST_TYPE_NV_VIDEO_WINDOW, GstNvVideoWindowClass))
'''
DISPLAY_X11_H = '''#pragma once
#define XLIB_ILLEGAL_ACCESS
#include <X11/Xlib.h>
#include "window.h"
typedef struct { GstNvVideoDisplay parent; Display *dpy; } GstNvVideoDisplayX11;
typedef struct { GstObjectClass parent_class; } GstNvVideoDisplayX11Class;
GType gst_nv_video_display_x11_get_type(void);
#define GST_NV_VIDEO_DISPLAY_X11(o) \\
  (G_TYPE_CHECK_INSTANCE_CAST((o), gst_nv_video_display_x11_get_type(), GstNvVideoDisplayX11))
'''


@unittest.skipUnless(shutil.which('gcc') and shutil.which('pkg-config') and not subprocess.run(PC, capture_output=True).returncode,
                     'no gcc or no GStreamer and Xlib development files')
class X11Window(unittest.TestCase):
    def test_window(self):
        flags = subprocess.run(PC, capture_output=True, text=True, check=True).stdout.split()
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / 'window.h').write_text(WINDOW_H)
            (Path(d) / 'display_x11.h').write_text(DISPLAY_X11_H)
            # -lX11 is not used: a call to an Xlib function that the test does not know stops the build
            subprocess.run(['gcc', '-std=gnu11', '-O2', '-Wall', '-Wextra', '-Werror', '-I', d, '-I', GAPS,
                            GAPS / 'video_sink_test/x11_window_test.c', GAPS / 'jnr_x11_window.c', '-o', d + '/test',
                            *(f for f in flags if f != '-lX11')], check=True, timeout=120)
            r = subprocess.run([d + '/test'], capture_output=True, text=True, timeout=60, env={'G_DEBUG': 'fatal-criticals'})
            self.assertEqual((r.returncode, r.stdout), (0, 'ok\n'), r.stderr)


if __name__ == '__main__':
    unittest.main()
