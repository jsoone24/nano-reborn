/* SPDX-License-Identifier: MIT
 * Nano Reborn SDK kit: VPI 1.2.3 stereo disparity, KLT tracker and
 * remap in the R32 island process, CUDA against CPU and against an analytic truth.  Run only through
 * /opt/nano-reborn/sdk-kit/bin/jsdk-vpi1-run (R32 G3 + island libraries); the maps audit linked in reports every NVIDIA object
 * mapped at exit.
 *
 *   jsdk_vpi1_algos [--only stereo|klt|remap] [--cpu-only] [--json FILE]
 *
 * Inputs are synthetic, so the right answer is known:
 * - stereo: a random-texture left image (Y16_ER, values 0..255) and a right image shifted by D = 8 pixels
 *   (right(x) = left(x + D)); truth disparity D everywhere (Q10.5: D * 32).  maxDisparity 64, windowSize 5.  The CPU
 *   backend takes no confidence map; CUDA writes one (U16).  The output is filled with a sentinel (0xBEEF) first.
 *   Per backend: fraction of interior pixels within 1 pixel of D ("accuracy"); CUDA also against CPU (agreement).
 * - klt: a smooth textured U8 frame and the same frame moved by (DX, DY) = (3, 2) pixels; one 32x32 box at (140, 100)
 *   with template update requested (the stock sample's first frame).  Truth (143, 102).  The output
 *   box has already moved by the estimate, so the two must not be added.  The tracked position is the output box translation when the
 *   box moved (> 0.01 px), else input box + estimate (the stock sample's box * prediction); the output box, the
 *   estimate and whether input + estimate equals the output box (within 0.01 px) are recorded separately.
 * - remap: a dense warp map (one region, interval 1) with keypoint (x + 5, y + 3) for output pixel (x, y), NEAREST,
 *   ZERO border; checked against a C reference over the pixels whose source is inside the image.
 * Pass per algorithm: CPU and CUDA each within tolerance of the truth, and CUDA within tolerance of CPU.  A backend the
 * library rejects for an algorithm is reported with its status text (rc -1), never skipped silently.
 * Prints JSDK_VPI1_ALGOS={...} on its own line; exit 0 when every selected algorithm passes.
 */
#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include <vpi/Array.h>
#include <vpi/Image.h>
#include <vpi/Status.h>
#include <vpi/Stream.h>
#include <vpi/WarpMap.h>
#include <vpi/algo/KLTFeatureTracker.h>
#include <vpi/algo/Remap.h>
#include <vpi/algo/StereoDisparity.h>

#define W 320
#define H 240
#define SD_D 8
#define SD_MAX 64
#define SD_WIN 5
#define SENT16 0xBEEF
#define SENT8 77
#define KLT_X 140
#define KLT_Y 100
#define KLT_S 32
#define KLT_DX 3
#define KLT_DY 2
#define RM_DX 5
#define RM_DY 3

enum { A_STEREO, A_KLT, A_REMAP, A_N };
static const char *const names[A_N] = {"stereo_disparity", "klt_tracker", "remap"};
static char err[A_N][2][512];
static uint16_t sl[H][W], sr[H][W], dsp[2][H][W], conf[H][W];
static uint8_t kt[H][W], kr[H][W], rin[H][W], rout[2][H][W];
static float klt_pos[2][2], klt_obox[2][2], klt_est[2][2];
static int klt_moved[2], klt_consistent[2];
static int klt_status[2];
static double conf_mean;

static uint32_t rng = 12345u;
static uint32_t rnd(void) { rng = rng * 1664525u + 1013904223u; return rng >> 24; }

static void inputs(void) {
    for (int y = 0; y < H; y++)
        for (int x = 0; x < W; x++) sl[y][x] = (uint16_t)rnd();
    for (int y = 0; y < H; y++)
        for (int x = 0; x < W; x++) sr[y][x] = x + SD_D < W ? sl[y][x + SD_D] : (uint16_t)rnd();
    /* KLT: smooth texture (gradients everywhere), moved by an integer shift so the reference is exact */
    static uint8_t big[H + 16][W + 16];
    for (int y = 0; y < H + 16; y++)
        for (int x = 0; x < W + 16; x++)
            big[y][x] = (uint8_t)lrint(128 + 50 * sin(x / 5.0) * cos(y / 7.0) + 40 * sin((x + 2 * y) / 11.0) +
                                       20 * cos((3 * x - y) / 6.0));
    for (int y = 0; y < H; y++)
        for (int x = 0; x < W; x++) {
            kt[y][x] = big[y + 8][x + 8];
            kr[y][x] = big[y + 8 - KLT_DY][x + 8 - KLT_DX];   /* content at (x, y) of kt appears at (x + DX, y + DY) */
            rin[y][x] = (uint8_t)rnd();
        }
}

