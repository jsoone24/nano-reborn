/* SPDX-License-Identifier: MIT
 * Copyright (c) 2026 Nano Reborn contributors
 *
 * Runs jnr-cursor_gbm.so in the libgbm of this computer, with a stand-in for
 * the normal backend and a stand-in for the display driver: this program has
 * its own ioctl(). The steps for a cursor are those of Mutter 46.2,
 * create_cursor_drm_buffer_gbm() and meta_drm_buffer_gbm_ensure_fb_id(). */
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <drm/drm.h>
#include <drm/drm_fourcc.h>
#include <drm/drm_mode.h>
#include "gbm.h"

/* used by fake_tegra_gbm.c */
int fake_calls, fake_wrong_object, fake_devices, fake_version = 1;

/* the display driver */
static const char *driver = "tegra";
static int universal = 1, buffers, refuse_map, exported;
static uint32_t cursor_formats[2][2] = { { DRM_FORMAT_RGBA8888 }, { DRM_FORMAT_RGBA8888 } };
static int cursor_format_count = 1;
#define PTR(x) ((void *)(uintptr_t)(x))

int ioctl(int fd, unsigned long request, ...)
{
    va_list list;
    void *arg;

    va_start(list, request);
    arg = va_arg(list, void *);
    va_end(list);
    (void)fd;
    switch (request) {
    case DRM_IOCTL_VERSION: {
        struct drm_version *v = arg;
        size_t length = strlen(driver);
        if (v->name && v->name_len) memcpy(v->name, driver, v->name_len < length ? v->name_len : length);
        v->name_len = length; v->date_len = v->desc_len = 0;
        return 0; }
    case DRM_IOCTL_MODE_GETPLANERESOURCES: {
        /* 10, 12: primary; 11, 13: cursor of the two display heads; 14: overlay */
        static const uint32_t all[] = { 10, 11, 12, 13, 14 }, overlay[] = { 14 };
        struct drm_mode_get_plane_res *r = arg;
        uint32_t n = universal ? 5 : 1;
        if (r->count_planes >= n) memcpy(PTR(r->plane_id_ptr), universal ? all : overlay, n * 4);
        r->count_planes = n;
        return 0; }
    case DRM_IOCTL_MODE_OBJ_GETPROPERTIES: {
        struct drm_mode_obj_get_properties *p = arg;
        uint64_t type = p->obj_id == 14 ? 0 : p->obj_id % 2 ? 2 : 1;
        if (p->obj_type != DRM_MODE_OBJECT_PLANE) { errno = EINVAL; return -1; }
        if (p->count_props >= 2) {
            memcpy(PTR(p->props_ptr), (uint32_t[]){ 90, 91 }, 8);
            memcpy(PTR(p->prop_values_ptr), (uint64_t[]){ 2, type }, 16);
        }
        p->count_props = 2;
        return 0; }
    case DRM_IOCTL_MODE_GETPROPERTY: {
        struct drm_mode_get_property *p = arg;
        strcpy(p->name, p->prop_id == 91 ? "type" : "zpos");
        return 0; }
    case DRM_IOCTL_MODE_GETPLANE: {
        struct drm_mode_get_plane *p = arg;
        const uint32_t *formats = cursor_formats[p->plane_id == 13];
        if (p->count_format_types >= (uint32_t)cursor_format_count)
            memcpy(PTR(p->format_type_ptr), formats, cursor_format_count * 4);
        p->count_format_types = cursor_format_count;
        return 0; }
    case DRM_IOCTL_MODE_CREATE_DUMB: {
        struct drm_mode_create_dumb *c = arg;
        c->pitch = (c->width * c->bpp / 8 + 63) & ~63u; c->size = (uint64_t)c->pitch * c->height; c->handle = 500 + ++buffers;
        return 0; }
    case DRM_IOCTL_MODE_MAP_DUMB:
        if (refuse_map) { errno = EACCES; return -1; }
        ((struct drm_mode_map_dumb *)arg)->offset = 0;
        return 0;
    case DRM_IOCTL_MODE_DESTROY_DUMB:
        buffers--;
        return 0;
    case DRM_IOCTL_PRIME_HANDLE_TO_FD:
        exported = ((struct drm_prime_handle *)arg)->handle;
        ((struct drm_prime_handle *)arg)->fd = 2000;
        return 0;
    }
    errno = ENOTTY;
    return -1;
}

