/*
 * jnr-egl-x11: minimal EGL external platform for X11 (XCB or Xlib) servers
 * such as Xwayland under GNOME, for the R36.4.4 (540.4.0) NVIDIA EGL driver on
 * T210.
 *
 * Why: with this driver EGL gives no X11 display under Xwayland (observed on the
 * Nano), and NVIDIA's own EGL X11 platform, github.com/NVIDIA/egl-x11, supports
 * only 560 or later series drivers (its README.md).
 *
 * How: the interface is NVIDIA's public EGL External Platform interface
 * (github.com/NVIDIA/eglexternalplatform); the design is that of egl-wayland 1.1.11's local EGLStream path, which works on
 * this driver under GNOME, with Wayland replaced by DRI3 + Present:
 *   window surface = stream producer surface on an EGL_PLATFORM_DEVICE_EXT
 *   display; consumer = eglStreamImageConsumerConnectNV (mailbox, a
 *   block-linear modifier EGL and the X server both accept, see
 *   jnr_egl_x11_modifiers.h); each swap acquires an EGLImage, exports it as a dma-buf
 *   (EGL_MESA_image_dma_buf_export), wraps it once in a DRI3 pixmap and
 *   presents it with PresentPixmap. PresentIdleNotify releases the image.
 *
 * Hooks: every function in our table is also in the hook table of NVIDIA's
 * egl-x11 (src/base/platform-base.c and src/x11/x11-platform.c, 1.0.6) or
 * egl-wayland (src/wayland-external-exports.c, 1.1.11).
 *
 * Build with -DJNR_XLIB for the EGL_PLATFORM_X11_KHR (Xlib Display *) variant;
 * the default is EGL_PLATFORM_XCB_EXT.
 *
 * Environment:
 *   JNR_EGL_X11_MODIFIERS=auto    (default) EGL non-external-only, uncompressed
 *                                 modifiers the X server lists for the window
 *                                 (DRI3 1.2); none in common -> driver choice
 *   JNR_EGL_X11_MODIFIERS=driver  let the driver pick the consumer modifier
 *   JNR_EGL_X11_MODIFIERS=linear  LINEAR only (diagnostic: on the Nano Xwayland
 *                                 answered the import with BadAlloc)
 *   JNR_EGL_X11_NOFINISH=1        skip glFinish before the producer swap
 *   JNR_EGL_X11_DEBUG=1           print one line per state change to stderr
 *   JNR_EGL_X11_CLAIM=1           accept legacy eglGetDisplay(native) as ours
 *                                 (EGL_PLATFORM=x11 / xcb does the same)
 *   JNR_EGL_X11_STATS=1           print per-surface import/present counters to
 *                                 stderr (every 256 presents and at destroy;
 *                                 also on with JNR_EGL_X11_DEBUG)
 *   JNR_EGL_X11_ARGB=1            report the 32-bit visual of the X screen for configs
 *                                 with alpha (default: the 24-bit visual)
 *   JNR_EGL_X11_ACQUIRE_WAIT_MS=n wait up to n ms (default 20, 0..1000) for the
 *                                 swapped frame's IMAGE_AVAILABLE event when the
 *                                 non-blocking query has none
 *
 * Single display mutex; not a complete EGL platform (no pixmap surfaces, no
 * explicit sync, no PRIME).
 *
 * Consumer loop: it logs the return value, event and eglGetError of every
 * failing call. A failing or empty event query, a failed acquire and a failed
 * image creation mean "no frame this swap" (counted, the swap succeeds); they do
 * not fail the application. The loop waits up to JNR_EGL_X11_ACQUIRE_WAIT_MS for
 * the swapped frame, adopts an acquired EGLImage it did not create (never
 * destroyed by this library) and is bounded. With JNR_EGL_X11_DEBUG it forwards
 * the driver's EGL_KHR_debug messages. The stats line has the counters.
 */
#include <EGL/egl.h>
#include <EGL/eglext.h>
#include <pthread.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <time.h>
#include <unistd.h>
#include <xcb/xcb.h>
#include <xcb/dri3.h>
#include <xcb/present.h>
#ifdef JNR_XLIB
#include <X11/Xlib.h>
#include <X11/Xlib-xcb.h>
#endif
#include "eglexternalplatform.h"
#include "jnr_egl_x11_window.h"
#include "jnr_egl_x11_modifiers.h"

#define EXPORT __attribute__((visibility("default")))

#ifndef EGL_STREAM_CONSUMER_IMAGE_NV
#define EGL_STREAM_CONSUMER_IMAGE_NV 0x3373
#define EGL_STREAM_IMAGE_ADD_NV 0x3374
#define EGL_STREAM_IMAGE_REMOVE_NV 0x3375
#define EGL_STREAM_IMAGE_AVAILABLE_NV 0x3376
#endif
#ifndef EGL_PLATFORM_XCB_EXT
#define EGL_PLATFORM_XCB_EXT 0x31DC
#endif
#define MOD_LINEAR 0ULL
#define MAX_IMAGES 16
#define MAX_MODS 64
#define FOURCC(a, b, c, d) ((EGLint)(a) | ((EGLint)(b) << 8) | ((EGLint)(c) << 16) | ((EGLint)(d) << 24))

typedef void (*fn_t)(void);

static struct {
    const EGLExtDriver *drv;
    PFNEGLQUERYDEVICESEXTPROC QueryDevices;
    PFNEGLGETPLATFORMDISPLAYPROC GetPlatformDisplay;
    PFNEGLINITIALIZEPROC Initialize;
    PFNEGLTERMINATEPROC Terminate;
    PFNEGLCHOOSECONFIGPROC ChooseConfig;
    PFNEGLGETCONFIGATTRIBPROC GetConfigAttrib;
    PFNEGLQUERYSTRINGPROC QueryString;
    PFNEGLGETERRORPROC GetError;
    PFNEGLCREATESTREAMKHRPROC CreateStream;
    PFNEGLDESTROYSTREAMKHRPROC DestroyStream;
    PFNEGLCREATESTREAMPRODUCERSURFACEKHRPROC CreateStreamProducerSurface;
    EGLBoolean (*StreamImageConsumerConnect)(EGLDisplay, EGLStreamKHR, EGLint, const EGLuint64KHR *, const EGLAttrib *);
    EGLint (*QueryStreamConsumerEvent)(EGLDisplay, EGLStreamKHR, EGLTime, EGLenum *, EGLAttrib *);
    EGLBoolean (*StreamAcquireImage)(EGLDisplay, EGLStreamKHR, EGLImage *, EGLSync);
    EGLBoolean (*StreamReleaseImage)(EGLDisplay, EGLStreamKHR, EGLImage, EGLSync);
    EGLBoolean (*StreamFlush)(EGLDisplay, EGLStreamKHR);
    PFNEGLCREATEIMAGEKHRPROC CreateImage;
    PFNEGLDESTROYIMAGEKHRPROC DestroyImage;
    PFNEGLEXPORTDMABUFIMAGEQUERYMESAPROC ExportQuery;
    PFNEGLEXPORTDMABUFIMAGEMESAPROC Export;
    PFNEGLQUERYDMABUFMODIFIERSEXTPROC QueryDmaBufModifiers; /* optional */
    PFNEGLDESTROYSURFACEPROC DestroySurface;
    PFNEGLSWAPBUFFERSPROC SwapBuffers;
    PFNEGLSWAPINTERVALPROC SwapInterval;
    PFNEGLQUERYSURFACEPROC QuerySurface;
    PFNEGLGETCURRENTSURFACEPROC GetCurrentSurface;
    PFNEGLGETCURRENTCONTEXTPROC GetCurrentContext;
    PFNEGLMAKECURRENTPROC MakeCurrent;
    void (*Finish)(void);
    PFNEGLDEBUGMESSAGECONTROLKHRPROC DebugMessageControl; /* optional, JNR_EGL_X11_DEBUG only */
    PFNEGLQUERYDEBUGKHRPROC QueryDebug;                   /* optional */
} egl;

