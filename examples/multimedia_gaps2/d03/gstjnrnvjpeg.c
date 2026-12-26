/* gstjnrnvjpeg: the stock-named GStreamer elements nvjpegenc / nvjpegdec for the Nano Reborn editions.
 *
 * Hardware JPEG (NVJPG) runs in the R32.7.6 helper /opt/nvidia-gfx-r32/libexec/jnr-jpeg (jnr-jpeg.cpp), one helper
 * process per element instance, started through the private loader with a clean environment. This plugin links only
 * GLib/GStreamer: it can be loaded into any process (R36 pipelines, Python, GNOME apps) without bringing an NVIDIA
 * library of either generation into it. Replaces the R36 libgstnvjpeg.so, whose encoder failed in our
 * tests on the Nano (the kernel refuses that encoder: kernel patch 0144).
 *
 * Caps: both elements take or give video/x-raw and video/x-raw(memory:NVMM). NVMM frames are copied between the surface
 * and normal memory through NVIDIA's documented NvBufSurface interface (../jnr_nvmm.h); its libraries are opened only
 * when a pipeline uses these caps. The decoder gives the sampling of the JPEG when the next element takes it, otherwise
 * I420 (or YUY2 for a 4:2:2 JPEG). An element that takes memory:NVMM gets it: seen on the Nano, nvvidconv converts the
 * full range of a JPEG correctly only there (it ignores the colorimetry of video/x-raw caps), and it makes no RGB from
 * GRAY8. All others get video/x-raw. Each frame is copied over a socket to the helper and back.
 *
 * Ranks: PRIMARY for both (own choice; the R32.7.6 gstjpeg source has PRIMARY + 10 for nvjpegenc and + 15 for
 * nvjpegdec). The image's single GST_PLUGIN_FEATURE_RANK value may lower them.
 */
#ifdef HAVE_CONFIG_H
#include "config.h"
#endif
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <spawn.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/time.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

#include <gst/gst.h>
#include <gst/video/video.h>
#include <gst/video/gstvideoencoder.h>
#include <gst/video/gstvideodecoder.h>

#include "jnr_capture_meta.h"

#include "../jnr_nvmm.h"

#define PACKAGE "jnrnvjpeg"
#define VERSION "1.0"
#define R32_PREFIX "/opt/nvidia-gfx-r32"
#ifndef HELPER /* overridden only by the protocol test on a PC (d03_host_test.sh) */
#define HELPER R32_PREFIX "/libexec/jnr-jpeg"
#endif
#ifndef LOADER
#define LOADER "/lib/ld-linux-aarch64.so.1"
#endif
#define R32_EGL_VENDOR R32_PREFIX "/current/share/glvnd/egl_vendor.d/10_nvidia.json"
#define EGL_PLATFORMS R32_PREFIX "/libexec/egl-external-platform.d"
#define MAGIC_RQ 0x3151524au
#define MAGIC_RS 0x3153524au
#define MAX_PAYLOAD (64u << 20)
#define MAX_DIM 16384 /* as in jnr-jpeg.cpp */
#ifndef HELPER_LIMIT_S
#define HELPER_LIMIT_S 10 /* a helper that takes or gives no data for this long is stopped */
#endif

GST_DEBUG_CATEGORY_STATIC(jnr_nvjpeg_debug);
#define GST_CAT_DEFAULT jnr_nvjpeg_debug

/* ------------------------------------------------------------------ helper process */
typedef struct {
  pid_t pid;
  int fd;
} JnrHelper;

static gboolean xfer(int fd, void *p, size_t n, gboolean out) {
  size_t done = 0;
  while (done < n) {
    ssize_t r = out ? send(fd, (char *)p + done, n - done, MSG_NOSIGNAL) : recv(fd, (char *)p + done, n - done, 0);
    if (r < 0 && errno == EINTR) continue;
    if (r <= 0) return FALSE;
    done += (size_t)r;
  }
  return TRUE;
}

static void env_add(GPtrArray *a, const char *k, const char *v) {
  if (v) g_ptr_array_add(a, g_strdup_printf("%s=%s", k, v));
}

/* returns the wait status */
static int helper_stop(JnrHelper *h) {
  int st = 0;
  if (h->fd >= 0) {
    close(h->fd);
    h->fd = -1;
  }
  if (h->pid > 0) {
    int i;
    for (i = 0; i < 40; i++) { /* 2 s for a clean exit after EOF */
      const pid_t r = waitpid(h->pid, &st, WNOHANG);
      if (r == h->pid || (r < 0 && errno != EINTR)) break; /* or no child any more: the application ignores SIGCHLD */
      g_usleep(50000);
    }
    if (i == 40) {
      kill(h->pid, SIGKILL);
      waitpid(h->pid, &st, 0);
    }
    h->pid = -1;
  }
  return st;
}

/* reads a reply header; on status 0 returns the payload (g_free) */
static guint8 *helper_reply(JnrHelper *h, guint32 hd[6]) {
  if (!xfer(h->fd, hd, 6 * sizeof(guint32), FALSE) || hd[0] != MAGIC_RS || hd[5] > MAX_PAYLOAD) return NULL;
  guint8 *p = g_malloc(hd[5] ? hd[5] : 1);
  if (hd[5] && !xfer(h->fd, p, hd[5], FALSE)) {
    g_free(p);
    return NULL;
  }
  return p;
}

