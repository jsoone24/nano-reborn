# SPDX-License-Identifier: MIT
"""Programs of examples/multimedia_gaps2, hwenc and camera_exif when the other side fails: Ctrl-C, a reader that has gone,
frames above the limit, an X server without DRI3, a Wayland connection that ends, folders in /tmp, interrupted runs."""
import contextlib
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
GAPS, HWENC = ROOT / 'examples/multimedia_gaps2', ROOT / 'examples/hwenc'
IN = ROOT / 'artifacts/multimedia-inputs'
GST = ['gstreamer-1.0', 'gstreamer-base-1.0', 'gstreamer-video-1.0']
LOADER = '/lib64/ld-linux-x86-64.so.2'
PLUGINS = Path('/usr/lib/x86_64-linux-gnu/gstreamer-1.0')


def flags(*packages):
    if not shutil.which('gcc') or not shutil.which('pkg-config'):
        return None
    r = subprocess.run(['pkg-config', '--cflags', '--libs', *packages], capture_output=True, text=True)
    return None if r.returncode else r.stdout.split()


def gcc(*a):
    r = subprocess.run(['gcc', '-O1', '-g', '-Wall', *map(str, a)], capture_output=True, text=True)
    if r.returncode:
        raise AssertionError(r.stderr)


class Temp(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir)

    def write(self, name, text, mode=0o644):
        p = self.dir / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
        p.chmod(mode)
        return p


APP = r'''
#include <glib-unix.h>
#include <gst/gst.h>
#include <signal.h>
static GMainLoop *loop; static GstElement *p; static int rc;
static gboolean on_int(gpointer d) { (void)d; gst_element_send_event(p, gst_event_new_eos()); return TRUE; }
static gboolean on_msg(GstBus *b, GstMessage *m, gpointer d) {
  (void)b; (void)d;
  if (GST_MESSAGE_TYPE(m) == GST_MESSAGE_ERROR) {
    GError *e = NULL; gst_message_parse_error(m, &e, NULL); g_print("error: %s\n", e->message); rc = 1; g_main_loop_quit(loop);
  } else if (GST_MESSAGE_TYPE(m) == GST_MESSAGE_EOS) { g_print("eos\n"); g_main_loop_quit(loop); }
  return TRUE;
}
int main(int c, char **v) { /* MODE PIPELINE */
  (void)c;
  gst_init(NULL, NULL);
  if (!g_strcmp0(v[1], "ignore")) signal(SIGCHLD, SIG_IGN);
  loop = g_main_loop_new(NULL, FALSE);
  p = gst_parse_launch(v[2], NULL);
  if (!p) return 2;
  g_unix_signal_add(SIGINT, on_int, NULL);
  gst_bus_add_watch(gst_element_get_bus(p), on_msg, NULL);
  gst_element_set_state(p, GST_STATE_PLAYING);
  gst_element_get_state(p, NULL, NULL, 20 * GST_SECOND);
  g_print("ready\n"); fflush(stdout);
  g_main_loop_run(loop);
  gint64 t = g_get_monotonic_time();
  gst_element_set_state(p, GST_STATE_NULL);
  g_print("stop_ms=%d\n", (int)((g_get_monotonic_time() - t) / 1000));
  return rc;
}
'''
BAD_REPLY = r'''
#include <stdint.h>
#include <unistd.h>
int main(void) { /* takes one byte of JPEG, answers with a grey image of 64 x 2000000000 */
  uint32_t start[6] = {0x3153524a}, rq[6], rs[7] = {0x3153524a, 0, 64, 2000000000, 4, 13, 1}, plane[2] = {1, 1};
  char c;
  if (write(1, start, 24) != 24 || read(0, rq, 24) != 24 || read(0, &c, 1) != 1) return 1;
  if (write(1, rs, 28) != 28 || write(1, plane, 8) != 8 || write(1, &c, 1) != 1) return 1;
  return (int)read(0, &c, 1);
}
'''
NVINC = sorted(ROOT.glob('artifacts/nano-reborn-sdk/build-*/mmapi/src-r36/include/nvbufsurface.h'))