static int failures;
#define CHECK(x) do { if (!(x)) { printf("line %d: %s\n", __LINE__, #x); failures++; } } while (0)
#define CURSOR (GBM_BO_USE_CURSOR | GBM_BO_USE_WRITE)

static struct gbm_device *open_device(void)
{
    int fd = open("/dev/zero", O_RDWR | O_CLOEXEC);     /* a character device that mmap() accepts */
    return gbm_create_device(fd);
}
static void close_device(struct gbm_device *gbm)
{
    int fd = gbm_device_get_fd(gbm);
    gbm_device_destroy(gbm);
    close(fd);
    CHECK(fake_devices == 0 && fake_wrong_object == 0 && buffers == 0);
}

static void mutter_cursor(struct gbm_device *gbm, uint32_t size, uint32_t want_format)
{
    static const uint32_t pixels[] = { 0xff102030, 0x80402010, 0x00000000, 0x01010101 };
    struct gbm_bo *bo;
    uint32_t stride, *buffer, *shown;
    void *data;

    CHECK(gbm_device_is_format_supported(gbm, GBM_FORMAT_ARGB8888, CURSOR));
    bo = gbm_bo_create(gbm, size, size, GBM_FORMAT_ARGB8888, CURSOR);
    CHECK(bo);
    if (!bo) return;
    stride = gbm_bo_get_stride(bo);
    CHECK(stride >= size * 4);
    buffer = calloc(size, stride);
    memcpy(buffer, pixels, sizeof(pixels));
    memcpy((char *)buffer + stride * (size - 1), pixels, sizeof(pixels));
    CHECK(gbm_bo_write(bo, buffer, stride * size) == 0);
    CHECK(gbm_bo_write(bo, buffer, stride * size + 4) == -1 && errno == EINVAL);
    CHECK(gbm_bo_get_format(bo) == want_format);
    CHECK(gbm_bo_get_bpp(bo) == 32);
    CHECK(gbm_bo_get_width(bo) == size && gbm_bo_get_height(bo) == size);
    CHECK(gbm_bo_get_handle(bo).u32 > 500 && gbm_bo_get_handle_for_plane(bo, 0).u32 == gbm_bo_get_handle(bo).u32);
    CHECK(gbm_bo_get_handle_for_plane(bo, 1).s32 == -1);
    CHECK(gbm_bo_get_plane_count(bo) == 1 && gbm_bo_get_offset(bo, 0) == 0);
    CHECK(gbm_bo_get_modifier(bo) == DRM_FORMAT_MOD_LINEAR);
    CHECK(gbm_bo_get_fd(bo) == 2000 && (uint32_t)exported == gbm_bo_get_handle(bo).u32);
    CHECK(gbm_bo_get_fd_for_plane(bo, 0) == 2000 && gbm_bo_get_fd_for_plane(bo, 1) == -1);
    shown = gbm_bo_map(bo, 0, size - 1, size, 1, GBM_BO_TRANSFER_READ, &stride, &data);
    CHECK(shown);
    for (int i = 0; shown && i < 4; i++) {
        uint32_t argb = pixels[i];
        /* RGBA8888: R in the top byte, A in the low byte */
        uint32_t rgba = (argb >> 16 & 0xff) << 24 | (argb >> 8 & 0xff) << 16 | (argb & 0xff) << 8 | argb >> 24;
        CHECK(shown[i] == (want_format == DRM_FORMAT_RGBA8888 ? rgba : argb));
    }
    gbm_bo_unmap(bo, data);
    CHECK(!gbm_bo_map(bo, 1, 0, size, 1, 0, &stride, &data) && errno == EINVAL);
    free(buffer);
    gbm_bo_destroy(bo);
}

static void normal_buffer(struct gbm_device *gbm)
{
    struct gbm_bo *bo = gbm_bo_create(gbm, 640, 480, GBM_FORMAT_XRGB8888, GBM_BO_USE_SCANOUT | GBM_BO_USE_RENDERING);
    uint32_t stride;
    void *data;
    int before = fake_calls;

    CHECK(bo);
    CHECK(gbm_bo_get_stride(bo) == 1300 && gbm_bo_get_offset(bo, 1) == 1401 && gbm_bo_get_modifier(bo) == 1500);
    CHECK(gbm_bo_get_fd(bo) == 1001 && gbm_bo_get_fd_for_plane(bo, 2) == 1202 && gbm_bo_get_plane_count(bo) == 3);
    CHECK(gbm_bo_get_handle_for_plane(bo, 1).u32 == 1101 && gbm_bo_write(bo, "", 0) == 5);
    CHECK(gbm_bo_map(bo, 0, 0, 1, 1, 0, &stride, &data) == bo && stride == 77);
    gbm_bo_unmap(bo, data);
    gbm_bo_destroy(bo);
    CHECK(fake_calls == before + 11);
}