static gboolean helper_start(GstElement *el, JnrHelper *h) {
  int sv[2];
  h->pid = -1;
  h->fd = -1;
  if (access(HELPER, X_OK) != 0) {
    GST_ELEMENT_ERROR(el, RESOURCE, NOT_FOUND, ("hardware JPEG helper %s is not installed", HELPER), (NULL));
    return FALSE;
  }
  if (socketpair(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0, sv)) {
    GST_ELEMENT_ERROR(el, RESOURCE, FAILED, ("cannot start %s: %s", HELPER, g_strerror(errno)), (NULL));
    return FALSE;
  }
  GPtrArray *env = g_ptr_array_new_with_free_func(g_free);
  env_add(env, "PATH", "/usr/bin:/bin");
  env_add(env, "LANG", "C.UTF-8");
  env_add(env, "HOME", g_getenv("HOME"));
  env_add(env, "XDG_RUNTIME_DIR", g_getenv("XDG_RUNTIME_DIR"));
  env_add(env, "__EGL_VENDOR_LIBRARY_FILENAMES", R32_EGL_VENDOR);
  env_add(env, "__EGL_EXTERNAL_PLATFORM_CONFIG_DIRS", EGL_PLATFORMS);
  env_add(env, "JNR_GFX_GENERATION", "r32.7.6");
  env_add(env, "JNR_JPEG_LOADER", "inhibit-cache");
  g_ptr_array_add(env, NULL);
  char *argv[] = {(char *)LOADER, (char *)"--inhibit-cache", (char *)"--argv0", (char *)"jnr-jpeg", (char *)HELPER, NULL};
  posix_spawn_file_actions_t fa;
  posix_spawn_file_actions_init(&fa);
  posix_spawn_file_actions_adddup2(&fa, sv[1], 0);
  posix_spawn_file_actions_adddup2(&fa, sv[1], 1);
  posix_spawnattr_t at;
  sigset_t set;
  posix_spawnattr_init(&at);
  posix_spawnattr_setflags(&at, POSIX_SPAWN_SETSIGMASK | POSIX_SPAWN_SETSIGDEF | POSIX_SPAWN_SETPGROUP);
  sigemptyset(&set);
  posix_spawnattr_setsigmask(&at, &set);
  sigaddset(&set, SIGPIPE);
  sigaddset(&set, SIGINT);
  posix_spawnattr_setsigdefault(&at, &set);
  posix_spawnattr_setpgroup(&at, 0); /* Ctrl-C reaches the application, which then ends the stream */
  int e = posix_spawn(&h->pid, LOADER, &fa, &at, argv, (char **)env->pdata);
  posix_spawn_file_actions_destroy(&fa);
  posix_spawnattr_destroy(&at);
  g_ptr_array_unref(env);
  close(sv[1]);
  h->fd = sv[0];
  const struct timeval limit = {HELPER_LIMIT_S, 0}; /* recv and send then fail with EAGAIN */
  if (setsockopt(h->fd, SOL_SOCKET, SO_RCVTIMEO, &limit, sizeof limit) ||
      setsockopt(h->fd, SOL_SOCKET, SO_SNDTIMEO, &limit, sizeof limit))
    GST_WARNING_OBJECT(el, "no time limit for the helper: %s", g_strerror(errno));
  if (e) {
    h->pid = -1;
    helper_stop(h);
    GST_ELEMENT_ERROR(el, RESOURCE, FAILED, ("cannot start %s: %s", HELPER, g_strerror(e)), (NULL));
    return FALSE;
  }
  guint32 hd[6];
  guint8 *p = helper_reply(h, hd);
  g_free(p);
  if (!p || hd[1] != 0) {
    int st = helper_stop(h);
    GST_ELEMENT_ERROR(el, RESOURCE, FAILED, ("hardware JPEG helper did not start (exit %d, -1 = stopped after the time limit; 65 = foreign NVIDIA "
                      "generation mapped, 66 = not started through the private loader)",
                      WIFEXITED(st) ? WEXITSTATUS(st) : -1), (NULL));
    return FALSE;
  }
  return TRUE;
}

static guint8 *helper_call(JnrHelper *h, guint32 op, guint32 w, guint32 ht, guint32 q, const guint8 *data, guint32 len,
                           guint32 rs[6]) {
  guint32 hd[6] = {MAGIC_RQ, op, w, ht, q, len};
  if (len > MAX_PAYLOAD) { /* the helper would end; it is still there for the next frame */
    memset(rs, 0, 6 * sizeof(guint32));
    rs[1] = EFBIG;
    return g_malloc(1);
  }
  if (h->fd < 0 || !xfer(h->fd, hd, sizeof hd, TRUE) || !xfer(h->fd, (void *)data, len, TRUE)) return NULL;
  return helper_reply(h, rs);
}

/* ------------------------------------------------------------------ common properties */
/* the values of libjpeg's J_DCT_METHOD */
static GType idct_type(void) {
  static gsize t = 0;
  static const GEnumValue v[] = {{0, "Slow but accurate integer algorithm", "islow"}, {1, "Faster, less accurate integer method", "ifast"},
                                 {2, "Floating-point: accurate, fast on fast HW", "float"}, {0, NULL, NULL}};
  if (g_once_init_enter(&t)) g_once_init_leave(&t, g_enum_register_static("GstJnrJpegIdctMethod", v));
  return (GType)t;
}

typedef struct {
  gboolean on;
  guint64 us, frames;
} JnrPerf;

static void perf_print(JnrPerf *p, const char *name) {
  if (p->on && p->frames)
    g_print("%s: %" G_GUINT64_FORMAT " frames, %.2f ms per frame\n", name, p->frames, (double)p->us / 1000.0 / (double)p->frames);
  p->us = p->frames = 0;
}

static guint8 *helper_call_timed(JnrHelper *h, JnrPerf *p, guint32 op, guint32 w, guint32 ht, guint32 q, const guint8 *data,
                                 guint32 len, guint32 rs[6]) {
  gint64 t = g_get_monotonic_time();
  guint8 *r = helper_call(h, op, w, ht, q, data, len, rs);
  p->us += (guint64)(g_get_monotonic_time() - t);
  p->frames++;
  return r;
}

#define JPEG_RW (G_PARAM_READWRITE | G_PARAM_STATIC_STRINGS)
static void install_common(GObjectClass *oc, guint idct, guint perf) {
  g_object_class_install_property(oc, idct, g_param_spec_enum("idct-method", "IDCT Method",
      "Accepted for existing pipelines; the hardware has one method", idct_type(), 1, JPEG_RW));
  g_object_class_install_property(oc, perf, g_param_spec_boolean("Enableperf", "Enable perf",
      "Print the average time per frame at the end", FALSE, JPEG_RW));
}