typedef struct JImage {
    EGLImage img;
    xcb_pixmap_t pix;
    int busy;            /* presented, waiting for PresentIdleNotify */
    int foreign;         /* acquired handle this library did not create: never destroyed here */
    uint32_t serial;
} JImage;

typedef struct JDpy JDpy;

typedef struct JSurf {
    JDpy *d;
    xcb_window_t win;
    EGLConfig cfg;
    EGLStreamKHR stream;
    EGLSurface isurf;
    int w, h, pw, ph, depth;
    JImage img[MAX_IMAGES];
    int nimg;
    JImage *pending;     /* acquired, not yet presented */
    xcb_special_event_t *sev;
    uint32_t eid;
    uint32_t sent, done; /* PresentPixmap serials sent / completed */
    unsigned imports_ok, imports_failed, completes, idles;
    unsigned acquired, ev_errors, acq_errors, create_errors, adopted, unknown_ev, no_frame;
    const char *modsrc;  /* how the consumer modifier list was chosen */
    int interval;
    struct JSurf *next;
} JSurf;

struct JDpy {
    void *native;
    xcb_connection_t *conn;
#ifdef JNR_XLIB
    Display *xdpy;
#endif
    int own_conn;
    xcb_screen_t *screen;
    xcb_visualid_t vis24, vis32;
    int dri3_minor;
    EGLDisplay internal;
    int inited;
    JSurf *surfs;
    JDpy *next;
};

static pthread_mutex_t lock = PTHREAD_MUTEX_INITIALIZER;
static JDpy *dpys;
static int dbg, stats, acquire_wait_ms = 20;

#define DBG(...) do { if (dbg) { fprintf(stderr, "jnr-egl-x11: " __VA_ARGS__); fputc('\n', stderr); } } while (0)

static int wait_present(JSurf *s, int (*cond)(JSurf *), int ms);
static int throttled(JSurf *s);
static void print_stats(JSurf *s, const char *when);

static void seterr(EGLint err, const char *msg)
{
    DBG("error 0x%x: %s", err, msg);
    if (egl.drv && egl.drv->setError)
        egl.drv->setError(err, EGL_DEBUG_MSG_ERROR_KHR, msg);
}

static JDpy *find_dpy(EGLDisplay h)
{
    JDpy *d;
    for (d = dpys; d; d = d->next)
        if ((EGLDisplay)d == h)
            return d;
    return NULL;
}

static JSurf *find_surf(JDpy *d, EGLSurface h)
{
    JSurf *s;
    if (!d)
        return NULL;
    for (s = d->surfs; s; s = s->next)
        if ((EGLSurface)s == h)
            return s;
    return NULL;
}

/* ---- display ---- */

/* a request of an extension that the server does not have makes libxcb close the connection, which may be the application's */
static int x_has(xcb_connection_t *c, xcb_extension_t *ext)
{
    const xcb_query_extension_reply_t *r = xcb_get_extension_data(c, ext);
    return r && r->present;
}

static int x_connect(JDpy *d)
{
    const xcb_setup_t *setup;
    xcb_screen_iterator_t si;
    xcb_depth_iterator_t di;
    xcb_dri3_query_version_reply_t *dv;
    xcb_present_query_version_reply_t *pv;
    int scr = 0, i;

#ifdef JNR_XLIB
    d->xdpy = d->native;
    if (!d->xdpy) {
        d->xdpy = XOpenDisplay(NULL);
        d->own_conn = 1;
    }
    if (!d->xdpy)
        return 0;
    d->conn = XGetXCBConnection(d->xdpy);
    scr = DefaultScreen(d->xdpy);
#else
    d->conn = d->native;
    if (!d->conn) {
        d->conn = xcb_connect(NULL, &scr);
        d->own_conn = 1;
    }
#endif
    if (!d->conn || xcb_connection_has_error(d->conn))
        return 0;
    setup = xcb_get_setup(d->conn);
    si = xcb_setup_roots_iterator(setup);
    for (i = 0; i < scr && si.rem; i++)
        xcb_screen_next(&si);
    d->screen = si.data;
    if (!d->screen)
        return 0;
    d->vis24 = d->screen->root_visual;
    for (di = xcb_screen_allowed_depths_iterator(d->screen); di.rem; xcb_depth_next(&di)) {
        xcb_visualtype_iterator_t vi;
        if (di.data->depth != 32)
            continue;
        for (vi = xcb_depth_visuals_iterator(di.data); vi.rem; xcb_visualtype_next(&vi))
            if (vi.data->_class == XCB_VISUAL_CLASS_TRUE_COLOR) {
                d->vis32 = vi.data->visual_id;
                break;
            }
    }
    if (!x_has(d->conn, &xcb_dri3_id) || !x_has(d->conn, &xcb_present_id)) {
        seterr(EGL_NOT_INITIALIZED, "X server lacks DRI3 or Present");
        return 0;
    }
    dv = xcb_dri3_query_version_reply(d->conn, xcb_dri3_query_version(d->conn, 1, 2), NULL);
    pv = xcb_present_query_version_reply(d->conn, xcb_present_query_version(d->conn, 1, 2), NULL);
    if (!dv || !pv) {
        free(dv);
        free(pv);
        seterr(EGL_NOT_INITIALIZED, "X server lacks DRI3 or Present");
        return 0;
    }
    d->dri3_minor = dv->minor_version;
    DBG("DRI3 %u.%u Present %u.%u root visual 0x%x argb visual 0x%x", dv->major_version,
        dv->minor_version, pv->major_version, pv->minor_version, d->vis24, d->vis32);
    free(dv);
    free(pv);
    return 1;
}

static void x_disconnect(JDpy *d)
{
    if (!d->own_conn)
        return;
#ifdef JNR_XLIB
    if (d->xdpy)
        XCloseDisplay(d->xdpy);
    d->xdpy = NULL;
#else
    if (d->conn)
        xcb_disconnect(d->conn);
#endif
    d->conn = NULL;
    d->own_conn = 0;
}

static EGLDisplay getPlatformDisplay(void *data, EGLenum platform, void *native, const EGLAttrib *attribs)
{
    JDpy *d;
    (void)data;
    (void)attribs;
#ifdef JNR_XLIB
    if (platform != EGL_PLATFORM_X11_KHR)
        return EGL_NO_DISPLAY;
#else
    if (platform != EGL_PLATFORM_XCB_EXT)
        return EGL_NO_DISPLAY;
#endif
    pthread_mutex_lock(&lock);
    for (d = dpys; d; d = d->next)
        if (d->native == native)
            break;
    if (!d && (d = calloc(1, sizeof(*d)))) {
        d->native = native;
        d->next = dpys;
        dpys = d;
    }
    pthread_mutex_unlock(&lock);
    DBG("getPlatformDisplay(0x%x, %p) = %p", platform, native, (void *)d);
    return d ? (EGLDisplay)d : EGL_NO_DISPLAY;
}

