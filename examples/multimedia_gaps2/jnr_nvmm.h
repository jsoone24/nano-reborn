/* jnr_nvmm.h: read frames in NVIDIA's NVMM memory (caps feature memory:NVMM of the R36.4.4 elements) into normal memory.
 * Used by gstjnrnvjpeg.c and gstjnrhwenc.c, whose encoders run in a separate R32.7.6 process and take plain bytes.
 *
 * Only the interface that NVIDIA documents in nvbufsurface.h and nvbufsurftransform.h (Jetson Multimedia API R36.4.4) is
 * used. A GstBuffer of these caps maps to a NvBufSurface (published source of gst-nvvidconv R36.4.4). A decoder or
 * camera surface is normally block linear, which a CPU cannot read as rows, so NvBufSurfTransform copies it into a pitch
 * linear surface of our own, in the same colour format: no colour conversion and no scaling.
 *
 * The two NVIDIA libraries are opened when the first NVMM frame arrives. A pipeline with plain video/x-raw never loads
 * them. They are never opened in a process of the R32 generation: that one has libraries of the same names with other
 * structures.
 */
#ifndef JNR_NVMM_H
#define JNR_NVMM_H
#include <dlfcn.h>
#include <string.h>

#include <gst/gst.h>
#include <gst/video/video.h>
#include <nvbufsurface.h>
#include <nvbufsurftransform.h>

#define JNR_NVMM_FEATURE "memory:NVMM"

typedef struct {
  gboolean ready;
  int (*allocate)(NvBufSurface **, uint32_t, NvBufSurfaceAllocateParams *);
  int (*destroy)(NvBufSurface *);
  int (*map)(NvBufSurface *, int, int, NvBufSurfaceMemMapFlags);
  int (*unmap)(NvBufSurface *, int, int);
  int (*sync_cpu)(NvBufSurface *, int, int);
  int (*sync_device)(NvBufSurface *, int, int);
  NvBufSurfTransform_Error (*transform)(NvBufSurface *, NvBufSurface *, NvBufSurfTransformParams *);
} JnrNvmm;

/* one readable frame: planes as in GstVideoInfo of I420 or NV12 */
typedef struct {
  NvBufSurface *surf; /* our pitch linear copy */
  guint32 width, height;
  NvBufSurfaceColorFormat color;
} JnrNvmmReader;

/* FALSE with a reason that names what is missing */
static inline gboolean jnr_nvmm_load(JnrNvmm *n, const char **why) {
  static const char *const libs[2] = {"libnvbufsurface.so.1.0.0", "libnvbufsurftransform.so.1.0.0"};
  void *h[2];
  const char *gen = g_getenv("JNR_GFX_GENERATION");
  if (n->ready) return TRUE;
  if (gen && g_str_has_prefix(gen, "r32")) {
    *why = "this process uses the R32 drivers; memory:NVMM needs the R36 ones";
    return FALSE;
  }
  for (int i = 0; i < 2; i++) {
    if (!(h[i] = dlopen(libs[i], RTLD_NOW | RTLD_LOCAL))) {
      *why = libs[i];
      return FALSE;
    }
  }
#define JNR_SYM(lib, field, name)                          \
  if (!(*(void **)(&n->field) = dlsym(h[lib], name))) {    \
    *why = name;                                           \
    return FALSE;                                          \
  }
  JNR_SYM(0, allocate, "NvBufSurfaceAllocate")
  JNR_SYM(0, destroy, "NvBufSurfaceDestroy")
  JNR_SYM(0, map, "NvBufSurfaceMap")
  JNR_SYM(0, unmap, "NvBufSurfaceUnMap")
  JNR_SYM(0, sync_cpu, "NvBufSurfaceSyncForCpu")
  JNR_SYM(0, sync_device, "NvBufSurfaceSyncForDevice")
  JNR_SYM(1, transform, "NvBufSurfTransform")
#undef JNR_SYM
  n->ready = TRUE;
  return TRUE;
}

static inline NvBufSurface *jnr_nvmm_new(JnrNvmm *n, guint32 w, guint32 h, NvBufSurfaceColorFormat color, NvBufSurfaceTag tag) {
  NvBufSurfaceAllocateParams p;
  NvBufSurface *s = NULL;
  memset(&p, 0, sizeof p);
  p.params.width = w;
  p.params.height = h;
  p.params.colorFormat = color;
  p.params.layout = NVBUF_LAYOUT_PITCH;
  p.params.memType = NVBUF_MEM_SURFACE_ARRAY;
  p.memtag = tag;
  if (n->allocate(&s, 1, &p) || !s) return NULL;
  s->numFilled = 1;
  return s;
}

static inline void jnr_nvmm_reader_clear(JnrNvmm *n, JnrNvmmReader *r) {
  if (!r->surf) return;
  for (guint i = 0; i < r->surf->surfaceList[0].planeParams.num_planes; i++) n->unmap(r->surf, 0, (int)i);
  n->destroy(r->surf);
  r->surf = NULL;
}

static inline GstVideoFormat jnr_nvmm_format(NvBufSurfaceColorFormat c) {
  switch (c) {
    case NVBUF_COLOR_FORMAT_YUV420:
    case NVBUF_COLOR_FORMAT_YUV420_ER:
    case NVBUF_COLOR_FORMAT_YUV420_709:
    case NVBUF_COLOR_FORMAT_YUV420_709_ER:
    case NVBUF_COLOR_FORMAT_YUV420_2020:
      return GST_VIDEO_FORMAT_I420;
    case NVBUF_COLOR_FORMAT_NV12:
    case NVBUF_COLOR_FORMAT_NV12_ER:
    case NVBUF_COLOR_FORMAT_NV12_709:
    case NVBUF_COLOR_FORMAT_NV12_709_ER:
    case NVBUF_COLOR_FORMAT_NV12_2020:
      return GST_VIDEO_FORMAT_NV12;
    default:
      return GST_VIDEO_FORMAT_UNKNOWN;
  }
}