@unittest.skipUnless(flags(*GST) and flags('libjpeg') and NVINC and Path(LOADER).exists() and
                     (PLUGINS / 'libgstmultifile.so').exists(),
                     'no gcc, GStreamer or libjpeg development files, no gstreamer1.0-plugins-good, or no fetched nvbufsurface.h')
class JpegPlugin(Temp):
    def setUp(self):
        super().setUp()
        (self.dir / 'p').mkdir()
        self.plugin()
        for n in ('coreelements', 'videotestsrc', 'multifile'):
            (self.dir / 'p' / f'libgst{n}.so').symlink_to(PLUGINS / f'libgst{n}.so')
        self.app = self.dir / 'app'
        gcc(self.write('app.c', APP), '-o', self.app, *flags(*GST))
        self.env = {'PATH': '/usr/bin:/bin', 'HOME': str(self.dir), 'GST_PLUGIN_SYSTEM_PATH_1_0': str(self.dir / 'p'),
                    'GST_PLUGIN_PATH_1_0': '', 'GST_REGISTRY_1_0': str(self.dir / 'registry.bin'), 'GST_REGISTRY_FORK': 'no'}

    def plugin(self, source=GAPS / 'd03/mock_jnr_jpeg.c'):
        helper = self.dir / 'mock'
        gcc(f'-DSELF="{helper}"', source, '-o', helper, '-ljpeg')
        gcc('-shared', '-fPIC', f'-DHELPER="{helper}"', f'-DLOADER="{LOADER}"', '-I', ROOT / 'examples/camera_exif', '-I',
            NVINC[-1].parent, GAPS / 'd03/gstjnrnvjpeg.c', '-o', self.dir / 'p/libgstjnrnvjpeg.so', *flags(*GST))

    def run_app(self, mode, pipeline):
        return subprocess.run([self.app, mode, pipeline], env=self.env, capture_output=True, text=True, timeout=60)

    def test_ctrl_c_ends_the_stream_and_not_the_helper(self):
        p = subprocess.Popen([self.app, 'int', 'videotestsrc pattern=black ! video/x-raw,format=I420,width=1280,height=720 ! '
                              'nvjpegenc ! fakesink'], env=self.env, stdout=subprocess.PIPE, text=True, start_new_session=True)
        self.addCleanup(p.stdout.close)
        self.assertEqual(p.stdout.readline(), 'ready\n')
        time.sleep(0.5)
        os.killpg(p.pid, signal.SIGINT)     # what a terminal does: the whole foreground process group gets it
        out = p.communicate(timeout=30)[0]
        self.assertEqual((p.returncode, out.splitlines()[0]), (0, 'eos'), out)

    def test_stop_in_a_program_that_ignores_sigchld(self):
        r = self.run_app('ignore', 'videotestsrc num-buffers=2 ! video/x-raw,format=I420,width=64,height=64 ! nvjpegenc ! fakesink')
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertLess(int(re.search(r'stop_ms=(\d+)', r.stdout)[1]), 1500)

    def test_reply_with_an_impossible_size(self):
        self.plugin(self.write('bad.c', BAD_REPLY))
        jpg = self.write('x.jpg', 'x')
        r = self.run_app('bad', f'multifilesrc location={jpg} num-buffers=1 caps=image/jpeg ! nvjpegdec ! fakesink')
        self.assertEqual((r.returncode, r.stdout.count('error: hardware JPEG helper failed')), (1, 1), r.stdout + r.stderr)

    def test_frame_above_the_limit_has_its_own_message(self):
        r = self.run_app('big', 'videotestsrc num-buffers=1 pattern=black ! video/x-raw,format=I420,width=8192,height=8192 ! '
                         'nvjpegenc ! fakesink')
        self.assertEqual(r.returncode, 1)
        self.assertIn(os.strerror(27), r.stdout)     # EFBIG
        self.assertNotIn('helper gone', r.stdout)


