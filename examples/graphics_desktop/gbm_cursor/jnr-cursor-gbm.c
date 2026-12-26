/* SPDX-License-Identifier: MIT
 * Copyright (c) 2026 Nano Reborn contributors
 *
 * A GBM backend that adds one thing to the NVIDIA backend for tegra-drm: a
 * cursor buffer that the CPU can write.
 *
 * Mutter makes its mouse cursor with gbm_bo_create(GBM_BO_USE_CURSOR |
 * GBM_BO_USE_WRITE) and gbm_bo_write(). When that fails, or when the display
 * driver does not take the pixel format, Mutter draws the pointer with OpenGL
 * and every movement of the pointer costs a new frame. The cursor plane of
 * Tegra210 takes only RGBA8888; Mutter always writes ARGB8888.
 *
 * This backend loads the normal backend (tegra_gbm.so in the same directory)
 * and passes everything on to it, except cursor buffers. Those are "dumb"
 * buffers of the display driver (drm-memory(7)), and gbm_bo_write() puts the
 * four bytes of each pixel in the order that the plane takes.
 *
 * libgbm uses this file when GBM_BACKEND=jnr-cursor is set. If the backend
 * cannot work it makes no device, and libgbm goes on with the normal backend.
 * Interfaces: gbm_backend_abi.h of Mesa and the kernel's <drm/drm.h>.
 * JNR_CURSOR_DEBUG=1 prints what the backend does.
 */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <pthread.h>
#include <stdarg.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mman.h>

#include <drm/drm.h>
#include <drm/drm_fourcc.h>
#include <drm/drm_mode.h>

#include "gbm_backend_abi.h"

#define EXPORT __attribute__((visibility("default")))
#define NORMAL_BACKEND "tegra_gbm.so"
#define DRIVER "tegra"
#define CURSOR_USE (GBM_BO_USE_CURSOR | GBM_BO_USE_WRITE)
/* Far more than any display controller has; bounds what the kernel reports. */
#define MANY 256

struct cursor {
    struct gbm_bo bo;           /* first: libgbm and the caller see this */
    struct cursor *next;
    uint32_t handle;
    uint64_t size;
    void *map;
};

/* What this backend knows about one device of the normal backend. */
struct device {
    struct device *next;
    struct gbm_device *gbm;
    int fd;                             /* the caller's, open while gbm lives */
    struct gbm_device_v0 normal;        /* as the normal backend made it */
    bool asked;                         /* the planes were looked at */
    uint32_t format;                    /* for cursor buffers; 0: leave alone */
    struct cursor *cursors;
};

static pthread_mutex_t lock = PTHREAD_MUTEX_INITIALIZER;
static struct device *devices;
static void *normal_library;
static const struct gbm_backend *normal_backend;
static struct gbm_backend own_backend;

static void debug(const char *format, ...)
{
    const char *wanted = getenv("JNR_CURSOR_DEBUG");
    va_list arguments;

    if (!wanted || strcmp(wanted, "1") != 0)
        return;
    fputs("jnr-cursor: ", stderr);
    va_start(arguments, format);
    vfprintf(stderr, format, arguments);
    va_end(arguments);
    fputc('\n', stderr);
}

static int ask(int fd, unsigned long request, void *argument)
{
    int result;

    do
        result = ioctl(fd, request, argument);
    while (result == -1 && (errno == EINTR || errno == EAGAIN));
    return result;
}

/* --- what the cursor planes take ---------------------------------------- */

static bool plane_is_cursor(int fd, uint32_t plane)
{
    uint32_t ids[MANY];
    uint64_t values[MANY];
    struct drm_mode_obj_get_properties list = {
        .props_ptr = (uintptr_t)ids, .prop_values_ptr = (uintptr_t)values,
        .count_props = MANY, .obj_id = plane,
        .obj_type = DRM_MODE_OBJECT_PLANE };

    /* The kernel fills nothing in when there are more than fit. */
    if (ask(fd, DRM_IOCTL_MODE_OBJ_GETPROPERTIES, &list) || list.count_props > MANY)
        return false;
    for (uint32_t i = 0; i < list.count_props; i++) {
        struct drm_mode_get_property property = { .prop_id = ids[i] };

        if (ask(fd, DRM_IOCTL_MODE_GETPROPERTY, &property) == 0 &&
            strncmp(property.name, "type", sizeof(property.name)) == 0)
            return values[i] == 2;      /* DRM_PLANE_TYPE_CURSOR */
    }
    return false;
}

