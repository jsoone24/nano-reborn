/* SPDX-License-Identifier: MIT
 * Copyright (c) 2026 Nano Reborn contributors
 *
 * Does plain CUDA work here, without VPI? Writes, sets and reads back GPU memory through the public driver API. */
#include <dlfcn.h>
#include <stdio.h>
#include <string.h>

typedef int (*fn)();

int main(void)
{
    void *lib = dlopen("libcuda.so.1", RTLD_NOW);
    if (!lib) {
        printf("FAIL %s\n", dlerror());
        return 1;
    }
#define F(v, n) fn v = (fn)dlsym(lib, n)
    F(init, "cuInit");
    F(version, "cuDriverGetVersion");
    F(get, "cuDeviceGet");
    F(name, "cuDeviceGetName");
    F(cap, "cuDeviceComputeCapability");
    F(create, "cuCtxCreate_v2");
    F(alloc, "cuMemAlloc_v2");
    F(set, "cuMemsetD8_v2");
    F(read, "cuMemcpyDtoH_v2");
    F(release, "cuMemFree_v2");
    F(destroy, "cuCtxDestroy_v2");
    if (!init || !version || !get || !name || !cap || !create || !alloc || !set || !read || !release || !destroy) {
        printf("FAIL libcuda.so.1 lacks a needed function\n");
        return 1;
    }
    int r, ver = 0, dev = 0, major = 0, minor = 0;
    char text[128] = "";
    unsigned char back[4096];
    void *ctx = NULL;
    unsigned long long mem = 0;
#define DO(x)                              \
    do {                                   \
        if ((r = (x)) != 0) {              \
            printf("FAIL %s = %d\n", #x, r); \
            return 1;                      \
        }                                  \
    } while (0)
    DO(init(0));
    DO(version(&ver));
    DO(get(&dev, 0));
    DO(name(text, (int)sizeof text, dev));
    DO(cap(&major, &minor, dev));
    DO(create(&ctx, 0u, dev));
    DO(alloc(&mem, sizeof back));
    DO(set(mem, (unsigned char)0x5A, sizeof back));
    memset(back, 0, sizeof back);
    DO(read(back, mem, sizeof back));
    for (size_t i = 0; i < sizeof back; i++)
        if (back[i] != 0x5A) {
            printf("FAIL byte %zu read back as %u\n", i, back[i]);
            return 1;
        }
    DO(release(mem));
    DO(destroy(ctx));
    printf("PASS plain CUDA: %s, compute capability %d.%d, driver API %d\n", text, major, minor, ver);
    return 0;
}
