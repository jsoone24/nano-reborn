/*
 * PC check of jnr-egl-x11's consumer acquire -> export -> DRI3 import -> Present path
 * (a mock EGL driver and stub xcb, no GPU, no X server).
 *
 * The platform source (JNR_SRC, compiled in, xcb variant) is driven through hookSwapBuffers with a
 * scripted EGLStream image-consumer driver. The scenarios are what the extension
 * EGL_NV_stream_consumer_eglimage lets a driver answer:
 *   normal         ADD x3 on the first swap, then one AVAILABLE per swap, TIMEOUT when empty
 *   false_empty    as normal, but an empty queue returns EGL_FALSE (eglGetError EGL_BAD_STATE_KHR)
 *   late           AVAILABLE is only delivered to a blocking query (timeout > 0), empty -> EGL_FALSE
 *   late_timeout   as late, empty -> EGL_TIMEOUT_EXPIRED
 *   foreign        eglStreamAcquireImageNV returns a handle no IMAGE_ADD/eglCreateImage produced
 *   acq_fail_once  the first acquire fails (EGL_BAD_STATE_KHR), later ones succeed
 *   remove         normal plus IMAGE_REMOVE of the first image and a new ADD at swap 4
 *   unknown_event  normal plus one unknown event code before each AVAILABLE
 * Output: one line per scenario "SCEN name swaps=N ok=N presented=N imports=N completes=N first_err=0x..
 * destroyed=N foreign_destroyed=N live=N", and the platform's stats line on stderr.
 */
#define _GNU_SOURCE
#include JNR_SRC
#include <fcntl.h>

#define SWAPS 8
#define NIMG 3
enum { NORMAL, FALSE_EMPTY, LATE, LATE_TIMEOUT, FOREIGN, ACQ_FAIL_ONCE, REMOVE, UNKNOWN_EVENT, NSCEN };
static const char *scen_name[NSCEN] = { "normal", "false_empty", "late", "late_timeout", "foreign", "acq_fail_once", "remove", "unknown_event" };

static int scen, swapno, acquires, last_err, first_err, destroyed, foreign_destroyed, created;
static struct { EGLenum ev; EGLAttrib aux; int needs_wait; } q[64];
static int qh, qt;
static uintptr_t handles[16];
static int nh;
static EGLImage pending_frame; /* the image AVAILABLE refers to */

static void push(EGLenum ev, EGLAttrib aux, int w) { q[qt].ev = ev; q[qt].aux = aux; q[qt].needs_wait = w; qt++; }