/* ------------------------------------------------------------------ nvjpegenc */
typedef struct {
  GstVideoEncoder parent;
  JnrHelper h;
  gint quality, smoothing, idct;
  GstVideoCodecState *in;
  gboolean nvmm;
  JnrNvmm lib;
  JnrNvmmReader reader;
  JnrPerf perf;
  guint8 *raw; /* the frame as I420 */
  gsize raw_size;
} GstJnrJpegEnc;
typedef struct {
  GstVideoEncoderClass parent_class;
} GstJnrJpegEncClass;
G_DEFINE_TYPE(GstJnrJpegEnc, gst_jnr_jpeg_enc, GST_TYPE_VIDEO_ENCODER)
enum { PROP_0, PROP_QUALITY, PROP_SMOOTHING, PROP_IDCT, PROP_PERF };

static GstStaticPadTemplate enc_sink = GST_STATIC_PAD_TEMPLATE(
    "sink", GST_PAD_SINK, GST_PAD_ALWAYS,
    GST_STATIC_CAPS("video/x-raw, format=(string){ I420, YV12, NV12, GRAY8 }, width=(int)[2,16384], height=(int)[2,16384], "
                    "framerate=(fraction)[0/1,MAX]; "
                    "video/x-raw(" JNR_NVMM_FEATURE "), format=(string){ I420, NV12 }, width=(int)[2,16384], "
                    "height=(int)[2,16384], framerate=(fraction)[0/1,MAX]"));
static GstStaticPadTemplate enc_src = GST_STATIC_PAD_TEMPLATE(
    "src", GST_PAD_SRC, GST_PAD_ALWAYS,
    GST_STATIC_CAPS("image/jpeg, width=(int)[2,16384], height=(int)[2,16384], framerate=(fraction)[0/1,MAX]"));

static gboolean enc_start(GstVideoEncoder *e) { return helper_start(GST_ELEMENT(e), &((GstJnrJpegEnc *)e)->h); }
static gboolean enc_stop(GstVideoEncoder *e) {
  GstJnrJpegEnc *s = (GstJnrJpegEnc *)e;
  helper_stop(&s->h);
  jnr_nvmm_reader_clear(&s->lib, &s->reader);
  perf_print(&s->perf, "nvjpegenc");
  g_clear_pointer(&s->raw, g_free);
  s->raw_size = 0;
  g_clear_pointer(&s->in, gst_video_codec_state_unref);
  return TRUE;
}

static gboolean enc_set_format(GstVideoEncoder *e, GstVideoCodecState *st) {
  GstJnrJpegEnc *s = (GstJnrJpegEnc *)e;
  gint w = GST_VIDEO_INFO_WIDTH(&st->info), h = GST_VIDEO_INFO_HEIGHT(&st->info);
  if ((w & 1) || (h & 1)) {
    GST_ELEMENT_ERROR(e, STREAM, FORMAT, ("odd frame size %dx%d is not supported", w, h), (NULL));
    return FALSE;
  }
  g_clear_pointer(&s->in, gst_video_codec_state_unref);
  s->in = gst_video_codec_state_ref(st);
  s->nvmm = jnr_caps_nvmm(st->caps);
  GstVideoCodecState *out = gst_video_encoder_set_output_state(e, gst_caps_new_empty_simple("image/jpeg"), st);
  gst_video_codec_state_unref(out);
  return gst_video_encoder_negotiate(e);
}

/* the planes of `f` as tightly packed I420 */
static void to_i420(guint8 *d, const JnrFrame *f, GstVideoFormat fmt, guint w, guint h) {
  const guint cw = w / 2, ch = h / 2;
  guint8 *u = d + (gsize)w * h, *v = u + (gsize)cw * ch;
  jnr_copy_rows(d, w, f->data[0], f->stride[0], w, h);
  if (fmt == GST_VIDEO_FORMAT_GRAY8) {
    memset(u, 128, 2 * (gsize)cw * ch);
  } else if (fmt == GST_VIDEO_FORMAT_NV12) {
    for (guint y = 0; y < ch; y++) {
      const guint8 *p = f->data[1] + (gsize)y * f->stride[1];
      for (guint x = 0; x < cw; x++) {
        *u++ = p[2 * x];
        *v++ = p[2 * x + 1];
      }
    }
  } else {
    const guint iu = fmt == GST_VIDEO_FORMAT_YV12 ? 2 : 1;
    jnr_copy_rows(u, cw, f->data[iu], f->stride[iu], cw, ch);
    jnr_copy_rows(v, cw, f->data[3 - iu], f->stride[3 - iu], cw, ch);
  }
}

static GstFlowReturn enc_handle_frame(GstVideoEncoder *e, GstVideoCodecFrame *f) {
  GstJnrJpegEnc *s = (GstJnrJpegEnc *)e;
  JnrFrame in;
  const char *why = s->in ? jnr_frame_get(&in, s->nvmm, &s->lib, &s->reader, f->input_buffer, &s->in->info) : "no caps";
  if (why) {
    gst_video_codec_frame_unref(f);
    GST_ELEMENT_ERROR(e, STREAM, ENCODE, ("cannot read the input frame: %s", why), (NULL));
    return GST_FLOW_ERROR;
  }
  guint32 w = GST_VIDEO_INFO_WIDTH(&s->in->info), h = GST_VIDEO_INFO_HEIGHT(&s->in->info);
  gsize len = (gsize)w * h + 2 * ((w / 2) * (h / 2));
  if (s->raw_size != len) { /* kept: the pages of a new block of this size cost about 3 ms per frame on the Nano */
    g_free(s->raw);
    s->raw = g_malloc(len);
    s->raw_size = len;
  }
  to_i420(s->raw, &in, GST_VIDEO_INFO_FORMAT(&s->in->info), w, h);
  jnr_frame_done(&in);
  guint32 rs[6];
  guint8 *jpg = helper_call_timed(&s->h, &s->perf, 1, w, h, (guint32)s->quality, s->raw, (guint32)len, rs);
  if (!jpg || rs[1]) {
    g_free(jpg);
    gst_video_codec_frame_unref(f);
    GST_ELEMENT_ERROR(e, STREAM, ENCODE, ("hardware JPEG encode failed (%s)", jpg ? g_strerror(rs[1]) : "helper gone"),
                      (NULL));
    return GST_FLOW_ERROR;
  }
  f->output_buffer = gst_buffer_new_wrapped(jpg, rs[5]);
  struct jnr_capture c; /* a frame of the camera has it: the photo gets an EXIF block */
  if (jnr_capture_meta_get(f->input_buffer, &c))
    jnr_exif_prepend(f->output_buffer, &c, "nvjpegenc");
  GST_VIDEO_CODEC_FRAME_SET_SYNC_POINT(f);
  return gst_video_encoder_finish_frame(e, f);
}

