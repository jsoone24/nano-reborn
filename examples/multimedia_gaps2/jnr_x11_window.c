/* SPDX-License-Identifier: MIT
 * Copyright (c) 2026 Nano Reborn contributors
 *
 * The X11 window of nv3dsink. It implements the four virtual functions that window.h of gst-plugins-nv-video-sinks (LGPL)
 * declares, with Xlib calls. "draw" stays empty: nothing calls it.
 *
 * The renderer makes its EGL surface on the first window it gets and keeps it until the sink stops. For that reason our
 * window lives as long as this object: when the application gives a window of its own, ours is hidden and not destroyed. */
#include "jnr_x11_window.h"

#include <X11/Xutil.h>

#include "display_x11.h"

GST_DEBUG_CATEGORY_EXTERN(gst_debug_nv_video_window);
#define GST_CAT_DEFAULT gst_debug_nv_video_window

typedef struct {
  GstNvVideoWindow parent;
  guintptr handle; /* where to draw: our window, a window of the application, or 0. The render thread reads it: atomic. */
  Window own;      /* the window made here, or None */
} JnrX11Window;

typedef struct {
  GstNvVideoWindowClass parent_class;
} JnrX11WindowClass;

static GType jnr_x11_window_get_type(void);
G_DEFINE_TYPE(JnrX11Window, jnr_x11_window, GST_TYPE_NV_VIDEO_WINDOW)
#define JNR_X11_WINDOW(object) (G_TYPE_CHECK_INSTANCE_CAST((object), jnr_x11_window_get_type(), JnrX11Window))

static Display *connection(JnrX11Window *self) {
  return GST_NV_VIDEO_DISPLAY_X11(self->parent.display)->dpy;
}

static guintptr get_handle(GstNvVideoWindow *window) {
  return (guintptr)g_atomic_pointer_get(&JNR_X11_WINDOW(window)->handle);
}

static gboolean set_handle(GstNvVideoWindow *window, guintptr id) {
  JnrX11Window *self = JNR_X11_WINDOW(window);
  if (self->own != None) {
    Display *dpy = connection(self);
    XWithdrawWindow(dpy, self->own, DefaultScreen(dpy));
    XFlush(dpy);
  }
  g_atomic_pointer_set(&self->handle, id);
  GST_DEBUG_OBJECT(self, "window 0x%" G_GINTPTR_MODIFIER "x of the application", id);
  return TRUE;
}

/* What the window manager needs to know before the window is mapped. It may ignore the place given to XCreateWindow. */
static void describe(Display *dpy, Window id, int x, int y, int width, int height) {
  XSizeHints *hints = XAllocSizeHints();
  if (hints) {
    hints->flags = USPosition | PSize;
    hints->x = x;
    hints->y = y;
    hints->width = width;
    hints->height = height;
    XSetWMNormalHints(dpy, id, hints);
    XFree(hints);
  }
}

static gboolean create_window(GstNvVideoWindow *window, gint x, gint y, gint width, gint height) {
  JnrX11Window *self = JNR_X11_WINDOW(window);
  Display *dpy = connection(self);
  if (width < 1 || height < 1 || width > G_MAXUINT16 || height > G_MAXUINT16) { /* CARD16 in the X protocol, 0 is an error */
    GST_ERROR_OBJECT(self, "an X window cannot have the size %dx%d", width, height);
    return FALSE;
  }
  if (self->own != None) {
    XMoveResizeWindow(dpy, self->own, x, y, width, height);
  } else {
    /* Black until the first picture. Depth and visual are those of the root window. */
    XSetWindowAttributes look = {.background_pixel = BlackPixel(dpy, DefaultScreen(dpy))};
    self->own = XCreateWindow(dpy, DefaultRootWindow(dpy), x, y, width, height, 0, CopyFromParent, InputOutput, CopyFromParent,
                              CWBackPixel, &look);
    XStoreName(dpy, self->own, "nv3dsink");
    /* Without this protocol the window manager may answer the close button by closing our X connection, and Xlib then ends
     * the process. With it we get a message. nv3dsink has no event loop, so the close button does nothing. */
    Atom close_button = XInternAtom(dpy, "WM_DELETE_WINDOW", False);
    XSetWMProtocols(dpy, self->own, &close_button, 1);
  }
  describe(dpy, self->own, x, y, width, height);
  XMapWindow(dpy, self->own);
  XSync(dpy, False); /* the EGL library may use another connection: the server must know the window first */
  g_atomic_pointer_set(&self->handle, (guintptr)self->own);
  GST_DEBUG_OBJECT(self, "own window 0x%lx, %dx%d at %d,%d", self->own, width, height, x, y);
  return TRUE;
}

static void jnr_x11_window_finalize(GObject *object) {
  JnrX11Window *self = JNR_X11_WINDOW(object);
  if (self->own != None) {
    XDestroyWindow(connection(self), self->own);
    XSync(connection(self), False);
  }
  G_OBJECT_CLASS(jnr_x11_window_parent_class)->finalize(object); /* this lets go of the display */
}

static void jnr_x11_window_class_init(JnrX11WindowClass *klass) {
  GstNvVideoWindowClass *window_class = GST_NV_VIDEO_WINDOW_CLASS(klass);
  window_class->get_handle = get_handle;
  window_class->set_handle = set_handle;
  window_class->create_window = create_window;
  G_OBJECT_CLASS(klass)->finalize = jnr_x11_window_finalize;
}

static void jnr_x11_window_init(JnrX11Window *self) {
  (void)self; /* GObject clears the memory: no window yet */
}

GstNvVideoWindow *jnr_x11_window_new(void) {
  return GST_NV_VIDEO_WINDOW(gst_object_ref_sink(g_object_new(jnr_x11_window_get_type(), NULL)));
}
