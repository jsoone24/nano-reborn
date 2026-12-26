// SPDX-License-Identifier: MIT
// Copyright (c) 2026 Nano Reborn contributors
//
// Uses only TensorRT's public API: print the version, create a builder.
#include <NvInfer.h>
#include <cstdio>

struct Log : nvinfer1::ILogger {
    void log(Severity s, const char *m) noexcept override
    { std::printf("[TensorRT severity %d] %s\n", int(s), m); std::fflush(stdout); }
};

int main()
{
    std::printf("built with TensorRT headers %d.%d.%d\n",
                NV_TENSORRT_MAJOR, NV_TENSORRT_MINOR, NV_TENSORRT_PATCH);
    std::printf("getInferLibVersion() = %d\n", getInferLibVersion());
    std::fflush(stdout);
    Log log;
    nvinfer1::IBuilder *b = nvinfer1::createInferBuilder(log);
    std::printf("createInferBuilder() = %s\n", b ? "builder" : "null");
    if (b) {
        std::printf("getNbDLACores() = %d\n", b->getNbDLACores());
        delete b;
    }
    std::puts("probe finished");
    return 0;
}