static void enc_set_property(GObject *o, guint id, const GValue *v, GParamSpec *ps) {
  GstJnrJpegEnc *s = (GstJnrJpegEnc *)o;
  switch (id) {
    case PROP_QUALITY: s->quality = g_value_get_int(v); break;
    case PROP_SMOOTHING: s->smoothing = g_value_get_int(v); break;
    case PROP_IDCT: s->idct = g_value_get_enum(v); break;
    case PROP_PERF: s->perf.on = g_value_get_boolean(v); break;
    default: G_OBJECT_WARN_INVALID_PROPERTY_ID(o, id, ps);
  }
}
static void enc_get_property(GObject *o, guint id, GValue *v, GParamSpec *ps) {
  GstJnrJpegEnc *s = (GstJnrJpegEnc *)o;
  switch (id) {
    case PROP_QUALITY: g_value_set_int(v, s->quality); break;
    case PROP_SMOOTHING: g_value_set_int(v, s->smoothing); break;
    case PROP_IDCT: g_value_set_enum(v, s->idct); break;
    case PROP_PERF: g_value_set_boolean(v, s->perf.on); break;
    default: G_OBJECT_WARN_INVALID_PROPERTY_ID(o, id, ps);
  }
}

static void gst_jnr_jpeg_enc_class_init(GstJnrJpegEncClass *k) {
  GObjectClass *oc = G_OBJECT_CLASS(k);
  GstElementClass *ec = GST_ELEMENT_CLASS(k);
  GstVideoEncoderClass *vc = GST_VIDEO_ENCODER_CLASS(k);
  oc->set_property = enc_set_property;
  oc->get_property = enc_get_property;
  g_object_class_install_property(oc, PROP_QUALITY,
      g_param_spec_int("quality", "Quality", "Quality of encoding", 0, 100, 85,
                       G_PARAM_READWRITE | G_PARAM_STATIC_STRINGS));
  g_object_class_install_property(oc, PROP_SMOOTHING,
      g_param_spec_int("smoothing", "Smoothing", "Accepted for existing pipelines; no effect on YUV input, as in the stock element",
                       0, 100, 0, JPEG_RW));
  install_common(oc, PROP_IDCT, PROP_PERF);
  gst_element_class_add_static_pad_template(ec, &enc_sink);
  gst_element_class_add_static_pad_template(ec, &enc_src);
  gst_element_class_set_static_metadata(ec, "JPEG encoder", "Codec/Encoder/Image",
      "Hardware JPEG encoder (NVJPG, R32.7.6 out of process)", "Nano Reborn");
  vc->start = enc_start;
  vc->stop = enc_stop;
  vc->set_format = enc_set_format;
  vc->handle_frame = enc_handle_frame;
}
static void gst_jnr_jpeg_enc_init(GstJnrJpegEnc *s) {
  s->quality = 85;
  s->idct = 1;
  s->h.pid = -1;
  s->h.fd = -1;
}

/* ------------------------------------------------------------------ nvjpegdec */
typedef struct {
  GstVideoDecoder parent;
  JnrHelper h;
  GstVideoCodecState *in;
  GstVideoFormat native; /* sampling of the last JPEG */
  gboolean nvmm;
  JnrNvmm lib;
  JnrPerf perf;
  gint max_errors, errors, idct;
  gboolean deepstream;
} GstJnrJpegDec;
typedef struct {
  GstVideoDecoderClass parent_class;
} GstJnrJpegDecClass;
G_DEFINE_TYPE(GstJnrJpegDec, gst_jnr_jpeg_dec, GST_TYPE_VIDEO_DECODER)
enum { PROP_D0, PROP_D_IDCT, PROP_D_MAX_ERRORS, PROP_D_PERF, PROP_D_DEEPSTREAM };

/* ---- NVMM output: memory whose map gives a NvBufSurface, as in the published gst-nvvidconv source of R36.4.4 */
typedef struct {
  GstMemory mem;
  NvBufSurface *surf;
} JnrNvmmMemory;
typedef struct {
  GstAllocator parent;
  JnrNvmm lib;
  guint w, h;
  NvBufSurfaceColorFormat color;
} JnrNvmmAllocator;
typedef struct {
  GstAllocatorClass parent_class;
} JnrNvmmAllocatorClass;
G_DEFINE_TYPE(JnrNvmmAllocator, jnr_nvmm_allocator, GST_TYPE_ALLOCATOR)

static GstMemory *nvmm_alloc(GstAllocator *a, gsize size, GstAllocationParams *p) {
  JnrNvmmAllocator *n = (JnrNvmmAllocator *)a;
  NvBufSurface *surf = jnr_nvmm_new(&n->lib, n->w, n->h, n->color, NvBufSurfaceTag_JPEG);
  if (!surf) return NULL;
  JnrNvmmMemory *m = g_new0(JnrNvmmMemory, 1);
  gst_memory_init(&m->mem, GST_MEMORY_FLAG_NO_SHARE, a, NULL, sizeof(NvBufSurface), 0, 0, sizeof(NvBufSurface));
  m->surf = surf;
  return &m->mem;
}
static void nvmm_free(GstAllocator *a, GstMemory *mem) {
  JnrNvmmMemory *m = (JnrNvmmMemory *)mem;
  ((JnrNvmmAllocator *)a)->lib.destroy(m->surf);
  g_free(m);
}
static gpointer nvmm_mem_map(GstMemory *mem, gsize max, GstMapFlags fl) { return ((JnrNvmmMemory *)mem)->surf; }
static void nvmm_mem_unmap(GstMemory *mem) {}
static void jnr_nvmm_allocator_class_init(JnrNvmmAllocatorClass *k) {
  GST_ALLOCATOR_CLASS(k)->alloc = nvmm_alloc;
  GST_ALLOCATOR_CLASS(k)->free = nvmm_free;
}
static void jnr_nvmm_allocator_init(JnrNvmmAllocator *a) {
  GstAllocator *b = GST_ALLOCATOR_CAST(a);
  b->mem_type = "JnrNvmmMemory";
  b->mem_map = nvmm_mem_map;
  b->mem_unmap = nvmm_mem_unmap;
  GST_OBJECT_FLAG_SET(a, GST_ALLOCATOR_FLAG_CUSTOM_ALLOC);
}

