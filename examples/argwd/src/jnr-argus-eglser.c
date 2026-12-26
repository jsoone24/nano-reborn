/* SPDX-License-Identifier: MIT
 * Copyright (c) 2026 Nano Reborn contributors
 *
 * jnr-argus-eglser: loader --preload library for nvargus-daemon only. The EGL calls that set up or take down displays,
 * contexts, surfaces and streams run one at a time in the process.
 *
 * Why: when two camera programs start at the same moment, the camera service prepares EGL for both of them in two threads.
 * EGL 1.5, section 2.6, demands that an implementation is thread-safe. This library helps where one is not.
 *
 * How: it has the EGL functions of the lists below, with the prototypes of the Khronos headers EGL/egl.h and EGL/eglext.h.
 * Each one takes one lock of the process, calls the function of the same name in the next library and gives the lock back.
 * eglGetProcAddress gives the locked version of the same functions. All other EGL functions are untouched, above all those
 * that wait for a frame or a fence and those that run for every frame.
 *
 * No deadlock: the lock is recursive, and a thread waits at most LOCK_MS for it, then it calls without the lock.
 * It writes no log, and it reads and changes nothing of another library. A program that asks one EGL library for its
 * functions by dlopen(3) and dlsym(3) does not come through here.
 * JNR_ARGUS_EGLSER=0 in the environment turns the lock off.
 */
#define _GNU_SOURCE
#define EGL_EGLEXT_PROTOTYPES 1
#include <EGL/egl.h>
#include <EGL/eglext.h>
#include <dlfcn.h>
#include <pthread.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#ifndef LOCK_MS
#define LOCK_MS 2000
#endif

#define PUBLIC __attribute__((visibility("default")))
typedef __eglMustCastToProperFunctionPointerType proc_t;
typedef proc_t (EGLAPIENTRYP getproc_t)(const char *);

static pthread_mutex_t lock;
static int on = 1;

__attribute__((constructor)) static void init(void)
{
    pthread_mutexattr_t a;
    const char *e = getenv("JNR_ARGUS_EGLSER");

    on = !(e && strcmp(e, "0") == 0);
    pthread_mutexattr_init(&a);
    pthread_mutexattr_settype(&a, PTHREAD_MUTEX_RECURSIVE);
    pthread_mutex_init(&lock, &a);
    pthread_mutexattr_destroy(&a);
}

static int take(void)
{
    struct timespec t;

    if (!on)
        return 0;
    clock_gettime(CLOCK_MONOTONIC, &t);
    t.tv_sec += LOCK_MS / 1000;
    t.tv_nsec += LOCK_MS % 1000 * 1000000L;
    if (t.tv_nsec >= 1000000000L) {
        t.tv_sec++;
        t.tv_nsec -= 1000000000L;
    }
    return pthread_mutex_clocklock(&lock, CLOCK_MONOTONIC, &t) == 0;
}

static void give(int taken)
{
    if (taken)
        pthread_mutex_unlock(&lock);
}

/* the symbol in the next library, or in libEGL.so.1 when a library that was opened with RTLD_LOCAL brought it */
static void *real_symbol(const char *name)
{
    void *p = dlsym(RTLD_NEXT, name), *h;

    if (!p && (h = dlopen("libEGL.so.1", RTLD_LAZY)) != NULL)
        p = dlsym(h, name);
    return p;
}

/* an extension function may exist only behind eglGetProcAddress */
static proc_t next(const char *name)
{
    proc_t f;
    getproc_t g;

    *(void **)&f = real_symbol(name);
    if (f)
        return f;
    *(void **)&g = real_symbol("eglGetProcAddress");
    return g ? g(name) : NULL;
}

