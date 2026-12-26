/* PC test only (host_test.sh): software stand-ins for the three R32.7.6 GStreamer elements that jnr-hwenc uses, so the
 * real jnr-hwenc.c and gstjnrhwenc.c can run on a PC. nvvidconv only renames the caps feature; the encoders are libx264
 * and libx265. Property names, types and values are those of the published gst-nvvideo4linux2 source. MOCK_LOG gets the
 * settings of each start and every later change. Not part of an image. */
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <gst/base/gstbasetransform.h>
#include <gst/video/gstvideoencoder.h>
#include <gst/video/video.h>
#include <x264.h>
#include <x265.h>
#define PACKAGE "mockr32"
#ifndef MOCK_LOG
#error "-DMOCK_LOG=\"/abs/path\""
#endif
static void note(const char *fmt, ...) G_GNUC_PRINTF(1, 2);
static void note(const char *fmt, ...) {
  FILE *f = fopen(MOCK_LOG, "a");
  va_list a;
  if (!f) return;
  va_start(a, fmt);
  vfprintf(f, fmt, a);
  va_end(a);
  fclose(f);
}

/* ---- nvvidconv */
typedef struct { GstBaseTransform p; } Conv;
typedef struct { GstBaseTransformClass p; } ConvClass;
G_DEFINE_TYPE(Conv, conv, GST_TYPE_BASE_TRANSFORM)
static GstStaticPadTemplate cs = GST_STATIC_PAD_TEMPLATE("sink", GST_PAD_SINK, GST_PAD_ALWAYS, GST_STATIC_CAPS("video/x-raw, format={I420,NV12}"));
static GstStaticPadTemplate cr = GST_STATIC_PAD_TEMPLATE("src", GST_PAD_SRC, GST_PAD_ALWAYS, GST_STATIC_CAPS("video/x-raw(memory:NVMM), format={I420,NV12}"));
static GstCaps *conv_caps(GstBaseTransform *t, GstPadDirection d, GstCaps *c, GstCaps *filter) {
  GstCaps *r = gst_caps_copy(c);
  for (guint i = 0; i < gst_caps_get_size(r); i++)
    gst_caps_set_features(r, i, d == GST_PAD_SINK ? gst_caps_features_new("memory:NVMM", NULL) : gst_caps_features_new_empty());
  if (filter) { GstCaps *x = gst_caps_intersect_full(filter, r, GST_CAPS_INTERSECT_FIRST); gst_caps_unref(r); r = x; }
  return r;
}
static gboolean conv_size(GstBaseTransform *t, GstCaps *c, gsize *n) {
  GstVideoInfo i;
  if (!gst_video_info_from_caps(&i, c)) return FALSE;
  *n = i.size;
  return TRUE;
}
/* the real element does not follow a GstVideoMeta: rows other than the default ones give a wrong picture */
static GstFlowReturn conv_ip(GstBaseTransform *t, GstBuffer *b) {
  GstVideoMeta *m = gst_buffer_get_video_meta(b);
  if (m) gst_buffer_remove_meta(b, (GstMeta *)m);
  return GST_FLOW_OK;
}
static void conv_class_init(ConvClass *k) {
  gst_element_class_add_static_pad_template(GST_ELEMENT_CLASS(k), &cs);
  gst_element_class_add_static_pad_template(GST_ELEMENT_CLASS(k), &cr);
  gst_element_class_set_static_metadata(GST_ELEMENT_CLASS(k), "mock", "Filter", "mock", "test");
  k->p.transform_caps = conv_caps;
  k->p.get_unit_size = conv_size;
  k->p.transform_ip = conv_ip;
}
static void conv_init(Conv *c) {}