/* JPEG files carry full-range BT.601 values (JFIF); "ER" is the header's name for the full range. The header has no such
 * format for planar 4:2:2, and the Nano's allocator refuses the one for planar 4:4:4: these two get the values of the
 * limited range (nvmm_limited). */
static NvBufSurfaceColorFormat nvmm_color(GstVideoFormat f) {
  switch (f) {
    case GST_VIDEO_FORMAT_Y42B: return NVBUF_COLOR_FORMAT_YUV422;
    case GST_VIDEO_FORMAT_Y444: return NVBUF_COLOR_FORMAT_YUV444;
    case GST_VIDEO_FORMAT_GRAY8: return NVBUF_COLOR_FORMAT_GRAY8;
    case GST_VIDEO_FORMAT_YUY2: return NVBUF_COLOR_FORMAT_YUYV_ER;
    default: return NVBUF_COLOR_FORMAT_YUV420_ER;
  }
}

static gboolean nvmm_limited(GstVideoFormat f) { return f == GST_VIDEO_FORMAT_Y42B || f == GST_VIDEO_FORMAT_Y444; }

/* full range to limited range, in place: 0..255 becomes 16..235 (Y) or 16..240 (chroma) */
static void to_limited(guint8 *p, gsize n, gboolean chroma) {
  guint8 map[256];
  for (gint v = 0; v < 256; v++) map[v] = (guint8)(16 + (v * (chroma ? 224 : 219) + 127) / 255);
  if (chroma) map[128] = 128;
  for (gsize i = 0; i < n; i++) p[i] = map[p[i]];
}

static GstStaticPadTemplate dec_sink =
    GST_STATIC_PAD_TEMPLATE("sink", GST_PAD_SINK, GST_PAD_ALWAYS, GST_STATIC_CAPS("image/jpeg"));
static GstStaticPadTemplate dec_src = GST_STATIC_PAD_TEMPLATE(
    "src", GST_PAD_SRC, GST_PAD_ALWAYS,
    GST_STATIC_CAPS("video/x-raw, format=(string){ I420, Y42B, Y444, GRAY8, YUY2 }, width=(int)[1,16384], "
                    "height=(int)[1,16384], framerate=(fraction)[0/1,MAX]; "
                    "video/x-raw(" JNR_NVMM_FEATURE "), format=(string){ I420, Y42B, Y444, GRAY8, YUY2 }, width=(int)[2,16384], "
                    "height=(int)[2,16384], framerate=(fraction)[0/1,MAX]"));

static gboolean dec_start(GstVideoDecoder *d) {
  gst_video_decoder_set_packetized(d, TRUE);
  return helper_start(GST_ELEMENT(d), &((GstJnrJpegDec *)d)->h);
}
static gboolean dec_stop(GstVideoDecoder *d) {
  GstJnrJpegDec *s = (GstJnrJpegDec *)d;
  helper_stop(&s->h);
  perf_print(&s->perf, "nvjpegdec");
  s->native = GST_VIDEO_FORMAT_UNKNOWN;
  s->errors = 0;
  g_clear_pointer(&s->in, gst_video_codec_state_unref);
  return TRUE;
}
static gboolean dec_set_format(GstVideoDecoder *d, GstVideoCodecState *st) {
  GstJnrJpegDec *s = (GstJnrJpegDec *)d;
  g_clear_pointer(&s->in, gst_video_codec_state_unref);
  s->in = gst_video_codec_state_ref(st);
  return TRUE;
}

static gboolean dec_decide_allocation(GstVideoDecoder *d, GstQuery *q) {
  GstJnrJpegDec *s = (GstJnrJpegDec *)d;
  GstCaps *caps = NULL;
  GstVideoInfo vi;
  gst_query_parse_allocation(q, &caps, NULL);
  if (!jnr_caps_nvmm(caps)) return GST_VIDEO_DECODER_CLASS(gst_jnr_jpeg_dec_parent_class)->decide_allocation(d, q);
  if (!gst_video_info_from_caps(&vi, caps)) return FALSE;
  JnrNvmmAllocator *a = g_object_new(jnr_nvmm_allocator_get_type(), NULL);
  gst_object_ref_sink(a);
  a->lib = s->lib;
  a->w = (guint)GST_VIDEO_INFO_WIDTH(&vi);
  a->h = (guint)GST_VIDEO_INFO_HEIGHT(&vi);
  a->color = nvmm_color(GST_VIDEO_INFO_FORMAT(&vi));
  GstBufferPool *pool = gst_buffer_pool_new();
  GstStructure *c = gst_buffer_pool_get_config(pool);
  gst_buffer_pool_config_set_params(c, caps, sizeof(NvBufSurface), 2, 0);
  gst_buffer_pool_config_set_allocator(c, GST_ALLOCATOR_CAST(a), NULL);
  gboolean ok = gst_buffer_pool_set_config(pool, c);
  if (gst_query_get_n_allocation_pools(q)) gst_query_set_nth_allocation_pool(q, 0, pool, sizeof(NvBufSurface), 2, 0);
  else gst_query_add_allocation_pool(q, pool, sizeof(NvBufSurface), 2, 0);
  /* An allocation that fails later looks like a flush to the base class: the pipeline would stop without a message. */
  ok = ok && gst_buffer_pool_set_active(pool, TRUE);
  if (!ok)
    GST_ELEMENT_ERROR(d, RESOURCE, NO_SPACE_LEFT, ("NVIDIA's buffer library gave no %s surface of %ux%u",
                      gst_video_format_to_string(GST_VIDEO_INFO_FORMAT(&vi)), a->w, a->h), (NULL));
  gst_object_unref(pool);
  gst_object_unref(a);
  return ok;
}

