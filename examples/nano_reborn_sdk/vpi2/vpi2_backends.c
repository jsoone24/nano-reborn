/* SPDX-License-Identifier: MIT
 * Copyright (c) 2026 Nano Reborn contributors
 *
 * Which backends does VPI 2.4.8 offer?  vpi2_backends FLAGS   (0 = VPI's default, 1 = CPU, 2 = CUDA, ...)
 * Exit 0 when the context starts with every asked CPU/CUDA backend, reports no PVA, and refuses a PVA stream. */
#include <stdio.h>
#include <stdlib.h>
#include <unistd.h>
#include <vpi/Context.h>
#include <vpi/Status.h>
#include <vpi/Stream.h>

static VPIStatus say(const char *what, VPIStatus s)
{
    char m[VPI_MAX_STATUS_MESSAGE_LENGTH] = "";
    if (s != VPI_SUCCESS)
        vpiGetLastStatusMessage(m, sizeof m);
    printf("  %s: %s%s%s\n", what, vpiStatusGetName(s), m[0] ? ": " : "", m);
    return s;
}

static void finish(int code)
{
    fflush(stdout);
    _exit(code); /* a context that failed half-way is not a place to run exit handlers */
}

int main(int argc, char **argv)
{
    uint64_t ask = argc > 1 ? strtoull(argv[1], NULL, 0) : 0, got = 0;
    uint64_t need = ask ? ask & (VPI_BACKEND_CPU | VPI_BACKEND_CUDA) : VPI_BACKEND_CPU | VPI_BACKEND_CUDA;
    VPIContext ctx;
    VPIStream st;

    printf("context with flags 0x%llx\n", (unsigned long long)ask);
    if (say("create", vpiContextCreate(ask, &ctx)) || vpiContextSetCurrent(ctx) || vpiContextGetFlags(ctx, &got)) {
        printf("FAIL the context does not start\n");
        finish(1);
    }
    printf("  backends: CPU %d, CUDA %d, PVA %d, VIC %d, NVENC %d, OFA %d\n", !!(got & VPI_BACKEND_CPU),
           !!(got & VPI_BACKEND_CUDA), !!(got & VPI_BACKEND_PVA), !!(got & VPI_BACKEND_VIC),
           !!(got & VPI_BACKEND_NVENC), !!(got & VPI_BACKEND_OFA));
    int pva = say("stream on PVA only (must be refused)", vpiStreamCreate(VPI_BACKEND_PVA, &st)) == VPI_SUCCESS;
    int bad = (got & need) != need || (got & VPI_BACKEND_PVA) || pva;
    printf("%s flags 0x%llx\n", bad ? "FAIL" : "PASS", (unsigned long long)ask);
    if (!bad)
        vpiContextDestroy(ctx);
    finish(bad);
}