/* ---- encoders */
typedef struct {
  GstVideoEncoder p;
  gboolean h265;
  GstVideoCodecState *in;
  x264_t *x4;
  x264_param_t p4;
  x265_encoder *x5;
  x265_param *p5;
  guint bitrate, iframe, idr, peak, vbv;
  gint profile, rate, preset, force;
  gboolean two, maxperf, headers;
} Enc;
typedef struct { GstVideoEncoderClass p; void (*force_idr)(Enc *); } EncClass;
typedef Enc Enc4; typedef EncClass Enc4Class; typedef Enc Enc5; typedef EncClass Enc5Class;
G_DEFINE_TYPE(Enc, enc, GST_TYPE_VIDEO_ENCODER)
G_DEFINE_TYPE(Enc4, enc4, enc_get_type())
G_DEFINE_TYPE(Enc5, enc5, enc_get_type())
enum { P0, P_BITRATE, P_IFRAME, P_IDR, P_PEAK, P_VBV, P_PROFILE, P_RATE, P_PRESET, P_TWO, P_MAX, P_HEADERS };
static GstStaticPadTemplate es = GST_STATIC_PAD_TEMPLATE("sink", GST_PAD_SINK, GST_PAD_ALWAYS, GST_STATIC_CAPS("video/x-raw(memory:NVMM), format={I420,NV12}"));
static GstStaticPadTemplate e4 = GST_STATIC_PAD_TEMPLATE("src", GST_PAD_SRC, GST_PAD_ALWAYS, GST_STATIC_CAPS("video/x-h264, stream-format=byte-stream, alignment=au"));
static GstStaticPadTemplate e5 = GST_STATIC_PAD_TEMPLATE("src", GST_PAD_SRC, GST_PAD_ALWAYS, GST_STATIC_CAPS("video/x-h265, stream-format=byte-stream, alignment=au"));