/*
 * The format for cursor buffers: ARGB8888 if every cursor plane takes it, else
 * RGBA8888 if every one takes that, else 0. The kernel lists cursor planes only
 * for a file that has asked for universal planes. Mutter asks for them when it
 * opens the device; this backend does not change the state of a file it does
 * not own.
 */
static uint32_t cursor_format(int fd)
{
    uint32_t planes[MANY];
    struct drm_mode_get_plane_res list = {
        .plane_id_ptr = (uintptr_t)planes, .count_planes = MANY };
    bool found = false, argb = true, rgba = true;

    if (ask(fd, DRM_IOCTL_MODE_GETPLANERESOURCES, &list) || list.count_planes > MANY)
        return 0;
    for (uint32_t i = 0; i < list.count_planes; i++) {
        uint32_t formats[MANY];
        struct drm_mode_get_plane plane = {
            .plane_id = planes[i], .count_format_types = MANY,
            .format_type_ptr = (uintptr_t)formats };
        bool has_argb = false, has_rgba = false;

        if (!plane_is_cursor(fd, planes[i]))
            continue;
        if (ask(fd, DRM_IOCTL_MODE_GETPLANE, &plane) || plane.count_format_types > MANY)
            return 0;
        for (uint32_t k = 0; k < plane.count_format_types; k++) {
            has_argb |= formats[k] == DRM_FORMAT_ARGB8888;
            has_rgba |= formats[k] == DRM_FORMAT_RGBA8888;
        }
        found = true;
        argb &= has_argb;
        rgba &= has_rgba;
    }
    if (!found)
        return 0;
    return argb ? DRM_FORMAT_ARGB8888 : rgba ? DRM_FORMAT_RGBA8888 : 0;
}

/* --- finding our own objects --------------------------------------------- */

/* Call with the lock held. NULL cannot happen while a device is in use. */
static struct device *find_device(const struct gbm_device *gbm)
{
    struct device *device = devices;

    while (device && device->gbm != gbm)
        device = device->next;
    return device;
}

static struct device *device_of(const struct gbm_device *gbm)
{
    struct device *device;

    pthread_mutex_lock(&lock);
    device = find_device(gbm);
    pthread_mutex_unlock(&lock);
    return device;
}

/* Our cursor for a buffer object, or NULL when the normal backend made it. */
static struct cursor *cursor_of(const struct gbm_bo *bo)
{
    struct device *device;
    struct cursor *cursor = NULL;

    pthread_mutex_lock(&lock);
    device = find_device(bo->gbm);
    if (device)
        cursor = device->cursors;
    while (cursor && &cursor->bo != bo)
        cursor = cursor->next;
    pthread_mutex_unlock(&lock);
    return cursor;
}

static uint32_t format_for(struct device *device)
{
    uint32_t format;

    pthread_mutex_lock(&lock);
    if (!device->asked) {
        /* An empty list may only mean that it is too early: ask again. */
        device->format = cursor_format(device->fd);
        device->asked = device->format != 0;
        debug("cursor planes take %s",
              device->format == DRM_FORMAT_ARGB8888 ? "ARGB8888" :
              device->format == DRM_FORMAT_RGBA8888 ? "RGBA8888" :
              "neither ARGB8888 nor RGBA8888, or are not listed");
    }
    format = device->format;
    pthread_mutex_unlock(&lock);
    return format;
}

static bool is_cursor_request(uint32_t format, uint32_t usage)
{
    return usage == CURSOR_USE && (format == GBM_FORMAT_ARGB8888 ||
                                   format == GBM_BO_FORMAT_ARGB8888);
}

/* --- cursor buffers ------------------------------------------------------- */

static void free_cursor(int fd, struct cursor *cursor)
{
    struct drm_mode_destroy_dumb destroy = { .handle = cursor->handle };

    if (cursor->map)
        munmap(cursor->map, cursor->size);
    ask(fd, DRM_IOCTL_MODE_DESTROY_DUMB, &destroy);
    free(cursor);
}

