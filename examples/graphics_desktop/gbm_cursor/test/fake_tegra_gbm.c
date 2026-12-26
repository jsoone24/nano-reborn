/* SPDX-License-Identifier: MIT
 * Copyright (c) 2026 Nano Reborn contributors
 *
 * Test stand-in for the normal GBM backend. Its cursor support fails, as in a
 * driver that has no CPU-writable buffer. It counts the calls that reach it and
 * refuses a buffer object that it did not make. */
#include <errno.h>
#include <stdlib.h>
#include "gbm_backend_abi.h"

struct fake_device { struct gbm_device base; int secret; };
struct fake_bo { struct gbm_bo base; int secret; };
extern int fake_calls, fake_wrong_object, fake_devices, fake_version;

static void check(struct gbm_bo *bo)
{
    fake_calls++;
    if (((struct fake_bo *)bo)->secret != 4711)
        fake_wrong_object++;
}
static void destroy(struct gbm_device *gbm)
{
    /* the device must come back the way it was made */
    if (((struct fake_device *)gbm)->secret != 815 || gbm->v0.destroy != destroy)
        fake_wrong_object++;
    fake_devices--;
    free(gbm);
}
static int is_format_supported(struct gbm_device *g, uint32_t f, uint32_t u)
{ (void)g; (void)f; fake_calls++; return !(u & GBM_BO_USE_WRITE); }
static int plane_count(struct gbm_device *g, uint32_t f, uint64_t m)
{ (void)g; (void)f; (void)m; return 1; }
static struct gbm_bo *bo_create(struct gbm_device *g, uint32_t w, uint32_t h, uint32_t f, uint32_t u,
                                const uint64_t *m, const unsigned int c)
{
    struct fake_bo *bo;
    (void)m; (void)c;
    fake_calls++;
    if (u & GBM_BO_USE_WRITE) { errno = EINVAL; return NULL; }
    bo = calloc(1, sizeof(*bo));
    bo->secret = 4711;
    bo->base.gbm = g; bo->base.v0.width = w; bo->base.v0.height = h; bo->base.v0.format = f;
    return &bo->base;
}
static struct gbm_bo *bo_import(struct gbm_device *g, uint32_t t, void *b, uint32_t u)
{ (void)t; (void)b; (void)u; return bo_create(g, 1, 1, GBM_FORMAT_ARGB8888, 0, NULL, 0); }
static void *bo_map(struct gbm_bo *bo, uint32_t x, uint32_t y, uint32_t w, uint32_t h, uint32_t f, uint32_t *s, void **d)
{ (void)x; (void)y; (void)w; (void)h; (void)f; check(bo); *s = 77; *d = bo; return bo; }
static void bo_unmap(struct gbm_bo *bo, void *d) { (void)d; check(bo); }
static int bo_write(struct gbm_bo *bo, const void *b, size_t n) { (void)b; (void)n; check(bo); return 5; }
static int bo_get_fd(struct gbm_bo *bo) { check(bo); return 1001; }
static int bo_get_planes(struct gbm_bo *bo) { check(bo); return 3; }
static union gbm_bo_handle bo_get_handle(struct gbm_bo *bo, int p)
{ union gbm_bo_handle h = { .u32 = 1100 + p }; check(bo); return h; }
static int bo_get_plane_fd(struct gbm_bo *bo, int p) { check(bo); return 1200 + p; }
static uint32_t bo_get_stride(struct gbm_bo *bo, int p) { check(bo); return 1300 + p; }
static uint32_t bo_get_offset(struct gbm_bo *bo, int p) { check(bo); return 1400 + p; }
static uint64_t bo_get_modifier(struct gbm_bo *bo) { check(bo); return 1500; }
static void bo_destroy(struct gbm_bo *bo) { check(bo); free(bo); }

static struct gbm_device *create_device(int fd, uint32_t version)
{
    struct fake_device *d = calloc(1, sizeof(*d));
    d->secret = 815;
    d->base.v0 = (struct gbm_device_v0){
        .backend_version = version, .fd = fd, .name = "nvidia", .destroy = destroy,
        .is_format_supported = is_format_supported, .get_format_modifier_plane_count = plane_count,
        .bo_create = bo_create, .bo_import = bo_import, .bo_map = bo_map, .bo_unmap = bo_unmap, .bo_write = bo_write,
        .bo_get_fd = bo_get_fd, .bo_get_planes = bo_get_planes, .bo_get_handle = bo_get_handle,
        .bo_get_plane_fd = bo_get_plane_fd, .bo_get_stride = bo_get_stride, .bo_get_offset = bo_get_offset,
        .bo_get_modifier = bo_get_modifier, .bo_destroy = bo_destroy };
    fake_devices++;
    return &d->base;
}
static struct gbm_backend backend = { .v0 = { .backend_name = "fake", .create_device = create_device } };
__attribute__((visibility("default"))) const struct gbm_backend *gbmint_get_backend(const struct gbm_core *core)
{ (void)core; backend.v0.backend_version = fake_version; return &backend; }
