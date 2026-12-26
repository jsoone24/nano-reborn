/* SPDX-License-Identifier: MIT */
/* Copyright (c) 2026 Nano Reborn contributors */
/* checkCudaErrors() of the sample matrixMulDynlinkJIT: stops the program when a driver call fails. */
#ifndef JNR_HELPER_CUDA_DRVAPI_H
#define JNR_HELPER_CUDA_DRVAPI_H

#include <stdio.h>
#include <stdlib.h>

#include "cuda_drvapi_dynlink.h"

#define checkCudaErrors(call) jnrCheckCuda((call), #call, __FILE__, __LINE__)

static inline void jnrCheckCuda(CUresult result, const char *call, const char *file, int line)
{
    if (result == CUDA_SUCCESS)
        return;
    fprintf(stderr, "%s:%d: %s failed with CUDA driver error %d\n", file, line, call, (int)result);
    exit(EXIT_FAILURE);
}

#endif