static struct gbm_bo *new_cursor(struct device *device, uint32_t width,
                                 uint32_t height, uint32_t format)
{
    struct drm_mode_create_dumb create = {
        .width = width, .height = height, .bpp = 32 };
    struct drm_mode_map_dumb map = { 0 };
    struct cursor *cursor = calloc(1, sizeof(*cursor));
    int fd = device->fd, saved;

    if (!cursor)
        return NULL;
    if (ask(fd, DRM_IOCTL_MODE_CREATE_DUMB, &create)) {
        saved = errno;
        free(cursor);
        errno = saved;
        return NULL;
    }
    cursor->handle = create.handle;
    cursor->size = create.size;
    map.handle = create.handle;
    if (ask(fd, DRM_IOCTL_MODE_MAP_DUMB, &map) == 0) {
        void *address = mmap(NULL, create.size, PROT_READ | PROT_WRITE,
                             MAP_SHARED, fd, (off_t)map.offset);
        if (address != MAP_FAILED)
            cursor->map = address;
    }
    if (!cursor->map) {
        saved = errno;
        free_cursor(fd, cursor);
        errno = saved;
        return NULL;
    }
    cursor->bo.gbm = device->gbm;
    cursor->bo.v0.width = width;
    cursor->bo.v0.height = height;
    cursor->bo.v0.stride = create.pitch;
    cursor->bo.v0.format = format;
    cursor->bo.v0.handle.u32 = create.handle;

    pthread_mutex_lock(&lock);
    cursor->next = device->cursors;
    device->cursors = cursor;
    pthread_mutex_unlock(&lock);
    debug("cursor buffer %ux%u, %u bytes a line, %s", width, height,
          create.pitch, format == DRM_FORMAT_RGBA8888 ? "RGBA8888" : "ARGB8888");
    return &cursor->bo;
}

/* --- functions that libgbm calls ------------------------------------------ */

static int is_format_supported(struct gbm_device *gbm, uint32_t format,
                               uint32_t usage)
{
    struct device *device = device_of(gbm);

    if (is_cursor_request(format, usage) && format_for(device))
        return 1;
    return device->normal.is_format_supported(gbm, format, usage);
}

static struct gbm_bo *bo_create(struct gbm_device *gbm, uint32_t width,
                                uint32_t height, uint32_t format, uint32_t usage,
                                const uint64_t *modifiers, const unsigned int count)
{
    struct device *device = device_of(gbm);
    uint32_t plane;

    if (is_cursor_request(format, usage) && count == 0 &&
        (plane = format_for(device)) != 0)
        return new_cursor(device, width, height, plane);
    return device->normal.bo_create(gbm, width, height, format, usage,
                                    modifiers, count);
}

static struct gbm_bo *bo_import(struct gbm_device *gbm, uint32_t type,
                                void *buffer, uint32_t usage)
{
    struct device *device = device_of(gbm);

    /*
     * An application may give its own ARGB8888 buffer as the cursor. The CPU
     * cannot reorder it, so refuse it when the plane does not take it. Mutter
     * then draws this one cursor with OpenGL; a buffer that the display driver
     * refuses would turn the hardware cursor off for the whole session.
     */
    if ((usage & GBM_BO_USE_CURSOR) && format_for(device) == DRM_FORMAT_RGBA8888) {
        errno = ENOTSUP;
        return NULL;
    }
    return device->normal.bo_import(gbm, type, buffer, usage);
}

static void *bo_map(struct gbm_bo *bo, uint32_t x, uint32_t y, uint32_t width,
                    uint32_t height, uint32_t flags, uint32_t *stride,
                    void **map_data)
{
    struct cursor *cursor = cursor_of(bo);

    if (!cursor)
        return device_of(bo->gbm)->normal.bo_map(bo, x, y, width, height, flags,
                                                 stride, map_data);
    if (x > bo->v0.width || width > bo->v0.width - x ||
        y > bo->v0.height || height > bo->v0.height - y) {
        errno = EINVAL;
        return NULL;
    }
    *stride = bo->v0.stride;
    *map_data = cursor->map;
    return (char *)cursor->map + (size_t)y * bo->v0.stride + (size_t)x * 4;
}

