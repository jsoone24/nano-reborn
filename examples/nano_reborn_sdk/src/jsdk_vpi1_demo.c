/* SPDX-License-Identifier: MIT
 * Copyright (c) 2026 Nano Reborn contributors
 *
 * Nano Reborn SDK kit: the VPI 1.2.3 half of jsdk-vpi1-demo. It runs in the R32 process of jsdk-vpi1-run, computes on
 * the GPU and opens no window: jsdk-vpi1-demo reads the video and shows the result.
 *
 *   jsdk_vpi1_demo stereo|remap WIDTH HEIGHT
 *
 * For every frame on standard input one result goes to standard output; the program ends with the input.
 *   stereo   in: left and right image, 8-bit grey    out: disparity, 8-bit, 255 = MAXD pixels
 *   remap    in: image, three 8-bit planes          out: the planes through a lens whose strength changes with time
 *            (one plane at a time: remap of an RGB8 or BGR8 image exchanges red and blue in VPI 1.2.3)
 */
#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#include <vpi/Image.h>
#include <vpi/Status.h>
#include <vpi/Stream.h>
#include <vpi/WarpMap.h>
#include <vpi/algo/Remap.h>
#include <vpi/algo/StereoDisparity.h>

#define MAXD 64
#define STEPS 24

#define TRY(x)                                                                                           \
    do {                                                                                                 \
        VPIStatus st_ = (x);                                                                             \
        if (st_ != VPI_SUCCESS) {                                                                        \
            char msg_[VPI_MAX_STATUS_MESSAGE_LENGTH];                                                    \
            vpiGetLastStatusMessage(msg_, sizeof msg_);                                                  \
            fprintf(stderr, "jsdk_vpi1_demo: %.60s: %s: %s\n", #x, vpiStatusGetName(st_), msg_);          \
            exit(1);                                                                                     \
        }                                                                                                \
    } while (0)

static int w, h;

static uint8_t *row_of(const VPIImageData *d, int y) {
    return (uint8_t *)d->planes[0].data + (size_t)y * d->planes[0].pitchBytes;
}

/* stereo: grey 0..255 as 16-bit, the range that the estimator was given in jsdk_vpi1_algos */
static void put(VPIImage img, const uint8_t *src, int wide) {
    VPIImageData d;
    TRY(vpiImageLock(img, VPI_LOCK_WRITE, &d));
    for (int y = 0; y < h; y++) {
        const uint8_t *s = src + (size_t)y * w;
        if (wide) for (int x = 0; x < w; x++) ((uint16_t *)row_of(&d, y))[x] = s[x];
        else memcpy(row_of(&d, y), s, (size_t)w);
    }
    TRY(vpiImageUnlock(img));
}

static int stereo(VPIStream stream) {
    size_t n = (size_t)w * h;
    uint8_t *in = malloc(2 * n), *out = malloc(n);
    VPIImage l, r, o, c;
    VPIPayload pl;
    VPIStereoDisparityEstimatorCreationParams cp;
    VPIStereoDisparityEstimatorParams p;
    if (!in || !out) return 1;
    TRY(vpiInitStereoDisparityEstimatorCreationParams(&cp));
    cp.maxDisparity = MAXD;
    TRY(vpiCreateStereoDisparityEstimator(VPI_BACKEND_CUDA, w, h, VPI_IMAGE_FORMAT_Y16_ER, &cp, &pl));
    TRY(vpiInitStereoDisparityEstimatorParams(&p));
    p.maxDisparity = MAXD;
    p.windowSize = 5;
    TRY(vpiImageCreate(w, h, VPI_IMAGE_FORMAT_Y16_ER, 0, &l));
    TRY(vpiImageCreate(w, h, VPI_IMAGE_FORMAT_Y16_ER, 0, &r));
    TRY(vpiImageCreate(w, h, VPI_IMAGE_FORMAT_U16, 0, &o));
    TRY(vpiImageCreate(w, h, VPI_IMAGE_FORMAT_U16, 0, &c));
    while (fread(in, 1, 2 * n, stdin) == 2 * n) {
        VPIImageData d;
        put(l, in, 1);
        put(r, in + n, 1);
        TRY(vpiSubmitStereoDisparityEstimator(stream, VPI_BACKEND_CUDA, pl, l, r, o, c, &p));
        TRY(vpiStreamSync(stream));
        TRY(vpiImageLock(o, VPI_LOCK_READ, &d));
        for (int y = 0; y < h; y++)      /* disparity is Q10.5 */
            for (int x = 0; x < w; x++) {
                int v = ((uint16_t *)row_of(&d, y))[x] * 255 / (MAXD * 32);
                out[(size_t)y * w + x] = (uint8_t)(v > 255 ? 255 : v);
            }
        TRY(vpiImageUnlock(o));
        if (fwrite(out, 1, n, stdout) != n || fflush(stdout)) break;
    }
    return 0;
}

static int lens(VPIStream stream) {
    size_t plane = (size_t)w * h, n = plane * 3;
    uint8_t *buf = malloc(n);
    VPIImage i, o;
    VPIPayload pl[STEPS];
    VPIWarpMap map;
    if (!buf) return 1;
    memset(&map, 0, sizeof map);
    map.grid.numHorizRegions = map.grid.numVertRegions = 1;
    map.grid.regionWidth[0] = (int16_t)w;
    map.grid.regionHeight[0] = (int16_t)h;
    map.grid.horizInterval[0] = map.grid.vertInterval[0] = 1;
    TRY(vpiWarpMapAllocData(&map));
    double cx = w / 2.0, cy = h / 2.0, r2 = cx * cx + cy * cy;
    for (int s = 0; s < STEPS; s++) {
        double k = 0.9 * sin(M_PI * s / (STEPS - 1));
        for (int y = 0; y < map.numVertPoints; y++) {
            VPIKeypoint *q = (VPIKeypoint *)((uint8_t *)map.keypoints + (size_t)y * map.pitchBytes);
            for (int x = 0; x < map.numHorizPoints; x++) {
                double dx = x - cx, dy = y - cy, f = (1 + k * (dx * dx + dy * dy) / r2) / (1 + k);
                q[x].x = (float)(cx + dx * f);
                q[x].y = (float)(cy + dy * f);
            }
        }
        TRY(vpiCreateRemap(VPI_BACKEND_CUDA, &map, &pl[s]));
    }
    vpiWarpMapFreeData(&map);
    TRY(vpiImageCreate(w, h, VPI_IMAGE_FORMAT_U8, 0, &i));
    TRY(vpiImageCreate(w, h, VPI_IMAGE_FORMAT_U8, 0, &o));
    for (unsigned t = 0; fread(buf, 1, n, stdin) == n; t++) {
        VPIImageData d;
        int s = (int)(t / 2 % (2 * STEPS - 2));
        for (uint8_t *b = buf; b < buf + n; b += plane) {
            put(i, b, 0);
            TRY(vpiSubmitRemap(stream, VPI_BACKEND_CUDA, pl[s < STEPS ? s : 2 * STEPS - 2 - s], i, o, VPI_INTERP_LINEAR, VPI_BORDER_ZERO, 0));
            TRY(vpiStreamSync(stream));
            TRY(vpiImageLock(o, VPI_LOCK_READ, &d));
            for (int y = 0; y < h; y++) memcpy(b + (size_t)y * w, row_of(&d, y), (size_t)w);
            TRY(vpiImageUnlock(o));
        }
        if (fwrite(buf, 1, n, stdout) != n || fflush(stdout)) break;
    }
    return 0;
}

int main(int argc, char **argv) {
    VPIStream stream;
    if (argc != 4 || (strcmp(argv[1], "stereo") && strcmp(argv[1], "remap")) || (w = atoi(argv[2])) < 16 || w > 4096 ||
        (h = atoi(argv[3])) < 16 || h > 4096) {
        fprintf(stderr, "usage: jsdk_vpi1_demo stereo|remap WIDTH HEIGHT\n");
        return 64;
    }
    TRY(vpiStreamCreate(VPI_BACKEND_CUDA, &stream));
    int rc = strcmp(argv[1], "stereo") ? lens(stream) : stereo(stream);
    _exit(rc);      /* without the report of jsdk_maps_audit.c, which is for the checks */
}
