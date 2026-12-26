/* Test, run on the build computer, of egl-gbm eGbmChooseConfigHook's attribute-list allocation (SPDX-License-Identifier: MIT).
 * Links the real gbm-display.c/gbm-handle.c/gbm-mutex.c/gbm-utils.c with AddressSanitizer and a stub driver
 * ChooseConfig, then calls the hook with the four attribute shapes (with/without EGL_SURFACE_TYPE,
 * with/without EGL_NATIVE_VISUAL_ID). egl-gbm 1.1.0 overflows newAttribs by 2 EGLints when EGL_SURFACE_TYPE is
 * absent; the patched source must pass every case. Driver, GBM and DRM are not exercised (not called). */
#include "gbm-display.h"
#include "gbm-handle.h"
#include <stdio.h>
#include <string.h>

static EGLint seen[64];
static int seen_n;

static EGLBoolean stub_choose(EGLDisplay d, const EGLint *a, EGLConfig *c, EGLint sz, EGLint *n)
{
    (void)d; (void)c; (void)sz;
    for (seen_n = 0; a[seen_n] != EGL_NONE; seen_n++)
        seen[seen_n] = a[seen_n];
    *n = 0;
    return EGL_TRUE;
}

static void noop_free(GbmObject *o) { (void)o; }

static void stub_set_error(EGLint e, EGLint t, const char *m)
{
    printf("setError 0x%x %s\n", e, m ? m : "");
    (void)t;
}

static int run(const char *name, const EGLint *attribs, int want_surface_stream)
{
    static GbmPlatformData data;
    static GbmDisplay disp;
    EGLConfig cfg;
    EGLint n = 0; /* the hook reads *numConfig on the native-visual path */
    int i, has_stream = 0, has_nvid = 0;
    memset(&disp, 0, sizeof(disp));
    data.egl.ChooseConfig = stub_choose;
    data.driver.setError = stub_set_error;
    disp.base.free = noop_free;
    disp.base.dpy = &disp;
    disp.base.type = EGL_OBJECT_DISPLAY_KHR;
    disp.base.refCount = 1;
    disp.data = &data;
    if (eGbmAddObject(&disp.base) != &disp.base) {
        printf("CASE %s result=FAIL add_object\n", name);
        return 1;
    }
    eGbmChooseConfigHook((EGLDisplay)&disp, attribs, &cfg, 1, &n);
    for (i = 0; i < seen_n; i += 2) {
        if (seen[i] == EGL_SURFACE_TYPE && (seen[i + 1] & EGL_STREAM_BIT_KHR) && !(seen[i + 1] & EGL_WINDOW_BIT))
            has_stream = 1;
        if (seen[i] == EGL_NATIVE_VISUAL_ID)
            has_nvid = 1;
    }
    eGbmDestroyHandle((GbmHandle)&disp);
    i = (has_stream == want_surface_stream) && !has_nvid;
    printf("CASE %s forwarded=%d result=%s\n", name, seen_n, i ? "PASS" : "FAIL");
    return !i;
}

int main(void)
{
    const EGLint plain[] = {EGL_RED_SIZE, 8, EGL_GREEN_SIZE, 8, EGL_NONE};
    const EGLint surf[] = {EGL_SURFACE_TYPE, EGL_WINDOW_BIT, EGL_RED_SIZE, 8, EGL_NONE};
    const EGLint nvid[] = {EGL_RED_SIZE, 8, EGL_NATIVE_VISUAL_ID, 0x34325258, EGL_NONE};
    const EGLint both[] = {EGL_SURFACE_TYPE, EGL_WINDOW_BIT, EGL_NATIVE_VISUAL_ID, 0x34325258, EGL_NONE};
    const EGLint empty[] = {EGL_NONE};
    int f = 0;
    f |= run("empty", empty, 1);
    f |= run("no_surface_type", plain, 1);
    f |= run("surface_type", surf, 1);
    f |= run("native_visual_only", nvid, 1);
    f |= run("surface_type_and_native_visual", both, 1);
    printf("RESULT %s\n", f ? "FAIL" : "PASS");
    return f;
}
