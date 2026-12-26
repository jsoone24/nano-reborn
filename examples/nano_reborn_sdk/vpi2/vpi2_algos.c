/* SPDX-License-Identifier: MIT
 * Copyright (c) 2026 Nano Reborn contributors
 *
 * VPI 2.4.8 algorithm test for the CPU and CUDA backends. Public VPI API only.
 *   vpi2_algos cpu        every algorithm on the CPU backend against our own reference
 *   vpi2_algos cuda       the same on the CUDA backend
 *   vpi2_algos both       both, and CPU against CUDA
 * No fallback can hide: each stream, image, array and payload is made for ONE backend, and the submit names it.
 * Every output buffer is new and filled with a pattern first; an output that keeps it, or is flat, fails. */
#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <vpi/Array.h>
#include <vpi/Context.h>
#include <vpi/Image.h>
#include <vpi/Pyramid.h>
#include <vpi/Status.h>
#include <vpi/Stream.h>
#include <vpi/Version.h>
#include <vpi/WarpMap.h>
#include <vpi/algo/BoxFilter.h>
#include <vpi/algo/ConvertImageFormat.h>
#include <vpi/algo/Convolution.h>
#include <vpi/algo/GaussianFilter.h>
#include <vpi/algo/GaussianPyramid.h>
#include <vpi/algo/HarrisCorners.h>
#include <vpi/algo/MedianFilter.h>
#include <vpi/algo/OpticalFlowPyrLK.h>
#include <vpi/algo/Remap.h>
#include <vpi/algo/Rescale.h>
#include <vpi/algo/StereoDisparity.h>

enum { W = 640, H = 480, N = W * H, MAXPT = 1024, FILL = 0xA5 };
static uint64_t BE; /* the backend under test */
static VPIStream st;
/* The host reads and writes images and arrays through the CPU backend, so memory and context have it too. The stream
 * and every algorithm name only BE: a CUDA test cannot run on the CPU. */
#define MEM (BE | VPI_BACKEND_CPU)
static float *out; /* result of the test, as float, for CPU against CUDA */
static int nout;
static char why[512];

