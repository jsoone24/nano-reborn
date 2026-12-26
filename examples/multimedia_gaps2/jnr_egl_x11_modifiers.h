/*
 * jnr-egl-x11 consumer modifier selection, header-only so that a test on a PC
 * can exercise it without the NVIDIA driver.
 *
 * The X server's modifier list alone is not enough: on the Nano Xwayland answered a LINEAR DRI3
 * PixmapFromBuffers with BadAlloc.
 *
 * The selection keeps a modifier only when
 *   - EGL does not report it external_only: EGL_EXT_image_dma_buf_import_modifiers allows such an
 *     image only as GL_TEXTURE_EXTERNAL_OES, not as a 2D texture,
 *   - it is not LINEAR or INVALID,
 *   - it is not an NVIDIA compressed layout,
 *   - the X server lists it for the window or screen (DRI3 1.2 GetSupportedModifiers).
 * Order follows the EGL list. Empty result: the caller lets the driver choose (block-linear).
 */
#ifndef JNR_EGL_X11_MODIFIERS_H
#define JNR_EGL_X11_MODIFIERS_H
#include <stdint.h>

#define JNR_MOD_LINEAR 0ULL
#define JNR_MOD_INVALID 0x00ffffffffffffffULL
#define JNR_MOD_VENDOR_NVIDIA 0x03ULL

/* NVIDIA 16Bx2 block-linear: bits 23..25 = compression type (drm_fourcc.h, DRM_FORMAT_MOD_NVIDIA_BLOCK_LINEAR_2D) */
static inline int jnr_mod_nv_compressed(uint64_t m)
{
    return (m >> 56) == JNR_MOD_VENDOR_NVIDIA && (m & 0x10) && ((m >> 23) & 7) != 0;
}

static inline int jnr_mod_in(uint64_t m, const uint64_t *l, int n)
{
    int i;
    for (i = 0; l && i < n; i++)
        if (l[i] == m)
            return 1;
    return 0;
}

static inline int jnr_select_modifiers(const uint64_t *egl_mods, const unsigned *external_only, int negl,
                                       const uint64_t *win_mods, int nwin, const uint64_t *scr_mods, int nscr,
                                       uint64_t *out, int max)
{
    int i, n = 0;
    for (i = 0; i < negl && n < max; i++) {
        uint64_t m = egl_mods[i];
        if (external_only && external_only[i])
            continue;
        if (m == JNR_MOD_LINEAR || m == JNR_MOD_INVALID || jnr_mod_nv_compressed(m))
            continue;
        if (!jnr_mod_in(m, win_mods, nwin) && !jnr_mod_in(m, scr_mods, nscr))
            continue;
        if (jnr_mod_in(m, out, n))
            continue;
        out[n++] = m;
    }
    return n;
}
#endif
