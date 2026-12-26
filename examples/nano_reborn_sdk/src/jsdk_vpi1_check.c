/* SPDX-License-Identifier: MIT
 * Nano Reborn SDK kit: VPI 1.2.3 (JetPack 4.6.1 and later 4.6 releases have VPI 1.2) in the R32
 * island process.  Run only through /opt/nano-reborn/sdk-kit/bin/jsdk-vpi1-run (R32 G3 + island libraries, ld.so
 * --inhibit-cache, clean environment); the maps audit linked in reports every NVIDIA object mapped at exit.
 *
 *   jsdk_vpi1_check [--cpu-only]
 *
 * Per algorithm (box 5x5, convolution 3x3, gaussian 5x5, rescale 1/2) and per backend (CPU, CUDA):
 * - a fresh input image and a fresh output image per run; the output is filled with a sentinel value (77) before the
 *   submit, so a backend that runs no kernel leaves it unchanged (a reused output
 *   buffer could still hold the CPU result);
 * - "written" = less than 20 % of the output still equals the sentinel and the output is not uniform (std > 1);
 * - CPU box and convolution are checked against a C reference (max |diff| <= 1); CUDA against the CPU backend's fresh
 *   output (max |diff| <= 1).
 * Prints JSDK_VPI1={...}; exit 0 when every algorithm passes on both backends (CPU only with --cpu-only).
 */
#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include <vpi/Image.h>
#include <vpi/Status.h>
#include <vpi/Stream.h>
#include <vpi/algo/BoxFilter.h>
#include <vpi/algo/Convolution.h>
#include <vpi/algo/GaussianFilter.h>
#include <vpi/algo/Rescale.h>

#define W 320
#define H 240
#define SENTINEL 77

enum { A_BOX, A_CONV, A_GAUSS, A_RESCALE, A_N };
static const char *const names[A_N] = {"box_filter", "convolution", "gaussian_filter", "rescale"};
static const float k3[9] = {1 / 16.f, 2 / 16.f, 1 / 16.f, 2 / 16.f, 4 / 16.f, 2 / 16.f, 1 / 16.f, 2 / 16.f, 1 / 16.f};
static uint8_t src[H][W];
static char err[A_N][2][512];

static void pattern(void) {
    uint32_t s = 12345u;
    for (int y = 0; y < H; y++)
        for (int x = 0; x < W; x++) {
            s = s * 1664525u + 1013904223u;
            double sm = (sin(x / 9.0) + cos(y / 7.0)) * 60 + 128;
            src[y][x] = (uint8_t)(((int)(s >> 24) + (int)sm) / 2);
        }
}

static int out_w(int a) { return a == A_RESCALE ? W / 2 : W; }
static int out_h(int a) { return a == A_RESCALE ? H / 2 : H; }

/* fill (sentinel or the pattern) / read back an U8 image through a host lock */
static VPIStatus put(VPIImage img, int w, int h, const uint8_t *data, int fill) {
    VPIImageData d;
    VPIStatus st = vpiImageLock(img, VPI_LOCK_WRITE, &d);
    if (st != VPI_SUCCESS) return st;
    for (int y = 0; y < h; y++) {
        uint8_t *row = (uint8_t *)d.planes[0].data + (size_t)y * d.planes[0].pitchBytes;
        if (data) memcpy(row, data + (size_t)y * w, w);
        else memset(row, fill, w);
    }
    return vpiImageUnlock(img);
}

static VPIStatus get(VPIImage img, int w, int h, uint8_t *out) {
    VPIImageData d;
    VPIStatus st = vpiImageLock(img, VPI_LOCK_READ, &d);
    if (st != VPI_SUCCESS) return st;
    for (int y = 0; y < h; y++) memcpy(out + (size_t)y * w, (uint8_t *)d.planes[0].data + (size_t)y * d.planes[0].pitchBytes, w);
    return vpiImageUnlock(img);
}