/* copy rows in/out of a host lock */
static VPIStatus put(VPIImage img, const void *data, int bpp, int fill16) {
    VPIImageData d;
    VPIStatus st = vpiImageLock(img, VPI_LOCK_WRITE, &d);
    if (st != VPI_SUCCESS) return st;
    for (int y = 0; y < H; y++) {
        uint8_t *row = (uint8_t *)d.planes[0].data + (size_t)y * d.planes[0].pitchBytes;
        if (data) memcpy(row, (const uint8_t *)data + (size_t)y * W * bpp, (size_t)W * bpp);
        else if (bpp == 2) for (int x = 0; x < W; x++) ((uint16_t *)row)[x] = (uint16_t)fill16;
        else memset(row, fill16, W);
    }
    return vpiImageUnlock(img);
}

static VPIStatus get(VPIImage img, void *out, int bpp) {
    VPIImageData d;
    VPIStatus st = vpiImageLock(img, VPI_LOCK_READ, &d);
    if (st != VPI_SUCCESS) return st;
    for (int y = 0; y < H; y++)
        memcpy((uint8_t *)out + (size_t)y * W * bpp, (uint8_t *)d.planes[0].data + (size_t)y * d.planes[0].pitchBytes,
               (size_t)W * bpp);
    return vpiImageUnlock(img);
}

