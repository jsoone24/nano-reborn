/* SPDX-License-Identifier: MIT
 * Copyright (c) 2026 Nano Reborn contributors
 *
 * Compiled against NVIDIA's unmodified public cudla.h, so names, argument
 * types and error values are the published ones.  Calls all 16 functions.
 */
#include <stdio.h>
#include <cudla.h>

/* In the CUDA 11.4 API reference, not in the header of cuDLA 1.2.1. */
cudlaStatus cudlaSetTaskTimeoutInMs(cudlaDevHandle const, uint32_t const);

_Static_assert(sizeof(cudlaStatus) == sizeof(int), "status is int sized");
_Static_assert(sizeof(cudlaDevAttributeType) == sizeof(int), "enum is int sized");
_Static_assert(sizeof(cudlaModuleAttributeType) == sizeof(int), "enum is int sized");

static int failed, count;
#define EQ(expr, want) do { long long g_ = (long long)(expr), w_ = (long long)(want); \
    count++; if (g_ != w_) { failed++; printf("FAIL line %d: %s = %lld, want %lld\n", \
    __LINE__, #expr, g_, w_); } } while (0)

int main(void)
{
    uint64_t v = 77, buf[4] = {0}, *mapped = buf;
    int a, b;
    cudlaDevHandle none = NULL, bogus = (cudlaDevHandle)&a, out = bogus;
    cudlaModule nomod = NULL, badmod = (cudlaModule)&b, mout = badmod;
    cudlaDevAttribute da; cudlaModuleAttribute ma; cudlaTask task = {0};
    cudlaExternalMemoryHandleDesc md = {0}; cudlaExternalSemaphoreHandleDesc sd = {0};

    EQ(cudlaGetVersion(NULL), cudlaErrorInvalidParam);
    EQ(cudlaGetVersion(&v), cudlaSuccess);
    EQ(v, 1000000 * CUDLA_VER_MAJOR + 1000 * CUDLA_VER_MINOR + CUDLA_VER_PATCH);
    v = 77;
    EQ(cudlaDeviceGetCount(NULL), cudlaErrorInvalidParam);
    EQ(cudlaDeviceGetCount(&v), cudlaSuccess);
    EQ(v, 0);

    for (uint64_t d = 0; d < 2; d++) {
        EQ(cudlaCreateDevice(d, &out, CUDLA_CUDA_DLA), cudlaErrorCreationFailed);
        EQ(cudlaCreateDevice(d, &out, CUDLA_STANDALONE), cudlaErrorCreationFailed);
    }
    EQ(cudlaCreateDevice(0, NULL, CUDLA_CUDA_DLA), cudlaErrorInvalidParam);
    EQ(cudlaCreateDevice(2, &out, CUDLA_CUDA_DLA), cudlaErrorInvalidParam);
    EQ(cudlaCreateDevice(0, &out, 2), cudlaErrorInvalidParam);
    EQ(out == bogus, 1);                      /* output untouched on error */

    cudlaDevHandle h[2] = {none, bogus};
    for (int i = 0; i < 2; i++) {
        EQ(cudlaDestroyDevice(h[i]), cudlaErrorInvalidDevice);
        EQ(cudlaDeviceGetAttribute(h[i], CUDLA_UNIFIED_ADDRESSING, &da), cudlaErrorInvalidDevice);
        EQ(cudlaDeviceGetAttribute(h[i], CUDLA_DEVICE_VERSION, NULL), cudlaErrorInvalidDevice);
        EQ(cudlaGetLastError(h[i]), cudlaErrorInvalidDevice);
        EQ(cudlaMemRegister(h[i], buf, sizeof buf, &mapped, 0), cudlaErrorInvalidDevice);
        EQ(cudlaMemUnregister(h[i], buf), cudlaErrorInvalidDevice);
        EQ(cudlaImportExternalMemory(h[i], &md, &mapped, 0), cudlaErrorInvalidDevice);
        EQ(cudlaImportExternalSemaphore(h[i], &sd, &mapped, 0), cudlaErrorInvalidDevice);
        EQ(cudlaModuleLoadFromMemory(h[i], (uint8_t *)buf, sizeof buf, &mout, 0), cudlaErrorInvalidDevice);
        EQ(cudlaSubmitTask(h[i], &task, 1, NULL, 0), cudlaErrorInvalidDevice);
        EQ(cudlaSetTaskTimeoutInMs(h[i], 1000), cudlaErrorInvalidParam);
        EQ(cudlaSetTaskTimeoutInMs(h[i], 0), cudlaErrorInvalidParam);
    }
    EQ(mapped == buf, 1);
    EQ(mout == badmod, 1);

    EQ(cudlaModuleGetAttributes(nomod, CUDLA_NUM_INPUT_TENSORS, &ma), cudlaErrorInvalidModule);
    EQ(cudlaModuleGetAttributes(badmod, CUDLA_NUM_INPUT_TENSORS, &ma), cudlaErrorInvalidDevice);
    EQ(cudlaModuleUnload(nomod, 0), cudlaErrorInvalidModule);
    EQ(cudlaModuleUnload(badmod, 0), cudlaErrorInvalidDevice);

    EQ(cudlaGetNvSciSyncAttributes(NULL, CUDLA_NVSCISYNC_ATTR_WAIT), cudlaErrorInvalidParam);
    EQ(cudlaGetNvSciSyncAttributes(buf, 0), cudlaErrorInvalidParam);
    EQ(cudlaGetNvSciSyncAttributes(buf, 4), cudlaErrorInvalidParam);
    for (uint32_t f = 1; f < 4; f++)
        EQ(cudlaGetNvSciSyncAttributes(buf, f), cudlaErrorUnsupportedOperation);

    printf("%d checks, %d failed\n", count, failed);
    return failed != 0;
}