/* one algorithm on one backend, all objects fresh; returns 0 and fills out on success */
static int run(int a, uint32_t backend, int bi, uint8_t *out) {
    VPIStream stream = NULL;
    VPIImage in = NULL, o = NULL;
    VPIStatus st;
    char msg[VPI_MAX_STATUS_MESSAGE_LENGTH];
#define TRY(x)                                                                                      \
    do {                                                                                            \
        st = (x);                                                                                   \
        if (st != VPI_SUCCESS) {                                                                    \
            vpiGetLastStatusMessage(msg, sizeof msg);                                               \
            snprintf(err[a][bi], sizeof err[a][bi], "%.60s: %.40s: %.300s", #x, vpiStatusGetName(st), msg); \
            for (char *q = err[a][bi]; *q; q++)                                                     \
                if (*q == '"' || *q == '\\' || (unsigned char)*q < 32) *q = '\'';                     \
            goto done;                                                                              \
        }                                                                                           \
    } while (0)
    TRY(vpiStreamCreate(backend, &stream));
    TRY(vpiImageCreate(W, H, VPI_IMAGE_FORMAT_U8, 0, &in));
    TRY(vpiImageCreate(out_w(a), out_h(a), VPI_IMAGE_FORMAT_U8, 0, &o));
    TRY(put(in, W, H, &src[0][0], 0));
    TRY(put(o, out_w(a), out_h(a), NULL, SENTINEL));
    switch (a) {
    case A_BOX: TRY(vpiSubmitBoxFilter(stream, backend, in, o, 5, 5, VPI_BORDER_ZERO)); break;
    case A_CONV: TRY(vpiSubmitConvolution(stream, backend, in, o, k3, 3, 3, VPI_BORDER_ZERO)); break;
    case A_GAUSS: TRY(vpiSubmitGaussianFilter(stream, backend, in, o, 5, 5, 1.5f, 1.5f, VPI_BORDER_ZERO)); break;
    default: TRY(vpiSubmitRescale(stream, backend, in, o, VPI_INTERP_LINEAR, VPI_BORDER_CLAMP, 0)); break;
    }
    TRY(vpiStreamSync(stream));
    TRY(get(o, out_w(a), out_h(a), out));
done:
    if (stream) vpiStreamDestroy(stream);
    if (in) vpiImageDestroy(in);
    if (o) vpiImageDestroy(o);
    return st == VPI_SUCCESS ? 0 : -1;
#undef TRY
}

static int ref_px(int a, int y, int x) { /* C reference for box (ZERO border, k 5) and conv (ZERO border, k3) */
    double s = 0;
    int r = a == A_BOX ? 2 : 1;
    for (int dy = -r; dy <= r; dy++)
        for (int dx = -r; dx <= r; dx++) {
            int yy = y + dy, xx = x + dx;
            double v = (yy < 0 || yy >= H || xx < 0 || xx >= W) ? 0 : src[yy][xx];
            s += a == A_BOX ? v / 25.0 : v * k3[(dy + 1) * 3 + dx + 1];
        }
    return (int)lrint(s);
}

static void stats(const uint8_t *p, int n, double *sd, double *sent) {
    double m = 0, q = 0;
    int c = 0;
    for (int i = 0; i < n; i++) {
        m += p[i];
        q += (double)p[i] * p[i];
        c += p[i] == SENTINEL;
    }
    m /= n;
    *sd = sqrt(q / n - m * m > 0 ? q / n - m * m : 0);
    *sent = (double)c / n;
}

int main(int argc, char **argv) {
    /* An R32 library prints "NVMEDIA_ARRAY: 53, Version 2.1" / "NVMEDIA_VPI : 172, Version 2.4" to stdout
     * when the CUDA backend first runs, which would land inside the JSON line.  The record is built in memory
     * and written once at the end, on its own line, and (--json FILE) to a file the batch reads. */
    int cpu_only = 0;
    const char *json_path = NULL;
    for (int i = 1; i < argc; i++) {
        if (!strcmp(argv[i], "--cpu-only")) cpu_only = 1;
        else if (!strcmp(argv[i], "--json") && i + 1 < argc) json_path = argv[++i];
    }
    static uint8_t outc[H * W], outg[H * W];
    int all = 1;
    char *jbuf = NULL;
    size_t jlen = 0;
    FILE *js = open_memstream(&jbuf, &jlen);
    if (!js) return 2;
    pattern();
    fprintf(js, "{\"vpi\":\"1.2\",\"sentinel\":%d,\"algorithms\":{", SENTINEL);
    for (int a = 0; a < A_N; a++) {
        int n = out_w(a) * out_h(a), refd = -1, gd = -1;
        double sdc = 0, sc = 1, sdg = 0, sg = 1;
        int rc = run(a, VPI_BACKEND_CPU, 0, outc);
        int wc = 0, okc = 0, wg = 0, okg = 0, rg = -1;
        if (!rc) {
            stats(outc, n, &sdc, &sc);
            wc = sc < 0.2 && sdc > 1.0;
            okc = wc;
            if (a == A_BOX || a == A_CONV) {
                refd = 0;
                for (int y = 0; y < H; y++)
                    for (int x = 0; x < W; x++) {
                        int d = abs(outc[y * W + x] - ref_px(a, y, x));
                        if (d > refd) refd = d;
                    }
                okc = wc && refd <= 1;
            }
        }
        if (!cpu_only) {
            rg = run(a, VPI_BACKEND_CUDA, 1, outg);
            if (!rg) {
                stats(outg, n, &sdg, &sg);
                wg = sg < 0.2 && sdg > 1.0;
                gd = 0;
                for (int i = 0; i < n; i++) {
                    int d = abs(outg[i] - outc[i]);
                    if (d > gd) gd = d;
                }
                okg = wg && !rc && gd <= 1;
            }
        }
        int pass = okc && (cpu_only || okg);
        all &= pass;
        fprintf(js, "%s\"%s\":{\"cpu\":{\"rc\":%d,\"std\":%.3f,\"sentinel_fraction\":%.4f,\"written\":%s,\"vs_c_reference_max_diff\":%d,"
               "\"ok\":%s,\"error\":\"%s\"},",
               a ? "," : "", names[a], rc, sdc, sc, wc ? "true" : "false", refd, okc ? "true" : "false", err[a][0]);
        fprintf(js, "\"cuda\":{\"run\":%s,\"rc\":%d,\"std\":%.3f,\"sentinel_fraction\":%.4f,\"written\":%s,\"vs_cpu_max_diff\":%d,"
               "\"ok\":%s,\"error\":\"%s\"},\"pass\":%s}",
               cpu_only ? "false" : "true", rg, sdg, sg, wg ? "true" : "false", gd, okg ? "true" : "false", err[a][1],
               pass ? "true" : "false");
    }
    fprintf(js, "},\"cpu_only\":%s,\"pass\":%s}", cpu_only ? "true" : "false", all ? "true" : "false");
    fclose(js);
    fflush(stdout);
    printf("\nJSDK_VPI1=%s\n", jbuf);
    fflush(stdout);
    if (json_path) {
        FILE *f = fopen(json_path, "w");
        if (!f || fprintf(f, "%s\n", jbuf) < 0 || fclose(f)) { fprintf(stderr, "jsdk_vpi1_check: cannot write %s\n", json_path); return 2; }
    }
    free(jbuf);
    return all ? 0 : 1;
}
