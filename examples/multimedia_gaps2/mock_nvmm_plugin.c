/* PC test only: mocknvup (normal memory to a block linear NVMM surface) and mocknvdown (the way back) around
 * mock_nvbufsurface.c, to feed and to check the NVMM caps of nvjpegenc, nvjpegdec and nvv4l2h264enc. Not part of an image. */
#include <string.h>
#include <gst/base/gstbasetransform.h>
#include "jnr_nvmm.h"
#define PACKAGE "mocknvmm"
typedef struct { GstMemory m; NvBufSurface *s; } Mem;
typedef struct { GstAllocator p; } Alloc;
typedef struct { GstAllocatorClass p; } AllocClass;
G_DEFINE_TYPE(Alloc, alloc, GST_TYPE_ALLOCATOR)
static JnrNvmm L;
static void a_free(GstAllocator *a, GstMemory *m) { L.destroy(((Mem *)m)->s); g_free(m); }
static gpointer a_map(GstMemory *m, gsize n, GstMapFlags f) { return ((Mem *)m)->s; }
static void a_unmap(GstMemory *m) {}
static void alloc_class_init(AllocClass *k) { GST_ALLOCATOR_CLASS(k)->free = a_free; }
static void alloc_init(Alloc *a) { GST_ALLOCATOR_CAST(a)->mem_type = "Mock"; GST_ALLOCATOR_CAST(a)->mem_map = a_map; GST_ALLOCATOR_CAST(a)->mem_unmap = a_unmap; GST_OBJECT_FLAG_SET(a, GST_ALLOCATOR_FLAG_CUSTOM_ALLOC); }