MOCK_R32 = r'''
#include <gst/gst.h>
typedef struct { GstElement e; GstPad *src; } Mock; typedef struct { GstElementClass c; } MockClass;
G_DEFINE_TYPE(Mock, mock, GST_TYPE_ELEMENT)
static GstStaticPadTemplate ti = GST_STATIC_PAD_TEMPLATE("sink", GST_PAD_SINK, GST_PAD_ALWAYS, GST_STATIC_CAPS_ANY);
static GstStaticPadTemplate to = GST_STATIC_PAD_TEMPLATE("src", GST_PAD_SRC, GST_PAD_ALWAYS, GST_STATIC_CAPS_ANY);
static GstFlowReturn chain(GstPad *p, GstObject *o, GstBuffer *b) { (void)p; return gst_pad_push(((Mock *)o)->src, b); }
static gboolean event(GstPad *p, GstObject *o, GstEvent *ev) { /* raw -> raw NVMM -> H.264 */
  if (GST_EVENT_TYPE(ev) != GST_EVENT_CAPS) return gst_pad_event_default(p, o, ev);
  GstCaps *c; gst_event_parse_caps(ev, &c);
  if (gst_structure_has_name(gst_caps_get_structure(c, 0), "video/x-raw") &&
      !gst_caps_features_contains(gst_caps_get_features(c, 0), "memory:NVMM")) {
    c = gst_caps_copy(c); gst_caps_set_features(c, 0, gst_caps_features_new("memory:NVMM", NULL));
  } else c = gst_caps_from_string("video/x-h264,stream-format=byte-stream,alignment=au");
  gst_event_unref(ev);
  gboolean ok = gst_pad_push_event(((Mock *)o)->src, gst_event_new_caps(c)); gst_caps_unref(c); return ok;
}
static void set(GObject *o, guint i, const GValue *v, GParamSpec *s) { (void)o; (void)i; (void)v; (void)s; }
static void mock_class_init(MockClass *k) {
  G_OBJECT_CLASS(k)->set_property = set;
  g_object_class_install_property(G_OBJECT_CLASS(k), 1, g_param_spec_uint("bitrate", "", "", 0, G_MAXUINT, 0, G_PARAM_WRITABLE));
  g_object_class_install_property(G_OBJECT_CLASS(k), 2, g_param_spec_boolean("insert-sps-pps", "", "", 0, G_PARAM_WRITABLE));
  gst_element_class_set_static_metadata(GST_ELEMENT_CLASS(k), "m", "m", "m", "m");
  gst_element_class_add_static_pad_template(GST_ELEMENT_CLASS(k), &ti);
  gst_element_class_add_static_pad_template(GST_ELEMENT_CLASS(k), &to);
}
static void mock_init(Mock *m) {
  GstPad *s = gst_pad_new_from_static_template(&ti, "sink");
  gst_pad_set_chain_function(s, chain); gst_pad_set_event_function(s, event); gst_element_add_pad(&m->e, s);
  gst_element_add_pad(&m->e, m->src = gst_pad_new_from_static_template(&to, "src"));
}
static gboolean init(GstPlugin *p) {
  return gst_element_register(p, "nvvidconv", 1, mock_get_type()) && gst_element_register(p, "nvv4l2h264enc", 1, mock_get_type()) &&
         gst_element_register(p, "h264parse", 1, mock_get_type());
}
#define PACKAGE "mock"
GST_PLUGIN_DEFINE(GST_VERSION_MAJOR, GST_VERSION_MINOR, mockr32, "mock", init, "1", "LGPL", "mock", "mock")
'''


@unittest.skipUnless(flags(*GST) and Path(LOADER).exists() and (PLUGINS / 'libgstrawparse.so').exists(),
                     'no gcc or no GStreamer development files')