static void close_enc(Enc *s) {
  if (s->x4) x264_encoder_close(s->x4);
  if (s->x5) x265_encoder_close(s->x5);
  if (s->p5) x265_param_free(s->p5);
  s->x4 = NULL; s->x5 = NULL; s->p5 = NULL;
}
static gboolean set_format(GstVideoEncoder *e, GstVideoCodecState *st) {
  Enc *s = (Enc *)e;
  GstVideoInfo *i = &st->info;
  close_enc(s);
  if (s->in) gst_video_codec_state_unref(s->in);
  s->in = gst_video_codec_state_ref(st);
  note("start %s %dx%d %s fps=%d/%d bitrate=%u iframeinterval=%u idrinterval=%u profile=%d control-rate=%d peak=%u preset=%d vbv=%u two=%d max=%d headers=%d\n",
       s->h265 ? "h265" : "h264", i->width, i->height, i->finfo->name, i->fps_n, i->fps_d, s->bitrate, s->iframe, s->idr, s->profile,
       s->rate, s->peak, s->preset, s->vbv, s->two, s->maxperf, s->headers);
  if (s->h265) {
    s->p5 = x265_param_alloc();
    x265_param_default_preset(s->p5, "ultrafast", "zerolatency");
    s->p5->sourceWidth = i->width; s->p5->sourceHeight = i->height;
    s->p5->fpsNum = i->fps_n; s->p5->fpsDenom = i->fps_d;
    s->p5->bframes = 0; s->p5->keyframeMax = s->iframe; s->p5->bRepeatHeaders = 1; s->p5->bAnnexB = 1; s->p5->logLevel = X265_LOG_ERROR;
    s->p5->rc.rateControlMode = X265_RC_ABR; s->p5->rc.bitrate = s->bitrate / 1000;
    if (!(s->x5 = x265_encoder_open(s->p5))) return FALSE;
  } else {
    x264_param_default_preset(&s->p4, "ultrafast", "zerolatency");
    s->p4.i_width = i->width; s->p4.i_height = i->height; s->p4.i_fps_num = i->fps_n; s->p4.i_fps_den = i->fps_d;
    s->p4.i_csp = i->finfo->format == GST_VIDEO_FORMAT_NV12 ? X264_CSP_NV12 : X264_CSP_I420;
    s->p4.i_keyint_max = s->iframe; s->p4.b_repeat_headers = 1; s->p4.b_annexb = 1; s->p4.i_log_level = X264_LOG_ERROR;
    s->p4.i_threads = 1; s->p4.rc.i_rc_method = X264_RC_ABR; s->p4.rc.i_bitrate = s->bitrate / 1000;
    s->p4.rc.i_vbv_max_bitrate = s->bitrate / 1000; s->p4.rc.i_vbv_buffer_size = s->bitrate / 1000;
    if (s->profile == 4) s->p4.analyse.b_transform_8x8 = 1;
    if (s->profile) s->p4.b_cabac = 1;
    x264_param_apply_profile(&s->p4, s->profile == 4 ? "high" : s->profile == 2 ? "main" : "baseline");
    if (!(s->x4 = x264_encoder_open(&s->p4))) return FALSE;
  }
  GstCaps *c = gst_static_pad_template_get_caps(s->h265 ? &e5 : &e4);
  gst_video_codec_state_unref(gst_video_encoder_set_output_state(e, c, st));
  return TRUE;
}
static GstFlowReturn handle(GstVideoEncoder *e, GstVideoCodecFrame *f) {
  Enc *s = (Enc *)e;
  GstVideoFrame v;
  GstBuffer *o = NULL;
  gboolean key = FALSE;
  gboolean force = g_atomic_int_compare_and_exchange(&s->force, 1, 0);
  if (!gst_video_frame_map(&v, &s->in->info, f->input_buffer, GST_MAP_READ)) return GST_FLOW_ERROR;
  if (s->h265) {
    x265_picture in, *out = x265_picture_alloc();
    x265_nal *n; uint32_t nn = 0;
    x265_picture_init(s->p5, &in);
    guint8 *tmp = NULL;
    for (guint i = 0; i < 3; i++) if (v.info.finfo->n_planes > i) { in.planes[i] = v.data[i]; in.stride[i] = GST_VIDEO_FRAME_PLANE_STRIDE(&v, i); }
    if (v.info.finfo->n_planes == 2) {
      gint cw = v.info.width / 2, ch = v.info.height / 2;
      tmp = g_malloc(2 * cw * ch);
      for (gint y = 0; y < ch; y++) for (gint x = 0; x < cw; x++) {
        const guint8 *p = (guint8 *)v.data[1] + y * GST_VIDEO_FRAME_PLANE_STRIDE(&v, 1) + 2 * x;
        tmp[y * cw + x] = p[0]; tmp[cw * ch + y * cw + x] = p[1];
      }
      in.planes[1] = tmp; in.planes[2] = tmp + cw * ch; in.stride[1] = in.stride[2] = cw;
    }
    in.pts = f->system_frame_number;
    in.sliceType = force ? X265_TYPE_IDR : X265_TYPE_AUTO;
    if (x265_encoder_encode(s->x5, &n, &nn, &in, out) > 0 && nn) {
      gsize t = 0;
      for (uint32_t i = 0; i < nn; i++) t += n[i].sizeBytes;
      o = gst_buffer_new_allocate(NULL, t, NULL); t = 0;
      for (uint32_t i = 0; i < nn; i++) { gst_buffer_fill(o, t, n[i].payload, n[i].sizeBytes); t += n[i].sizeBytes; }
      key = out->sliceType == X265_TYPE_IDR;
    }
    g_free(tmp);
    x265_picture_free(out);
  } else {
    x264_picture_t in, out; x264_nal_t *n; int nn;
    x264_picture_init(&in);
    in.img.i_csp = s->p4.i_csp; in.img.i_plane = v.info.finfo->n_planes;
    for (gint i = 0; i < in.img.i_plane; i++) { in.img.plane[i] = v.data[i]; in.img.i_stride[i] = GST_VIDEO_FRAME_PLANE_STRIDE(&v, i); }
    in.i_type = force ? X264_TYPE_IDR : X264_TYPE_AUTO;
    in.i_pts = f->system_frame_number;
    int t = x264_encoder_encode(s->x4, &n, &nn, &in, &out);
    if (t > 0) { o = gst_buffer_new_memdup(n[0].p_payload, t); key = out.b_keyframe; }
  }
  gst_video_frame_unmap(&v);
  if (!o) { note("no output for a frame\n"); gst_video_codec_frame_unref(f); return GST_FLOW_ERROR; }
  f->output_buffer = o;
  if (key) GST_VIDEO_CODEC_FRAME_SET_SYNC_POINT(f);
  return gst_video_encoder_finish_frame(e, f);
}
static gboolean stop(GstVideoEncoder *e) { Enc *s = (Enc *)e; close_enc(s); if (s->in) gst_video_codec_state_unref(s->in); s->in = NULL; note("stop\n"); return TRUE; }
static void force_idr(Enc *s) { note("force-IDR\n"); g_atomic_int_set(&s->force, 1); }
static void setp(GObject *o, guint id, const GValue *v, GParamSpec *ps) {
  Enc *s = (Enc *)o;
  switch (id) {
    case P_BITRATE: s->bitrate = g_value_get_uint(v);
      if (s->x4 || s->x5) {
        note("bitrate %u\n", s->bitrate);
        if (s->x4) { s->p4.rc.i_bitrate = s->p4.rc.i_vbv_max_bitrate = s->p4.rc.i_vbv_buffer_size = s->bitrate / 1000; x264_encoder_reconfig(s->x4, &s->p4); }
      }
      break;
    case P_IFRAME: s->iframe = g_value_get_uint(v); break;
    case P_IDR: s->idr = g_value_get_uint(v); break;
    case P_PEAK: s->peak = g_value_get_uint(v); break;
    case P_VBV: s->vbv = g_value_get_uint(v); break;
    case P_PROFILE: s->profile = g_value_get_enum(v); break;
    case P_RATE: s->rate = g_value_get_enum(v); break;
    case P_PRESET: s->preset = g_value_get_enum(v); break;
    case P_TWO: s->two = g_value_get_boolean(v); break;
    case P_MAX: s->maxperf = g_value_get_boolean(v); break;
    case P_HEADERS: s->headers = g_value_get_boolean(v); break;
  }
}
static void enc_class_init(EncClass *k) {
  static const GEnumValue pr[] = {{0, "B", "Baseline"}, {2, "M", "Main"}, {4, "H", "High"}, {0, NULL, NULL}};
  static const GEnumValue ra[] = {{0, "V", "variable_bitrate"}, {1, "C", "constant_bitrate"}, {0, NULL, NULL}};
  static const GEnumValue le[] = {{0, "0", "DisablePreset"}, {1, "1", "UltraFastPreset"}, {2, "2", "FastPreset"}, {3, "3", "MediumPreset"}, {4, "4", "SlowPreset"}, {0, NULL, NULL}};
  GObjectClass *o = G_OBJECT_CLASS(k);
  o->set_property = setp;
#define U(id, n, d) g_object_class_install_property(o, id, g_param_spec_uint(n, n, n, 0, G_MAXUINT, d, G_PARAM_WRITABLE | G_PARAM_CONSTRUCT))
#define E(id, n, t, v, d) g_object_class_install_property(o, id, g_param_spec_enum(n, n, n, g_enum_register_static(t, v), d, G_PARAM_WRITABLE | G_PARAM_CONSTRUCT))
#define T(id, n) g_object_class_install_property(o, id, g_param_spec_boolean(n, n, n, FALSE, G_PARAM_WRITABLE | G_PARAM_CONSTRUCT))
  U(P_BITRATE, "bitrate", 4000000); U(P_IFRAME, "iframeinterval", 30); U(P_IDR, "idrinterval", 256); U(P_PEAK, "peak-bitrate", 0); U(P_VBV, "vbv-size", 4000000);
  E(P_PROFILE, "profile", "MockProfile", pr, 0); E(P_RATE, "control-rate", "MockRate", ra, 1); E(P_PRESET, "preset-level", "MockPreset", le, 1);
  T(P_TWO, "EnableTwopassCBR"); T(P_MAX, "maxperf-enable"); T(P_HEADERS, "insert-sps-pps");
  k->force_idr = force_idr;
  g_signal_new("force-IDR", G_TYPE_FROM_CLASS(k), G_SIGNAL_RUN_LAST | G_SIGNAL_ACTION, G_STRUCT_OFFSET(EncClass, force_idr), NULL, NULL, NULL, G_TYPE_NONE, 0);
  gst_element_class_add_static_pad_template(GST_ELEMENT_CLASS(k), &es);
  k->p.set_format = set_format; k->p.handle_frame = handle; k->p.stop = stop;
}
static void enc_init(Enc *s) {}
static void enc4_class_init(EncClass *k) { gst_element_class_add_static_pad_template(GST_ELEMENT_CLASS(k), &e4); gst_element_class_set_static_metadata(GST_ELEMENT_CLASS(k), "m", "Codec/Encoder/Video", "m", "t"); }
static void enc4_init(Enc *s) {}
static void enc5_class_init(EncClass *k) { gst_element_class_add_static_pad_template(GST_ELEMENT_CLASS(k), &e5); gst_element_class_set_static_metadata(GST_ELEMENT_CLASS(k), "m", "Codec/Encoder/Video", "m", "t"); }
static void enc5_init(Enc *s) { s->h265 = TRUE; }
static gboolean init(GstPlugin *p) {
  return gst_element_register(p, "nvvidconv", 0, conv_get_type()) && gst_element_register(p, "nvv4l2h264enc", 0, enc4_get_type()) &&
         gst_element_register(p, "nvv4l2h265enc", 0, enc5_get_type());
}
GST_PLUGIN_DEFINE(GST_VERSION_MAJOR, GST_VERSION_MINOR, mockr32, "test", init, "1", "MIT/X11", "t", "http://localhost/")