typedef struct { GstBaseTransform p; GstVideoInfo i; GstAllocator *a; } MockT;
typedef struct { GstBaseTransformClass p; gboolean up; } MockTClass;
typedef MockT MockUp; typedef MockTClass MockUpClass; typedef MockT MockDown; typedef MockTClass MockDownClass;
G_DEFINE_TYPE(MockT, t, GST_TYPE_BASE_TRANSFORM)
G_DEFINE_TYPE(MockUp, up, t_get_type())
G_DEFINE_TYPE(MockDown, down, t_get_type())
#define UP(t) (((MockTClass *)G_OBJECT_GET_CLASS(t))->up)
#define F "format={I420,NV12,Y42B,Y444,GRAY8,YUY2}"
static GstStaticPadTemplate us = GST_STATIC_PAD_TEMPLATE("sink", GST_PAD_SINK, GST_PAD_ALWAYS, GST_STATIC_CAPS("video/x-raw," F));
static GstStaticPadTemplate ur = GST_STATIC_PAD_TEMPLATE("src", GST_PAD_SRC, GST_PAD_ALWAYS, GST_STATIC_CAPS("video/x-raw(memory:NVMM)," F));
static GstStaticPadTemplate ds = GST_STATIC_PAD_TEMPLATE("sink", GST_PAD_SINK, GST_PAD_ALWAYS, GST_STATIC_CAPS("video/x-raw(memory:NVMM)," F));
static GstStaticPadTemplate dr = GST_STATIC_PAD_TEMPLATE("src", GST_PAD_SRC, GST_PAD_ALWAYS, GST_STATIC_CAPS("video/x-raw," F));
static GstCaps *t_caps(GstBaseTransform *b, GstPadDirection d, GstCaps *c, GstCaps *filter) {
  GstCaps *r = gst_caps_copy(c);
  gboolean to_nvmm = (d == GST_PAD_SINK) == UP(b);
  for (guint i = 0; i < gst_caps_get_size(r); i++) gst_caps_set_features(r, i, to_nvmm ? gst_caps_features_new("memory:NVMM", NULL) : gst_caps_features_new_empty());
  if (filter) { GstCaps *x = gst_caps_intersect_full(filter, r, GST_CAPS_INTERSECT_FIRST); gst_caps_unref(r); r = x; }
  return r;
}
static gboolean t_set(GstBaseTransform *b, GstCaps *in, GstCaps *out) { const char *w; return jnr_nvmm_load(&L, &w) && gst_video_info_from_caps(&((MockT *)b)->i, in); }
static gboolean t_size(GstBaseTransform *b, GstPadDirection d, GstCaps *c, gsize n, GstCaps *o, gsize *on) {
  GstVideoInfo i; gst_video_info_from_caps(&i, o); *on = jnr_caps_nvmm(o) ? sizeof(NvBufSurface) : i.size; return TRUE;
}
static NvBufSurface *mk(GstVideoInfo *i, NvBufSurfaceLayout l) {
  NvBufSurfaceAllocateParams p; NvBufSurface *s = NULL; memset(&p, 0, sizeof p);
  p.params.width = i->width; p.params.height = i->height; p.params.layout = l; p.params.memType = NVBUF_MEM_SURFACE_ARRAY;
  switch (i->finfo->format) {
    case GST_VIDEO_FORMAT_NV12: p.params.colorFormat = NVBUF_COLOR_FORMAT_NV12_709; break;
    case GST_VIDEO_FORMAT_Y42B: p.params.colorFormat = NVBUF_COLOR_FORMAT_YUV422; break;
    case GST_VIDEO_FORMAT_Y444: p.params.colorFormat = NVBUF_COLOR_FORMAT_YUV444; break;
    case GST_VIDEO_FORMAT_GRAY8: p.params.colorFormat = NVBUF_COLOR_FORMAT_GRAY8; break;
    case GST_VIDEO_FORMAT_YUY2: p.params.colorFormat = NVBUF_COLOR_FORMAT_YUYV_ER; break;
    default: p.params.colorFormat = NVBUF_COLOR_FORMAT_YUV420_ER;
  }
  if (L.allocate(&s, 1, &p)) return NULL;
  s->numFilled = 1;
  return s;
}
static GstFlowReturn t_prep(GstBaseTransform *b, GstBuffer *in, GstBuffer **out) {
  MockT *t = (MockT *)b;
  if (!UP(b)) { *out = gst_buffer_new_allocate(NULL, t->i.size, NULL); gst_buffer_copy_into(*out, in, GST_BUFFER_COPY_TIMESTAMPS | GST_BUFFER_COPY_FLAGS, 0, -1); return GST_FLOW_OK; }
  Mem *m = g_new0(Mem, 1);
  if (!t->a) t->a = gst_object_ref_sink(g_object_new(alloc_get_type(), NULL));
  gst_memory_init(&m->m, GST_MEMORY_FLAG_NO_SHARE, t->a, NULL, sizeof(NvBufSurface), 0, 0, sizeof(NvBufSurface));
  m->s = mk(&t->i, NVBUF_LAYOUT_BLOCK_LINEAR);
  *out = gst_buffer_new(); gst_buffer_append_memory(*out, &m->m);
  gst_buffer_copy_into(*out, in, GST_BUFFER_COPY_TIMESTAMPS | GST_BUFFER_COPY_FLAGS, 0, -1);
  return GST_FLOW_OK;
}
static GstFlowReturn t_do(GstBaseTransform *b, GstBuffer *in, GstBuffer *out) {
  MockT *t = (MockT *)b; gboolean up = UP(b); GstVideoFrame v; GstMapInfo m;
  NvBufSurface *tmp = mk(&t->i, NVBUF_LAYOUT_PITCH); NvBufSurfTransformParams tp; memset(&tp, 0, sizeof tp);
  if (!gst_video_frame_map(&v, &t->i, up ? in : out, up ? GST_MAP_READ : GST_MAP_WRITE) || !gst_buffer_map(up ? out : in, &m, GST_MAP_READ)) return GST_FLOW_ERROR;
  NvBufSurface *s = (NvBufSurface *)m.data;
  if (!up && (s->surfaceList[0].colorFormat != tmp->surfaceList[0].colorFormat || L.transform(s, tmp, &tp))) return GST_FLOW_ERROR;
  for (guint p = 0; p < GST_VIDEO_FRAME_N_PLANES(&v); p++) {
    if (L.map(tmp, 0, p, NVBUF_MAP_READ_WRITE) || L.sync_cpu(tmp, 0, p)) return GST_FLOW_ERROR;
    NvBufSurfacePlaneParams *pp = &tmp->surfaceList[0].planeParams;
    for (guint y = 0; y < pp->height[p]; y++) {
      guint8 *a = (guint8 *)v.data[p] + y * GST_VIDEO_FRAME_PLANE_STRIDE(&v, p), *c = (guint8 *)tmp->surfaceList[0].mappedAddr.addr[p] + y * pp->pitch[p];
      if (up) memcpy(c, a, pp->width[p]); else memcpy(a, c, pp->width[p]);
    }
    L.unmap(tmp, 0, p);
  }
  if (up && L.transform(tmp, s, &tp)) return GST_FLOW_ERROR;
  L.destroy(tmp); gst_buffer_unmap(up ? out : in, &m); gst_video_frame_unmap(&v);
  return GST_FLOW_OK;
}
static void t_class_init(MockTClass *k) { k->p.transform_caps = t_caps; k->p.set_caps = t_set; k->p.transform_size = t_size; k->p.prepare_output_buffer = t_prep; k->p.transform = t_do; }
static void t_init(MockT *t) {}
static void meta(gpointer k, GstStaticPadTemplate *a, GstStaticPadTemplate *b) { gst_element_class_add_static_pad_template(k, a); gst_element_class_add_static_pad_template(k, b); gst_element_class_set_static_metadata(k, "m", "Filter", "m", "t"); }
static void up_class_init(MockTClass *k) { k->up = TRUE; meta(k, &us, &ur); }
static void down_class_init(MockTClass *k) { meta(k, &ds, &dr); }
static void up_init(MockT *t) {}
static void down_init(MockT *t) {}
static gboolean init(GstPlugin *p) { return gst_element_register(p, "mocknvup", 0, up_get_type()) && gst_element_register(p, "mocknvdown", 0, down_get_type()); }
GST_PLUGIN_DEFINE(GST_VERSION_MAJOR, GST_VERSION_MINOR, mocknvmm, "test", init, "1", "MIT/X11", "t", "http://localhost/")