#define TRY(x)                                                                                              \
    do {                                                                                                    \
        st = (x);                                                                                           \
        if (st != VPI_SUCCESS) {                                                                            \
            char msg_[VPI_MAX_STATUS_MESSAGE_LENGTH];                                                       \
            vpiGetLastStatusMessage(msg_, sizeof msg_);                                                     \
            snprintf(err[a][bi], sizeof err[a][bi], "%.60s: %.40s: %.300s", #x, vpiStatusGetName(st), msg_); \
            for (char *q = err[a][bi]; *q; q++)                                                             \
                if (*q == '"' || *q == '\\' || (unsigned char)*q < 32) *q = '\'';                             \
            goto done;                                                                                      \
        }                                                                                                   \
    } while (0)

static int run_stereo(uint32_t backend, int bi) {
    const int a = A_STEREO;
    VPIStream stream = NULL;
    VPIImage l = NULL, r = NULL, o = NULL, c = NULL;
    VPIPayload pl = NULL;
    VPIStatus st;
    VPIStereoDisparityEstimatorCreationParams cp;
    VPIStereoDisparityEstimatorParams p;
    TRY(vpiStreamCreate(backend, &stream));
    TRY(vpiInitStereoDisparityEstimatorCreationParams(&cp));
    cp.maxDisparity = SD_MAX;
    TRY(vpiCreateStereoDisparityEstimator(backend, W, H, VPI_IMAGE_FORMAT_Y16_ER, &cp, &pl));
    TRY(vpiInitStereoDisparityEstimatorParams(&p));
    p.maxDisparity = SD_MAX;
    p.windowSize = SD_WIN;
    TRY(vpiImageCreate(W, H, VPI_IMAGE_FORMAT_Y16_ER, 0, &l));
    TRY(vpiImageCreate(W, H, VPI_IMAGE_FORMAT_Y16_ER, 0, &r));
    TRY(vpiImageCreate(W, H, VPI_IMAGE_FORMAT_U16, 0, &o));
    if (backend == VPI_BACKEND_CUDA) TRY(vpiImageCreate(W, H, VPI_IMAGE_FORMAT_U16, 0, &c));
    TRY(put(l, sl, 2, 0));
    TRY(put(r, sr, 2, 0));
    TRY(put(o, NULL, 2, SENT16));
    if (c) TRY(put(c, NULL, 2, 0));
    TRY(vpiSubmitStereoDisparityEstimator(stream, backend, pl, l, r, o, c, &p));
    TRY(vpiStreamSync(stream));
    TRY(get(o, dsp[bi], 2));
    if (c) {
        TRY(get(c, conf, 2));
        double s = 0;
        for (int y = 0; y < H; y++)
            for (int x = 0; x < W; x++) s += conf[y][x];
        conf_mean = s / (W * H);
    }
done:
    if (stream) vpiStreamDestroy(stream);
    if (pl) vpiPayloadDestroy(pl);
    if (l) vpiImageDestroy(l);
    if (r) vpiImageDestroy(r);
    if (o) vpiImageDestroy(o);
    if (c) vpiImageDestroy(c);
    return st == VPI_SUCCESS ? 0 : -1;
}

static int run_klt(uint32_t backend, int bi) {
    const int a = A_KLT;
    VPIStream stream = NULL;
    VPIImage t = NULL, r = NULL;
    VPIArray ib = NULL, ip = NULL, ob = NULL, oe = NULL;
    VPIPayload pl = NULL;
    VPIStatus st;
    VPIKLTFeatureTrackerParams p;
    static VPIKLTTrackedBoundingBox box[1];
    static VPIHomographyTransform2D pred[1];
    int32_t nbox = 1, npred = 1;
    VPIArrayData bd, pd, obd, oed;
    memset(box, 0, sizeof box);
    memset(pred, 0, sizeof pred);
    box[0].bbox.xform.mat3[0][0] = box[0].bbox.xform.mat3[1][1] = box[0].bbox.xform.mat3[2][2] = 1;
    box[0].bbox.xform.mat3[0][2] = KLT_X;
    box[0].bbox.xform.mat3[1][2] = KLT_Y;
    box[0].bbox.width = box[0].bbox.height = KLT_S;
    box[0].trackingStatus = 0;
    box[0].templateStatus = 1;
    pred[0].mat3[0][0] = pred[0].mat3[1][1] = pred[0].mat3[2][2] = 1;
    klt_status[bi] = -1;
    TRY(vpiStreamCreate(backend, &stream));
    TRY(vpiImageCreate(W, H, VPI_IMAGE_FORMAT_U8, 0, &t));
    TRY(vpiImageCreate(W, H, VPI_IMAGE_FORMAT_U8, 0, &r));
    TRY(put(t, kt, 1, 0));
    TRY(put(r, kr, 1, 0));
    memset(&bd, 0, sizeof bd);
    bd.type = VPI_ARRAY_TYPE_KLT_TRACKED_BOUNDING_BOX;
    bd.capacity = 1;
    bd.sizePointer = &nbox;
    bd.data = box;
    TRY(vpiArrayCreateHostMemWrapper(&bd, 0, &ib));
    memset(&pd, 0, sizeof pd);
    pd.type = VPI_ARRAY_TYPE_HOMOGRAPHY_TRANSFORM_2D;
    pd.capacity = 1;
    pd.sizePointer = &npred;
    pd.data = pred;
    TRY(vpiArrayCreateHostMemWrapper(&pd, 0, &ip));
    TRY(vpiArrayCreate(8, VPI_ARRAY_TYPE_KLT_TRACKED_BOUNDING_BOX, 0, &ob));
    TRY(vpiArrayCreate(8, VPI_ARRAY_TYPE_HOMOGRAPHY_TRANSFORM_2D, 0, &oe));
    TRY(vpiCreateKLTFeatureTracker(backend, W, H, VPI_IMAGE_FORMAT_U8, NULL, &pl));
    TRY(vpiInitKLTFeatureTrackerParams(&p));
    TRY(vpiSubmitKLTFeatureTracker(stream, backend, pl, t, ib, ip, r, ob, oe, &p));
    TRY(vpiStreamSync(stream));
    TRY(vpiArrayLock(ob, VPI_LOCK_READ, &obd));
    TRY(vpiArrayLock(oe, VPI_LOCK_READ, &oed));
    {
        const VPIKLTTrackedBoundingBox *u = (const VPIKLTTrackedBoundingBox *)obd.data;
        const VPIHomographyTransform2D *e = (const VPIHomographyTransform2D *)oed.data;
        klt_status[bi] = u[0].trackingStatus;
        klt_obox[bi][0] = u[0].bbox.xform.mat3[0][2];
        klt_obox[bi][1] = u[0].bbox.xform.mat3[1][2];
        klt_est[bi][0] = e[0].mat3[0][2];
        klt_est[bi][1] = e[0].mat3[1][2];
        klt_moved[bi] = hypot(klt_obox[bi][0] - KLT_X, klt_obox[bi][1] - KLT_Y) > 0.01;
        klt_consistent[bi] = hypot(KLT_X + klt_est[bi][0] - klt_obox[bi][0], KLT_Y + klt_est[bi][1] - klt_obox[bi][1]) <= 0.01;
        klt_pos[bi][0] = klt_moved[bi] ? klt_obox[bi][0] : KLT_X + klt_est[bi][0];
        klt_pos[bi][1] = klt_moved[bi] ? klt_obox[bi][1] : KLT_Y + klt_est[bi][1];
    }
    TRY(vpiArrayUnlock(oe));
    TRY(vpiArrayUnlock(ob));
done:
    if (stream) vpiStreamDestroy(stream);
    if (pl) vpiPayloadDestroy(pl);
    if (ib) vpiArrayDestroy(ib);
    if (ip) vpiArrayDestroy(ip);
    if (ob) vpiArrayDestroy(ob);
    if (oe) vpiArrayDestroy(oe);
    if (t) vpiImageDestroy(t);
    if (r) vpiImageDestroy(r);
    return st == VPI_SUCCESS ? 0 : -1;
}

static int run_remap(uint32_t backend, int bi) {
    const int a = A_REMAP;
    VPIStream stream = NULL;
    VPIImage i = NULL, o = NULL;
    VPIPayload pl = NULL;
    VPIStatus st;
    VPIWarpMap map;
    int have_map = 0;
    memset(&map, 0, sizeof map);
    map.grid.numHorizRegions = 1;
    map.grid.numVertRegions = 1;
    map.grid.regionWidth[0] = W;
    map.grid.regionHeight[0] = H;
    map.grid.horizInterval[0] = 1;
    map.grid.vertInterval[0] = 1;
    TRY(vpiWarpMapAllocData(&map));
    have_map = 1;
    for (int y = 0; y < map.numVertPoints; y++) {
        VPIKeypoint *row = (VPIKeypoint *)((uint8_t *)map.keypoints + (size_t)y * map.pitchBytes);
        for (int x = 0; x < map.numHorizPoints; x++) {
            row[x].x = (float)(x + RM_DX);
            row[x].y = (float)(y + RM_DY);
        }
    }
    TRY(vpiStreamCreate(backend, &stream));
    TRY(vpiCreateRemap(backend, &map, &pl));
    TRY(vpiImageCreate(W, H, VPI_IMAGE_FORMAT_U8, 0, &i));
    TRY(vpiImageCreate(W, H, VPI_IMAGE_FORMAT_U8, 0, &o));
    TRY(put(i, rin, 1, 0));
    TRY(put(o, NULL, 1, SENT8));
    TRY(vpiSubmitRemap(stream, backend, pl, i, o, VPI_INTERP_NEAREST, VPI_BORDER_ZERO, 0));
    TRY(vpiStreamSync(stream));
    TRY(get(o, rout[bi], 1));
done:
    if (have_map) vpiWarpMapFreeData(&map);
    if (stream) vpiStreamDestroy(stream);
    if (pl) vpiPayloadDestroy(pl);
    if (i) vpiImageDestroy(i);
    if (o) vpiImageDestroy(o);
    return st == VPI_SUCCESS ? 0 : -1;
}
#undef TRY

/* stereo metrics over the interior (window margin; left edge: no match for x < maxDisparity on the right image;
 * right edge: right(x) is random for x + D >= W) */
static void stereo_metrics(int bi, double *acc, double *sent, double *mean) {
    int n = 0, good = 0, s = 0;
    double m = 0;
    for (int y = SD_WIN; y < H - SD_WIN; y++)
        for (int x = SD_MAX + SD_WIN; x < W - SD_D - SD_WIN; x++) {
            int v = dsp[bi][y][x];
            n++;
            s += v == SENT16;
            m += v / 32.0;
            good += abs(v - SD_D * 32) <= 32;
        }
    *acc = (double)good / n;
    *sent = (double)s / n;
    *mean = m / n;
}

static double stereo_agree(void) {
    int n = 0, good = 0;
    for (int y = SD_WIN; y < H - SD_WIN; y++)
        for (int x = SD_MAX + SD_WIN; x < W - SD_D - SD_WIN; x++) {
            n++;
            good += abs((int)dsp[0][y][x] - (int)dsp[1][y][x]) <= 32;
        }
    return (double)good / n;
}

/* remap: pixels whose source (x + DX, y + DY) is inside the image must equal it exactly; returns mismatches */
static int remap_bad(int bi, double *sent) {
    int bad = 0, s = 0, n = 0;
    for (int y = 0; y + RM_DY < H; y++)
        for (int x = 0; x + RM_DX < W; x++) {
            n++;
            s += rout[bi][y][x] == SENT8 && rin[y + RM_DY][x + RM_DX] != SENT8;
            bad += rout[bi][y][x] != rin[y + RM_DY][x + RM_DX];
        }
    *sent = (double)s / n;
    return bad;
}

int main(int argc, char **argv) {
    int cpu_only = 0, only = -1, all = 1;
    const char *json_path = NULL;
    for (int i = 1; i < argc; i++) {
        if (!strcmp(argv[i], "--cpu-only")) cpu_only = 1;
        else if (!strcmp(argv[i], "--json") && i + 1 < argc) json_path = argv[++i];
        else if (!strcmp(argv[i], "--only") && i + 1 < argc) {
            const char *w = argv[++i];
            only = !strcmp(w, "stereo") ? A_STEREO : !strcmp(w, "klt") ? A_KLT : !strcmp(w, "remap") ? A_REMAP : -2;
            if (only == -2) { fprintf(stderr, "usage: jsdk_vpi1_algos [--only stereo|klt|remap] [--cpu-only] [--json FILE]\n"); return 64; }
        } else { fprintf(stderr, "usage: jsdk_vpi1_algos [--only stereo|klt|remap] [--cpu-only] [--json FILE]\n"); return 64; }
    }
    char *jbuf = NULL;
    size_t jlen = 0;
    FILE *js = open_memstream(&jbuf, &jlen);
    if (!js) return 2;
    inputs();
    fprintf(js, "{\"vpi\":\"1.2\",\"size\":[%d,%d],\"algorithms\":{", W, H);
    int first = 1;
    for (int a = 0; a < A_N; a++) {
        if (only >= 0 && a != only) continue;
        int rc[2] = {-1, -1}, pass = 0;
        uint32_t be[2] = {VPI_BACKEND_CPU, VPI_BACKEND_CUDA};
        for (int bi = 0; bi < 2; bi++) {
            if (bi && cpu_only) break;
            rc[bi] = a == A_STEREO ? run_stereo(be[bi], bi) : a == A_KLT ? run_klt(be[bi], bi) : run_remap(be[bi], bi);
        }
        fprintf(js, "%s\"%s\":{", first ? "" : ",", names[a]);
        first = 0;
        if (a == A_STEREO) {
            double acc[2] = {0, 0}, sent[2] = {1, 1}, mean[2] = {0, 0}, agree = -1;
            for (int bi = 0; bi < 2; bi++)
                if (!rc[bi]) stereo_metrics(bi, &acc[bi], &sent[bi], &mean[bi]);
            if (!rc[0] && !rc[1]) agree = stereo_agree();
            int okc = !rc[0] && acc[0] >= 0.9 && sent[0] == 0, okg = !rc[1] && acc[1] >= 0.9 && sent[1] == 0;
            pass = okc && (cpu_only || (okg && agree >= 0.9));
            fprintf(js, "\"truth_disparity\":%d,\"max_disparity\":%d,\"window\":%d,\"tolerance_px\":1,\"min_accuracy\":0.9,", SD_D,
                    SD_MAX, SD_WIN);
            for (int bi = 0; bi < 2; bi++)
                fprintf(js, "\"%s\":{\"run\":%s,\"rc\":%d,\"accuracy\":%.4f,\"sentinel_fraction\":%.4f,\"mean_disparity\":%.3f,"
                        "\"ok\":%s,\"error\":\"%s\"%s},", bi ? "cuda" : "cpu", bi && cpu_only ? "false" : "true", rc[bi], acc[bi],
                        sent[bi], mean[bi], (bi ? okg : okc) ? "true" : "false", err[a][bi], "");
            fprintf(js, "\"cuda_confidence_mean\":%.1f,\"cuda_vs_cpu_agreement\":%.4f,", conf_mean, agree);
        } else if (a == A_KLT) {
            double e[2] = {99, 99}, gd = 99;
            for (int bi = 0; bi < 2; bi++)
                if (!rc[bi]) e[bi] = hypot(klt_pos[bi][0] - (KLT_X + KLT_DX), klt_pos[bi][1] - (KLT_Y + KLT_DY));
            if (!rc[0] && !rc[1]) gd = hypot(klt_pos[0][0] - klt_pos[1][0], klt_pos[0][1] - klt_pos[1][1]);
            int okc = !rc[0] && !klt_status[0] && e[0] <= 0.5, okg = !rc[1] && !klt_status[1] && e[1] <= 0.5;
            pass = okc && (cpu_only || (okg && gd <= 0.25));
            fprintf(js, "\"box\":[%d,%d,%d,%d],\"truth_shift\":[%d,%d],\"tolerance_px\":0.5,", KLT_X, KLT_Y, KLT_S, KLT_S, KLT_DX, KLT_DY);
            for (int bi = 0; bi < 2; bi++)
                fprintf(js, "\"%s\":{\"run\":%s,\"rc\":%d,\"tracking_status\":%d,\"position\":[%.3f,%.3f],\"output_box\":[%.3f,%.3f],"
                        "\"estimate\":[%.3f,%.3f],\"box_moved\":%s,\"input_plus_estimate_is_output_box\":%s,\"error_px\":%.4f,\"ok\":%s,"
                        "\"error\":\"%s\"},", bi ? "cuda" : "cpu", bi && cpu_only ? "false" : "true", rc[bi], klt_status[bi],
                        klt_pos[bi][0], klt_pos[bi][1], klt_obox[bi][0], klt_obox[bi][1], klt_est[bi][0], klt_est[bi][1],
                        klt_moved[bi] ? "true" : "false", klt_consistent[bi] ? "true" : "false", e[bi],
                        (bi ? okg : okc) ? "true" : "false", err[a][bi]);
            fprintf(js, "\"cuda_vs_cpu_px\":%.4f,", gd);
        } else {
            int bad[2] = {-1, -1}, gd = -1;
            double sent[2] = {1, 1};
            for (int bi = 0; bi < 2; bi++)
                if (!rc[bi]) bad[bi] = remap_bad(bi, &sent[bi]);
            if (!rc[0] && !rc[1]) {
                gd = 0;
                for (int y = 0; y < H; y++)
                    for (int x = 0; x < W; x++) gd += rout[0][y][x] != rout[1][y][x];
            }
            int okc = !rc[0] && bad[0] == 0, okg = !rc[1] && bad[1] == 0;
            pass = okc && (cpu_only || (okg && gd == 0));
            fprintf(js, "\"shift\":[%d,%d],\"interp\":\"nearest\",\"border\":\"zero\",", RM_DX, RM_DY);
            for (int bi = 0; bi < 2; bi++)
                fprintf(js, "\"%s\":{\"run\":%s,\"rc\":%d,\"vs_c_reference_mismatches\":%d,\"sentinel_fraction\":%.4f,\"ok\":%s,"
                        "\"error\":\"%s\"},", bi ? "cuda" : "cpu", bi && cpu_only ? "false" : "true", rc[bi], bad[bi], sent[bi],
                        (bi ? okg : okc) ? "true" : "false", err[a][bi]);
            fprintf(js, "\"cuda_vs_cpu_mismatches\":%d,", gd);
        }
        fprintf(js, "\"pass\":%s}", pass ? "true" : "false");
        all &= pass;
    }
    fprintf(js, "},\"cpu_only\":%s,\"pass\":%s}", cpu_only ? "true" : "false", all ? "true" : "false");
    fclose(js);
    fflush(stdout);
    printf("\nJSDK_VPI1_ALGOS=%s\n", jbuf);
    if (json_path) {
        FILE *f = fopen(json_path, "w");
        if (f) {
            fprintf(f, "%s\n", jbuf);
            fclose(f);
        }
    }
    free(jbuf);
    return all ? 0 : 1;
}