#define TRY(x)                                                                                                         \
    do {                                                                                                               \
        VPIStatus s_ = (x);                                                                                            \
        if (s_ != VPI_SUCCESS) {                                                                                       \
            char m_[VPI_MAX_STATUS_MESSAGE_LENGTH] = "";                                                               \
            vpiGetLastStatusMessage(m_, sizeof m_);                                                                    \
            snprintf(why, sizeof why, "%.60s -> %s: %.300s", #x, vpiStatusGetName(s_), m_);                            \
            return 0;                                                                                                  \
        }                                                                                                              \
    } while (0)

/* ---- input pictures: smooth random texture, defined everywhere, so shifted copies are exact ---- */
static uint32_t hash(int x, int y)
{
    uint32_t h = (uint32_t)x * 374761393u + (uint32_t)y * 668265263u;
    h = (h ^ (h >> 13)) * 1274126177u;
    return h ^ (h >> 16);
}
static float noise(int x, int y, int c)
{
    int X = (x + 65536) / c, Y = (y + 65536) / c;
    float a = (float)((x + 65536) % c) / c, b = (float)((y + 65536) % c) / c;
    a = a * a * (3 - 2 * a);
    b = b * b * (3 - 2 * b);
    float p = hash(X, Y) & 255, q = hash(X + 1, Y) & 255, r = hash(X, Y + 1) & 255, s = hash(X + 1, Y + 1) & 255;
    return (p * (1 - a) + q * a) * (1 - b) + (r * (1 - a) + s * a) * b;
}
static uint8_t tex(int x, int y)
{
    return (uint8_t)(0.55f * noise(x, y, 13) + 0.3f * noise(x + 999, y + 77, 5) + 0.15f * noise(x + 5, y + 3000, 3));
}
static uint8_t A[N];

static int put(VPIImage im, const void *src, int bpp)
{
    VPIImageData d;
    TRY(vpiImageLockData(im, VPI_LOCK_WRITE, VPI_IMAGE_BUFFER_HOST_PITCH_LINEAR, &d));
    VPIImagePlanePitchLinear *p = &d.buffer.pitch.planes[0];
    for (int y = 0; y < p->height; y++)
        memcpy((char *)p->data + (size_t)y * p->pitchBytes, (const char *)src + (size_t)y * p->width * bpp,
               (size_t)p->width * bpp);
    TRY(vpiImageUnlock(im));
    return 1;
}
static int fill(VPIImage im, int bpp)
{
    VPIImageData d;
    TRY(vpiImageLockData(im, VPI_LOCK_WRITE, VPI_IMAGE_BUFFER_HOST_PITCH_LINEAR, &d));
    VPIImagePlanePitchLinear *p = &d.buffer.pitch.planes[0];
    for (int y = 0; y < p->height; y++)
        memset((char *)p->data + (size_t)y * p->pitchBytes, FILL, (size_t)p->width * bpp);
    TRY(vpiImageUnlock(im));
    return 1;
}
/* read back into out[]; kind: 1 = u8, 2 = s16, 3 = 3 x u8 */
static int get(VPIImage im, int kind)
{
    VPIImageData d;
    TRY(vpiImageLockData(im, VPI_LOCK_READ, VPI_IMAGE_BUFFER_HOST_PITCH_LINEAR, &d));
    VPIImagePlanePitchLinear *p = &d.buffer.pitch.planes[0];
    int n = p->width * (kind == 3 ? 3 : 1), same = 1;
    nout = 0;
    for (int y = 0; y < p->height; y++) {
        const uint8_t *r = (const uint8_t *)p->data + (size_t)y * p->pitchBytes;
        for (int x = 0; x < n; x++) {
            out[nout] = kind == 2 ? (float)((const int16_t *)r)[x] : (float)r[x];
            if (out[nout] != out[0])
                same = 0;
            nout++;
        }
    }
    TRY(vpiImageUnlock(im));
    if (same) {
        snprintf(why, sizeof why, "output is flat (value %g)", out[0]);
        return 0;
    }
    return 1;
}
/* compare out[] with ref[], leaving out m border pixels */
static int cmp(const float *ref, int w, int h, int c, int m, float tol)
{
    int bad = 0, n = 0;
    float mx = 0;
    for (int y = m; y < h - m; y++)
        for (int x = m * c; x < (w - m) * c; x++) {
            float e = fabsf(out[y * w * c + x] - ref[y * w * c + x]);
            if (e > mx)
                mx = e;
            if (e > tol)
                bad++;
            n++;
        }
    snprintf(why, sizeof why, "largest difference from the reference %.3g (allowed %g), %d of %d values outside", mx,
             tol, bad, n);
    return bad == 0;
}
static int at(const uint8_t *im, int x, int y, int clamp)
{
    if (clamp) {
        x = x < 0 ? 0 : x >= W ? W - 1 : x;
        y = y < 0 ? 0 : y >= H ? H - 1 : y;
    } else if (x < 0 || y < 0 || x >= W || y >= H)
        return 0;
    return im[y * W + x];
}
static float *R; /* reference */
static void refconv(const float *k, int kw, int kh, int clamp, int flip)
{
    for (int y = 0; y < H; y++)
        for (int x = 0; x < W; x++) {
            double s = 0;
            for (int j = 0; j < kh; j++)
                for (int i = 0; i < kw; i++)
                    s += (double)k[j * kw + i] * (flip ? at(A, x - (i - kw / 2), y - (j - kh / 2), clamp)
                                                       : at(A, x + i - kw / 2, y + j - kh / 2, clamp));
            s = s < 0 ? 0 : s > 255 ? 255 : s;
            R[y * W + x] = (float)s;
        }
}
static float bil(float x, float y)
{
    int X = (int)floorf(x), Y = (int)floorf(y);
    float a = x - X, b = y - Y;
    return (at(A, X, Y, 0) * (1 - a) + at(A, X + 1, Y, 0) * a) * (1 - b) +
           (at(A, X, Y + 1, 0) * (1 - a) + at(A, X + 1, Y + 1, 0) * a) * b;
}

#define IN_OUT(ow, oh)                                                                                                 \
    VPIImage in, o;                                                                                                    \
    TRY(vpiImageCreate(W, H, VPI_IMAGE_FORMAT_U8, MEM, &in));                                                          \
    TRY(vpiImageCreate(ow, oh, VPI_IMAGE_FORMAT_U8, MEM, &o));                                                         \
    if (!put(in, A, 1) || !fill(o, 1))                                                                                 \
    return 0
#define DONE                                                                                                           \
    vpiImageDestroy(in);                                                                                               \
    vpiImageDestroy(o)

static int t_box(void)
{
    IN_OUT(W, H);
    TRY(vpiSubmitBoxFilter(st, BE, in, o, 5, 5, VPI_BORDER_ZERO));
    TRY(vpiStreamSync(st));
    if (!get(o, 1))
        return 0;
    float k[25];
    for (int i = 0; i < 25; i++)
        k[i] = 1 / 25.f;
    refconv(k, 5, 5, 0, 0);
    DONE;
    return cmp(R, W, H, 1, 0, 1.01f);
}
static int t_gauss(void)
{
    IN_OUT(W, H);
    TRY(vpiSubmitGaussianFilter(st, BE, in, o, 7, 7, 1.7f, 1.7f, VPI_BORDER_CLAMP));
    TRY(vpiStreamSync(st));
    if (!get(o, 1))
        return 0;
    float k[49], s = 0;
    for (int i = 0; i < 49; i++)
        s += k[i] = expf(-((i % 7 - 3) * (i % 7 - 3) + (i / 7 - 3) * (i / 7 - 3)) / (2 * 1.7f * 1.7f));
    for (int i = 0; i < 49; i++)
        k[i] /= s;
    refconv(k, 7, 7, 1, 0);
    DONE;
    return cmp(R, W, H, 1, 0, 1.01f);
}
static int t_conv(void)
{ /* not symmetric on purpose: shows which way the kernel is applied */
    static const float k[9] = {0.30f, 0.05f, 0, 0.20f, 0.10f, 0.05f, 0.25f, 0.05f, 0};
    char a[200];
    IN_OUT(W, H);
    TRY(vpiSubmitConvolution(st, BE, in, o, k, 3, 3, VPI_BORDER_ZERO));
    TRY(vpiStreamSync(st));
    if (!get(o, 1))
        return 0;
    DONE;
    refconv(k, 3, 3, 0, 1);
    int f = cmp(R, W, H, 1, 0, 1.01f);
    snprintf(a, sizeof a, "%.190s", why);
    refconv(k, 3, 3, 0, 0);
    int c = cmp(R, W, H, 1, 0, 1.01f);
    if (f == c) {
        snprintf(why, sizeof why, "mirrored kernel: %d, kernel as given: %d (exactly one should fit)", f, c);
        return 0;
    }
    if (f)
        snprintf(why, sizeof why, "%.190s", a);
    strcat(why, f ? "; kernel mirrored, as in a convolution" : "; kernel applied as given");
    return 1;
}
static int t_sep(void)
{
    static const float kx[5] = {0.1f, 0.2f, 0.4f, 0.2f, 0.1f}, ky[3] = {0.25f, 0.5f, 0.25f};
    float k[15];
    IN_OUT(W, H);
    TRY(vpiSubmitSeparableConvolution(st, BE, in, o, kx, 5, ky, 3, VPI_BORDER_CLAMP));
    TRY(vpiStreamSync(st));
    if (!get(o, 1))
        return 0;
    DONE;
    for (int i = 0; i < 15; i++)
        k[i] = ky[i / 5] * kx[i % 5];
    refconv(k, 5, 3, 1, 0);
    return cmp(R, W, H, 1, 0, 1.01f);
}
static int t_rescale(void)
{
    IN_OUT(W / 2, H / 2);
    TRY(vpiSubmitRescale(st, BE, in, o, VPI_INTERP_LINEAR, VPI_BORDER_ZERO, 0));
    TRY(vpiStreamSync(st));
    if (!get(o, 1))
        return 0;
    DONE;
    for (int y = 0; y < H / 2; y++)
        for (int x = 0; x < W / 2; x++)
            R[y * (W / 2) + x] = bil(2 * x + 0.5f, 2 * y + 0.5f);
    return cmp(R, W / 2, H / 2, 1, 1, 1.01f);
}
static int t_format(void)
{ /* BGR -> RGB swaps the outer channels; U8 -> S16 with scale and offset */
    static uint8_t b[N * 3];
    for (int i = 0; i < N; i++) {
        b[3 * i] = A[i];
        b[3 * i + 1] = (uint8_t)(255 - A[i]);
        b[3 * i + 2] = (uint8_t)(A[i] / 2);
    }
    VPIImage p, q, r, s;
    VPIConvertImageFormatParams c;
    TRY(vpiImageCreate(W, H, VPI_IMAGE_FORMAT_U8, MEM, &p));
    TRY(vpiImageCreate(W, H, VPI_IMAGE_FORMAT_S16, MEM, &q));
    if (!put(p, A, 1) || !fill(q, 2))
        return 0;
    TRY(vpiInitConvertImageFormatParams(&c));
    c.scale = 3;
    c.offset = -100;
    TRY(vpiSubmitConvertImageFormat(st, BE, p, q, &c));
    TRY(vpiStreamSync(st));
    if (!get(q, 2))
        return 0;
    for (int i = 0; i < N; i++)
        R[i] = 3.f * A[i] - 100;
    if (!cmp(R, W, H, 1, 0, 0.01f))
        return 0;
    TRY(vpiImageCreate(W, H, VPI_IMAGE_FORMAT_BGR8, MEM, &r));
    TRY(vpiImageCreate(W, H, VPI_IMAGE_FORMAT_RGB8, MEM, &s));
    if (!put(r, b, 3) || !fill(s, 3))
        return 0;
    TRY(vpiSubmitConvertImageFormat(st, BE, r, s, NULL));
    TRY(vpiStreamSync(st));
    if (!get(s, 3))
        return 0;
    for (int i = 0; i < N; i++) {
        R[3 * i] = b[3 * i + 2];
        R[3 * i + 1] = b[3 * i + 1];
        R[3 * i + 2] = b[3 * i];
    }
    vpiImageDestroy(p);
    vpiImageDestroy(q);
    vpiImageDestroy(r);
    vpiImageDestroy(s);
    return cmp(R, W, H, 3, 0, 0.01f);
}
static int t_remap(void)
{
    VPIWarpMap m;
    memset(&m, 0, sizeof m);
    m.grid.numHorizRegions = m.grid.numVertRegions = 1;
    m.grid.regionWidth[0] = W;
    m.grid.regionHeight[0] = H;
    m.grid.horizInterval[0] = m.grid.vertInterval[0] = 1;
    TRY(vpiWarpMapAllocData(&m));
    TRY(vpiWarpMapGenerateIdentity(&m));
    for (int y = 0; y < m.numVertPoints; y++) {
        VPIKeypointF32 *r = (VPIKeypointF32 *)((char *)m.keypoints + (size_t)y * m.pitchBytes);
        for (int x = 0; x < m.numHorizPoints; x++) {
            r[x].x += 3.5f;
            r[x].y += 2.25f;
        }
    }
    VPIPayload p;
    TRY(vpiCreateRemap(BE, &m, &p));
    IN_OUT(W, H);
    TRY(vpiSubmitRemap(st, BE, p, in, o, VPI_INTERP_LINEAR, VPI_BORDER_ZERO, 0));
    TRY(vpiStreamSync(st));
    if (!get(o, 1))
        return 0;
    DONE;
    vpiPayloadDestroy(p);
    vpiWarpMapFreeData(&m);
    for (int y = 0; y < H; y++)
        for (int x = 0; x < W; x++)
            R[y * W + x] = bil(x + 3.5f, y + 2.25f);
    return cmp(R, W, H, 1, 6, 1.51f);
}
static int t_median(void)
{
    IN_OUT(W, H);
    TRY(vpiSubmitMedianFilter(st, BE, in, o, 3, 3, NULL, VPI_BORDER_ZERO));
    TRY(vpiStreamSync(st));
    if (!get(o, 1))
        return 0;
    DONE;
    for (int y = 0; y < H; y++)
        for (int x = 0; x < W; x++) {
            int v[9], n = 0;
            for (int j = -1; j < 2; j++)
                for (int i = -1; i < 2; i++) {
                    int a = at(A, x + i, y + j, 0), t = n++;
                    while (t > 0 && v[t - 1] > a) {
                        v[t] = v[t - 1];
                        t--;
                    }
                    v[t] = a;
                }
            R[y * W + x] = (float)v[4];
        }
    return cmp(R, W, H, 1, 0, 0.01f);
}
static int t_harris(void)
{
    static uint8_t s[N];
    int cx[64], cy[64], n = 0;
    memset(s, 20, N);
    for (int j = 0; j < 3; j++)
        for (int i = 0; i < 4; i++) {
            int x0 = 60 + 140 * i, y0 = 60 + 130 * j;
            for (int y = y0; y < y0 + 60; y++)
                memset(s + y * W + x0, 220, 70);
            int X[2] = {x0, x0 + 69}, Y[2] = {y0, y0 + 59};
            for (int k = 0; k < 4; k++) {
                cx[n] = X[k & 1];
                cy[n++] = Y[k >> 1];
            }
        }
    VPIImage in;
    VPIArray kp, sc;
    VPIPayload p;
    VPIHarrisCornerDetectorParams hp;
    VPIArrayData d;
    TRY(vpiImageCreate(W, H, VPI_IMAGE_FORMAT_U8, MEM, &in));
    if (!put(in, s, 1))
        return 0;
    TRY(vpiArrayCreate(8192, VPI_ARRAY_TYPE_KEYPOINT_F32, MEM, &kp));
    TRY(vpiArrayCreate(8192, VPI_ARRAY_TYPE_U32, MEM, &sc));
    TRY(vpiCreateHarrisCornerDetector(BE, W, H, &p));
    TRY(vpiInitHarrisCornerDetectorParams(&hp));
    TRY(vpiSubmitHarrisCornerDetector(st, BE, p, in, kp, sc, &hp));
    TRY(vpiStreamSync(st));
    TRY(vpiArrayLockData(kp, VPI_LOCK_READ, VPI_ARRAY_BUFFER_HOST_AOS, &d));
    int f = *d.buffer.aos.sizePointer, hit = 0, stray = 0;
    const VPIKeypointF32 *k = d.buffer.aos.data;
    for (int i = 0; i < n; i++) {
        int ok = 0;
        for (int q = 0; q < f; q++)
            if (fabsf(k[q].x - cx[i]) <= 3 && fabsf(k[q].y - cy[i]) <= 3)
                ok = 1;
        hit += ok;
        out[i] = (float)ok;
    }
    for (int q = 0; q < f; q++) {
        int ok = 0;
        for (int i = 0; i < n; i++)
            if (fabsf(k[q].x - cx[i]) <= 3 && fabsf(k[q].y - cy[i]) <= 3)
                ok = 1;
        stray += !ok;
    }
    nout = n;
    TRY(vpiArrayUnlock(kp));
    vpiImageDestroy(in);
    vpiArrayDestroy(kp);
    vpiArrayDestroy(sc);
    vpiPayloadDestroy(p);
    snprintf(why, sizeof why, "%d of %d true corners found, %d found elsewhere", hit, n, stray);
    return hit == n && stray == 0;
}
static int t_lk(void)
{
    static uint8_t s[N];
    const int DX = 5, DY = -3;
    for (int y = 0; y < H; y++)
        for (int x = 0; x < W; x++)
            s[y * W + x] = tex(x - DX, y - DY); /* picture moved by (DX,DY) */
    VPIImage a, b;
    VPIPyramid pa, pb;
    VPIArray p0, p1, ts;
    VPIPayload pl;
    VPIOpticalFlowPyrLKParams lp;
    VPIArrayData d, e;
    TRY(vpiImageCreate(W, H, VPI_IMAGE_FORMAT_U8, MEM, &a));
    TRY(vpiImageCreate(W, H, VPI_IMAGE_FORMAT_U8, MEM, &b));
    if (!put(a, A, 1) || !put(b, s, 1))
        return 0;
    TRY(vpiPyramidCreate(W, H, VPI_IMAGE_FORMAT_U8, 4, 0.5f, MEM, &pa));
    TRY(vpiPyramidCreate(W, H, VPI_IMAGE_FORMAT_U8, 4, 0.5f, MEM, &pb));
    TRY(vpiSubmitGaussianPyramidGenerator(st, BE, a, pa, VPI_BORDER_CLAMP));
    TRY(vpiSubmitGaussianPyramidGenerator(st, BE, b, pb, VPI_BORDER_CLAMP));
    TRY(vpiArrayCreate(MAXPT, VPI_ARRAY_TYPE_KEYPOINT_F32, MEM, &p0));
    TRY(vpiArrayCreate(MAXPT, VPI_ARRAY_TYPE_KEYPOINT_F32, MEM, &p1));
    TRY(vpiArrayCreate(MAXPT, VPI_ARRAY_TYPE_U8, MEM, &ts));
    TRY(vpiArrayLockData(p0, VPI_LOCK_WRITE, VPI_ARRAY_BUFFER_HOST_AOS, &d));
    int n = 0;
    for (int y = 60; y < H - 60; y += 40)
        for (int x = 60; x < W - 60; x += 40) {
            ((VPIKeypointF32 *)d.buffer.aos.data)[n].x = (float)x;
            ((VPIKeypointF32 *)d.buffer.aos.data)[n++].y = (float)y;
        }
    *d.buffer.aos.sizePointer = n;
    TRY(vpiArrayUnlock(p0));
    TRY(vpiCreateOpticalFlowPyrLK(BE, W, H, VPI_IMAGE_FORMAT_U8, 4, 0.5f, &pl));
    TRY(vpiInitOpticalFlowPyrLKParams(&lp));
    TRY(vpiSubmitOpticalFlowPyrLK(st, BE, pl, pa, pb, p0, p1, ts, &lp));
    TRY(vpiStreamSync(st));
    TRY(vpiArrayLockData(p1, VPI_LOCK_READ, VPI_ARRAY_BUFFER_HOST_AOS, &d));
    TRY(vpiArrayLockData(ts, VPI_LOCK_READ, VPI_ARRAY_BUFFER_HOST_AOS, &e));
    int got = *d.buffer.aos.sizePointer, ok = 0, i = 0;
    float mx = 0;
    nout = 0;
    for (int y = 60; y < H - 60; y += 40)
        for (int x = 60; x < W - 60; x += 40, i++) {
            VPIKeypointF32 q = ((VPIKeypointF32 *)d.buffer.aos.data)[i];
            int lost = ((uint8_t *)e.buffer.aos.data)[i];
            float er = fmaxf(fabsf(q.x - x - DX), fabsf(q.y - y - DY));
            out[nout++] = q.x;
            out[nout++] = q.y;
            if (!lost && er < 0.25f)
                ok++;
            if (!lost && er > mx)
                mx = er;
        }
    TRY(vpiArrayUnlock(p1));
    TRY(vpiArrayUnlock(ts));
    vpiImageDestroy(a);
    vpiImageDestroy(b);
    vpiPyramidDestroy(pa);
    vpiPyramidDestroy(pb);
    vpiArrayDestroy(p0);
    vpiArrayDestroy(p1);
    vpiArrayDestroy(ts);
    vpiPayloadDestroy(pl);
    snprintf(why, sizeof why, "%d of %d points follow the true move (%d,%d) within 0.25 px, largest error %.3g px", ok,
             n, DX, DY, mx);
    return got == n && ok == n;
}
/* The first 64 columns (the largest disparity) can have no partner in the other picture, so their result is not
 * defined. They, and 10 more pixels at each edge for the matching window, are not compared. */
enum { STEREO_EDGE = 10, STEREO_LEFT = 64 + STEREO_EDGE };
static int t_stereo(void)
{
    const int D = 8;
    static uint8_t r[N];
    for (int y = 0; y < H; y++)
        for (int x = 0; x < W; x++)
            r[y * W + x] = tex(x + D, y);
    VPIImage a, b, o;
    VPIPayload p;
    VPIStereoDisparityEstimatorCreationParams cp;
    VPIStereoDisparityEstimatorParams sp;
    TRY(vpiImageCreate(W, H, VPI_IMAGE_FORMAT_U8, MEM, &a));
    TRY(vpiImageCreate(W, H, VPI_IMAGE_FORMAT_U8, MEM, &b));
    TRY(vpiImageCreate(W, H, VPI_IMAGE_FORMAT_S16, MEM, &o));
    if (!put(a, A, 1) || !put(b, r, 1) || !fill(o, 2))
        return 0;
    TRY(vpiInitStereoDisparityEstimatorCreationParams(&cp));
    cp.maxDisparity = 64;
    TRY(vpiInitStereoDisparityEstimatorParams(&sp));
    sp.maxDisparity = 64;
    TRY(vpiCreateStereoDisparityEstimator(BE, W, H, VPI_IMAGE_FORMAT_U8, &cp, &p));
    TRY(vpiSubmitStereoDisparityEstimator(st, BE, p, a, b, o, NULL, &sp));
    TRY(vpiStreamSync(st));
    if (!get(o, 2))
        return 0;
    int n = 0, ok = 0;
    for (int y = STEREO_EDGE; y < H - STEREO_EDGE; y++)
        for (int x = STEREO_LEFT; x < W - STEREO_EDGE; x++, n++)
            if (fabsf(out[y * W + x] / 32 - D) <= 0.5f)
                ok++;
    vpiImageDestroy(a);
    vpiImageDestroy(b);
    vpiImageDestroy(o);
    vpiPayloadDestroy(p);
    nout = 0; /* keep only the compared pixels for CPU against CUDA */
    for (int y = STEREO_EDGE; y < H - STEREO_EDGE; y++)
        for (int x = STEREO_LEFT; x < W - STEREO_EDGE; x++)
            out[nout++] = out[y * W + x];
    snprintf(why, sizeof why,
             "%.2f %% of the pixels show the true disparity %d within 0.5 px (left %d columns and %d px at the other "
             "edges left out)",
             100.0 * ok / n, D, STEREO_LEFT, STEREO_EDGE);
    return ok >= 0.95 * n;
}

/* tol: allowed CPU/CUDA difference per value; share: how many values may differ more (NVIDIA's release notes say the
 * stereo results of the two backends differ, so there only the comparison with the truth counts) */
static const struct {
    const char *name;
    int (*run)(void);
    float tol, share;
} T[] = {{"box_filter", t_box, 1.01f, 0},
         {"gaussian_filter", t_gauss, 1.01f, 0},
         {"convolution", t_conv, 1.01f, 0},
         {"separable_convolution", t_sep, 1.01f, 0},
         {"rescale", t_rescale, 1.01f, 0},
         {"convert_format", t_format, 0.01f, 0},
         {"remap", t_remap, 2.01f, 0},
         {"median_filter", t_median, 0.01f, 0},
         {"harris_corners", t_harris, 0.01f, 0},
         {"optical_flow_pyrlk", t_lk, 0.3f, 0},
         {"stereo_disparity", t_stereo, 16.01f, 0.10f}};
enum { NT = sizeof T / sizeof T[0] };

static int start(uint64_t be, VPIContext *c)
{
    uint64_t f = 0;
    BE = be;
    TRY(vpiContextCreate(be | VPI_BACKEND_CPU, c));
    TRY(vpiContextSetCurrent(*c));
    TRY(vpiContextGetFlags(*c, &f));
    if (!(f & be)) {
        snprintf(why, sizeof why, "the backend is not in the context (flags 0x%llx)", (unsigned long long)f);
        return 0;
    }
    TRY(vpiStreamCreate(be, &st));
    return 1;
}
int main(int argc, char **argv)
{
    setvbuf(stdout, NULL, _IOLBF, 0);
    const char *mode = argc > 1 ? argv[1] : "cpu", *only = argc > 2 ? argv[2] : NULL;
    int fails = 0, ran = 0, two = !strcmp(mode, "both");
    static float *keep[NT];
    static int kn[NT];
    if (!two && strcmp(mode, "cpu") && strcmp(mode, "cuda")) {
        fprintf(stderr, "usage: %s cpu|cuda|both [algorithm]\n", argv[0]);
        return 2;
    }
    for (int y = 0; y < H; y++)
        for (int x = 0; x < W; x++)
            A[y * W + x] = tex(x, y);
    out = malloc(sizeof *out * N * 3);
    R = malloc(sizeof *R * N * 3);
    printf("VPI library %u.%u.%u\n", vpiGetVersion() / 1000000, vpiGetVersion() / 10000 % 100,
           vpiGetVersion() / 100 % 100);
    for (int pass = 0; pass < 1 + two; pass++) {
        int cuda = two ? pass : !strcmp(mode, "cuda");
        const char *b = cuda ? "CUDA" : "CPU";
        VPIContext c;
        if (!start(cuda ? VPI_BACKEND_CUDA : VPI_BACKEND_CPU, &c)) {
            printf("FAIL %s backend does not start: %s\n", b, why);
            fflush(stdout);
            _exit(3);
        }
        for (int i = 0; i < NT; i++) {
            if (only && strcmp(only, T[i].name))
                continue;
            for (int k = 0; k < N * 3; k++)
                out[k] = -9999;
            why[0] = 0;
            nout = 0;
            int ok = T[i].run();
            ran++;
            fails += !ok;
            printf("%s %-4s %-22s %s\n", ok ? "PASS" : "FAIL", b, T[i].name, why);
            if (two && !pass && ok) {
                keep[i] = malloc(sizeof(float) * nout);
                memcpy(keep[i], out, sizeof(float) * nout);
                kn[i] = nout;
            }
            if (two && pass && ok && keep[i]) {
                int bad = kn[i] != nout;
                float mx = 0;
                int n = 0;
                if (!bad)
                    for (int k = 0; k < nout; k++) {
                        float e = fabsf(out[k] - keep[i][k]);
                        if (e > mx)
                            mx = e;
                        if (e > T[i].tol)
                            n++;
                    }
                bad |= n > T[i].share * nout;
                fails += bad;
                printf("%s CPU against CUDA %-10s %s: largest difference %g, %d of %d above %g\n",
                       bad ? "FAIL" : "PASS", "", T[i].name, mx, n, nout, T[i].tol);
            }
        }
        vpiStreamDestroy(st);
        vpiContextDestroy(c);
    }
    printf("RESULT %s: %d algorithm runs, %d failures\n", fails || !ran ? "FAIL" : "PASS", ran, fails);
    return fails || !ran;
}