class HwEnc(Temp):
    def setUp(self):
        super().setUp()
        p = self.dir / 'r32'
        for d in ('gfx-r32-test/lib', 'gfx-r32-test/gst', 'libexec/gst-system', 'libexec/egl-external-platform.d'):
            (p / d).mkdir(parents=True)
        (p / 'current').symlink_to('gfx-r32-test')
        (p / 'libexec/gst-system/libgstcoreelements.so').symlink_to(PLUGINS / 'libgstcoreelements.so')
        shutil.copy(PLUGINS / 'libgstrawparse.so', p / 'current/gst')
        gcc('-shared', '-fPIC', self.write('m.c', MOCK_R32), '-o', p / 'current/gst/libgstmockr32.so', *flags(*GST))
        self.exe = p / 'libexec/jnr-hwenc'
        gcc('-DJNR_G3_ID="gfx-r32-test"', f'-DR32_PREFIX="{p}"', f'-DLOADER="{LOADER}"', HWENC / 'jnr-hwenc.c', '-o', self.exe, '-ldl')

    def start(self, *a, **env):
        with (self.dir / 'err').open('w') as err:
            p = subprocess.Popen([self.exe, '--codec', 'h264', '--width', '64', '--height', '64', '--fps', '30', *a],
                                 env={'PATH': '/usr/bin:/bin', **env}, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=err)
        self.addCleanup(p.stdout.close)
        self.addCleanup(p.wait)
        self.addCleanup(p.kill)
        return p

    def test_framed_ends_when_the_reader_has_gone(self):
        p = self.start('--framed', HOME=str(self.dir))

        def feed():
            with contextlib.suppress(OSError):
                while True:
                    p.stdin.write(bytes(6144))
                    p.stdin.flush()
                    time.sleep(0.005)
            with contextlib.suppress(OSError):
                p.stdin.close()
        t = threading.Thread(target=feed, daemon=True)
        t.start()
        self.addCleanup(t.join, 5)
        self.assertEqual(p.stdout.read(4), b'JHE1', (self.dir / 'err').read_text())
        p.stdout.close()
        self.assertEqual(p.wait(timeout=15), 70)

    def test_registry_without_home_is_not_in_a_folder_of_everybody(self):
        p = self.start('--dry-run', '--hold', '30')
        self.addCleanup(p.stdin.close)
        end = time.time() + 20
        while time.time() < end and 'JNR_HWENC_HOLD' not in (self.dir / 'err').read_text():
            time.sleep(0.1)
        err = (self.dir / 'err').read_text()
        self.assertIn('stage=dry_run_ready', err)
        env = dict(x.split('=', 1) for x in Path(f'/proc/{p.pid}/environ').read_text().split('\0') if x)
        d = Path(env['GST_REGISTRY_1_0']).parent
        while not d.exists() or d.name.startswith('jnr-hwenc'):
            d = d.parent
        self.assertFalse(d.is_dir() and d.stat().st_mode & stat.S_IWOTH, env['GST_REGISTRY_1_0'])


YUY2 = r'''
#include <gst/video/video.h>
#include <stdio.h>
PART
int main(void) {
  /* 4:2:2 picture of 3x1: the second chroma pair belongs to the last pixel alone */
  guint8 y[] = {1, 2, 3}, u[] = {11, 12, 13}, v[] = {21, 22, 23}, out[8];
  const JnrPlane s[3] = {{y, 3, 1}, {u, 2, 1}, {v, 2, 1}};
  guint8 *d[3] = {out};
  const guint stride[3] = {8};
  memset(out, 99, sizeof out);
  write_planes(GST_VIDEO_FORMAT_YUY2, GST_VIDEO_FORMAT_Y42B, s, 3, 1, d, stride);
  for (int i = 0; i < 8; i++) printf("%d ", out[i]);
  return 0;
}
'''


@unittest.skipUnless(flags(*GST), 'no gcc or no GStreamer development files')
class JpegRows(Temp):
    def test_yuy2_of_an_odd_width_has_its_last_chroma_value(self):
        t = (GAPS / 'd03/gstjnrnvjpeg.c').read_text()
        part = t[t.index('typedef struct {\n  guint8 *p;'):t.index('/* writes a decoded frame into an NVMM buffer')]
        nvmm = (GAPS / 'jnr_nvmm.h').read_text()
        copy = re.search(r'^static[^\n]*jnr_copy_rows.*?^}', nvmm, re.M | re.S)[0]
        gcc(self.write('y.c', YUY2.replace('PART', copy + '\n' + part)), '-o', self.dir / 'y', *flags(*GST))
        r = subprocess.run([self.dir / 'y'], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.stdout.split(), '1 11 2 21 3 12 3 22'.split())