/* TRUE if the caps of the next element name memory:NVMM; an element that takes anything does not name it */
static gboolean names_nvmm(const GstCaps *peer) {
  for (guint i = 0; !gst_caps_is_any(peer) && i < gst_caps_get_size(peer); i++) {
    GstCapsFeatures *f = gst_caps_get_features(peer, i);
    if (!gst_caps_features_is_any(f) && gst_caps_features_contains(f, JNR_NVMM_FEATURE)) return TRUE;
  }
  return FALSE;
}

/* Output format for a JPEG of sampling `native`: what the next element takes, best first. */
static GstVideoFormat choose_output(GstJnrJpegDec *s, GstVideoFormat native, guint w, guint h, gboolean *nvmm) {
  GstPad *src = GST_VIDEO_DECODER_SRC_PAD(s);
  const gboolean c422 = native == GST_VIDEO_FORMAT_Y42B, grey = native == GST_VIDEO_FORMAT_GRAY8;
  /* NVMM: YUY2 keeps the full range of a 4:2:2 file. nvvidconv makes no RGB from a GRAY8 surface, but from I420. */
  const GstVideoFormat f[2][3] = {
      {native, c422 ? GST_VIDEO_FORMAT_YUY2 : GST_VIDEO_FORMAT_I420, GST_VIDEO_FORMAT_I420},
      {c422 ? GST_VIDEO_FORMAT_YUY2 : grey ? GST_VIDEO_FORMAT_I420 : native, native, GST_VIDEO_FORMAT_I420}};
  /* Not gst_pad_get_allowed_caps: it asks with a filter, and nvvidconv then leaves its NVMM caps out. */
  GstCaps *peer = gst_pad_peer_query_caps(src, NULL), *own = gst_pad_get_pad_template_caps(src);
  GstCaps *allowed = gst_caps_intersect(own, peer);
  const char *why = "";
  const guint first = names_nvmm(peer) && jnr_nvmm_load(&s->lib, &why);
  GST_DEBUG_OBJECT(s, "NVMM first: %u %s, allowed: %" GST_PTR_FORMAT, first, why, allowed);
  gst_caps_unref(peer);
  gst_caps_unref(own);
  for (guint i = 0; i < 9; i++) {
    const guint kind = i < 6 ? first ^ (i / 3) : 1;
    const GstVideoFormat fmt = f[kind][i % 3];
    if (kind && ((w | h) & 1) && fmt != GST_VIDEO_FORMAT_Y444 && fmt != GST_VIDEO_FORMAT_GRAY8 && i < 6)
      continue; /* normal memory takes an odd size; without it the caller posts the error */
    GstCaps *c = gst_caps_new_simple("video/x-raw", "format", G_TYPE_STRING, gst_video_format_to_string(fmt), "width", G_TYPE_INT,
                                     (gint)w, "height", G_TYPE_INT, (gint)h, NULL);
    if (kind) gst_caps_set_features_simple(c, gst_caps_features_new(JNR_NVMM_FEATURE, NULL));
    gboolean ok = gst_caps_can_intersect(c, allowed);
    gst_caps_unref(c);
    if (ok) {
      gst_caps_unref(allowed);
      *nvmm = kind;
      return fmt;
    }
  }
  gst_caps_unref(allowed);
  *nvmm = FALSE;
  return native;
}

typedef struct {
  guint8 *p;
  guint32 bytes, rows; /* one row, tightly packed */
} JnrPlane;
static inline guint px(const JnrPlane *s, guint x, guint y) { return s->p[(gsize)MIN(y, s->rows - 1) * s->bytes + MIN(x, s->bytes - 1)]; }

/* the helper's planes in the output format; chroma is averaged where the output has less of it */
static void write_planes(GstVideoFormat out, GstVideoFormat native, const JnrPlane *s, guint w, guint h, guint8 *const d[3],
                         const guint stride[3]) {
  const guint cw = (w + 1) / 2, ch = (h + 1) / 2;
  if (out == native) {
    const guint n = out == GST_VIDEO_FORMAT_GRAY8 ? 1 : 3;
    for (guint i = 0; i < n; i++) {
      const guint pw = i && out != GST_VIDEO_FORMAT_Y444 ? cw : w, ph = i && out == GST_VIDEO_FORMAT_I420 ? ch : h;
      jnr_copy_rows(d[i], stride[i], s[i].p, s[i].bytes, MIN(pw, s[i].bytes), MIN(ph, s[i].rows));
    }
  } else if (out == GST_VIDEO_FORMAT_YUY2) {
    for (guint y = 0; y < h; y++) {
      guint8 *o = d[0] + (gsize)y * stride[0];
      for (guint x = 0; x < 2 * cw; x++) { /* two pixels share their chroma: an odd width needs the second one too */
        o[2 * x] = (guint8)px(&s[0], x, y);
        o[2 * x + 1] = (guint8)px(&s[1 + (x & 1)], x / 2, y);
      }
    }
  } else { /* I420 from another sampling */
    jnr_copy_rows(d[0], stride[0], s[0].p, s[0].bytes, MIN(w, s[0].bytes), MIN(h, s[0].rows));
    for (guint i = 1; i < 3; i++) {
      for (guint y = 0; y < ch; y++) {
        guint8 *o = d[i] + (gsize)y * stride[i];
        for (guint x = 0; x < cw; x++) {
          if (native == GST_VIDEO_FORMAT_GRAY8) o[x] = 128;
          else if (native == GST_VIDEO_FORMAT_Y42B) o[x] = (guint8)((px(&s[i], x, 2 * y) + px(&s[i], x, 2 * y + 1) + 1) / 2);
          else o[x] = (guint8)((px(&s[i], 2 * x, 2 * y) + px(&s[i], 2 * x + 1, 2 * y) + px(&s[i], 2 * x, 2 * y + 1) +
                                px(&s[i], 2 * x + 1, 2 * y + 1) + 2) / 4);
        }
      }
    }
  }
}

