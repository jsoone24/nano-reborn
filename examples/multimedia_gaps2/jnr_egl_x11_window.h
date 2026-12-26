/*
 * jnr-egl-x11: native window handle resolution (header-only, host-testable).
 *
 * EGL 1.5 gives the X11 window two encodings: eglCreateWindowSurface takes the
 * Window (an XID) by value, eglCreatePlatformWindowSurface takes a pointer to
 * it. NVIDIA's egl-x11 has one hook for each call and passes on which one it
 * was (create_platform in src/base/platform-base.c). Here one resolver serves
 * both hooks and accepts both encodings, so a wrong one is never dereferenced.
 *
 * Rule: a non-zero value that fits an X resource ID (the X protocol keeps the
 * top three bits of an XID clear) and names an existing drawable is the XID.
 * Otherwise a value at or above Linux's default mmap_min_addr is read as a
 * pointer to the handle, and the handle it holds must name a drawable. Any
 * other value is rejected (EGL_BAD_NATIVE_WINDOW), never dereferenced.
 * A pointer below 0x20000000 that happens to equal a live XID of the same
 * connection would be taken as the XID (only possible for non-PIE data).
 */
#ifndef JNR_EGL_X11_WINDOW_H
#define JNR_EGL_X11_WINDOW_H
#include <stdint.h>

#define JNR_XID_MAX 0x1fffffffu
#define JNR_MIN_PTR 0x10000u

typedef int (*jnr_valid_window_fn)(void *ctx, uint32_t xid);

/* handle_is_ulong: 1 when a pointed-to handle is an Xlib Window (unsigned long),
 * 0 when it is an xcb_window_t (uint32_t). Returns 1 on success with *out set and
 * *how = "xid" or "pointer"; 0 when the value names no drawable. */
static inline int jnr_resolve_window(uintptr_t v, int handle_is_ulong, jnr_valid_window_fn valid, void *ctx,
                                     uint32_t *out, const char **how)
{
    uintptr_t w;

    if (v && v <= JNR_XID_MAX && valid(ctx, (uint32_t)v)) {
        *out = (uint32_t)v;
        *how = "xid";
        return 1;
    }
    if (v < JNR_MIN_PTR)
        return 0;
    w = handle_is_ulong ? (uintptr_t) * (const unsigned long *)v : (uintptr_t) * (const uint32_t *)v;
    if (w && w <= JNR_XID_MAX && valid(ctx, (uint32_t)w)) {
        *out = (uint32_t)w;
        *how = "pointer";
        return 1;
    }
    return 0;
}
#endif
