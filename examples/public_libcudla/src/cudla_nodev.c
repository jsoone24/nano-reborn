/* SPDX-License-Identifier: MIT
 * Copyright (c) 2026 Nano Reborn contributors
 *
 * libcudla.so.1 for boards that have no deep learning accelerator (DLA).
 *
 * It reports zero DLA devices.  Every other call that needs a device returns
 * an error that the public cuDLA API reference (CUDA 11.4) lists for that
 * call.  No DLA work is ever done here.  See SOURCES.md for the documents.
 *
 * Two rules decide the result of the calls that take a handle:
 *   - No device can be created, so no device handle is ever valid, and no
 *     module is ever loaded.  The handle is checked first; the documentation
 *     gives no order of checks.
 *   - Output arguments are written only on success.
 */
#include <stddef.h>
#include <stdint.h>

#define API __attribute__((visibility("default")))

/* Values from the published enum cudlaStatus.  An enum with these values has
 * the size of int in the AArch64 C ABI, so int is used as return type. */
enum {
    OK = 0,
    INVALID_PARAM = 1,
    CREATION_FAILED = 3,
    INVALID_DEVICE = 8,
    INVALID_MODULE = 12,
    UNSUPPORTED_OPERATION = 13
};

enum { MODE_CUDA_DLA = 0, MODE_STANDALONE = 1 };    /* enum cudlaMode */
enum { ATTR_WAIT = 1, ATTR_SIGNAL = 2 };            /* enum cudlaNvSciSyncAttributes */

/* Version of the API that is implemented: cuDLA 1.2.1 (CUDA 11.4). */
#define VER_MAJOR 1u
#define VER_MINOR 2u
#define VER_PATCH 1u

typedef struct dev *dev_t_;       /* opaque, like cudlaDevHandle */
typedef struct module *module_t_; /* opaque, like cudlaModule */

/* "1000000*major + 1000*minor + patch" */
API int cudlaGetVersion(uint64_t *version)
{
    if (!version)
        return INVALID_PARAM;
    *version = 1000000u * VER_MAJOR + 1000u * VER_MINOR + VER_PATCH;
    return OK;
}

/* "Get number of DLA devices available to use."  There are none. */
API int cudlaDeviceGetCount(uint64_t *count)
{
    if (!count)
        return INVALID_PARAM;
    *count = 0;
    return OK;
}

/* Handle creation succeeds only after a successful ping of the DLA
 * (CUDA for Tegra, table NvMediaDla to cuDLA), so it fails here. */
API int cudlaCreateDevice(uint64_t device, dev_t_ *handle, uint32_t flags)
{
    if (!handle || device > 1)                      /* "can be 0 or 1" */
        return INVALID_PARAM;
    if (flags != MODE_CUDA_DLA && flags != MODE_STANDALONE)
        return INVALID_PARAM;
    return CREATION_FAILED;
}

API int cudlaDestroyDevice(dev_t_ handle)
{
    (void)handle;
    return INVALID_DEVICE;
}

API int cudlaDeviceGetAttribute(dev_t_ handle, int attrib, void *value)
{
    (void)handle; (void)attrib; (void)value;
    return INVALID_DEVICE;
}

API int cudlaGetLastError(dev_t_ handle)
{
    (void)handle;
    return INVALID_DEVICE;
}

API int cudlaMemRegister(dev_t_ handle, const uint64_t *ptr, size_t size,
                         uint64_t **dev_ptr, uint32_t flags)
{
    (void)handle; (void)ptr; (void)size; (void)dev_ptr; (void)flags;
    return INVALID_DEVICE;
}

API int cudlaMemUnregister(dev_t_ handle, const uint64_t *dev_ptr)
{
    (void)handle; (void)dev_ptr;
    return INVALID_DEVICE;
}

API int cudlaImportExternalMemory(dev_t_ handle, const void *desc,
                                  uint64_t **dev_ptr, uint32_t flags)
{
    (void)handle; (void)desc; (void)dev_ptr; (void)flags;
    return INVALID_DEVICE;
}

API int cudlaImportExternalSemaphore(dev_t_ handle, const void *desc,
                                     uint64_t **dev_ptr, uint32_t flags)
{
    (void)handle; (void)desc; (void)dev_ptr; (void)flags;
    return INVALID_DEVICE;
}

API int cudlaModuleLoadFromMemory(dev_t_ handle, const uint8_t *data,
                                  size_t size, module_t_ *module, uint32_t flags)
{
    (void)handle; (void)data; (void)size; (void)module; (void)flags;
    return INVALID_DEVICE;
}

/* "returns cudlaErrorInvalidDevice if the module is not loaded in any
 * device": true for every module here.  NULL is no module at all. */
static int module_error(module_t_ module)
{
    return module ? INVALID_DEVICE : INVALID_MODULE;
}

API int cudlaModuleGetAttributes(module_t_ module, int type, void *value)
{
    (void)type; (void)value;
    return module_error(module);
}

API int cudlaModuleUnload(module_t_ module, uint32_t flags)
{
    (void)flags;
    return module_error(module);
}

API int cudlaSubmitTask(dev_t_ handle, const void *tasks, uint32_t num_tasks,
                        void *stream, uint32_t flags)
{
    (void)handle; (void)tasks; (void)num_tasks; (void)stream; (void)flags;
    return INVALID_DEVICE;
}

/* The only handle call whose documentation names cudlaErrorInvalidParam for
 * an invalid handle; cudlaErrorInvalidDevice is not in its list. */
API int cudlaSetTaskTimeoutInMs(dev_t_ handle, uint32_t timeout)
{
    (void)handle; (void)timeout;
    return INVALID_PARAM;
}

/* Takes no handle.  Flags are WAIT, SIGNAL or both.  Without NvSci the
 * documented answer is cudlaErrorUnsupportedOperation. */
API int cudlaGetNvSciSyncAttributes(uint64_t *attr_list, uint32_t flags)
{
    if (!attr_list || !flags || (flags & ~(uint32_t)(ATTR_WAIT | ATTR_SIGNAL)))
        return INVALID_PARAM;
    return UNSUPPORTED_OPERATION;
}
