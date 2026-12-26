// SPDX-License-Identifier: MIT
// Copyright (c) 2026 Nano Reborn contributors
//
// Clean-room implementation of NvBufSurf::NvDestroy(int). It was written
// only from the declaration in NvBufSurface.h and the documented C API in
// nvbufsurface.h, without access to NVIDIA's NvBufSurface.cpp.

#include "NvBufSurface.h"
#include "nvbufsurface.h"

int NvBufSurf::NvDestroy(int fd)
{
    if (fd < 0)
        return -1;

    NvBufSurface *surface = nullptr;
    if (NvBufSurfaceFromFd(fd, reinterpret_cast<void **>(&surface)) != 0 || surface == nullptr)
        return -1;

    return NvBufSurfaceDestroy(surface) == 0 ? 0 : -1;
}
