/* SPDX-License-Identifier: MIT
 * Copyright (c) 2026 Nano Reborn contributors
 *
 * "This board has no PVA" library for VPI 2.4.8 on Jetson Nano (Tegra210).
 *
 * VPI 2.4.8 and cuPVA 2.3 are linked against libnvpvaintf.so, NVIDIA's user-space driver for the Programmable
 * Vision Accelerator. The Nano has no such engine, and NVIDIA's library stops there with an error that also stops
 * VPI's CPU and CUDA backends. This file is written from scratch and takes the place of that library on the Nano.
 * It contains no driver: it reports no chip number and no engine data, and every request for a PVA object gets
 * "device unavailable". VPI then leaves its PVA backend off.
 *
 * Where every name and value comes from: SOURCES.md. Not an NVIDIA product.
 */
#define _POSIX_C_SOURCE 200809L
#include <stddef.h>
#include <stdlib.h>

#define API __attribute__((visibility("default")))

/* The two result codes used here. SOURCES.md, "Values". */
enum { NOPVA_OK = 0, NOPVA_DEVICE_UNAVAILABLE = 3 };

/* The query itself works and has nothing to tell. The caller's buffer is left as it is: no invented data. */
API int PvaGetCharacteristics(void) { return NOPVA_OK; }

/* All the rest needs a PVA device. Arguments are not looked at. */
#define NO_DEVICE(name) API int name(void) { return NOPVA_DEVICE_UNAVAILABLE; }
NO_DEVICE(PvaContextCreate)
NO_DEVICE(PvaContextCreateCUDAWrapper)
NO_DEVICE(PvaContextDestroy)
NO_DEVICE(PvaExecutableCreate)
NO_DEVICE(PvaExecutableDestroy)
NO_DEVICE(PvaExecutableGetSymbolMemHandleTable)
NO_DEVICE(PvaFenceFillFromNvSciSyncFence)
NO_DEVICE(PvaFenceGetTimeStamp)
NO_DEVICE(PvaFenceSynchronizeWithConfig)
NO_DEVICE(PvaFillNvSciSyncAttrList)
NO_DEVICE(PvaGetNumberofPFSDTests)
NO_DEVICE(PvaIsVMStateOperational)
NO_DEVICE(PvaMemAlloc)
NO_DEVICE(PvaMemDestroy)
NO_DEVICE(PvaMemFillNvSciBufAttrs)
NO_DEVICE(PvaMemGetHostPtr)
NO_DEVICE(PvaMemImportFromCudaDevicePtr)
NO_DEVICE(PvaMemImportFromHostPtr)
NO_DEVICE(PvaMemImportFromNvSciBuf)
NO_DEVICE(PvaNvSciSyncFenceFillFromPvaFence)
NO_DEVICE(PvaProgramCreate)
NO_DEVICE(PvaProgramDestroy)
NO_DEVICE(PvaProgramInitDMAParams)
NO_DEVICE(PvaProgramSetDMAChannels)
NO_DEVICE(PvaProgramSetDMADescriptors)
NO_DEVICE(PvaProgramSetDMADescriptorsV2)
NO_DEVICE(PvaProgramSetHWSequencerBin)
NO_DEVICE(PvaProgramSetParameterValue)
NO_DEVICE(PvaProgramSetPointerValue)
NO_DEVICE(PvaProgramSetPointerValueEx)
NO_DEVICE(PvaProgramStatusQuery)
NO_DEVICE(PvaQueueCreate)
NO_DEVICE(PvaQueueCreateCUDAWrapper)
NO_DEVICE(PvaQueueDestroy)
NO_DEVICE(PvaQueueSubmit)
NO_DEVICE(PvaQueueSubmitV2)
NO_DEVICE(PvaReadVPUPrintBuffer)
NO_DEVICE(PvaSetVPUPrintBufferSize)
NO_DEVICE(PvaSyncObjCreate)
NO_DEVICE(PvaSyncObjDestroy)
NO_DEVICE(PvaSyncObjImportFromNvSciSync)

/* libnvmedia.so of Jetson Linux R36 no longer has these two functions, which VPI 2.4.8 (made for R35) calls.
 * NVIDIA's DRIVE OS 5 API reference documents them: Create returns NULL when there is no device, Destroy returns
 * nothing. */
API void *NvMediaDeviceCreate(void) { return NULL; }
API void NvMediaDeviceDestroy(void *device) { (void)device; }

/* VPI asks EGL for the default display. On the desktop DISPLAY is set, and NVIDIA's EGL library then has no default
 * display unless EGL_PLATFORM names one, so every VPI 2 program that was started from a desktop terminal stopped with
 * EGL_BAD_DISPLAY. Each of them loads this library first: name X11, which is what DISPLAY stands for. EGL cannot use the
 * screen of another computer (ssh -X), so VPI then works without one. A value that the user has set stays. */
__attribute__((constructor)) static void name_the_egl_platform(void)
{
    const char *display = getenv("DISPLAY");

    if (display && *display)
        setenv("EGL_PLATFORM", *display == ':' ? "x11" : "surfaceless", 0);
}
