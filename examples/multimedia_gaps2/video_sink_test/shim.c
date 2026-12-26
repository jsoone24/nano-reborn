/* SPDX-License-Identifier: MIT
 * Copyright (c) 2026 Nano Reborn contributors
 *
 * For nv3dsink_test.sh and nveglglessink_test.sh: takes the place of the X server, of NVIDIA's libraries and of the window
 * surface, so that a video sink runs on a computer without a display. EGL and OpenGL ES are the real Mesa libraries: an X11 display becomes Mesa's
 * surfaceless platform and a window becomes a pbuffer of the same size.
 *
 *   SHIM_OUT=FILE    eglSwapBuffers appends the size of the picture and its RGBA pixels, from the bottom row up
 *   SHIM_FAIL=X      init | config | context | surface: that EGL call fails
 *   SHIM_LOG=FILE    one line for each X window and each call into the CUDA library
 */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include <EGL/egl.h>
#include <EGL/eglext.h>
#include <GLES2/gl2.h>
#define XLIB_ILLEGAL_ACCESS
#include <X11/Xlib.h>
#include <X11/Xutil.h>

static int win_w = 64, win_h = 64;

static void note(const char *fmt, long a, long b) {
  const char *n = getenv("SHIM_LOG");
  FILE *f = n ? fopen(n, "a") : NULL;
  if (f) {
    fprintf(f, fmt, a, b);
    fputc('\n', f);
    fclose(f);
  }
}

static int fails(const char *what) {
  const char *f = getenv("SHIM_FAIL");
  return f && !strcmp(f, what);
}

static void *real(const char *name) {
  static void *h;
  if (!h)
    h = dlopen(getenv("SHIM_EGL") ? getenv("SHIM_EGL") : "/usr/lib/x86_64-linux-gnu/libEGL.so.1", RTLD_NOW | RTLD_LOCAL);
  void *p = h ? dlsym(h, name) : NULL;
  if (!p) {
    fprintf(stderr, "shim: no %s\n", name);
    abort();
  }
  return p;
}
#define REAL(f) ((__typeof__(&f))real(#f))

/* ---- X11: a connection with one screen; windows are numbers */
Display *XOpenDisplay(const char *name) {
  static Screen screen;
  _XPrivDisplay d = calloc(1, 4096);
  (void)name;
  screen.root = 1;
  d->screens = &screen;
  d->nscreens = 1;
  return (Display *)d;
}
int XCloseDisplay(Display *d) { note("XCloseDisplay", 0, 0); free(d); return 0; }
Status XInitThreads(void) { return 1; }
Window XCreateWindow(Display *d, Window p, int x, int y, unsigned w, unsigned h, unsigned b, int depth, unsigned cls, Visual *v,
                     unsigned long mask, XSetWindowAttributes *a) {
  static Window next = 100;
  (void)d; (void)p; (void)b; (void)depth; (void)cls; (void)v; (void)mask; (void)a;
  win_w = (int)w;
  win_h = (int)h;
  note("XCreateWindow at %ld,%ld", x, y);
  note("XCreateWindow size %ldx%ld", w, h);
  return next++;
}
Window XCreateSimpleWindow(Display *d, Window p, int x, int y, unsigned w, unsigned h, unsigned b, unsigned long c, unsigned long g) {
  (void)c; (void)g;
  return XCreateWindow(d, p, x, y, w, h, b, 0, 0, NULL, 0, NULL);
}
int XMapWindow(Display *d, Window w) { return XMapRaised(d, w); }
int XMoveResizeWindow(Display *d, Window w, int x, int y, unsigned wi, unsigned h) {
  (void)d; (void)x; (void)y; (void)wi; (void)h;
  note("XMoveResizeWindow %ld", (long)w, 0);
  return 1;
}
Status XWithdrawWindow(Display *d, Window w, int s) { (void)d; (void)s; note("XWithdrawWindow %ld", (long)w, 0); return 1; }
void XSetWMNormalHints(Display *d, Window w, XSizeHints *h) { (void)d; (void)w; (void)h; }
int XFlush(Display *d) { (void)d; return 1; }
int XPending(Display *d) { (void)d; return 0; }
int XNextEvent(Display *d, XEvent *e) { (void)d; (void)e; abort(); } /* nothing is pending */
Atom XInternAtom(Display *d, const char *n, Bool b) { (void)d; (void)n; (void)b; return 1; }
int XSetNormalHints(Display *d, Window w, XSizeHints *h) { (void)d; (void)w; (void)h; return 1; }
Status XSetWMProtocols(Display *d, Window w, Atom *a, int n) { (void)d; (void)w; (void)a; (void)n; return 1; }
int XSetWindowBackgroundPixmap(Display *d, Window w, Pixmap p) { (void)d; (void)w; (void)p; return 1; }
int XStoreName(Display *d, Window w, const char *n) { (void)d; (void)w; (void)n; return 1; }
int XDestroyWindow(Display *d, Window w) { (void)d; note("XDestroyWindow %ld", (long)w, 0); return 1; }
int XMapRaised(Display *d, Window w) { (void)d; note("XMapRaised %ld", (long)w, 0); return 1; }
int XSync(Display *d, Bool b) { (void)d; (void)b; return 1; }
int XFree(void *p) { free(p); return 1; }
XSizeHints *XAllocSizeHints(void) { return calloc(1, sizeof(XSizeHints)); }
void Xutf8SetWMProperties(Display *d, Window w, const char *a, const char *b, char **c, int n, XSizeHints *s, XWMHints *h, XClassHint *k) {
  (void)d; (void)w; (void)a; (void)b; (void)c; (void)n; (void)s; (void)h; (void)k;
}