static void bo_unmap(struct gbm_bo *bo, void *map_data)
{
    if (!cursor_of(bo))         /* a cursor stays mapped until it is destroyed */
        device_of(bo->gbm)->normal.bo_unmap(bo, map_data);
}

static int bo_write(struct gbm_bo *bo, const void *data, size_t count)
{
    struct cursor *cursor = cursor_of(bo);
    volatile uint32_t *to;

    if (!cursor)
        return device_of(bo->gbm)->normal.bo_write(bo, data, count);
    if (count > cursor->size || count % 4 != 0) {
        errno = EINVAL;
        return -1;
    }
    to = cursor->map;
    for (size_t i = 0; i < count / 4; i++) {
        uint32_t pixel;

        memcpy(&pixel, (const char *)data + i * 4, 4);
        /* ARGB8888 is A in the top byte of a 32-bit number, RGBA8888 is A in
         * the low byte (drm_fourcc.h). */
        if (bo->v0.format == DRM_FORMAT_RGBA8888)
            pixel = pixel << 8 | pixel >> 24;
        to[i] = pixel;
    }
    return 0;
}

static int export_fd(struct gbm_bo *bo, struct cursor *cursor)
{
    struct drm_prime_handle prime = {
        .handle = cursor->handle, .flags = DRM_CLOEXEC | DRM_RDWR, .fd = -1 };

    if (ask(device_of(bo->gbm)->fd, DRM_IOCTL_PRIME_HANDLE_TO_FD, &prime))
        return -1;
    return prime.fd;
}

static int bo_get_fd(struct gbm_bo *bo)
{
    struct cursor *cursor = cursor_of(bo);

    return cursor ? export_fd(bo, cursor)
                  : device_of(bo->gbm)->normal.bo_get_fd(bo);
}

static int bo_get_planes(struct gbm_bo *bo)
{
    return cursor_of(bo) ? 1 : device_of(bo->gbm)->normal.bo_get_planes(bo);
}

static union gbm_bo_handle bo_get_handle(struct gbm_bo *bo, int plane)
{
    union gbm_bo_handle none = { .s32 = -1 };

    if (!cursor_of(bo))
        return device_of(bo->gbm)->normal.bo_get_handle(bo, plane);
    return plane == 0 ? bo->v0.handle : none;
}

static int bo_get_plane_fd(struct gbm_bo *bo, int plane)
{
    struct cursor *cursor = cursor_of(bo);

    if (!cursor)
        return device_of(bo->gbm)->normal.bo_get_plane_fd(bo, plane);
    if (plane != 0) {
        errno = EINVAL;
        return -1;
    }
    return export_fd(bo, cursor);
}

static uint32_t bo_get_stride(struct gbm_bo *bo, int plane)
{
    if (!cursor_of(bo))
        return device_of(bo->gbm)->normal.bo_get_stride(bo, plane);
    return plane == 0 ? bo->v0.stride : 0;
}

static uint32_t bo_get_offset(struct gbm_bo *bo, int plane)
{
    return cursor_of(bo) ? 0 : device_of(bo->gbm)->normal.bo_get_offset(bo, plane);
}

static uint64_t bo_get_modifier(struct gbm_bo *bo)
{
    return cursor_of(bo) ? DRM_FORMAT_MOD_LINEAR
                         : device_of(bo->gbm)->normal.bo_get_modifier(bo);
}

static void bo_destroy(struct gbm_bo *bo)
{
    struct cursor *cursor = cursor_of(bo), **link;
    struct device *device = device_of(bo->gbm);

    if (!cursor) {
        device->normal.bo_destroy(bo);
        return;
    }
    pthread_mutex_lock(&lock);
    for (link = &device->cursors; *link != cursor; link = &(*link)->next)
        ;
    *link = cursor->next;
    pthread_mutex_unlock(&lock);
    free_cursor(device->fd, cursor);
}

static void destroy(struct gbm_device *gbm)
{
    struct device **link, *device;

    pthread_mutex_lock(&lock);
    for (link = &devices; (*link)->gbm != gbm; link = &(*link)->next)
        ;
    device = *link;
    *link = device->next;
    pthread_mutex_unlock(&lock);

    while (device->cursors) {
        struct cursor *cursor = device->cursors;

        device->cursors = cursor->next;
        free_cursor(device->fd, cursor);
    }
    /* Hand the device back as it was made, except for libgbm's own field. */
    device->normal.backend_desc = gbm->v0.backend_desc;
    gbm->v0 = device->normal;
    free(device);
    gbm->v0.destroy(gbm);
}