/* writes a decoded frame into an NVMM buffer; NULL on success */
static const char *fill_nvmm(JnrNvmm *n, GstBuffer *b, GstVideoFormat out, GstVideoFormat native, const JnrPlane *s, guint w, guint h) {
  GstMapInfo m;
  guint8 *d[3];
  guint stride[3], i, k;
  const char *why = NULL;
  if (!gst_buffer_map(b, &m, GST_MAP_WRITE)) return "the output buffer cannot be mapped";
  NvBufSurface *surf = (NvBufSurface *)m.data;
  const NvBufSurfaceParams *sp = &surf->surfaceList[0];
  const guint np = sp->planeParams.num_planes;
  if (np != (out == GST_VIDEO_FORMAT_GRAY8 || out == GST_VIDEO_FORMAT_YUY2 ? 1u : 3u)) {
    gst_buffer_unmap(b, &m);
    return "unexpected number of planes";
  }
  for (i = 0; i < np; i++) {
    if (n->map(surf, 0, (int)i, NVBUF_MAP_READ_WRITE)) {
      why = "NvBufSurfaceMap failed";
      break;
    }
    d[i] = sp->mappedAddr.addr[i];
    stride[i] = sp->planeParams.pitch[i];
  }
  for (k = 0; !why && k < np; k++) if (n->sync_cpu(surf, 0, (int)k)) why = "NvBufSurfaceSyncForCpu failed";
  if (!why) write_planes(out, native, s, w, h, d, stride);
  for (k = 0; k < i; k++) {
    if (!why && n->sync_device(surf, 0, (int)k)) why = "NvBufSurfaceSyncForDevice failed";
    n->unmap(surf, 0, (int)k);
  }
  surf->numFilled = 1;
  gst_buffer_unmap(b, &m);
  return why;
}

static GstFlowReturn dec_handle_frame(GstVideoDecoder *d, GstVideoCodecFrame *f) {
  GstJnrJpegDec *s = (GstJnrJpegDec *)d;
  static const GstVideoFormat fmts[] = {GST_VIDEO_FORMAT_UNKNOWN, GST_VIDEO_FORMAT_I420, GST_VIDEO_FORMAT_Y42B,
                                        GST_VIDEO_FORMAT_Y444, GST_VIDEO_FORMAT_GRAY8};
  GstMapInfo m;
  guint32 rs[6];
  const char *why = "hardware JPEG helper failed";
  if (!gst_buffer_map(f->input_buffer, &m, GST_MAP_READ)) goto error;
  guint8 *p = helper_call_timed(&s->h, &s->perf, 2, 0, 0, 0, m.data, (guint32)m.size, rs);
  gst_buffer_unmap(f->input_buffer, &m);
  if (!p || rs[1] || rs[4] < 1 || rs[4] > 4 || rs[5] < 4) {
    GST_ELEMENT_WARNING(d, STREAM, DECODE, ("hardware JPEG decode failed (%s)",
                        !p ? "helper gone" : rs[1] ? g_strerror(rs[1]) : "bad reply"), (NULL));
    g_free(p);
    if (!p) goto error;
    if (s->max_errors > 0 && ++s->errors > s->max_errors) {
      why = "more bad JPEG frames in a row than max-errors allows";
      goto error;
    }
    return gst_video_decoder_drop_frame(d, f);
  }
  s->errors = 0;
  const guint32 w = rs[2], h = rs[3], np = ((guint32 *)p)[0], *ph = (guint32 *)p;
  const GstVideoFormat native = fmts[rs[4]];
  JnrPlane pl[3];
  gsize at = 4 + 8 * (gsize)np;
  if (np != (native == GST_VIDEO_FORMAT_GRAY8 ? 1u : 3u) || rs[5] < at || !w || !h || w > MAX_DIM || h > MAX_DIM) goto bad_reply;
  for (guint i = 0; i < np; i++) {
    pl[i] = (JnrPlane){p + at, ph[1 + 2 * i], ph[2 + 2 * i]};
    if (!pl[i].bytes || !pl[i].rows || (guint64)pl[i].bytes * pl[i].rows > rs[5] - at) goto bad_reply;
    at += (gsize)pl[i].bytes * pl[i].rows;
  }
  GstVideoCodecState *out = gst_video_decoder_get_output_state(d);
  if (!out || s->native != native || GST_VIDEO_INFO_WIDTH(&out->info) != (gint)w || GST_VIDEO_INFO_HEIGHT(&out->info) != (gint)h ||
      gst_pad_needs_reconfigure(GST_VIDEO_DECODER_SRC_PAD(d))) {
    gboolean ok = TRUE;
    if (out) gst_video_codec_state_unref(out);
    GstVideoFormat fmt = choose_output(s, native, w, h, &s->nvmm);
    if (s->nvmm && !jnr_nvmm_load(&s->lib, &why)) {
      g_free(p);
      goto error;
    }
    if (s->nvmm && fmt != GST_VIDEO_FORMAT_Y444 && fmt != GST_VIDEO_FORMAT_GRAY8 && ((w | h) & 1)) {
      why = "memory:NVMM output needs an even frame size";
      g_free(p);
      goto error;
    }
    out = gst_video_decoder_set_output_state(d, fmt, w, h, s->in);
    /* JFIF: full-range BT.601. Without this GStreamer assumes limited range, and BT.709 for large frames. */
    out->info.colorimetry.range = s->nvmm && nvmm_limited(fmt) ? GST_VIDEO_COLOR_RANGE_16_235 : GST_VIDEO_COLOR_RANGE_0_255;
    out->info.colorimetry.matrix = GST_VIDEO_COLOR_MATRIX_BT601;
    out->info.colorimetry.transfer = GST_VIDEO_TRANSFER_UNKNOWN;
    out->info.colorimetry.primaries = GST_VIDEO_COLOR_PRIMARIES_UNKNOWN;
    if (s->nvmm) {
      out->caps = gst_video_info_to_caps(&out->info);
      gst_caps_set_features_simple(out->caps, gst_caps_features_new(JNR_NVMM_FEATURE, NULL));
    }
    ok = gst_video_decoder_negotiate(d);
    if (!ok) {
      gst_video_codec_state_unref(out);
      g_free(p);
      if (GST_PAD_IS_FLUSHING(GST_VIDEO_DECODER_SRC_PAD(d))) {
        gst_video_decoder_drop_frame(d, f);
        return GST_FLOW_FLUSHING;
      }
      gst_video_decoder_drop_frame(d, f);
      return GST_FLOW_NOT_NEGOTIATED;
    }
    s->native = native;
  }
  GstFlowReturn ret = gst_video_decoder_allocate_output_frame(d, f);
  if (ret != GST_FLOW_OK) {
    gst_video_codec_state_unref(out);
    g_free(p);
    gst_video_decoder_drop_frame(d, f);
    return ret;
  }
  const GstVideoFormat fmt = GST_VIDEO_INFO_FORMAT(&out->info);
  const char *bad = NULL;
  if (s->nvmm) {
    for (guint i = 0; nvmm_limited(fmt) && i < np; i++) to_limited(pl[i].p, (gsize)pl[i].bytes * pl[i].rows, i > 0);
    bad = fill_nvmm(&s->lib, f->output_buffer, fmt, native, pl, w, h);
  } else {
    GstVideoFrame vf;
    if (!gst_video_frame_map(&vf, &out->info, f->output_buffer, GST_MAP_WRITE)) {
      bad = "the output buffer cannot be mapped";
    } else {
      guint8 *dp[3];
      guint ds[3];
      for (guint i = 0; i < GST_VIDEO_FRAME_N_PLANES(&vf); i++) {
        dp[i] = GST_VIDEO_FRAME_PLANE_DATA(&vf, i);
        ds[i] = (guint)GST_VIDEO_FRAME_PLANE_STRIDE(&vf, i);
      }
      write_planes(fmt, native, pl, w, h, dp, ds);
      gst_video_frame_unmap(&vf);
    }
  }
  gst_video_codec_state_unref(out);
  g_free(p);
  if (bad) {
    why = bad;
    goto error;
  }
  return gst_video_decoder_finish_frame(d, f);
bad_reply:
  g_free(p);
error:
  gst_video_decoder_drop_frame(d, f);
  GST_ELEMENT_ERROR(d, STREAM, DECODE, ("%s", why), (NULL));
  return GST_FLOW_ERROR;
}