/* ---- EGL */
static EGLConfig config;
EGLDisplay eglGetDisplay(EGLNativeDisplayType d) {
  (void)d;
  PFNEGLGETPLATFORMDISPLAYEXTPROC f = (PFNEGLGETPLATFORMDISPLAYEXTPROC)REAL(eglGetProcAddress)("eglGetPlatformDisplayEXT");
  return f(EGL_PLATFORM_SURFACELESS_MESA, EGL_DEFAULT_DISPLAY, NULL);
}
EGLBoolean eglInitialize(EGLDisplay d, EGLint *a, EGLint *b) { return fails("init") ? EGL_FALSE : REAL(eglInitialize)(d, a, b); }
EGLBoolean eglTerminate(EGLDisplay d) { return REAL(eglTerminate)(d); }
EGLBoolean eglBindAPI(EGLenum a) { return REAL(eglBindAPI)(a); }
EGLint eglGetError(void) { return REAL(eglGetError)(); }
EGLBoolean eglChooseConfig(EGLDisplay d, const EGLint *a, EGLConfig *c, EGLint n, EGLint *num) {
  static const EGLint want[] = {EGL_SURFACE_TYPE, EGL_PBUFFER_BIT, EGL_RENDERABLE_TYPE, EGL_OPENGL_ES2_BIT, EGL_RED_SIZE, 8,
                                EGL_GREEN_SIZE, 8, EGL_BLUE_SIZE, 8, EGL_NONE};
  (void)a;
  if (fails("config")) { /* no such configuration: EGL returns true and 0 */
    *num = 0;
    return EGL_TRUE;
  }
  EGLBoolean r = REAL(eglChooseConfig)(d, want, c, n, num);
  config = *c;
  return r;
}
EGLContext eglCreateContext(EGLDisplay d, EGLConfig c, EGLContext s, const EGLint *a) {
  return fails("context") ? EGL_NO_CONTEXT : REAL(eglCreateContext)(d, c, s, a);
}
EGLBoolean eglDestroyContext(EGLDisplay d, EGLContext c) { return REAL(eglDestroyContext)(d, c); }
EGLSurface eglCreateWindowSurface(EGLDisplay d, EGLConfig c, EGLNativeWindowType w, const EGLint *a) {
  EGLint at[] = {EGL_WIDTH, win_w, EGL_HEIGHT, win_h, EGL_NONE};
  (void)w; (void)a;
  return fails("surface") ? EGL_NO_SURFACE : REAL(eglCreatePbufferSurface)(d, c, at);
}
EGLBoolean eglDestroySurface(EGLDisplay d, EGLSurface s) { return REAL(eglDestroySurface)(d, s); }
EGLBoolean eglQuerySurface(EGLDisplay d, EGLSurface s, EGLint a, EGLint *v) { return REAL(eglQuerySurface)(d, s, a, v); }
EGLBoolean eglMakeCurrent(EGLDisplay d, EGLSurface a, EGLSurface b, EGLContext c) { return REAL(eglMakeCurrent)(d, a, b, c); }
__eglMustCastToProperFunctionPointerType eglGetProcAddress(const char *n) { return REAL(eglGetProcAddress)(n); }
EGLContext eglGetCurrentContext(void) { return REAL(eglGetCurrentContext)(); }
EGLBoolean eglReleaseThread(void) { return REAL(eglReleaseThread)(); }
const char *eglQueryString(EGLDisplay d, EGLint n) { return REAL(eglQueryString)(d, n); }
EGLBoolean eglSwapBuffers(EGLDisplay d, EGLSurface s) {
  const char *n = getenv("SHIM_OUT");
  FILE *f = n ? fopen(n, "ab") : NULL;
  (void)d; (void)s;
  if (f) {
    int size[2] = {win_w, win_h};
    unsigned char *p = malloc(4 * (size_t)win_w * (size_t)win_h);
    glPixelStorei(GL_PACK_ALIGNMENT, 1);
    glReadPixels(0, 0, win_w, win_h, GL_RGBA, GL_UNSIGNED_BYTE, p);
    fwrite(size, sizeof(size), 1, f);
    fwrite(p, 4, (size_t)win_w * (size_t)win_h, f);
    free(p);
    fclose(f);
  }
  return EGL_TRUE;
}