/* Copies the NVMM frame of `buf` (format and size of `vi`) into the planes data[]/stride[] of our own mapped surface.
 * The planes stay valid until the next call. NULL on success, else the reason. */
static inline const char *jnr_nvmm_read(JnrNvmm *n, JnrNvmmReader *r, GstBuffer *buf, const GstVideoInfo *vi,
                                        const guint8 *data[3], guint stride[3]) {
  const char *why = NULL;
  GstMapInfo m;
  if (!jnr_nvmm_load(n, &why)) return why;
  if (!gst_buffer_map(buf, &m, GST_MAP_READ)) return "the buffer cannot be mapped";
  NvBufSurface *src = (NvBufSurface *)m.data;
  if (m.size < sizeof(NvBufSurface) || !src || src->batchSize < 1 || !src->surfaceList) {
    why = "the buffer holds no NvBufSurface";
    goto out;
  }
  const NvBufSurfaceParams *sp = &src->surfaceList[0];
  if (jnr_nvmm_format(sp->colorFormat) != GST_VIDEO_INFO_FORMAT(vi) || sp->width < (guint32)GST_VIDEO_INFO_WIDTH(vi) ||
      sp->height < (guint32)GST_VIDEO_INFO_HEIGHT(vi)) {
    why = "the surface does not have the format or size of its caps";
    goto out;
  }
  if (r->surf && (r->width != sp->width || r->height != sp->height || r->color != sp->colorFormat)) jnr_nvmm_reader_clear(n, r);
  if (!r->surf) {
    if (!(r->surf = jnr_nvmm_new(n, sp->width, sp->height, sp->colorFormat, NvBufSurfaceTag_VIDEO_CONVERT))) {
      why = "NvBufSurfaceAllocate failed";
      goto out;
    }
    r->width = sp->width;
    r->height = sp->height;
    r->color = sp->colorFormat;
    for (guint i = 0; i < r->surf->surfaceList[0].planeParams.num_planes; i++) {
      if (n->map(r->surf, 0, (int)i, NVBUF_MAP_READ)) {
        why = "NvBufSurfaceMap failed";
        while (i--) n->unmap(r->surf, 0, (int)i);
        n->destroy(r->surf);
        r->surf = NULL;
        goto out;
      }
    }
  }
  NvBufSurfTransformParams t;
  memset(&t, 0, sizeof t);
  t.transform_flag = NVBUFSURF_TRANSFORM_FILTER;
  t.transform_filter = NvBufSurfTransformInter_Nearest;
  if (n->transform(src, r->surf, &t) != NvBufSurfTransformError_Success) {
    why = "NvBufSurfTransform failed";
    goto out;
  }
  const NvBufSurfaceParams *dp = &r->surf->surfaceList[0];
  if (dp->planeParams.num_planes != GST_VIDEO_INFO_N_PLANES(vi)) {
    why = "unexpected number of planes";
    goto out;
  }
  for (guint i = 0; i < dp->planeParams.num_planes; i++) {
    if (n->sync_cpu(r->surf, 0, (int)i)) {
      why = "NvBufSurfaceSyncForCpu failed";
      goto out;
    }
    data[i] = dp->mappedAddr.addr[i];
    stride[i] = dp->planeParams.pitch[i];
  }
out:
  gst_buffer_unmap(buf, &m);
  return why;
}

static inline gboolean jnr_caps_nvmm(const GstCaps *c) {
  GstCapsFeatures *f = c && gst_caps_get_size(c) ? gst_caps_get_features(c, 0) : NULL;
  return f && gst_caps_features_contains(f, JNR_NVMM_FEATURE);
}

/* A frame's planes, from NVMM or from normal memory; jnr_frame_done() releases them. NULL on success, else the reason. */
typedef struct {
  GstVideoFrame vf;
  gboolean mapped;
  const guint8 *data[3];
  guint stride[3];
} JnrFrame;

static inline const char *jnr_frame_get(JnrFrame *f, gboolean nvmm, JnrNvmm *n, JnrNvmmReader *r, GstBuffer *buf,
                                        GstVideoInfo *vi) {
  f->mapped = FALSE;
  if (nvmm) return jnr_nvmm_read(n, r, buf, vi, f->data, f->stride);
  if (!gst_video_frame_map(&f->vf, vi, buf, GST_MAP_READ)) return "the buffer cannot be mapped";
  f->mapped = TRUE;
  for (guint i = 0; i < GST_VIDEO_FRAME_N_PLANES(&f->vf) && i < 3; i++) {
    f->data[i] = GST_VIDEO_FRAME_PLANE_DATA(&f->vf, i);
    f->stride[i] = (guint)GST_VIDEO_FRAME_PLANE_STRIDE(&f->vf, i);
  }
  return NULL;
}

static inline void jnr_frame_done(JnrFrame *f) {
  if (f->mapped) gst_video_frame_unmap(&f->vf);
  f->mapped = FALSE;
}

static inline void jnr_copy_rows(guint8 *d, guint ds, const guint8 *s, guint ss, guint bytes, guint rows) {
  for (guint y = 0; y < rows; y++) memcpy(d + (gsize)y * ds, s + (gsize)y * ss, bytes);
}
#endif
