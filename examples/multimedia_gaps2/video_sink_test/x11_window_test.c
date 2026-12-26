/* SPDX-License-Identifier: MIT
 * Copyright (c) 2026 Nano Reborn contributors
 *
 * jnr_x11_window.c without an X server: the Xlib functions here write down each call. tests/test_x11_window.py builds it with
 * small stand-ins for window.h and display_x11.h; with -DREAL_XLIB it uses a real X server and only the mapping is left out,
 * so that nothing appears on the screen. */
#undef NDEBUG
#include <assert.h>
#include <stdio.h>
#include <string.h>
#include <X11/Xutil.h>

#include "display_x11.h"
#include "jnr_x11_window.h"

GST_DEBUG_CATEGORY(gst_debug_nv_video_window);
static GString *calls;
#define NOTE(...) g_string_append_printf(calls, __VA_ARGS__)

/* ---- the base classes, as window.c and display_x11.c have them */
G_DEFINE_ABSTRACT_TYPE(GstNvVideoWindow, gst_nv_video_window, GST_TYPE_OBJECT)
static void gst_nv_video_window_init(GstNvVideoWindow *w) { (void)w; }
static void window_finalize(GObject *o) {
  NOTE("display_released ");
  gst_object_unref(((GstNvVideoWindow *)o)->display);
  G_OBJECT_CLASS(gst_nv_video_window_parent_class)->finalize(o);
}
static void gst_nv_video_window_class_init(GstNvVideoWindowClass *k) { G_OBJECT_CLASS(k)->finalize = window_finalize; }
G_DEFINE_TYPE(GstNvVideoDisplayX11, gst_nv_video_display_x11, GST_TYPE_OBJECT)
static void gst_nv_video_display_x11_init(GstNvVideoDisplayX11 *d) { (void)d; }
static void gst_nv_video_display_x11_class_init(GstNvVideoDisplayX11Class *k) { (void)k; }

int XMapWindow(Display *d, Window w) {
  (void)d;
  NOTE("map:%lx ", w);
  return 1;
}

#ifndef REAL_XLIB
static void expect(const char *want) {
  if (strcmp(calls->str, want)) {
    fprintf(stderr, "calls: %s\nwant:  %s\n", calls->str, want);
    abort();
  }
  g_string_truncate(calls, 0);
}

static Screen screen = {.root = 1, .black_pixel = 7};
static struct { char start[4096]; } memory;

static Display *open_display(void) {
  _XPrivDisplay d = (_XPrivDisplay)&memory;
  d->screens = &screen;
  d->nscreens = 1;
  return (Display *)d;
}
Window XCreateWindow(Display *d, Window p, int x, int y, unsigned w, unsigned h, unsigned b, int depth, unsigned cls, Visual *v,
                     unsigned long mask, XSetWindowAttributes *a) {
  static Window next = 0xa0;
  (void)d;
  assert(p == 1 && b == 0 && depth == CopyFromParent && cls == InputOutput && v == CopyFromParent);
  assert(mask == CWBackPixel && a->background_pixel == 7);
  NOTE("create:%d,%d,%ux%u ", x, y, w, h);
  return next++;
}
int XMoveResizeWindow(Display *d, Window w, int x, int y, unsigned wi, unsigned h) {
  (void)d;
  NOTE("move:%lx:%d,%d,%ux%u ", w, x, y, wi, h);
  return 1;
}
Atom XInternAtom(Display *d, const char *n, Bool b) { (void)d; (void)b; assert(!strcmp(n, "WM_DELETE_WINDOW")); return 55; }
Status XSetWMProtocols(Display *d, Window w, Atom *a, int n) { (void)d; assert(n == 1 && *a == 55); NOTE("protocols:%lx ", w); return 1; }
int XStoreName(Display *d, Window w, const char *n) { (void)d; (void)w; assert(*n); return 1; }
XSizeHints *XAllocSizeHints(void) { return calloc(1, sizeof(XSizeHints)); }
int XFree(void *p) { free(p); return 1; }
void XSetWMNormalHints(Display *d, Window w, XSizeHints *s) {
  (void)d;
  assert(s->flags & USPosition);
  NOTE("hints:%lx:%d,%d ", w, s->x, s->y);
}
Status XWithdrawWindow(Display *d, Window w, int s) { (void)d; assert(s == 0); NOTE("withdraw:%lx ", w); return 1; }
int XDestroyWindow(Display *d, Window w) { (void)d; NOTE("destroy:%lx ", w); return 1; }
int XSync(Display *d, Bool b) { (void)d; assert(!b); NOTE("sync "); return 1; }
int XFlush(Display *d) { (void)d; return 1; }
#endif

