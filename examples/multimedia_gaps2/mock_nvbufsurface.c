/* PC test only: stand-ins for the documented NvBufSurface functions that jnr_nvmm.h and gstjnrnvjpeg.c use. Built twice:
 * -DTRANSFORM gives libnvbufsurftransform.so.1.0.0, otherwise libnvbufsurface.so.1.0.0. A block linear surface keeps its
 * bytes inverted and cannot be mapped, so a caller that reads one without NvBufSurfTransform fails or gets wrong pixels.
 * The rules of the header are checked: mapping before access, SyncForCpu after a transform. Not part of an image. */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <nvbufsurface.h>
#include <nvbufsurftransform.h>

typedef struct { unsigned char *p[3]; size_t n[3]; int mapped[3], hw_written; } priv_t;
#define PRIV(s) ((priv_t *)(s)->surfaceList[0].dataPtr)

#ifdef TRANSFORM
NvBufSurfTransform_Error NvBufSurfTransform(NvBufSurface *a, NvBufSurface *b, NvBufSurfTransformParams *t) {
  NvBufSurfaceParams *x = &a->surfaceList[0], *y = &b->surfaceList[0];
  if (!t || !a->numFilled || x->width != y->width || x->height != y->height || x->colorFormat != y->colorFormat) return (NvBufSurfTransform_Error)-1;
  for (unsigned i = 0; i < x->planeParams.num_planes; i++)
    for (size_t k = 0; k < PRIV(a)->n[i]; k++)
      PRIV(b)->p[i][k] = PRIV(a)->p[i][k] ^ (x->layout == y->layout ? 0 : 0xff);
  PRIV(b)->hw_written = 7;
  return NvBufSurfTransformError_Success;
}
#else
static int live;
static void report(void) { fprintf(stderr, "mock NvBufSurface: %d surfaces left\n", live); }
int NvBufSurfaceAllocate(NvBufSurface **out, uint32_t batch, NvBufSurfaceAllocateParams *q) {
  unsigned w = q->params.width, h = q->params.height, np, bw[3] = {w, w / 2, w / 2}, bh[3] = {h, h / 2, h / 2};
  switch (q->params.colorFormat) {
    case NVBUF_COLOR_FORMAT_YUV420: case NVBUF_COLOR_FORMAT_YUV420_ER: np = 3; break;
    case NVBUF_COLOR_FORMAT_NV12: case NVBUF_COLOR_FORMAT_NV12_709: np = 2; bw[1] = w; break;
    case NVBUF_COLOR_FORMAT_YUV422: np = 3; bh[1] = bh[2] = h; break;
    /* not YUV444_ER: the library on the Nano refuses it */
    case NVBUF_COLOR_FORMAT_YUV444: np = 3; bw[1] = bw[2] = w; bh[1] = bh[2] = h; break;
    case NVBUF_COLOR_FORMAT_GRAY8: np = 1; break;
    case NVBUF_COLOR_FORMAT_YUYV_ER: np = 1; bw[0] = 2 * w; break;
    default: return -1;
  }
  if (batch != 1 || q->params.memType != NVBUF_MEM_SURFACE_ARRAY) return -1;
  if (!live) atexit(report);
  NvBufSurface *s = calloc(1, sizeof *s);
  s->batchSize = 1; s->memType = q->params.memType;
  s->surfaceList = calloc(1, sizeof *s->surfaceList);
  NvBufSurfaceParams *p = s->surfaceList;
  p->width = w; p->height = h; p->colorFormat = q->params.colorFormat; p->layout = q->params.layout;
  p->planeParams.num_planes = np; p->dataPtr = calloc(1, sizeof(priv_t));
  for (unsigned i = 0; i < np; i++) {
    p->planeParams.width[i] = bw[i]; p->planeParams.height[i] = bh[i]; p->planeParams.pitch[i] = (bw[i] + 255) & ~255u;
    PRIV(s)->n[i] = (size_t)p->planeParams.pitch[i] * bh[i]; PRIV(s)->p[i] = malloc(PRIV(s)->n[i]); memset(PRIV(s)->p[i], 0x5a, PRIV(s)->n[i]);
  }
  __atomic_add_fetch(&live, 1, __ATOMIC_SEQ_CST);
  *out = s;
  return 0;
}
int NvBufSurfaceDestroy(NvBufSurface *s) {
  for (int i = 0; i < 3; i++) { if (PRIV(s)->mapped[i]) { fprintf(stderr, "mock NvBufSurface: destroyed while mapped\n"); abort(); } free(PRIV(s)->p[i]); }
  free(PRIV(s)); free(s->surfaceList); free(s);
  __atomic_sub_fetch(&live, 1, __ATOMIC_SEQ_CST);
  return 0;
}
int NvBufSurfaceMap(NvBufSurface *s, int b, int i, NvBufSurfaceMemMapFlags f) {
  if (b || i < 0 || s->surfaceList[0].layout != NVBUF_LAYOUT_PITCH || PRIV(s)->mapped[i]) return -1;
  PRIV(s)->mapped[i] = 1; s->surfaceList[0].mappedAddr.addr[i] = PRIV(s)->p[i];
  return 0;
}
int NvBufSurfaceUnMap(NvBufSurface *s, int b, int i) {
  if (!PRIV(s)->mapped[i]) return -1;
  PRIV(s)->mapped[i] = 0; s->surfaceList[0].mappedAddr.addr[i] = NULL;
  return 0;
}
int NvBufSurfaceSyncForCpu(NvBufSurface *s, int b, int i) { if (!PRIV(s)->mapped[i]) return -1; PRIV(s)->hw_written &= ~(1 << i); return 0; }
int NvBufSurfaceSyncForDevice(NvBufSurface *s, int b, int i) { return PRIV(s)->mapped[i] ? 0 : -1; }
#endif