X_TEST = r'''
#include JNR_SRC
static int queries, disconnects;
static xcb_screen_t screen;
static xcb_query_extension_reply_t no_ext;
__asm__(".data\n.globl xcb_dri3_id, xcb_present_id\nxcb_dri3_id:\nxcb_present_id: .quad 0, 0\n.text");
xcb_connection_t *xcb_connect(const char *n, int *s) { (void)n; (void)s; return (xcb_connection_t *)&screen; }
void xcb_disconnect(xcb_connection_t *c) { (void)c; disconnects++; }
int xcb_connection_has_error(xcb_connection_t *c) { (void)c; return 0; }
const xcb_setup_t *xcb_get_setup(xcb_connection_t *c) { (void)c; return NULL; }
xcb_screen_iterator_t xcb_setup_roots_iterator(const xcb_setup_t *s) { (void)s; return (xcb_screen_iterator_t){&screen, 1, 0}; }
xcb_depth_iterator_t xcb_screen_allowed_depths_iterator(const xcb_screen_t *s) { (void)s; return (xcb_depth_iterator_t){0}; }
const xcb_query_extension_reply_t *xcb_get_extension_data(xcb_connection_t *c, xcb_extension_t *e) { (void)c; (void)e; return &no_ext; }
xcb_dri3_query_version_cookie_t xcb_dri3_query_version(xcb_connection_t *c, uint32_t a, uint32_t b) {
  (void)c; (void)a; (void)b; queries++; return (xcb_dri3_query_version_cookie_t){0}; }
xcb_dri3_query_version_reply_t *xcb_dri3_query_version_reply(xcb_connection_t *c, xcb_dri3_query_version_cookie_t k, xcb_generic_error_t **e) {
  (void)c; (void)k; (void)e; return NULL; }
xcb_present_query_version_cookie_t xcb_present_query_version(xcb_connection_t *c, uint32_t a, uint32_t b) {
  (void)c; (void)a; (void)b; queries++; return (xcb_present_query_version_cookie_t){0}; }
xcb_present_query_version_reply_t *xcb_present_query_version_reply(xcb_connection_t *c, xcb_present_query_version_cookie_t k, xcb_generic_error_t **e) {
  (void)c; (void)k; (void)e; return NULL; }
int main(void) {
  EGLDisplay d = getPlatformDisplay(NULL, EGL_PLATFORM_XCB_EXT, NULL, NULL);
  EGLBoolean ok = hookInitialize(d, NULL, NULL);
  printf("ok=%d queries=%d disconnects=%d\n", (int)ok, queries, disconnects);
  return 0;
}
'''


# eglQuerySurface while another thread holds the lock and destroys the surface
X_QUERY = r'''
#include JNR_SRC
static int done;
static EGLBoolean query(EGLDisplay d, EGLSurface s, EGLint a, EGLint *v) { (void)d; (void)a; *v = s == (EGLSurface)7; return EGL_TRUE; }
static JDpy d;
static JSurf *s;
static void *other(void *p) {
  EGLint v = -1;
  (void)p;
  hookQuerySurface((EGLDisplay)&d, (EGLSurface)s, EGL_WIDTH, &v);
  __atomic_store_n(&done, 1, __ATOMIC_SEQ_CST);
  return NULL;
}
int main(void) {
  pthread_t t;
  EGLint w = 0, h = 0, i = 0;
  s = calloc(1, sizeof *s);
  s->d = &d; s->w = 5; s->h = 6; s->isurf = (EGLSurface)7;
  egl.QuerySurface = query; d.inited = 1; d.surfs = s; dpys = &d;
  hookQuerySurface((EGLDisplay)&d, (EGLSurface)s, EGL_WIDTH, &w);
  hookQuerySurface((EGLDisplay)&d, (EGLSurface)s, EGL_HEIGHT, &h);
  hookQuerySurface((EGLDisplay)&d, (EGLSurface)s, EGL_CONFIG_ID, &i);
  pthread_mutex_lock(&lock);
  pthread_create(&t, NULL, other, NULL);
  usleep(300000);
  printf("%d %d inner=%d read_under_the_lock_of_another=%d\n", w, h, i, __atomic_load_n(&done, __ATOMIC_SEQ_CST));
  d.surfs = NULL;
  free(s);
  pthread_mutex_unlock(&lock);
  pthread_join(t, NULL);
  return 0;
}
'''