static EGLBoolean hookInitialize(EGLDisplay dpy, EGLint *major, EGLint *minor)
{
    JDpy *d;
    EGLDeviceEXT dev[8];
    EGLint ndev = 0;
    EGLBoolean ok = EGL_FALSE;

    pthread_mutex_lock(&lock);
    d = find_dpy(dpy);
    if (!d) {
        seterr(EGL_BAD_DISPLAY, "not a jnr-egl-x11 display");
        goto out;
    }
    if (!d->inited) {
        if (!x_connect(d)) {
            seterr(EGL_NOT_INITIALIZED, "cannot use the X connection");
            goto out_x;
        }
        if (!egl.QueryDevices(8, dev, &ndev) || ndev < 1) {
            seterr(EGL_NOT_INITIALIZED, "no EGL device");
            goto out_x;
        }
        d->internal = egl.GetPlatformDisplay(EGL_PLATFORM_DEVICE_EXT, dev[0], NULL);
        if (d->internal == EGL_NO_DISPLAY) {
            seterr(EGL_NOT_INITIALIZED, "no device display");
            goto out_x;
        }
    }
    if (!egl.Initialize(d->internal, major, minor))
        goto out_x;
    d->inited++;
    ok = EGL_TRUE;
    DBG("initialized internal %p (%d devices)", (void *)d->internal, ndev);
    goto out;
out_x:
    if (!d->inited)
        x_disconnect(d);
out:
    pthread_mutex_unlock(&lock);
    return ok;
}

static void surf_teardown(JSurf *s);

static EGLBoolean hookTerminate(EGLDisplay dpy)
{
    JDpy *d;
    pthread_mutex_lock(&lock);
    d = find_dpy(dpy);
    if (!d) {
        pthread_mutex_unlock(&lock);
        seterr(EGL_BAD_DISPLAY, "not a jnr-egl-x11 display");
        return EGL_FALSE;
    }
    if (d->inited) {
        while (d->surfs) {
            JSurf *s = d->surfs;
            d->surfs = s->next;
            surf_teardown(s);
            free(s);
        }
        egl.Terminate(d->internal);
        x_disconnect(d);
        d->inited = 0;
    }
    pthread_mutex_unlock(&lock);
    return EGL_TRUE;
}

/* ---- configs: window surfaces are stream producer surfaces ---- */

static EGLBoolean hookChooseConfig(EGLDisplay dpy, const EGLint *attribs, EGLConfig *cfgs, EGLint size, EGLint *num)
{
    JDpy *d = find_dpy(dpy);
    EGLint buf[128];
    int i = 0, seen = 0;

    if (!d || !d->inited) {
        seterr(EGL_NOT_INITIALIZED, "display not initialized");
        return EGL_FALSE;
    }
    for (; attribs && attribs[0] != EGL_NONE && i < 124; attribs += 2) {
        buf[i] = attribs[0];
        buf[i + 1] = attribs[1];
        if (attribs[0] == EGL_SURFACE_TYPE) {
            seen = 1;
            if (attribs[1] != (EGLint)EGL_DONT_CARE && (attribs[1] & EGL_WINDOW_BIT))
                buf[i + 1] = (attribs[1] & ~EGL_WINDOW_BIT) | EGL_STREAM_BIT_KHR;
        }
        i += 2;
    }
    if (!seen) {
        buf[i++] = EGL_SURFACE_TYPE;
        buf[i++] = EGL_STREAM_BIT_KHR;
    }
    buf[i] = EGL_NONE;
    return egl.ChooseConfig(d->internal, buf, cfgs, size, num);
}

static EGLBoolean hookGetConfigAttrib(EGLDisplay dpy, EGLConfig cfg, EGLint attr, EGLint *val)
{
    JDpy *d = find_dpy(dpy);
    EGLint alpha = 0;

    if (!d || !d->inited) {
        seterr(EGL_NOT_INITIALIZED, "display not initialized");
        return EGL_FALSE;
    }
    switch (attr) {
    case EGL_NATIVE_VISUAL_ID:
        egl.GetConfigAttrib(d->internal, cfg, EGL_ALPHA_SIZE, &alpha);
        *val = (alpha && d->vis32 && getenv("JNR_EGL_X11_ARGB")) ? (EGLint)d->vis32 : (EGLint)d->vis24;
        return EGL_TRUE;
    case EGL_NATIVE_VISUAL_TYPE:
        *val = XCB_VISUAL_CLASS_TRUE_COLOR;
        return EGL_TRUE;
    case EGL_NATIVE_RENDERABLE:
        *val = EGL_TRUE;
        return EGL_TRUE;
    case EGL_SURFACE_TYPE:
        if (!egl.GetConfigAttrib(d->internal, cfg, attr, val))
            return EGL_FALSE;
        if (*val & EGL_STREAM_BIT_KHR)
            *val |= EGL_WINDOW_BIT;
        return EGL_TRUE;
    }
    return egl.GetConfigAttrib(d->internal, cfg, attr, val);
}

/* ---- window surfaces ---- */

static void release_image(JSurf *s, JImage *im)
{
    if (im->img != EGL_NO_IMAGE)
        egl.StreamReleaseImage(s->d->internal, s->stream, im->img, EGL_NO_SYNC);
    im->busy = 0;
}

static void drop_image(JSurf *s, JImage *im)
{
    if (im->pix)
        xcb_free_pixmap(s->d->conn, im->pix);
    if (im->img != EGL_NO_IMAGE && !im->foreign)
        egl.DestroyImage(s->d->internal, im->img);
    memset(im, 0, sizeof(*im));
}

static void ctx_teardown(JSurf *s)
{
    int i;
    for (i = 0; i < s->nimg; i++)
        drop_image(s, &s->img[i]);
    s->nimg = 0;
    s->pending = NULL;
    if (s->isurf != EGL_NO_SURFACE)
        egl.DestroySurface(s->d->internal, s->isurf);
    s->isurf = EGL_NO_SURFACE;
    if (s->stream != EGL_NO_STREAM_KHR)
        egl.DestroyStream(s->d->internal, s->stream);
    s->stream = EGL_NO_STREAM_KHR;
}

static void surf_teardown(JSurf *s)
{
    ctx_teardown(s);
    if (s->sev)
        xcb_unregister_for_special_event(s->d->conn, s->sev);
    s->sev = NULL;
    xcb_flush(s->d->conn);
}

/*
 * Consumer modifier list. LINEAR is not offered by default: on the Nano Xwayland answered a LINEAR
 * DRI3 PixmapFromBuffers with BadAlloc, while the driver's block-linear choice was imported. Returns the count (0 = driver choice).
 */
