/*
 * Test client of c05_egl_x11.sh: EGL + GLES2 on an X11 window (Xwayland under GNOME).
 *
 * Usage: c05_egl_x11_test <xlib|xcb|legacy> [frames]
 *   xlib    eglGetPlatformDisplay(EGL_PLATFORM_X11_KHR, Display *)
 *   xcb     eglGetPlatformDisplay(EGL_PLATFORM_XCB_EXT, xcb_connection_t *)
 *   legacy  eglGetDisplay(Display *)  (what es2gears_x11 does)
 *
 * Draws a red clear plus a green triangle, reads back the centre pixel with
 * glReadPixels before each swap and swaps <frames> times. Prints one
 * "C05 key=value" line per fact; exit 0 only if every check passed.
 * Holds the window for JNR_C05_HOLD_MS (default 1500) so that c05_egl_x11.sh can read
 * /proc/<pid>/maps. JNR_C05_WIN=WxH sets the window size (default 320x240;
 * es2gears uses 300x300).
 */
#include <EGL/egl.h>
#include <EGL/eglext.h>
#include <GLES2/gl2.h>
#include <X11/Xlib.h>
#include <X11/Xutil.h>
#include <X11/Xlib-xcb.h>
#include <xcb/xcb.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

#ifndef EGL_PLATFORM_XCB_EXT
#define EGL_PLATFORM_XCB_EXT 0x31DC
#endif

static void EGLAPIENTRY on_debug(EGLenum err, const char *cmd, EGLint type, EGLLabelKHR tl,
                                 EGLLabelKHR ol, const char *msg)
{
    (void)tl;
    (void)ol;
    printf("C05 egl_debug type=0x%x err=0x%x cmd=%s msg=%s\n", type, err, cmd ? cmd : "-", msg ? msg : "-");
}

static GLuint shader(GLenum t, const char *src)
{
    GLuint s = glCreateShader(t);
    GLint ok = 0;
    glShaderSource(s, 1, &src, NULL);
    glCompileShader(s);
    glGetShaderiv(s, GL_COMPILE_STATUS, &ok);
    return ok ? s : 0;
}