/* ---- Wayland: the test uses X11 windows only */
#define NO_WAYLAND(f) void *f(void) { abort(); }
#define NO_INTERFACE(i) const long i[8] = {0};
NO_WAYLAND(wl_display_connect)
NO_WAYLAND(wl_display_disconnect)
NO_WAYLAND(wl_display_dispatch)
NO_WAYLAND(wl_display_flush)
NO_WAYLAND(wl_display_roundtrip)
NO_WAYLAND(wl_egl_window_create)
NO_WAYLAND(wl_egl_window_destroy)
NO_WAYLAND(wl_proxy_add_listener)
NO_WAYLAND(wl_proxy_destroy)
NO_WAYLAND(wl_proxy_get_version)
NO_WAYLAND(wl_proxy_marshal_flags)
NO_INTERFACE(wl_compositor_interface)
NO_INTERFACE(wl_registry_interface)
NO_INTERFACE(wl_shell_interface)
NO_INTERFACE(wl_shell_surface_interface)
NO_INTERFACE(wl_surface_interface)

/* ---- NVIDIA's libraries: the test has no buffer of theirs. A call is an error of the test, and it is noted. */
#define NOT_HERE(f) \
  int f(void) { note(#f, 0, 0); return 999; }
NOT_HERE(cuInit)
NOT_HERE(cuCtxCreate_v2)
NOT_HERE(cuCtxDestroy_v2)
NOT_HERE(cuCtxSetCurrent)
NOT_HERE(cuGraphicsGLRegisterImage)
NOT_HERE(cuGraphicsUnregisterResource)
NOT_HERE(cuGraphicsMapResources)
NOT_HERE(cuGraphicsUnmapResources)
NOT_HERE(cuGraphicsSubResourceGetMappedArray)
NOT_HERE(cuMemcpy2D_v2)
int NvBufSurfaceMapEglImage(void *s, int i) { (void)s; (void)i; note("NvBufSurfaceMapEglImage", 0, 0); return -1; }
int NvBufSurfaceUnMapEglImage(void *s, int i) { (void)s; (void)i; return 0; }