static int choose_modifiers(JSurf *s, EGLuint64KHR *out, int max)
{
    const char *m = getenv("JNR_EGL_X11_MODIFIERS");
    EGLuint64KHR emods[MAX_MODS];
    EGLBoolean eext[MAX_MODS];
    unsigned ext[MAX_MODS];
    EGLint ne = 0, fmt = s->depth == 32 ? FOURCC('A', 'R', '2', '4') : FOURCC('X', 'R', '2', '4');
    xcb_dri3_get_supported_modifiers_reply_t *r;
    int i, n;

    if (m && !strcmp(m, "linear")) {
        out[0] = MOD_LINEAR;
        s->modsrc = "linear";
        return 1;
    }
    if (m && !strcmp(m, "driver")) {
        s->modsrc = "driver";
        return 0;
    }
    if (!egl.QueryDmaBufModifiers || s->d->dri3_minor < 2) {
        s->modsrc = "driver(no_modifier_query)";
        return 0;
    }
    if (!egl.QueryDmaBufModifiers(s->d->internal, fmt, MAX_MODS, emods, eext, &ne) || ne <= 0) {
        s->modsrc = "driver(egl_query_failed)";
        return 0;
    }
    if (ne > MAX_MODS)
        ne = MAX_MODS;
    for (i = 0; i < ne; i++)
        ext[i] = eext[i] ? 1 : 0;
    r = xcb_dri3_get_supported_modifiers_reply(s->d->conn,
            xcb_dri3_get_supported_modifiers(s->d->conn, s->win, s->depth, 32), NULL);
    if (!r) {
        s->modsrc = "driver(x_query_failed)";
        return 0;
    }
    n = jnr_select_modifiers((const uint64_t *)emods, ext, ne,
            (const uint64_t *)xcb_dri3_get_supported_modifiers_window_modifiers(r),
            xcb_dri3_get_supported_modifiers_window_modifiers_length(r),
            (const uint64_t *)xcb_dri3_get_supported_modifiers_screen_modifiers(r),
            xcb_dri3_get_supported_modifiers_screen_modifiers_length(r), (uint64_t *)out, max);
    DBG("modifiers: egl %d (format %.4s), x window %d screen %d, common %d%s", ne, (char *)&fmt,
        xcb_dri3_get_supported_modifiers_window_modifiers_length(r),
        xcb_dri3_get_supported_modifiers_screen_modifiers_length(r), n, n ? "" : " -> driver choice");
    for (i = 0; i < n; i++)
        DBG("  offer modifier 0x%llx", (unsigned long long)out[i]);
    free(r);
    s->modsrc = n ? "auto" : "driver(no_common_modifier)";
    return n;
}

static void EGLAPIENTRY driver_debug(EGLenum error, const char *command, EGLint type, EGLLabelKHR tl,
                                      EGLLabelKHR ol, const char *msg)
{
    (void)tl;
    (void)ol;
    fprintf(stderr, "jnr-egl-x11: driver debug: %s error 0x%x type 0x%x: %s\n", command ? command : "-", error, type,
            msg ? msg : "-");
}

/* JNR_EGL_X11_DEBUG: forward the driver's EGL_KHR_debug messages, unless the application set a callback */
static void driver_debug_once(void)
{
    static int done;
    EGLAttrib cur = 0;
    const EGLAttrib on[] = { EGL_DEBUG_MSG_CRITICAL_KHR, EGL_TRUE, EGL_DEBUG_MSG_ERROR_KHR, EGL_TRUE,
                             EGL_DEBUG_MSG_WARN_KHR, EGL_TRUE, EGL_NONE };
    if (done || !dbg || !egl.DebugMessageControl)
        return;
    done = 1;
    if (egl.QueryDebug && egl.QueryDebug(EGL_DEBUG_CALLBACK_KHR, &cur) && cur) {
        DBG("driver debug: application callback present, not replaced");
        return;
    }
    DBG("driver debug: callback %s", egl.DebugMessageControl(driver_debug, on) == EGL_SUCCESS ? "installed" : "refused");
}

static int ctx_create(JSurf *s)
{
    EGLint sattr[] = { EGL_STREAM_FIFO_LENGTH_KHR, 0, EGL_NONE };
    EGLint pattr[] = { EGL_WIDTH, s->w, EGL_HEIGHT, s->h, EGL_NONE };
    EGLuint64KHR mods[MAX_MODS];
    int nmod = choose_modifiers(s, mods, MAX_MODS);

    driver_debug_once();
    s->stream = egl.CreateStream(s->d->internal, sattr);
    if (s->stream == EGL_NO_STREAM_KHR) {
        seterr(EGL_BAD_ALLOC, "eglCreateStreamKHR failed");
        return 0;
    }
    if (!egl.StreamImageConsumerConnect(s->d->internal, s->stream, nmod, nmod ? mods : NULL, NULL)) {
        seterr(EGL_BAD_ALLOC, "eglStreamImageConsumerConnectNV failed");
        goto fail;
    }
    s->isurf = egl.CreateStreamProducerSurface(s->d->internal, s->cfg, s->stream, pattr);
    if (s->isurf == EGL_NO_SURFACE) {
        seterr(EGL_BAD_ALLOC, "eglCreateStreamProducerSurfaceKHR failed");
        goto fail;
    }
    DBG("stream %p surface %p %dx%d modifiers=%s (%d offered)", (void *)s->stream, (void *)s->isurf,
        s->w, s->h, s->modsrc, nmod);
    return 1;
fail:
    ctx_teardown(s);
    return 0;
}

/* errors are taken here: with e == NULL they would reach Xlib's event queue,
 * whose default handler exits the client */
static xcb_get_geometry_reply_t *geometry(xcb_connection_t *c, uint32_t xid)
{
    xcb_generic_error_t *e = NULL;
    xcb_get_geometry_reply_t *g = xcb_get_geometry_reply(c, xcb_get_geometry(c, xid), &e);
    free(e);
    return g;
}

static int valid_window(void *ctx, uint32_t xid)
{
    xcb_get_geometry_reply_t *g = geometry(ctx, xid);
    free(g);
    return g != NULL;
}

