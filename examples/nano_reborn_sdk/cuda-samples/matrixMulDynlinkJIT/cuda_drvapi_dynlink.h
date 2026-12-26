/* SPDX-License-Identifier: MIT */
/* Copyright (c) 2026 Nano Reborn contributors */
/*
 * The CUDA driver functions that the sample matrixMulDynlinkJIT calls, looked up at run time.
 *
 * The declarations come from the CUDA Toolkit's own <cuda.h>, so types and prototypes always fit the installed toolkit.
 * cuda.h also renames functions whose parameters changed (cuMemAlloc is cuMemAlloc_v2, for instance). The name that is
 * looked up is the renamed one, because the preprocessor replaces it before JNR_STR makes a string of it.
 */
#ifndef JNR_CUDA_DRVAPI_DYNLINK_H
#define JNR_CUDA_DRVAPI_DYNLINK_H

#include <cuda.h>

/* The sample hands this number to cuInit(). A driver older than it is reported and then tried. */
#ifndef __CUDA_API_VERSION
#define __CUDA_API_VERSION CUDA_VERSION
#endif

/* Every driver function of the sample. A function that is used but not listed here is an unresolved symbol at link time,
 * because the program is not linked with libcuda. */
#define JNR_CUDA_FUNCTIONS(X)    \
    X(cuDeviceGetCount)          \
    X(cuDeviceGet)               \
    X(cuDeviceComputeCapability) \
    X(cuDeviceGetName)           \
    X(cuCtxCreate)               \
    X(cuCtxDestroy)              \
    X(cuCtxSynchronize)          \
    X(cuModuleLoadDataEx)        \
    X(cuModuleGetFunction)       \
    X(cuMemAlloc)                \
    X(cuMemFree)                 \
    X(cuMemcpyHtoD)              \
    X(cuMemcpyDtoH)              \
    X(cuLaunchKernel)

#ifdef __cplusplus
extern "C" {
#endif

/* one pointer per function, with the type that cuda.h gives the function: jnr_cuMemAlloc and so on */
#define JNR_DECLARE(f) extern __typeof__(&f) jnr_##f;
JNR_CUDA_FUNCTIONS(JNR_DECLARE)
#undef JNR_DECLARE

/* Opens libcuda.so.1, fills in the pointers and calls the driver's cuInit(flags). */
CUresult jnrCudaInit(unsigned int flags, int version);

#ifdef __cplusplus
}
#endif

#ifndef JNR_CUDA_DYNLINK_IMPLEMENTATION
#undef cuDeviceGetCount
#undef cuDeviceGet
#undef cuDeviceComputeCapability
#undef cuDeviceGetName
#undef cuCtxCreate
#undef cuCtxDestroy
#undef cuCtxSynchronize
#undef cuModuleLoadDataEx
#undef cuModuleGetFunction
#undef cuMemAlloc
#undef cuMemFree
#undef cuMemcpyHtoD
#undef cuMemcpyDtoH
#undef cuLaunchKernel
#define cuDeviceGetCount jnr_cuDeviceGetCount
#define cuDeviceGet jnr_cuDeviceGet
#define cuDeviceComputeCapability jnr_cuDeviceComputeCapability
#define cuDeviceGetName jnr_cuDeviceGetName
#define cuCtxCreate jnr_cuCtxCreate
#define cuCtxDestroy jnr_cuCtxDestroy
#define cuCtxSynchronize jnr_cuCtxSynchronize
#define cuModuleLoadDataEx jnr_cuModuleLoadDataEx
#define cuModuleGetFunction jnr_cuModuleGetFunction
#define cuMemAlloc jnr_cuMemAlloc
#define cuMemFree jnr_cuMemFree
#define cuMemcpyHtoD jnr_cuMemcpyHtoD
#define cuMemcpyDtoH jnr_cuMemcpyDtoH
#define cuLaunchKernel jnr_cuLaunchKernel
#define cuInit(flags, version) jnrCudaInit((flags), (version))
#endif

#endif