static void dec_set_property(GObject *o, guint id, const GValue *v, GParamSpec *ps) {
  GstJnrJpegDec *s = (GstJnrJpegDec *)o;
  switch (id) {
    case PROP_D_IDCT: s->idct = g_value_get_enum(v); break;
    case PROP_D_MAX_ERRORS: s->max_errors = g_value_get_int(v); break;
    case PROP_D_PERF: s->perf.on = g_value_get_boolean(v); break;
    case PROP_D_DEEPSTREAM: s->deepstream = g_value_get_boolean(v); break;
    default: G_OBJECT_WARN_INVALID_PROPERTY_ID(o, id, ps);
  }
}
static void dec_get_property(GObject *o, guint id, GValue *v, GParamSpec *ps) {
  GstJnrJpegDec *s = (GstJnrJpegDec *)o;
  switch (id) {
    case PROP_D_IDCT: g_value_set_enum(v, s->idct); break;
    case PROP_D_MAX_ERRORS: g_value_set_int(v, s->max_errors); break;
    case PROP_D_PERF: g_value_set_boolean(v, s->perf.on); break;
    case PROP_D_DEEPSTREAM: g_value_set_boolean(v, s->deepstream); break;
    default: G_OBJECT_WARN_INVALID_PROPERTY_ID(o, id, ps);
  }
}

static void gst_jnr_jpeg_dec_class_init(GstJnrJpegDecClass *k) {
  GObjectClass *oc = G_OBJECT_CLASS(k);
  oc->set_property = dec_set_property;
  oc->get_property = dec_get_property;
  install_common(oc, PROP_D_IDCT, PROP_D_PERF);
  g_object_class_install_property(oc, PROP_D_MAX_ERRORS, g_param_spec_int("max-errors", "Maximum Consecutive Decoding Errors",
      "Stop after more than this many bad frames in a row (0 or -1 = skip them without a limit)", -1, G_MAXINT, 0, JPEG_RW));
  g_object_class_install_property(oc, PROP_D_DEEPSTREAM, g_param_spec_boolean("DeepStream", "Is the pipeline DeepStream",
      "Accepted for existing pipelines; no effect", FALSE, JPEG_RW));
  GstElementClass *ec = GST_ELEMENT_CLASS(k);
  GstVideoDecoderClass *vc = GST_VIDEO_DECODER_CLASS(k);
  gst_element_class_add_static_pad_template(ec, &dec_sink);
  gst_element_class_add_static_pad_template(ec, &dec_src);
  gst_element_class_set_static_metadata(ec, "JPEG decoder", "Codec/Decoder/Image",
      "Hardware JPEG decoder (NVJPG, R32.7.6 out of process)", "Nano Reborn");
  vc->start = dec_start;
  vc->stop = dec_stop;
  vc->set_format = dec_set_format;
  vc->handle_frame = dec_handle_frame;
  vc->decide_allocation = dec_decide_allocation;
}
static void gst_jnr_jpeg_dec_init(GstJnrJpegDec *s) {
  s->idct = 1;
  s->h.pid = -1;
  s->h.fd = -1;
}

static gboolean plugin_init(GstPlugin *plugin) {
  GST_DEBUG_CATEGORY_INIT(jnr_nvjpeg_debug, "jnrnvjpeg", 0, "JNR hardware JPEG");
  return gst_element_register(plugin, "nvjpegenc", GST_RANK_PRIMARY, gst_jnr_jpeg_enc_get_type()) &&
         gst_element_register(plugin, "nvjpegdec", GST_RANK_PRIMARY, gst_jnr_jpeg_dec_get_type());
}

GST_PLUGIN_DEFINE(GST_VERSION_MAJOR, GST_VERSION_MINOR, jnrnvjpeg, "JNR hardware JPEG (NVJPG through R32.7.6 out of process)",
                  plugin_init, VERSION, "MIT/X11", "nano-reborn", "https://nano-reborn.invalid/")