static EGLSurface create_window(EGLDisplay dpy, EGLConfig cfg, uintptr_t native, const char *hook)
{
    JDpy *d;
    JSurf *s = NULL;
    xcb_get_geometry_reply_t *g;
    xcb_generic_error_t *e;
    xcb_window_t win = 0;
    const char *how = "invalid";

    pthread_mutex_lock(&lock);
    d = find_dpy(dpy);
    if (!d || !d->inited) {
        seterr(EGL_NOT_INITIALIZED, "display not initialized");
        goto out;
    }
#ifdef JNR_XLIB
    if (!jnr_resolve_window(native, 1, valid_window, d->conn, &win, &how)) {
#else
    if (!jnr_resolve_window(native, 0, valid_window, d->conn, &win, &how)) {
#endif
        DBG("%s(native %#lx): no X window", hook, (unsigned long)native);
        seterr(EGL_BAD_NATIVE_WINDOW, "invalid X window");
        goto out;
    }
    DBG("%s(native %#lx) -> window 0x%x (%s)", hook, (unsigned long)native, win, how);
    g = geometry(d->conn, win);
    if (!g) {
        seterr(EGL_BAD_NATIVE_WINDOW, "invalid X window");
        goto out;
    }
    s = calloc(1, sizeof(*s));
    if (!s) {
        free(g);
        seterr(EGL_BAD_ALLOC, "out of memory");
        goto out;
    }
    s->d = d;
    s->win = win;
    s->cfg = cfg;
    s->w = s->pw = g->width;
    s->h = s->ph = g->height;
    s->depth = g->depth;
    s->interval = 1;
    free(g);
    s->eid = xcb_generate_id(d->conn);
    s->sev = xcb_register_for_special_xge(d->conn, &xcb_present_id, s->eid, NULL);
    e = xcb_request_check(d->conn, xcb_present_select_input_checked(d->conn, s->eid, win,
            XCB_PRESENT_EVENT_MASK_CONFIGURE_NOTIFY | XCB_PRESENT_EVENT_MASK_COMPLETE_NOTIFY |
            XCB_PRESENT_EVENT_MASK_IDLE_NOTIFY));
    if (e) {
        free(e);
        seterr(EGL_BAD_NATIVE_WINDOW, "PresentSelectInput failed");
        goto fail;
    }
    if (!ctx_create(s))
        goto fail;
    s->next = d->surfs;
    d->surfs = s;
    DBG("window 0x%x depth %d -> surface %p", win, s->depth, (void *)s);
    pthread_mutex_unlock(&lock);
    return (EGLSurface)s;
fail:
    surf_teardown(s);
    free(s);
    s = NULL;
out:
    pthread_mutex_unlock(&lock);
    return EGL_NO_SURFACE;
}

static EGLSurface hookCreatePlatformWindowSurface(EGLDisplay dpy, EGLConfig cfg, void *native, const EGLAttrib *attribs)
{
    (void)attribs;
    if (!native) {
        seterr(EGL_BAD_NATIVE_WINDOW, "NULL native window");
        return EGL_NO_SURFACE;
    }
    return create_window(dpy, cfg, (uintptr_t)native, "eglCreatePlatformWindowSurface");
}

static EGLSurface hookCreateWindowSurface(EGLDisplay dpy, EGLConfig cfg, EGLNativeWindowType win, const EGLint *attribs)
{
    (void)attribs;
    return create_window(dpy, cfg, (uintptr_t)win, "eglCreateWindowSurface");
}

static EGLBoolean hookDestroySurface(EGLDisplay dpy, EGLSurface surf)
{
    JDpy *d;
    JSurf **pp;
    EGLBoolean ok = EGL_FALSE;

    pthread_mutex_lock(&lock);
    d = find_dpy(dpy);
    if (!d) {
        seterr(EGL_BAD_DISPLAY, "not a jnr-egl-x11 display");
        goto out;
    }
    for (pp = &d->surfs; *pp; pp = &(*pp)->next)
        if ((EGLSurface)*pp == surf) {
            JSurf *s = *pp;
            *pp = s->next;
            if (s->sent)
                wait_present(s, throttled, 250); /* collect the last CompleteNotify events */
            if (stats)
                print_stats(s, "destroy");
            surf_teardown(s);
            free(s);
            ok = EGL_TRUE;
            goto out;
        }
    ok = egl.DestroySurface(d->internal, surf);
out:
    pthread_mutex_unlock(&lock);
    return ok;
}

static EGLBoolean hookQuerySurface(EGLDisplay dpy, EGLSurface surf, EGLint attr, EGLint *val)
{
    JDpy *d;
    JSurf *s;
    EGLint w = 0, h = 0;

    pthread_mutex_lock(&lock); /* another thread may destroy a surface of this display */
    d = find_dpy(dpy);
    s = find_surf(d, surf);
    if (s) {
        w = s->w;
        h = s->h;
        surf = s->isurf;
    }
    pthread_mutex_unlock(&lock);
    if (!d) {
        seterr(EGL_BAD_DISPLAY, "not a jnr-egl-x11 display");
        return EGL_FALSE;
    }
    if (s && attr == EGL_WIDTH) {
        *val = w;
        return EGL_TRUE;
    }
    if (s && attr == EGL_HEIGHT) {
        *val = h;
        return EGL_TRUE;
    }
    return egl.QuerySurface(d->internal, surf, attr, val);
}

static EGLBoolean hookQueryDisplayAttrib(EGLDisplay dpy, EGLint name, EGLAttrib *val)
{
    JDpy *d = find_dpy(dpy);
    PFNEGLQUERYDISPLAYATTRIBEXTPROC q;

    if (!d || !d->inited) {
        seterr(EGL_NOT_INITIALIZED, "display not initialized");
        return EGL_FALSE;
    }
    q = (PFNEGLQUERYDISPLAYATTRIBEXTPROC)egl.drv->getProcAddress("eglQueryDisplayAttribEXT");
    return q ? q(d->internal, name, val) : EGL_FALSE;
}

static EGLSurface hookCreatePbufferSurface(EGLDisplay dpy, EGLConfig cfg, const EGLint *attribs)
{
    JDpy *d = find_dpy(dpy);
    PFNEGLCREATEPBUFFERSURFACEPROC c;

    if (!d || !d->inited) {
        seterr(EGL_NOT_INITIALIZED, "display not initialized");
        return EGL_NO_SURFACE;
    }
    c = (PFNEGLCREATEPBUFFERSURFACEPROC)egl.drv->getProcAddress("eglCreatePbufferSurface");
    return c ? c(d->internal, cfg, attribs) : EGL_NO_SURFACE;
}

/*
 * Pixmap surfaces are not implemented. NVIDIA's egl-x11 hooks both pixmap
 * functions (src/base/platform-base.c, 1.0.6) and returns an error when the
 * platform cannot make the surface; these hooks always return an error.
 */
static EGLSurface hookCreatePlatformPixmapSurface(EGLDisplay dpy, EGLConfig cfg, void *native, const EGLAttrib *attribs)
{
    (void)dpy;
    (void)cfg;
    (void)native;
    (void)attribs;
    seterr(EGL_BAD_MATCH, "pixmap surfaces are not supported");
    return EGL_NO_SURFACE;
}

static EGLSurface hookCreatePixmapSurface(EGLDisplay dpy, EGLConfig cfg, EGLNativePixmapType pix, const EGLint *attribs)
{
    (void)pix;
    (void)attribs;
    return hookCreatePlatformPixmapSurface(dpy, cfg, NULL, NULL);
}

/* ---- presentation ---- */

static void handle_present(JSurf *s, xcb_generic_event_t *ev)
{
    xcb_present_generic_event_t *ge = (xcb_present_generic_event_t *)ev;
    int i;

    if (ge->evtype == XCB_PRESENT_CONFIGURE_NOTIFY) {
        xcb_present_configure_notify_event_t *c = (void *)ev;
        s->pw = c->width;
        s->ph = c->height;
    } else if (ge->evtype == XCB_PRESENT_COMPLETE_NOTIFY) {
        xcb_present_complete_notify_event_t *c = (void *)ev;
        if (c->kind == XCB_PRESENT_COMPLETE_KIND_PIXMAP) {
            if (!s->completes++)
                DBG("first PresentCompleteNotify serial %u mode %u", c->serial, c->mode);
            if ((int32_t)(c->serial - s->done) > 0)
                s->done = c->serial;
        }
    } else if (ge->evtype == XCB_PRESENT_IDLE_NOTIFY) {
        xcb_present_idle_notify_event_t *c = (void *)ev;
        for (i = 0; i < s->nimg; i++)
            if (s->img[i].pix == c->pixmap && s->img[i].busy && s->img[i].serial == c->serial) {
                s->idles++;
                release_image(s, &s->img[i]);
                break;
            }
    }
    free(ev);
}

static void poll_present(JSurf *s)
{
    xcb_generic_event_t *ev;
    while ((ev = xcb_poll_for_special_event(s->d->conn, s->sev)))
        handle_present(s, ev);
}

/* Waits up to ms milliseconds for cond() while dispatching Present events. */
static int wait_present(JSurf *s, int (*cond)(JSurf *), int ms)
{
    struct timespec ts = { 0, 1000000 };
    int i;
    for (i = 0; i <= ms; i++) {
        poll_present(s);
        if (cond(s))
            return 1;
        xcb_flush(s->d->conn);
        nanosleep(&ts, NULL);
    }
    return 0;
}

static int throttled(JSurf *s) { return (int32_t)(s->sent - s->done) <= 0; }

/* Counters line: the client's own readback cannot show that the X server imported and presented
 * anything. */
static void print_stats(JSurf *s, const char *when)
{
    fprintf(stderr, "jnr-egl-x11: stats %s window 0x%x %dx%d modifiers=%s imports_ok=%u imports_failed=%u"
            " presented=%u completed=%u idle=%u acquired=%u event_errors=%u acquire_errors=%u create_errors=%u"
            " adopted=%u unknown_events=%u no_frame=%u\n", when, s->win, s->w, s->h, s->modsrc ? s->modsrc : "-",
            s->imports_ok, s->imports_failed, s->sent, s->completes, s->idles, s->acquired, s->ev_errors,
            s->acq_errors, s->create_errors, s->adopted, s->unknown_ev, s->no_frame);
}

static JImage *image_by_handle(JSurf *s, EGLImage img)
{
    int i;
    for (i = 0; i < s->nimg; i++)
        if (s->img[i].img == img)
            return &s->img[i];
    return NULL;
}

/* First 8 of each failure class are logged with JNR_EGL_X11_DEBUG; the stats line counts all. */
#define FAILLOG(cnt, ...) do { if ((cnt) <= 8) DBG(__VA_ARGS__); } while (0)

static void forget_image(JSurf *s, JImage *im)
{
    if (s->pending == im)
        s->pending = NULL;
    drop_image(s, im);
    if (im != &s->img[s->nimg - 1]) {
        *im = s->img[s->nimg - 1];
        if (s->pending == &s->img[s->nimg - 1])
            s->pending = im;
    }
    memset(&s->img[--s->nimg], 0, sizeof(JImage));
}

/*
 * Drains the stream's consumer events after a producer swap. want = a frame was just
 * swapped: with no IMAGE_AVAILABLE among the queued events, wait up to acquire_wait_ms for it.
 * Never fails the swap: a failing query, acquire or image creation is logged with the driver's
 * eglGetError, counted, and the swap presents nothing (or the previous pending frame).
 */
static void stream_events(JSurf *s, int want)
{
    EGLenum ev;
    EGLAttrib aux;
    EGLint r, err;
    EGLTime timeout = 0;
    EGLImage img;
    JImage *im;
    int n, got = 0;

    for (n = 0; n < 4 * MAX_IMAGES + 8; n++) {
        ev = 0;
        aux = 0;
        r = egl.QueryStreamConsumerEvent(s->d->internal, s->stream, timeout, &ev, &aux);
        if (r == EGL_TIMEOUT_EXPIRED) {
            if (want && !got && !s->pending && !timeout && acquire_wait_ms > 0) {
                timeout = (EGLTime)acquire_wait_ms * 1000000;
                continue;
            }
            break;
        }
        if (r != EGL_TRUE) {
            err = egl.GetError();
            s->ev_errors++;
            FAILLOG(s->ev_errors, "consumer event query (timeout %lld ns) returned 0x%x, eglGetError 0x%x, event 0x%x"
                    " (%u so far): treated as no further event", (long long)timeout, r, err, ev, s->ev_errors);
            if (want && !got && !s->pending && !timeout && acquire_wait_ms > 0) {
                timeout = (EGLTime)acquire_wait_ms * 1000000; /* once: the frame may need a blocking query */
                continue;
            }
            break;
        }
        timeout = 0;
        switch (ev) {
        case EGL_STREAM_IMAGE_ADD_NV:
            if (s->nimg >= MAX_IMAGES) {
                s->create_errors++;
                FAILLOG(s->create_errors, "image add: table full (%d)", s->nimg);
                break;
            }
            im = &s->img[s->nimg];
            memset(im, 0, sizeof(*im));
            im->img = egl.CreateImage(s->d->internal, EGL_NO_CONTEXT, EGL_STREAM_CONSUMER_IMAGE_NV,
                                      (EGLClientBuffer)s->stream, NULL);
            if (im->img == EGL_NO_IMAGE) {
                err = egl.GetError();
                s->create_errors++;
                FAILLOG(s->create_errors, "image add: eglCreateImage(EGL_STREAM_CONSUMER_IMAGE_NV) failed,"
                        " eglGetError 0x%x", err);
                break;
            }
            s->nimg++;
            DBG("image add %p (%d)", (void *)im->img, s->nimg);
            break;
        case EGL_STREAM_IMAGE_REMOVE_NV:
            im = image_by_handle(s, (EGLImage)aux);
            DBG("image remove %p (%s)", (void *)aux, im ? "known" : "unknown");
            if (im)
                forget_image(s, im);
            break;
        case EGL_STREAM_IMAGE_AVAILABLE_NV:
            img = EGL_NO_IMAGE;
            if (!egl.StreamAcquireImage(s->d->internal, s->stream, &img, EGL_NO_SYNC)) {
                err = egl.GetError();
                s->acq_errors++;
                FAILLOG(s->acq_errors, "image available: eglStreamAcquireImageNV failed, eglGetError 0x%x (%u so far)",
                        err, s->acq_errors);
                n = 1 << 30; /* the same event may be pending again: stop for this swap */
                break;
            }
            im = image_by_handle(s, img);
            if (!im && img != EGL_NO_IMAGE && s->nimg < MAX_IMAGES) {
                /* the driver acquired an image this consumer has no IMAGE_ADD handle for: present it as is */
                im = &s->img[s->nimg++];
                memset(im, 0, sizeof(*im));
                im->img = img;
                im->foreign = 1;
                s->adopted++;
                FAILLOG(s->adopted, "image available: acquired %p is not an added image, adopted (%d)", (void *)img,
                        s->nimg);
            }
            if (!im) {
                s->acq_errors++;
                FAILLOG(s->acq_errors, "image available: acquired %p, no table slot: released", (void *)img);
                egl.StreamReleaseImage(s->d->internal, s->stream, img, EGL_NO_SYNC);
                break;
            }
            if (!s->acquired++)
                DBG("first acquire %p%s", (void *)img, im->foreign ? " (adopted)" : "");
            if (s->pending && s->pending != im)
                release_image(s, s->pending); /* superseded before present */
            s->pending = im;
            got = 1;
            break;
        default:
            s->unknown_ev++;
            FAILLOG(s->unknown_ev, "unknown consumer event 0x%x aux %p: ignored", ev, (void *)aux);
            break;
        }
    }
}

static int make_pixmap(JSurf *s, JImage *im)
{
    int fourcc = 0, planes = 0, fd = -1;
    EGLint stride = 0, offset = 0;
    EGLuint64KHR mod = 0;
    xcb_generic_error_t *e;
    xcb_void_cookie_t ck;

    if (!egl.ExportQuery(s->d->internal, im->img, &fourcc, &planes, &mod) || planes != 1)
        return 0;
    if (!egl.Export(s->d->internal, im->img, &fd, &stride, &offset))
        return 0;
    im->pix = xcb_generate_id(s->d->conn);
    if (s->d->dri3_minor >= 2)
        ck = xcb_dri3_pixmap_from_buffers_checked(s->d->conn, im->pix, s->win, 1, s->w, s->h,
                stride, offset, 0, 0, 0, 0, 0, 0, s->depth, 32, mod, &fd);
    else
        ck = xcb_dri3_pixmap_from_buffer_checked(s->d->conn, im->pix, s->win, stride * s->h,
                s->w, s->h, stride, s->depth, 32, fd);
    /* xcb closes fd after sending */
    e = xcb_request_check(s->d->conn, ck);
    DBG("pixmap 0x%x %dx%d fourcc %.4s modifier 0x%llx stride %d offset %d depth %d DRI3 1.%d: %s"
        " (error %d major %d minor %d)", im->pix, s->w, s->h, (char *)&fourcc, (unsigned long long)mod,
        stride, offset, s->depth, s->d->dri3_minor, e ? "X error" : "ok", e ? e->error_code : 0,
        e ? e->major_code : 0, e ? e->minor_code : 0);
    if (e) {
        free(e);
        im->pix = 0;
        s->imports_failed++;
        return 0;
    }
    s->imports_ok++;
    return 1;
}

static int do_resize(JSurf *s)
{
    EGLSurface old = s->isurf, cur = egl.GetCurrentSurface(EGL_DRAW);
    EGLSurface rd = egl.GetCurrentSurface(EGL_READ);
    EGLContext ctx = egl.GetCurrentContext();
    EGLStreamKHR ostream = s->stream;
    int i, ow = s->w, oh = s->h;

    /* keep the old producer surface and stream until the new pair is current */
    for (i = 0; i < s->nimg; i++)
        drop_image(s, &s->img[i]);
    s->nimg = 0;
    s->pending = NULL;
    s->isurf = EGL_NO_SURFACE;
    s->stream = EGL_NO_STREAM_KHR;
    s->w = s->pw;
    s->h = s->ph;
    if (!ctx_create(s)) {
        s->isurf = old;
        s->stream = ostream;
        s->w = s->pw = ow;
        s->h = s->ph = oh;
        return 0;
    }
    if (cur == old || rd == old)
        egl.MakeCurrent(s->d->internal, cur == old ? s->isurf : cur, rd == old ? s->isurf : rd, ctx);
    egl.DestroySurface(s->d->internal, old);
    egl.DestroyStream(s->d->internal, ostream);
    DBG("resized to %dx%d", s->w, s->h);
    return 1;
}

static EGLBoolean hookSwapBuffers(EGLDisplay dpy, EGLSurface surf)
{
    JDpy *d;
    JSurf *s;
    JImage *im;
    EGLBoolean ok = EGL_FALSE;
    uint32_t opts;

    pthread_mutex_lock(&lock);
    d = find_dpy(dpy);
    s = find_surf(d, surf);
    if (!s) {
        EGLDisplay idpy = d ? d->internal : EGL_NO_DISPLAY;
        pthread_mutex_unlock(&lock);
        if (!d) {
            seterr(EGL_BAD_DISPLAY, "not a jnr-egl-x11 display");
            return EGL_FALSE;
        }
        return egl.SwapBuffers(idpy, surf); /* pbuffer */
    }
    if (s->interval > 0 && !wait_present(s, throttled, 100))
        DBG("throttle timeout sent %u done %u", s->sent, s->done);
    /* no explicit sync here: finish rendering before the frame goes to the X server */
    if (egl.Finish && !getenv("JNR_EGL_X11_NOFINISH"))
        egl.Finish();
    if (!egl.SwapBuffers(d->internal, s->isurf))
        goto out;
    if (egl.StreamFlush)
        egl.StreamFlush(d->internal, s->stream);
    stream_events(s, 1);
    ok = EGL_TRUE;
    im = s->pending;
    s->pending = NULL;
    if (im && (im->pix || make_pixmap(s, im))) {
        opts = s->interval == 0 ? XCB_PRESENT_OPTION_ASYNC : XCB_PRESENT_OPTION_NONE;
        im->serial = ++s->sent;
        im->busy = 1;
        xcb_present_pixmap(d->conn, s->win, im->pix, im->serial, 0, 0, 0, 0, 0, 0, 0, opts,
                           0, 0, 0, 0, NULL);
        xcb_flush(d->conn);
        if (stats && !(s->sent % 256))
            print_stats(s, "periodic");
    } else if (im) {
        release_image(s, im);
        seterr(EGL_BAD_NATIVE_WINDOW, "DRI3 pixmap import failed");
        ok = EGL_FALSE;
    } else {
        if (!s->no_frame++ || dbg > 1)
            DBG("swap produced no image (first; counted as no_frame)");
    }
    poll_present(s);
    if ((s->pw != s->w || s->ph != s->h) && s->pw > 0 && s->ph > 0)
        do_resize(s);
out:
    pthread_mutex_unlock(&lock);
    return ok;
}

static EGLBoolean hookSwapBuffersWithDamage(EGLDisplay dpy, EGLSurface surf, const EGLint *rects, EGLint n)
{
    (void)rects;
    (void)n;
    return hookSwapBuffers(dpy, surf);
}

static EGLBoolean hookSwapInterval(EGLDisplay dpy, EGLint interval)
{
    JDpy *d = find_dpy(dpy);
    JSurf *s;
    EGLSurface cur;

    if (!d || !d->inited) {
        seterr(EGL_NOT_INITIALIZED, "display not initialized");
        return EGL_FALSE;
    }
    cur = egl.GetCurrentSurface(EGL_DRAW);
    pthread_mutex_lock(&lock);
    for (s = d->surfs; s; s = s->next)
        if (s->isurf == cur)
            s->interval = interval < 0 ? 0 : interval;
    pthread_mutex_unlock(&lock);
    return EGL_TRUE;
}

/* ---- platform exports ---- */

typedef struct { const char *name; void *fn; } Hook;
static const Hook hooks[] = {
    /* keep sorted for bsearch */
    { "eglChooseConfig", (void *)hookChooseConfig },
    { "eglCreatePbufferSurface", (void *)hookCreatePbufferSurface },
    { "eglCreatePixmapSurface", (void *)hookCreatePixmapSurface },
    { "eglCreatePlatformPixmapSurface", (void *)hookCreatePlatformPixmapSurface },
    { "eglCreatePlatformWindowSurface", (void *)hookCreatePlatformWindowSurface },
    { "eglCreateWindowSurface", (void *)hookCreateWindowSurface },
    { "eglDestroySurface", (void *)hookDestroySurface },
    { "eglGetConfigAttrib", (void *)hookGetConfigAttrib },
    { "eglInitialize", (void *)hookInitialize },
    { "eglQueryDisplayAttribEXT", (void *)hookQueryDisplayAttrib },
    { "eglQueryDisplayAttribKHR", (void *)hookQueryDisplayAttrib },
    { "eglQueryDisplayAttribNV", (void *)hookQueryDisplayAttrib },
    { "eglQuerySurface", (void *)hookQuerySurface },
    { "eglSwapBuffers", (void *)hookSwapBuffers },
    { "eglSwapBuffersWithDamageEXT", (void *)hookSwapBuffersWithDamage },
    { "eglSwapBuffersWithDamageKHR", (void *)hookSwapBuffersWithDamage },
    { "eglSwapInterval", (void *)hookSwapInterval },
    { "eglTerminate", (void *)hookTerminate },
};

static int hookcmp(const void *k, const void *h) { return strcmp(k, ((const Hook *)h)->name); }

static void *getHookAddress(void *data, const char *name)
{
    const Hook *h = bsearch(name, hooks, sizeof(hooks) / sizeof(hooks[0]), sizeof(hooks[0]), hookcmp);
    (void)data;
    DBG("getHookAddress(%s) = %s", name, h ? "hook" : "NULL");
    return h ? h->fn : NULL;
}

static EGLBoolean isValidNativeDisplay(void *data, void *native)
{
    const char *p = getenv("EGL_PLATFORM");
    (void)data;
    DBG("isValidNativeDisplay(%p)", native);
    if (getenv("JNR_EGL_X11_CLAIM"))
        return EGL_TRUE;
#ifdef JNR_XLIB
    return p && !strcasecmp(p, "x11");
#else
    return p && !strcasecmp(p, "xcb");
#endif
}

static const char *queryString(void *data, EGLDisplay dpy, EGLExtPlatformString name)
{
    (void)data;
    DBG("queryString(%p, %d)", (void *)dpy, (int)name);
    if (name != EGL_EXT_PLATFORM_PLATFORM_CLIENT_EXTENSIONS && name != EGL_EXT_PLATFORM_DISPLAY_EXTENSIONS)
        return NULL;
    if (name == EGL_EXT_PLATFORM_DISPLAY_EXTENSIONS && dpy != EGL_NO_DISPLAY)
        return "";
#ifdef JNR_XLIB
    return "EGL_KHR_platform_x11 EGL_EXT_platform_x11";
#else
    return "EGL_EXT_platform_xcb";
#endif
}

static void *getInternalHandle(EGLDisplay dpy, EGLenum type, void *handle)
{
    JDpy *d;
    JSurf *s;
    if (type == EGL_OBJECT_DISPLAY_KHR) {
        d = find_dpy(handle);
        return d ? (void *)d->internal : handle;
    }
    if (type == EGL_OBJECT_SURFACE_KHR) {
        s = find_surf(find_dpy(dpy), handle);
        return s ? (void *)s->isurf : handle;
    }
    return handle;
}

static EGLBoolean unloadPlatform(void *data)
{
    (void)data;
    return EGL_TRUE;
}

#define LOAD(field, name) do { \
        egl.field = (void *)drv->getProcAddress(name); \
        if (!egl.field) { DBG("driver lacks %s", name); return EGL_FALSE; } \
    } while (0)