/* X(return type, value without an implementation, name, (parameters), (arguments)) */
#define CORE(X) \
    X(EGLDisplay, EGL_NO_DISPLAY, eglGetDisplay, (EGLNativeDisplayType d), (d)) \
    X(EGLDisplay, EGL_NO_DISPLAY, eglGetPlatformDisplay, (EGLenum p, void *d, const EGLAttrib *a), (p, d, a)) \
    X(EGLBoolean, EGL_FALSE, eglInitialize, (EGLDisplay d, EGLint *major, EGLint *minor), (d, major, minor)) \
    X(EGLBoolean, EGL_FALSE, eglTerminate, (EGLDisplay d), (d)) \
    X(EGLBoolean, EGL_FALSE, eglReleaseThread, (void), ()) \
    X(EGLBoolean, EGL_FALSE, eglChooseConfig, (EGLDisplay d, const EGLint *a, EGLConfig *c, EGLint n, EGLint *num), (d, a, c, n, num)) \
    X(EGLContext, EGL_NO_CONTEXT, eglCreateContext, (EGLDisplay d, EGLConfig c, EGLContext s, const EGLint *a), (d, c, s, a)) \
    X(EGLBoolean, EGL_FALSE, eglDestroyContext, (EGLDisplay d, EGLContext c), (d, c)) \
    X(EGLBoolean, EGL_FALSE, eglMakeCurrent, (EGLDisplay d, EGLSurface w, EGLSurface r, EGLContext c), (d, w, r, c)) \
    X(EGLSurface, EGL_NO_SURFACE, eglCreatePbufferSurface, (EGLDisplay d, EGLConfig c, const EGLint *a), (d, c, a)) \
    X(EGLBoolean, EGL_FALSE, eglDestroySurface, (EGLDisplay d, EGLSurface s), (d, s))
#define EXT(X) \
    X(EGLDisplay, EGL_NO_DISPLAY, eglGetPlatformDisplayEXT, (EGLenum p, void *d, const EGLint *a), (p, d, a)) \
    X(EGLBoolean, EGL_FALSE, eglQueryDevicesEXT, (EGLint max, EGLDeviceEXT *v, EGLint *n), (max, v, n)) \
    X(EGLStreamKHR, EGL_NO_STREAM_KHR, eglCreateStreamKHR, (EGLDisplay d, const EGLint *a), (d, a)) \
    X(EGLBoolean, EGL_FALSE, eglDestroyStreamKHR, (EGLDisplay d, EGLStreamKHR s), (d, s)) \
    X(EGLNativeFileDescriptorKHR, EGL_NO_FILE_DESCRIPTOR_KHR, eglGetStreamFileDescriptorKHR, (EGLDisplay d, EGLStreamKHR s), (d, s)) \
    X(EGLStreamKHR, EGL_NO_STREAM_KHR, eglCreateStreamFromFileDescriptorKHR, (EGLDisplay d, EGLNativeFileDescriptorKHR f), (d, f)) \
    X(EGLSurface, EGL_NO_SURFACE, eglCreateStreamProducerSurfaceKHR, (EGLDisplay d, EGLConfig c, EGLStreamKHR s, const EGLint *a), (d, c, s, a))

#define DEFINE(type, none, name, params, args) \
    PUBLIC type EGLAPIENTRY name params \
    { \
        static proc_t real; \
        proc_t next_fn = __atomic_load_n(&real, __ATOMIC_ACQUIRE); \
        type result; \
        int taken; \
        if (!next_fn) { \
            next_fn = next(#name); \
            if (!next_fn) \
                return none; \
            __atomic_store_n(&real, next_fn, __ATOMIC_RELEASE); \
        } \
        taken = take(); \
        result = ((type (EGLAPIENTRYP) params)next_fn) args; \
        give(taken); \
        return result; \
    }
CORE(DEFINE)
EXT(DEFINE)

#define ROW(type, none, name, params, args) { #name, (proc_t)name },
static const struct {
    const char *name;
    proc_t f;
} locked[] = { CORE(ROW) EXT(ROW) };

PUBLIC proc_t EGLAPIENTRY eglGetProcAddress(const char *name)
{
    static getproc_t real;
    getproc_t g = __atomic_load_n(&real, __ATOMIC_ACQUIRE);
    proc_t f;

    if (!g) {
        *(void **)&g = real_symbol("eglGetProcAddress");
        if (!g)
            return NULL;
        __atomic_store_n(&real, g, __ATOMIC_RELEASE);
    }
    f = g(name);
    /* only a function that the implementation has: a program may test for NULL */
    for (size_t i = 0; f && name && i < sizeof locked / sizeof locked[0]; i++)
        if (strcmp(name, locked[i].name) == 0)
            return locked[i].f;
    return f;
}