static GstNvVideoWindow *new_window(Display *dpy, GstNvVideoWindowClass **k) {
  GstNvVideoWindow *w = jnr_x11_window_new();
  assert(GST_OBJECT_REFCOUNT(w) == 1 && !g_object_is_floating(w));
  *k = G_TYPE_INSTANCE_GET_CLASS(w, gst_nv_video_window_get_type(), GstNvVideoWindowClass);
  assert((*k)->get_handle(w) == 0);
  GstNvVideoDisplayX11 *d = gst_object_ref_sink(g_object_new(gst_nv_video_display_x11_get_type(), NULL));
  d->dpy = dpy;
  w->display = (GstNvVideoDisplay *)d;
  return w;
}

#ifdef REAL_XLIB
static int x_errors;
static int on_error(Display *d, XErrorEvent *e) { (void)d; fprintf(stderr, "X error %d, request %d\n", e->error_code, e->request_code); return ++x_errors; }

int main(int argc, char **argv) {
  gst_init(&argc, &argv);
  calls = g_string_new("");
  XSetErrorHandler(on_error);
  Display *dpy = XOpenDisplay(NULL), *other = XOpenDisplay(NULL);
  assert(dpy && other);
  GstNvVideoWindowClass *k;
  GstNvVideoWindow *w = new_window(dpy, &k);
  assert(k->create_window(w, 33, 44, 640, 360));
  Window id = k->get_handle(w), root;
  /* a second connection sees the window at once */
  int x, y, n;
  unsigned wi, h, b, depth;
  assert(XGetGeometry(other, id, &root, &x, &y, &wi, &h, &b, &depth) && x == 33 && y == 44 && wi == 640 && h == 360 && b == 0);
  assert((int)depth == DefaultDepth(other, DefaultScreen(other)));
  XSizeHints hints;
  long given;
  assert(XGetWMNormalHints(other, id, &hints, &given) && (hints.flags & USPosition) && hints.x == 33 && hints.y == 44);
  Atom *p;
  assert(XGetWMProtocols(other, id, &p, &n) && n == 1 && p[0] == XInternAtom(other, "WM_DELETE_WINDOW", True));
  XFree(p);
  Window app = XCreateSimpleWindow(other, DefaultRootWindow(other), 0, 0, 10, 10, 0, 0, 0);
  XSync(other, False);
  assert(k->set_handle(w, app) && k->get_handle(w) == app);
  assert(k->create_window(w, 1, 2, 300, 200) && k->get_handle(w) == id);
  /* a window manager gets the new size as a request, and carries it out a little later */
  for (int i = 0; i < 40 && XGetGeometry(other, id, &root, &x, &y, &wi, &h, &b, &depth) && wi != 300; i++)
    g_usleep(50000);
  printf("size after the change: %ux%u\n", wi, h);
  assert(wi == 300 && h == 200);
  assert(k->set_handle(w, app));
  gst_object_unref(w);
  assert(!x_errors);
  assert(XGetGeometry(other, app, &root, &x, &y, &wi, &h, &b, &depth)); /* the application keeps its window */
  assert(!XGetGeometry(other, id, &root, &x, &y, &wi, &h, &b, &depth) && x_errors == 1);
  XCloseDisplay(other);
  XCloseDisplay(dpy);
  puts("ok");
  return 0;
}
#else
int main(int argc, char **argv) {
  gst_init(&argc, &argv);
  calls = g_string_new("");
  GstNvVideoWindowClass *k;
  GstNvVideoWindow *w = new_window(open_display(), &k);
  /* sizes that X does not allow */
  assert(!k->create_window(w, 0, 0, 0, 10) && !k->create_window(w, 0, 0, 10, -1) && !k->create_window(w, 0, 0, 65536, 10));
  assert(k->get_handle(w) == 0);
  expect("");
  /* the properties window-x, window-y, window-width and window-height */
  assert(k->create_window(w, 33, 44, 640, 360) && k->get_handle(w) == 0xa0);
  expect("create:33,44,640x360 protocols:a0 hints:a0:33,44 map:a0 sync ");
  /* the application gives a window: ours is hidden, because the renderer may still draw on it */
  assert(k->set_handle(w, 0x777) && k->get_handle(w) == 0x777);
  expect("withdraw:a0 ");
  /* the application takes its window back: ours is used again, not a second one */
  assert(k->create_window(w, 1, 2, 300, 200) && k->get_handle(w) == 0xa0);
  expect("move:a0:1,2,300x200 hints:a0:1,2 map:a0 sync ");
  assert(k->set_handle(w, 0x777));
  expect("withdraw:a0 ");
  /* at the end ours is destroyed while the display is open, and the window of the application is not touched */
  gst_object_unref(w);
  expect("destroy:a0 sync display_released ");
  /* a window of the application from the start: no window of ours */
  w = new_window(open_display(), &k);
  assert(k->set_handle(w, 0x888) && k->get_handle(w) == 0x888);
  gst_object_unref(w);
  expect("display_released ");
  puts("ok");
  return 0;
}
#endif