EXPORT EGLBoolean loadEGLExternalPlatform(int major, int minor, const EGLExtDriver *drv, EGLExtPlatform *plat)
{
    dbg = getenv("JNR_EGL_X11_DEBUG") != NULL;
    stats = dbg || getenv("JNR_EGL_X11_STATS") != NULL;
    if (getenv("JNR_EGL_X11_ACQUIRE_WAIT_MS")) {
        acquire_wait_ms = atoi(getenv("JNR_EGL_X11_ACQUIRE_WAIT_MS"));
        acquire_wait_ms = acquire_wait_ms < 0 ? 0 : acquire_wait_ms > 1000 ? 1000 : acquire_wait_ms;
    }
    if (!plat || !drv || !EGL_EXTERNAL_PLATFORM_VERSION_CHECK(major, minor))
        return EGL_FALSE;
    egl.drv = drv;
    LOAD(QueryDevices, "eglQueryDevicesEXT");
    LOAD(GetPlatformDisplay, "eglGetPlatformDisplay");
    LOAD(Initialize, "eglInitialize");
    LOAD(Terminate, "eglTerminate");
    LOAD(ChooseConfig, "eglChooseConfig");
    LOAD(GetConfigAttrib, "eglGetConfigAttrib");
    LOAD(QueryString, "eglQueryString");
    LOAD(GetError, "eglGetError");
    LOAD(CreateStream, "eglCreateStreamKHR");
    LOAD(DestroyStream, "eglDestroyStreamKHR");
    LOAD(CreateStreamProducerSurface, "eglCreateStreamProducerSurfaceKHR");
    LOAD(StreamImageConsumerConnect, "eglStreamImageConsumerConnectNV");
    LOAD(QueryStreamConsumerEvent, "eglQueryStreamConsumerEventNV");
    LOAD(StreamAcquireImage, "eglStreamAcquireImageNV");
    LOAD(StreamReleaseImage, "eglStreamReleaseImageNV");
    LOAD(CreateImage, "eglCreateImageKHR");
    LOAD(DestroyImage, "eglDestroyImageKHR");
    LOAD(ExportQuery, "eglExportDMABUFImageQueryMESA");
    LOAD(Export, "eglExportDMABUFImageMESA");
    LOAD(DestroySurface, "eglDestroySurface");
    LOAD(SwapBuffers, "eglSwapBuffers");
    LOAD(SwapInterval, "eglSwapInterval");
    LOAD(QuerySurface, "eglQuerySurface");
    LOAD(GetCurrentSurface, "eglGetCurrentSurface");
    LOAD(GetCurrentContext, "eglGetCurrentContext");
    LOAD(MakeCurrent, "eglMakeCurrent");
    egl.StreamFlush = (void *)drv->getProcAddress("eglStreamFlushNV");
    egl.QueryDmaBufModifiers = (void *)drv->getProcAddress("eglQueryDmaBufModifiersEXT");
    egl.Finish = (void *)drv->getProcAddress("glFinish");
    egl.DebugMessageControl = (void *)drv->getProcAddress("eglDebugMessageControlKHR");
    egl.QueryDebug = (void *)drv->getProcAddress("eglQueryDebugKHR");

    plat->version.major = 1;
    plat->version.minor = 1;
    plat->version.micro = 0;
#if defined(JNR_XLIB)
    plat->platform = EGL_PLATFORM_X11_KHR;
#else
    plat->platform = EGL_PLATFORM_XCB_EXT;
#endif
    plat->data = &egl;
    plat->exports.unloadEGLExternalPlatform = unloadPlatform;
    plat->exports.getHookAddress = getHookAddress;
    plat->exports.isValidNativeDisplay = isValidNativeDisplay;
    plat->exports.getPlatformDisplay = getPlatformDisplay;
    plat->exports.queryString = queryString;
    plat->exports.getInternalHandle = getInternalHandle;
    DBG("loaded (interface %d.%d, platform 0x%x, finish %s, flush %s, dmabuf modifier query %s)", major, minor,
        plat->platform, egl.Finish ? "yes" : "no", egl.StreamFlush ? "yes" : "no",
        egl.QueryDmaBufModifiers ? "yes" : "no");
    return EGL_TRUE;
}
