/* SPDX-License-Identifier: MIT
 * Copyright (c) 2026 Nano Reborn contributors
 *
 * The seven CUDA run-time functions that the VPI Python bindings call (CudaBuffer.cpp), written on the public CUDA
 * driver API of libcuda.so.1. The module then holds no code of NVIDIA's CUDA run-time library and also loads on a
 * machine without CUDA. Hidden symbols: a program that uses the real run-time library beside it keeps that one.
 */
#include <cuda.h>
#include <cuda_runtime.h>
#include <dlfcn.h>

#include <cstring>

namespace {

struct Driver
{
    decltype(&cuInit) init;
    decltype(&cuDeviceGet) deviceGet;
    decltype(&cuDevicePrimaryCtxRetain) primaryRetain;
    decltype(&cuCtxGetCurrent) ctxGetCurrent;
    decltype(&cuCtxSetCurrent) ctxSetCurrent;
    decltype(&cuPointerGetAttribute) pointerGetAttribute;
    decltype(&cuMemAlloc_v2) memAlloc;
    decltype(&cuMemFree_v2) memFree;
    decltype(&cuMemcpy2DUnaligned_v2) memcpy2D;
    decltype(&cuGetErrorName) errorName;
    decltype(&cuGetErrorString) errorString;
    bool loaded = false;

    template<class F>
    static bool find(void *lib, F &f, const char *name)
    {
        f = reinterpret_cast<F>(dlsym(lib, name));
        return f != nullptr;
    }

    Driver()
    {
        void *lib = dlopen("libcuda.so.1", RTLD_NOW | RTLD_LOCAL);
        loaded = lib && find(lib, init, "cuInit") && find(lib, deviceGet, "cuDeviceGet") &&
                 find(lib, primaryRetain, "cuDevicePrimaryCtxRetain") && find(lib, ctxGetCurrent, "cuCtxGetCurrent") &&
                 find(lib, ctxSetCurrent, "cuCtxSetCurrent") &&
                 find(lib, pointerGetAttribute, "cuPointerGetAttribute") && find(lib, memAlloc, "cuMemAlloc_v2") &&
                 find(lib, memFree, "cuMemFree_v2") && find(lib, memcpy2D, "cuMemcpy2DUnaligned_v2") &&
                 find(lib, errorName, "cuGetErrorName") && find(lib, errorString, "cuGetErrorString");
    }
};

const Driver &driver()
{
    static const Driver d;
    return d;
}

/* Both APIs number their common errors alike (cuda_runtime.h, cuda.h). */
cudaError_t convert(CUresult r)
{
    return static_cast<cudaError_t>(r);
}

/* As the run-time library does: device 0 with its primary context, unless the thread already has a context. */
CUresult ready()
{
    const Driver &d = driver();
    if (!d.loaded)
    {
        return CUDA_ERROR_NOT_INITIALIZED;
    }
    CUresult r = d.init(0);
    CUcontext ctx = nullptr;
    if (r != CUDA_SUCCESS || (r = d.ctxGetCurrent(&ctx)) != CUDA_SUCCESS || ctx)
    {
        return r;
    }
    CUdevice dev;
    if ((r = d.deviceGet(&dev, 0)) != CUDA_SUCCESS || (r = d.primaryRetain(&ctx, dev)) != CUDA_SUCCESS)
    {
        return r;
    }
    return d.ctxSetCurrent(ctx);
}

CUdeviceptr address(const void *p)
{
    return reinterpret_cast<CUdeviceptr>(p);
}

} // namespace

cudaError_t cudaPointerGetAttributes(cudaPointerAttributes *attributes, const void *ptr)
{
    std::memset(attributes, 0, sizeof *attributes);
    attributes->type = cudaMemoryTypeUnregistered;
    CUresult r = ready();
    if (r != CUDA_SUCCESS)
    {
        return convert(r);
    }
    unsigned int kind = 0;
    r = driver().pointerGetAttribute(&kind, CU_POINTER_ATTRIBUTE_MEMORY_TYPE, address(ptr));
    if (r == CUDA_ERROR_INVALID_VALUE)
    {
        return cudaSuccess; /* memory that CUDA does not know */
    }
    if (r != CUDA_SUCCESS)
    {
        return convert(r);
    }
    attributes->type = kind == CU_MEMORYTYPE_HOST ? cudaMemoryTypeHost : cudaMemoryTypeDevice;
    if (kind == CU_MEMORYTYPE_DEVICE)
    {
        attributes->devicePointer = const_cast<void *>(ptr);
    }
    else
    {
        attributes->hostPointer = const_cast<void *>(ptr);
    }
    return cudaSuccess;
}

cudaError_t cudaMalloc(void **devPtr, size_t size)
{
    *devPtr = nullptr;
    CUresult r = ready();
    if (r != CUDA_SUCCESS || size == 0)
    {
        return convert(r);
    }
    CUdeviceptr p = 0;
    r = driver().memAlloc(&p, size);
    *devPtr = reinterpret_cast<void *>(p);
    return convert(r);
}

cudaError_t cudaFree(void *devPtr)
{
    if (!devPtr)
    {
        return cudaSuccess;
    }
    CUresult r = ready();
    return convert(r != CUDA_SUCCESS ? r : driver().memFree(address(devPtr)));
}

cudaError_t cudaMemcpy2D(void *dst, size_t dpitch, const void *src, size_t spitch, size_t width, size_t height,
                         cudaMemcpyKind kind)
{
    if (kind != cudaMemcpyDeviceToDevice)
    {
        return cudaErrorInvalidMemcpyDirection; /* the bindings use no other direction */
    }
    CUresult r = ready();
    if (r != CUDA_SUCCESS)
    {
        return convert(r);
    }
    CUDA_MEMCPY2D c;
    std::memset(&c, 0, sizeof c);
    c.srcMemoryType = c.dstMemoryType = CU_MEMORYTYPE_DEVICE;
    c.srcDevice = address(src);
    c.srcPitch = spitch;
    c.dstDevice = address(dst);
    c.dstPitch = dpitch;
    c.WidthInBytes = width;
    c.Height = height;
    return convert(driver().memcpy2D(&c));
}

/* Every call above returns its error, and the bindings only use this one to clear the last error. */
cudaError_t cudaGetLastError(void)
{
    return cudaSuccess;
}

const char *cudaGetErrorName(cudaError_t error)
{
    const char *text = nullptr;
    if (!driver().loaded || driver().errorName(static_cast<CUresult>(error), &text) != CUDA_SUCCESS || !text)
    {
        return "libcuda.so.1 not available or unknown error";
    }
    return text;
}

const char *cudaGetErrorString(cudaError_t error)
{
    const char *text = nullptr;
    if (!driver().loaded || driver().errorString(static_cast<CUresult>(error), &text) != CUDA_SUCCESS || !text)
    {
        return "the CUDA driver library could not be used";
    }
    return text;
}