int main(void)
{
    struct gbm_device *gbm;
    struct gbm_bo *bo;

    /* Tegra210: the cursor plane takes RGBA8888 only */
    gbm = open_device();
    if (!gbm) { puts("no device"); return 2; }
    CHECK(!strcmp(gbm_device_get_backend_name(gbm), "nvidia"));   /* egl-gbm looks for this name */
    CHECK(*(void **)gbm == (void *)gbm_create_device);            /* EGL finds the platform by this */
    mutter_cursor(gbm, 64, DRM_FORMAT_RGBA8888);
    if (failures) return 1;
    mutter_cursor(gbm, 256, DRM_FORMAT_RGBA8888);
    mutter_cursor(gbm, 32, DRM_FORMAT_RGBA8888);
    normal_buffer(gbm);
    CHECK(!gbm_bo_import(gbm, GBM_BO_IMPORT_WL_BUFFER, &gbm, GBM_BO_USE_CURSOR) && errno == ENOTSUP);
    bo = gbm_bo_import(gbm, GBM_BO_IMPORT_WL_BUFFER, &gbm, GBM_BO_USE_SCANOUT);
    CHECK(bo);
    gbm_bo_destroy(bo);
    /* several at once, destroyed in another order; one is left to the device */
    struct gbm_bo *many[4];
    for (int i = 0; i < 4; i++) many[i] = gbm_bo_create(gbm, 64, 64, GBM_FORMAT_ARGB8888, CURSOR);
    CHECK(buffers == 4);
    gbm_bo_destroy(many[1]); gbm_bo_destroy(many[3]); gbm_bo_destroy(many[0]);
    CHECK(buffers == 1);
    refuse_map = 1;
    CHECK(!gbm_bo_create(gbm, 64, 64, GBM_FORMAT_ARGB8888, CURSOR) && errno == EACCES && buffers == 1);
    refuse_map = 0;
    close_device(gbm);

    /* a plane that takes what Mutter writes: no conversion */
    cursor_formats[0][1] = cursor_formats[1][1] = DRM_FORMAT_ARGB8888;
    cursor_format_count = 2;
    gbm = open_device();
    mutter_cursor(gbm, 64, DRM_FORMAT_ARGB8888);
    bo = gbm_bo_import(gbm, GBM_BO_IMPORT_WL_BUFFER, &gbm, GBM_BO_USE_CURSOR);
    CHECK(bo);
    gbm_bo_destroy(bo);
    close_device(gbm);

    /* the heads take different formats: nothing suits both, so the normal backend answers */
    cursor_format_count = 1;
    cursor_formats[1][0] = DRM_FORMAT_ARGB8888;
    gbm = open_device();
    CHECK(!gbm_device_is_format_supported(gbm, GBM_FORMAT_ARGB8888, CURSOR));
    CHECK(!gbm_bo_create(gbm, 64, 64, GBM_FORMAT_ARGB8888, CURSOR));
    close_device(gbm);
    cursor_formats[1][0] = DRM_FORMAT_RGBA8888;

    /* cursor planes are not listed yet, later they are */
    universal = 0;
    gbm = open_device();
    CHECK(!gbm_device_is_format_supported(gbm, GBM_FORMAT_ARGB8888, CURSOR));
    universal = 1;
    mutter_cursor(gbm, 64, DRM_FORMAT_RGBA8888);
    close_device(gbm);

    /* an older normal backend */
    fake_version = 0;
    gbm = open_device();
    CHECK(gbm);
    if (gbm) { mutter_cursor(gbm, 64, DRM_FORMAT_RGBA8888); close_device(gbm); }
    fake_version = 1;

    /* another driver: this backend steps aside (libgbm finds no backend with that name here) */
    static const char *others[] = { "tegr", "tegrax", "nouveau" };
    for (int i = 0; i < 3; i++) {
        driver = others[i];
        gbm = open_device();
        CHECK(!gbm);
        if (gbm) close_device(gbm);
    }
    CHECK(fake_devices == 0);
    printf(failures ? "%d checks failed\n" : "all checks passed\n", failures);
    return failures != 0;
}