/* --- making a device ------------------------------------------------------ */

static bool is_tegra(int fd)
{
    char name[sizeof(DRIVER)] = "";
    struct drm_version version = { .name = name, .name_len = sizeof(DRIVER) - 1 };

    /* The kernel reports the full length and copies what fits. */
    return ask(fd, DRM_IOCTL_VERSION, &version) == 0 &&
           version.name_len == sizeof(DRIVER) - 1 && strcmp(name, DRIVER) == 0;
}

static struct gbm_device *create_device(int fd, uint32_t version)
{
    struct gbm_device *gbm;
    struct device *device;

    if (!normal_backend || !is_tegra(fd))
        return NULL;
    device = calloc(1, sizeof(*device));
    if (!device)
        return NULL;
    gbm = normal_backend->v0.create_device(fd, version);
    if (!gbm) {
        free(device);
        return NULL;
    }
    device->gbm = gbm;
    device->fd = fd;
    device->normal = gbm->v0;
    /* The device stays the object that the normal backend made, because EGL
     * gets this pointer and expects its own device behind it. */
    gbm->v0.destroy = destroy;
    gbm->v0.is_format_supported = is_format_supported;
    gbm->v0.bo_create = bo_create;
    gbm->v0.bo_import = bo_import;
    gbm->v0.bo_map = bo_map;
    gbm->v0.bo_unmap = bo_unmap;
    gbm->v0.bo_write = bo_write;
    gbm->v0.bo_get_fd = bo_get_fd;
    gbm->v0.bo_get_planes = bo_get_planes;
    gbm->v0.bo_get_handle = bo_get_handle;
    gbm->v0.bo_get_plane_fd = bo_get_plane_fd;
    gbm->v0.bo_get_stride = bo_get_stride;
    gbm->v0.bo_get_offset = bo_get_offset;
    gbm->v0.bo_get_modifier = bo_get_modifier;
    gbm->v0.bo_destroy = bo_destroy;

    pthread_mutex_lock(&lock);
    device->next = devices;
    devices = device;
    pthread_mutex_unlock(&lock);
    debug("in use in front of the '%s' backend", gbm->v0.name ? gbm->v0.name : "?");
    return gbm;
}

static void load_normal_backend(const struct gbm_core *core)
{
    GBM_GET_BACKEND_PROC_PTR get_backend;
    char path[PATH_MAX];
    const char *slash;
    Dl_info self;

    if (!dladdr(&own_backend, &self) || !(slash = strrchr(self.dli_fname, '/')) ||
        snprintf(path, sizeof(path), "%.*s/" NORMAL_BACKEND,
                 (int)(slash - self.dli_fname), self.dli_fname) >= (int)sizeof(path))
        return;
    normal_library = dlopen(path, RTLD_NOW | RTLD_LOCAL);
    if (!normal_library) {
        debug("cannot load %s: %s", path, dlerror());
        return;
    }
    get_backend = (GBM_GET_BACKEND_PROC_PTR)dlsym(normal_library,
                                                 GBM_GET_BACKEND_PROC_NAME);
    if (get_backend)
        normal_backend = get_backend(core);
    if (!normal_backend)
        debug("%s is not a GBM backend", path);
}

EXPORT const struct gbm_backend *GBM_GET_BACKEND_PROC(const struct gbm_core *core)
{
    pthread_mutex_lock(&lock);
    if (!normal_library)
        load_normal_backend(core);
    own_backend.v0.backend_name = "jnr-cursor";
    own_backend.v0.create_device = create_device;
    own_backend.v0.backend_version = GBM_BACKEND_ABI_VERSION;
    if (normal_backend && normal_backend->v0.backend_version < GBM_BACKEND_ABI_VERSION)
        own_backend.v0.backend_version = normal_backend->v0.backend_version;
    pthread_mutex_unlock(&lock);
    /* Never NULL: libgbm reads the version without a check. */
    return &own_backend;
}

__attribute__((destructor)) static void unload(void)
{
    if (normal_library)
        dlclose(normal_library);
}