/* ---- mock driver ---- */
static EGLint m_GetError(void) { EGLint e = last_err ? last_err : EGL_SUCCESS; last_err = 0; return e; }
static EGLBoolean m_SwapBuffers(EGLDisplay d, EGLSurface s)
{
    int i;
    swapno++;
    if (swapno == 1)
        for (i = 0; i < NIMG; i++)
            push(0x3374, 0, 0);
    if (scen == REMOVE && swapno == 4) {
        push(0x3375, (EGLAttrib)handles[0], 0);
        push(0x3374, 0, 0);
    }
    if (scen == UNKNOWN_EVENT)
        push(0x3399, 0, 0);
    push(0x3376, 0, scen == LATE || scen == LATE_TIMEOUT);
    return EGL_TRUE;
}
static EGLBoolean m_Flush(EGLDisplay d, EGLStreamKHR s) { return EGL_TRUE; }
static void m_Finish(void) {}
static EGLint m_Query(EGLDisplay d, EGLStreamKHR st, EGLTime t, EGLenum *ev, EGLAttrib *aux)
{
    if (qh == qt || (q[qh].needs_wait && t == 0)) {
        if (scen == NORMAL || scen == LATE_TIMEOUT || scen == REMOVE || scen == UNKNOWN_EVENT || scen == FOREIGN || scen == ACQ_FAIL_ONCE)
            return EGL_TIMEOUT_EXPIRED;
        last_err = 0x321C; /* EGL_BAD_STATE_KHR */
        return EGL_FALSE;
    }
    *ev = q[qh].ev;
    *aux = q[qh].aux;
    qh++;
    return EGL_TRUE;
}
static EGLImage m_CreateImage(EGLDisplay d, EGLContext c, EGLenum t, EGLClientBuffer b, const EGLint *a)
{
    uintptr_t h = 0x1000 + 0x10 * (uintptr_t)(++created) + 1;
    handles[nh++ % 16] = h;
    return (EGLImage)h;
}
static EGLBoolean m_DestroyImage(EGLDisplay d, EGLImage i)
{
    destroyed++;
    if (((uintptr_t)i & 0xf0000) == 0x50000)
        foreign_destroyed++;
    return EGL_TRUE;
}
static EGLBoolean m_Acquire(EGLDisplay d, EGLStreamKHR s, EGLImage *img, EGLSync y)
{
    acquires++;
    if (scen == ACQ_FAIL_ONCE && acquires == 1) {
        last_err = 0x321C;
        return EGL_FALSE;
    }
    if (scen == FOREIGN) {
        *img = (EGLImage)(0x50000 + (uintptr_t)(acquires % NIMG) * 0x10);
        return EGL_TRUE;
    }
    *img = (EGLImage)handles[(acquires + (scen == REMOVE && swapno >= 4)) % NIMG + (scen == REMOVE && swapno >= 4)];
    return EGL_TRUE;
}
static EGLBoolean m_Release(EGLDisplay d, EGLStreamKHR s, EGLImage i, EGLSync y) { return EGL_TRUE; }
static EGLBoolean m_ExportQuery(EGLDisplay d, EGLImage i, int *fourcc, int *planes, EGLuint64KHR *mod)
{
    *fourcc = FOURCC('X', 'R', '2', '4');
    *planes = 1;
    *mod = 0x3000000000fe014ULL;
    return EGL_TRUE;
}
static EGLBoolean m_Export(EGLDisplay d, EGLImage i, int *fd, EGLint *stride, EGLint *offset)
{
    *fd = open("/dev/null", O_RDONLY | O_CLOEXEC);
    *stride = 4096;
    *offset = 0;
    return *fd >= 0;
}
static void m_setError(EGLint e, EGLint t, const char *m) { if (!first_err) first_err = e; }

/* ---- stub xcb (only the swap path is exercised) ---- */
static int presented, imports;
static xcb_generic_event_t *xq[256];
static int xh, xt;
static uint32_t xid = 0x400000;
uint32_t xcb_generate_id(xcb_connection_t *c) { return ++xid; }
int xcb_flush(xcb_connection_t *c) { return 1; }
xcb_void_cookie_t xcb_dri3_pixmap_from_buffers_checked(xcb_connection_t *c, xcb_pixmap_t p, xcb_window_t w,
        uint8_t n, uint16_t wd, uint16_t ht, uint32_t s0, uint32_t o0, uint32_t s1, uint32_t o1, uint32_t s2,
        uint32_t o2, uint32_t s3, uint32_t o3, uint8_t depth, uint8_t bpp, uint64_t mod, const int32_t *fds)
{
    xcb_void_cookie_t ck = { 0 };
    close(fds[0]);
    imports++;
    return ck;
}
xcb_void_cookie_t xcb_dri3_pixmap_from_buffer_checked(xcb_connection_t *c, xcb_pixmap_t p, xcb_drawable_t d,
        uint32_t size, uint16_t w, uint16_t h, uint16_t stride, uint8_t depth, uint8_t bpp, int32_t fd)
{
    xcb_void_cookie_t ck = { 0 };
    close(fd);
    imports++;
    return ck;
}
xcb_generic_error_t *xcb_request_check(xcb_connection_t *c, xcb_void_cookie_t ck) { return NULL; }
xcb_void_cookie_t xcb_present_pixmap(xcb_connection_t *c, xcb_window_t w, xcb_pixmap_t pix, uint32_t serial,
        xcb_xfixes_region_t v, xcb_xfixes_region_t u, int16_t x, int16_t y, xcb_randr_crtc_t crtc,
        xcb_sync_fence_t wf, xcb_sync_fence_t if_, uint32_t opts, uint64_t tmsc, uint64_t div, uint64_t rem,
        uint32_t nn, const xcb_present_notify_t *n)
{
    xcb_void_cookie_t ck = { 0 };
    xcb_present_complete_notify_event_t *cn = calloc(1, sizeof(*cn));
    xcb_present_idle_notify_event_t *in = calloc(1, sizeof(*in));
    presented++;
    cn->event_type = XCB_PRESENT_COMPLETE_NOTIFY;
    cn->kind = XCB_PRESENT_COMPLETE_KIND_PIXMAP;
    cn->serial = serial;
    in->event_type = XCB_PRESENT_IDLE_NOTIFY;
    in->pixmap = pix;
    in->serial = serial;
    xq[xt++ % 256] = (xcb_generic_event_t *)cn;
    xq[xt++ % 256] = (xcb_generic_event_t *)in;
    return ck;
}
xcb_generic_event_t *xcb_poll_for_special_event(xcb_connection_t *c, xcb_special_event_t *se)
{
    return xh == xt ? NULL : xq[xh++ % 256];
}
xcb_void_cookie_t xcb_free_pixmap(xcb_connection_t *c, xcb_pixmap_t p) { xcb_void_cookie_t ck = { 0 }; return ck; }
void xcb_unregister_for_special_event(xcb_connection_t *c, xcb_special_event_t *se) {}

