/* SPDX-License-Identifier: MIT */
/* Copyright (c) 2026 Nano Reborn contributors */
/*
 * libNVVM of CUDA 12.9 writes PTX with a version number that is newer than the driver of the board takes. jnr-samples
 * links this file into the libNVVM samples with "-Wl,--wrap": it lowers the number in the PTX text to the newest one of
 * the driver and then calls the driver. PTX with instructions that are really newer still fails there.
 */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include <cuda.h>

/* Jetson Linux R36.4 has the driver of CUDA 12.6, which reads PTX up to version 8.5 */
#define DRIVER_PTX_MAJOR 8
#define DRIVER_PTX_MINOR 5

/* cuda.h renames cuLinkAddData; the linker option needs the name that the program really calls */
CUresult __real_cuModuleLoadDataEx(CUmodule *module, const void *image, unsigned int options, CUjit_option *names,
                                   void **values);
CUresult __real_cuLinkAddData_v2(CUlinkState state, CUjitInputType type, void *data, size_t size, const char *name,
                                 unsigned int options, CUjit_option *names, void **values);

/* A copy of the PTX text with a lower version number, or NULL when the text can stay as it is. */
static char *lowered(const char *text)
{
    const char *line;
    int major = 0, minor = 0, length = 0;
    char *copy;

    /* PTX is text that starts with a comment or a directive; cubin and fatbin images do not */
    if (!text || (text[0] != '/' && text[0] != '.' && text[0] != '\n'))
        return NULL;
    line = strncmp(text, ".version ", 9) ? strstr(text, "\n.version ") : text;
    if (line && *line == '\n')
        line++;
    if (!line || sscanf(line, ".version %d.%d%n", &major, &minor, &length) != 2)
        return NULL;
    if (major < DRIVER_PTX_MAJOR || (major == DRIVER_PTX_MAJOR && minor <= DRIVER_PTX_MINOR))
        return NULL;
    copy = malloc(strlen(text) + 16);
    if (!copy)
        return NULL;
    memcpy(copy, text, (size_t)(line - text));
    sprintf(copy + (line - text), ".version %d.%d%s", DRIVER_PTX_MAJOR, DRIVER_PTX_MINOR, line + length);
    return copy;
}

CUresult __wrap_cuModuleLoadDataEx(CUmodule *module, const void *image, unsigned int options, CUjit_option *names,
                                   void **values)
{
    char *copy = lowered(image);
    CUresult result = __real_cuModuleLoadDataEx(module, copy ? copy : image, options, names, values);

    free(copy);
    return result;
}

CUresult __wrap_cuLinkAddData_v2(CUlinkState state, CUjitInputType type, void *data, size_t size, const char *name,
                                 unsigned int options, CUjit_option *names, void **values)
{
    char *copy = type == CU_JIT_INPUT_PTX ? lowered(data) : NULL;
    CUresult result = __real_cuLinkAddData_v2(state, type, copy ? copy : data, copy ? strlen(copy) + 1 : size, name,
                                              options, names, values);

    free(copy);
    return result;
}