@unittest.skipUnless(shutil.which('gcc') and (IN / 'sysroot/usr/include/xcb/dri3.h').is_file(), 'no gcc or no fetched headers')
class EglX11(Temp):
    def run_x(self, source):
        for n in ('xcb', 'EGL', 'KHR', 'GLES2'):
            (self.dir / n).symlink_to(IN / 'sysroot/usr/include' / n)
        gcc('-std=gnu99', '-w', '-no-pie', '-D_GNU_SOURCE', f'-DJNR_SRC="{GAPS}/jnr_egl_x11.c"',
            '-I', self.dir, '-I', IN / 'eglexternalplatform-1.2/interface',
            self.write('x.c', source), '-o', self.dir / 'x', '-lpthread', '-Wl,--unresolved-symbols=ignore-all')
        return subprocess.run([self.dir / 'x'], capture_output=True, text=True, timeout=30)

    def test_server_without_dri3(self):
        r = self.run_x(X_TEST)
        self.assertEqual(r.stdout, 'ok=0 queries=0 disconnects=1\n', r.stderr)

    def test_query_waits_for_a_thread_that_destroys_the_surface(self):
        r = self.run_x(X_QUERY)
        self.assertEqual((r.returncode, r.stdout), (0, '5 6 inner=1 read_under_the_lock_of_another=0\n'), r.stderr)


WL_TEST = r'''
#include <poll.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <sys/socket.h>
#include <unistd.h>
#include <wayland-client.h>
typedef int gboolean; typedef void *gpointer;
#define TRUE 1
#define FALSE 0
typedef struct { int xdg_closed; } WaylandWindowData;
static struct { struct wl_display *display; } w, *wayland_display = &w;
static void global(void *d, struct wl_registry *r, uint32_t n, const char *i, uint32_t v) { (void)d; (void)r; (void)n; (void)i; (void)v; }
static void gone(void *d, struct wl_registry *r, uint32_t n) { (void)d; (void)r; (void)n; }
static const struct wl_registry_listener l = {global, gone};
FUNCTION
int main(void) {
  int s[2];
  /* wl_registry.global_remove(1) for the default queue, then wl_display.error(object 1, code 0, "x") */
  const uint32_t ev[] = {2, 12u << 16 | 1, 1, 1, 24u << 16 | 0, 1, 0, 2, 'x'};
  if (socketpair(AF_UNIX, SOCK_STREAM, 0, s)) return 2;
  w.display = wl_display_connect_to_fd(s[0]);
  wl_registry_add_listener(wl_display_get_registry(w.display), &l, NULL);
  if (write(s[1], ev, sizeof ev) != sizeof ev) return 2;
  WaylandWindowData data = {0};
  gpointer p = &data;
  alarm(5);
  platform_dispatch_wayland(&p);
  printf("second=%d error=%d\n", platform_dispatch_wayland(&p), wl_display_get_error(w.display) != 0);
  return 0;
}
'''


class EglWayland(Temp):
    @unittest.skipUnless(flags('wayland-client'), 'no gcc or no libwayland development files')
    def test_dispatch_returns_after_a_connection_error(self):
        added = '\n'.join(x[1:] for x in (GAPS / 'gst-egl-xdg-shell.patch').read_text().splitlines() if x.startswith('+'))
        f = re.search(r'^gboolean\nplatform_dispatch_wayland .*?^}$', added, re.M | re.S)[0]
        gcc(self.write('w.c', WL_TEST.replace('FUNCTION', f)), '-o', self.dir / 'w', *flags('wayland-client'))
        r = subprocess.run([self.dir / 'w'], capture_output=True, text=True, timeout=30)
        self.assertEqual((r.returncode, r.stdout), (0, 'second=0 error=1\n'))