static EGLExtDriver drv;

int main(void)
{
    dbg = getenv("JNR_EGL_X11_DEBUG") != NULL;
    stats = 1;
    drv.setError = m_setError;
    egl.drv = &drv;
    egl.GetError = m_GetError;
    egl.SwapBuffers = m_SwapBuffers;
    egl.StreamFlush = m_Flush;
    egl.Finish = m_Finish;
    egl.QueryStreamConsumerEvent = m_Query;
    egl.StreamAcquireImage = m_Acquire;
    egl.StreamReleaseImage = m_Release;
    egl.CreateImage = m_CreateImage;
    egl.DestroyImage = m_DestroyImage;
    egl.ExportQuery = m_ExportQuery;
    egl.Export = m_Export;
    for (scen = 0; scen < NSCEN; scen++) {
        static JDpy d;
        static JSurf s;
        int i, ok = 0, live;
        memset(&d, 0, sizeof(d));
        memset(&s, 0, sizeof(s));
        d.conn = (xcb_connection_t *)&d;
        d.internal = (EGLDisplay)0x77;
        d.dri3_minor = 2;
        d.surfs = &s;
        s.d = &d;
        s.win = 0xc00013;
        s.w = s.pw = 1024;
        s.h = s.ph = 768;
        s.depth = 24;
        s.interval = 1;
        s.stream = (EGLStreamKHR)0x91;
        s.isurf = (EGLSurface)0x101;
        s.sev = (xcb_special_event_t *)&s;
        dpys = &d;
        swapno = acquires = first_err = destroyed = foreign_destroyed = created = nh = qh = qt = presented = imports = 0;
        xh = xt = 0;
        for (i = 0; i < SWAPS; i++)
            ok += hookSwapBuffers((EGLDisplay)&d, (EGLSurface)&s) == EGL_TRUE;
        poll_present(&s);
        print_stats(&s, "host-test");
        live = s.nimg;
        for (i = 0; i < s.nimg; i++)
            drop_image(&s, &s.img[i]);
        printf("SCEN %s swaps=%d ok=%d presented=%d imports=%d completes=%u first_err=0x%x destroyed=%d"
               " foreign_destroyed=%d live=%d\n", scen_name[scen], SWAPS, ok, presented, imports, s.completes,
               first_err, destroyed, foreign_destroyed, live);
        while (xh != xt)
            free(xq[xh++ % 256]);
    }
    return 0;
}