int main(int argc, char **argv)
{
    const char *mode = argc > 1 ? argv[1] : "xlib";
    int frames = argc > 2 ? atoi(argv[2]) : 120, i, fail = 0, nonzero = 0;
    const char *hold = getenv("JNR_C05_HOLD_MS");
    const char *wsz = getenv("JNR_C05_WIN");
    unsigned int ww = 320, wh = 240;
    Display *x;
    xcb_connection_t *c;
    Window win;
    xcb_window_t xw;
    EGLDisplay d;
    EGLConfig cfg;
    EGLint n = 0, maj = 0, min = 0, vid = 0;
    EGLSurface s;
    EGLContext ctx;
    PFNEGLDEBUGMESSAGECONTROLKHRPROC dbgctl;
    static const EGLAttrib dbgattr[] = { EGL_DEBUG_MSG_ERROR_KHR, EGL_TRUE, EGL_DEBUG_MSG_WARN_KHR, EGL_TRUE,
                                         EGL_DEBUG_MSG_INFO_KHR, EGL_TRUE, EGL_NONE };
    static const EGLint cattr[] = { EGL_SURFACE_TYPE, EGL_WINDOW_BIT, EGL_RENDERABLE_TYPE, EGL_OPENGL_ES2_BIT,
                                    EGL_RED_SIZE, 8, EGL_GREEN_SIZE, 8, EGL_BLUE_SIZE, 8, EGL_NONE };
    static const EGLint xattr[] = { EGL_CONTEXT_CLIENT_VERSION, 2, EGL_NONE };
    static const GLfloat tri[] = { -0.8f, -0.8f, 0.8f, -0.8f, 0.0f, 0.8f };
    GLuint prog, vs, fs;
    unsigned char px[4] = { 0 }, first[4] = { 0 };
    struct timespec t0, t1;
    double secs;

    setvbuf(stdout, NULL, _IOLBF, 0);
    if (wsz && (sscanf(wsz, "%ux%u", &ww, &wh) != 2 || !ww || !wh || ww > 4096 || wh > 4096)) {
        ww = 320;
        wh = 240;
    }
    printf("C05 mode=%s pid=%d DISPLAY=%s EGL_PLATFORM=%s\n", mode, (int)getpid(),
           getenv("DISPLAY") ? getenv("DISPLAY") : "-", getenv("EGL_PLATFORM") ? getenv("EGL_PLATFORM") : "-");
    printf("C05 client_extensions=%s\n", eglQueryString(EGL_NO_DISPLAY, EGL_EXTENSIONS));
    dbgctl = (PFNEGLDEBUGMESSAGECONTROLKHRPROC)eglGetProcAddress("eglDebugMessageControlKHR");
    if (dbgctl)
        dbgctl(on_debug, dbgattr);

    x = XOpenDisplay(NULL);
    if (!x) {
        printf("C05 x_open=FAIL\n");
        return 2;
    }
    c = XGetXCBConnection(x);
    if (!strcmp(mode, "xcb"))
        d = eglGetPlatformDisplay(EGL_PLATFORM_XCB_EXT, c, NULL);
    else if (!strcmp(mode, "legacy"))
        d = eglGetDisplay((EGLNativeDisplayType)x);
    else
        d = eglGetPlatformDisplay(EGL_PLATFORM_X11_KHR, x, NULL);
    printf("C05 get_display=%s err=0x%x\n", d != EGL_NO_DISPLAY ? "ok" : "FAIL", eglGetError());
    if (d == EGL_NO_DISPLAY)
        return 3;
    if (!eglInitialize(d, &maj, &min)) {
        printf("C05 egl_initialize=FAIL err=0x%x\n", eglGetError());
        return 4;
    }
    printf("C05 egl_initialize=ok version=%d.%d\n", maj, min);
    printf("C05 egl_vendor=%s\n", eglQueryString(d, EGL_VENDOR));
    printf("C05 egl_version=%s\n", eglQueryString(d, EGL_VERSION));
    if (!strstr(eglQueryString(d, EGL_VENDOR), "NVIDIA"))
        fail |= 1;
    if (!eglChooseConfig(d, cattr, &cfg, 1, &n) || n < 1) {
        printf("C05 choose_config=FAIL err=0x%x n=%d\n", eglGetError(), n);
        return 5;
    }
    eglGetConfigAttrib(d, cfg, EGL_NATIVE_VISUAL_ID, &vid);
    printf("C05 choose_config=ok native_visual=0x%x\n", vid);

    {
        XVisualInfo tmpl, *vi;
        XSetWindowAttributes wa;
        int nv = 0;
        tmpl.visualid = vid;
        vi = vid ? XGetVisualInfo(x, VisualIDMask, &tmpl, &nv) : NULL;
        memset(&wa, 0, sizeof(wa));
        wa.colormap = XCreateColormap(x, DefaultRootWindow(x), vi ? vi->visual : DefaultVisual(x, DefaultScreen(x)), AllocNone);
        wa.border_pixel = 0;
        printf("C05 window=%ux%u\n", ww, wh);
        win = XCreateWindow(x, DefaultRootWindow(x), 0, 0, ww, wh, 0, vi ? vi->depth : DefaultDepth(x, DefaultScreen(x)),
                            InputOutput, vi ? vi->visual : DefaultVisual(x, DefaultScreen(x)),
                            CWColormap | CWBorderPixel, &wa);
        XStoreName(x, win, "c05_egl_x11_test");
        XMapWindow(x, win);
        XSync(x, False);
        if (vi)
            XFree(vi);
    }
    xw = (xcb_window_t)win;
    if (!strcmp(mode, "legacy"))
        s = eglCreateWindowSurface(d, cfg, (EGLNativeWindowType)win, NULL);
    else if (!strcmp(mode, "xcb"))
        s = eglCreatePlatformWindowSurface(d, cfg, &xw, NULL);
    else
        s = eglCreatePlatformWindowSurface(d, cfg, &win, NULL);
    if (s == EGL_NO_SURFACE) {
        printf("C05 create_window_surface=FAIL err=0x%x\n", eglGetError());
        return 6;
    }
    printf("C05 create_window_surface=ok\n");
    eglBindAPI(EGL_OPENGL_ES_API);
    ctx = eglCreateContext(d, cfg, EGL_NO_CONTEXT, xattr);
    if (ctx == EGL_NO_CONTEXT || !eglMakeCurrent(d, s, s, ctx)) {
        printf("C05 make_current=FAIL err=0x%x\n", eglGetError());
        return 7;
    }
    printf("C05 gl_vendor=%s\nC05 gl_renderer=%s\nC05 gl_version=%s\n", glGetString(GL_VENDOR),
           glGetString(GL_RENDERER), glGetString(GL_VERSION));
    if (!strstr((const char *)glGetString(GL_VENDOR), "NVIDIA"))
        fail |= 2;

    vs = shader(GL_VERTEX_SHADER, "attribute vec2 p; void main(){gl_Position=vec4(p,0.0,1.0);}");
    fs = shader(GL_FRAGMENT_SHADER, "precision mediump float; void main(){gl_FragColor=vec4(0.0,1.0,0.0,1.0);}");
    prog = glCreateProgram();
    glAttachShader(prog, vs);
    glAttachShader(prog, fs);
    glBindAttribLocation(prog, 0, "p");
    glLinkProgram(prog);
    glUseProgram(prog);
    glVertexAttribPointer(0, 2, GL_FLOAT, GL_FALSE, 0, tri);
    glEnableVertexAttribArray(0);

    clock_gettime(CLOCK_MONOTONIC, &t0);
    for (i = 0; i < frames; i++) {
        EGLint w = 0, h = 0;
        eglQuerySurface(d, s, EGL_WIDTH, &w);
        eglQuerySurface(d, s, EGL_HEIGHT, &h);
        glViewport(0, 0, w, h);
        glClearColor(1.0f, 0.0f, 0.0f, 1.0f);
        glClear(GL_COLOR_BUFFER_BIT);
        glDrawArrays(GL_TRIANGLES, 0, 3);
        glReadPixels(w / 2, h / 2, 1, 1, GL_RGBA, GL_UNSIGNED_BYTE, px);
        if (i == 0)
            memcpy(first, px, 4);
        if (px[0] || px[1] || px[2])
            nonzero++;
        if (!eglSwapBuffers(d, s)) {
            printf("C05 swap=FAIL frame=%d err=0x%x\n", i, eglGetError());
            fail |= 4;
            break;
        }
    }
    clock_gettime(CLOCK_MONOTONIC, &t1);
    secs = (t1.tv_sec - t0.tv_sec) + (t1.tv_nsec - t0.tv_nsec) / 1e9;
    printf("C05 gl_error=0x%x\n", glGetError());
    printf("C05 readback_first=%u,%u,%u,%u readback_nonzero_frames=%d/%d\n", first[0], first[1], first[2], first[3],
           nonzero, frames);
    printf("C05 swaps=%d seconds=%.3f fps=%.1f\n", i, secs, secs > 0 ? i / secs : 0.0);
    if (nonzero != frames || first[1] < 200 || first[0] > 50)
        fail |= 8; /* centre pixel must be the green triangle */
    usleep((hold ? atoi(hold) : 1500) * 1000);
    eglMakeCurrent(d, EGL_NO_SURFACE, EGL_NO_SURFACE, EGL_NO_CONTEXT);
    eglDestroySurface(d, s);
    eglDestroyContext(d, ctx);
    eglTerminate(d);
    XDestroyWindow(x, win);
    XCloseDisplay(x);
    printf("C05 result=%s fail_mask=0x%x\n", fail ? "FAIL" : "PASS", fail);
    return fail ? 1 : 0;
}
