/* SPDX-License-Identifier: MIT */
/* Copyright (c) 2026 Nano Reborn contributors */
/* Opens the CUDA driver library at run time. See cuda_drvapi_dynlink.h. */
#include <dlfcn.h>
#include <stdio.h>

#define JNR_CUDA_DYNLINK_IMPLEMENTATION
#include "cuda_drvapi_dynlink.h"

#define JNR_STR2(x) #x
#define JNR_STR(x) JNR_STR2(x) /* expands x first, so a renamed function gives its real name */

#define JNR_DEFINE(f) __typeof__(&f) jnr_##f;
JNR_CUDA_FUNCTIONS(JNR_DEFINE)

static int lookup(void *lib, const char *name, void *pointer)
{
    /* POSIX gives functions as void *; writing through a void ** is its documented way to store them */
    *(void **)pointer = dlsym(lib, name);
    if (*(void **)pointer)
        return 1;
    fprintf(stderr, "libcuda.so.1 has no function %s\n", name);
    return 0;
}

CUresult jnrCudaInit(unsigned int flags, int version)
{
    __typeof__(&cuInit) init;
    __typeof__(&cuDriverGetVersion) driver_version;
    void *lib = dlopen("libcuda.so.1", RTLD_NOW);
    int driver = 0, ok = 1;
    CUresult result;

    if (!lib) {
        fprintf(stderr, "cannot open the CUDA driver library: %s\n", dlerror());
        return CUDA_ERROR_NOT_INITIALIZED;
    }
#define JNR_LOOKUP(f) ok &= lookup(lib, JNR_STR(f), &jnr_##f);
    JNR_CUDA_FUNCTIONS(JNR_LOOKUP)
    ok &= lookup(lib, JNR_STR(cuInit), &init);
    ok &= lookup(lib, JNR_STR(cuDriverGetVersion), &driver_version);
    if (!ok)
        return CUDA_ERROR_NOT_FOUND;
    if (driver_version(&driver) == CUDA_SUCCESS && driver < version)
        printf("> The driver is made for CUDA %d.%d, the sample was built with CUDA %d.%d\n", driver / 1000,
               driver / 10 % 100, version / 1000, version / 10 % 100);
    result = init(flags);
    return result;
}