class Scripts(Temp):
    def stubs(self, **files):
        for n, t in files.items():
            self.write('bin/' + n, '#!/bin/sh\n' + t, 0o755)
        return {'PATH': f'{self.dir}/bin:/usr/bin:/bin', 'LOG': str(self.dir / 'log')}

    def test_default_folders_are_new_and_private(self):
        env = self.stubs(date='echo T\n', aplay='exit 1\n')
        r = subprocess.run(['sh', GAPS / 'd09_xbar_route.sh'], env=env, capture_output=True, text=True, timeout=30)
        out = Path(re.search(r' out=(\S+)', r.stdout)[1])
        self.addCleanup(shutil.rmtree, out, True)
        self.assertEqual(stat.S_IMODE(out.stat().st_mode), 0o700)
        self.assertNotEqual(out.name, 'd09x-T')     # a name that another user can make first
        self.assertRegex((GAPS / 'd05_nveglglessink_gnome.sh').read_text(), r'(?m)^OUT=\$\{3:-\$\(mktemp -d ')

    def test_xbar_route_restores_the_mixer_when_it_is_stopped(self):
        env = self.stubs(alsactl='echo "alsactl $*" >> "$LOG"\n', amixer='echo "amixer $*" >> "$LOG"\n',
                         aplay='[ "$1" = -l ] && { echo "card 1: APE"; exit; }; echo playing >> "$LOG"; sleep 1\n')
        p = subprocess.Popen(['sh', GAPS / 'd09_xbar_route.sh'], env={**env, 'OUT': str(self.dir / 'o')},
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(p.wait)
        self.addCleanup(p.kill)
        end = time.time() + 30
        while time.time() < end and not ((self.dir / 'log').exists() and 'playing' in (self.dir / 'log').read_text()):
            time.sleep(0.05)
        p.terminate()
        self.assertEqual(p.wait(timeout=30), 130)
        self.assertIn('restore APE', (self.dir / 'log').read_text().splitlines()[-1])

    def test_a_client_that_hangs_does_not_stop_the_egl_test(self):
        s = (GAPS / 'c05_egl_x11.sh').read_text()
        f = '\n'.join(re.search(r'^%s\(\) \{.*?^\}$' % n, s, re.M | re.S)[0] for n in ('as_user', 'probe_run'))
        env = self.stubs(runuser='exec sleep 20\n', pgrep='exit 1\n')
        # the limit is 30 s above the time of the probe: 1 s here
        t = self.write('t.sh', f'RUN={self.dir} DUSER=u UIDN=1 XDISP=:0 XAUTH= VENDOR_JSON= PROBE_PAT=x\n{f}\n'
                               'probe_run a -29 ready prog; echo "PR_RC=$PR_RC"\n')
        r = subprocess.run(['sh', t], env=env, capture_output=True, text=True, timeout=15)
        self.assertIn('PR_RC=124\n', r.stdout, r.stderr)


class Inputs(Temp):
    def test_interrupted_extraction_leaves_no_folder(self):
        sys.path.insert(0, str(GAPS))
        self.addCleanup(sys.path.remove, str(GAPS))
        import inputs

        def extractall(_, path, **__):
            (Path(path) / 'eglexternalplatform-1.2').mkdir()
            raise KeyboardInterrupt
        with mock.patch.object(inputs, 'OUT', self.dir), mock.patch.object(inputs, 'fetch'), \
                mock.patch.object(inputs.tarfile, 'open') as o:
            o.return_value.__enter__.return_value.extractall = lambda *a, **k: extractall(None, *a, **k)
            with self.assertRaises(KeyboardInterrupt):
                inputs.external_platform('1.2')
        self.assertEqual(list(self.dir.iterdir()), [])


@unittest.skipUnless(shutil.which('gcc'), 'no gcc')
class ExifHeader(Temp):
    def test_needs_no_other_header(self):
        gcc('-Werror', '-Wextra', '-fsyntax-only', '-I', ROOT / 'examples/camera_exif',
            self.write('e.c', '#include "jnr_exif.h"\nint main(void) { return 0; }\n'))


if __name__ == '__main__':
    unittest.main()
