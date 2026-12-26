/* gstjnrhwenc: hardware H.264 and H.265 encoding for GStreamer applications of the Nano Reborn editions.
 *
 *   nvv4l2h264enc, nvv4l2h265enc    the names of the stock JetPack elements
 *   jnrh264enc, jnrh265enc          the same elements under names of our own
 *
 * The encoder runs in the separate program /opt/nvidia-gfx-r32/libexec/jnr-hwenc (jnr-hwenc.c), one process per element
 * and stream, with the R32.7.6 drivers. This plugin links only GLib and GStreamer. The R36.4.4 encoder elements must not
 * be used on this chip; the image's build of the R36 plugin does not register them, so these names are free.
 *
 * Input: video/x-raw or video/x-raw(memory:NVMM), I420 or NV12, even sizes from 32x32 to 4096x4096. NVMM frames are
 * copied to normal memory first (../multimedia_gaps2/jnr_nvmm.h). Every frame then goes through a socket to the program.
 * Output: byte-stream, one access unit per buffer, SPS and PPS before every IDR frame.
 *
 * Property names, types and defaults are those of the published gst-nvvideo4linux2 source of R32.7.6. "bitrate" and the
 * action signal "force-IDR" also work while the encoder runs.
 *
 * Threads: the streaming thread writes frames with the encoder's stream lock released; a reader thread takes the access
 * units and finishes the frames in order (the program is never asked for B frames).
 */
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <signal.h>
#include <spawn.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/wait.h>
#include <unistd.h>

#include <gst/gst.h>
#include <gst/video/gstvideoencoder.h>
#include <gst/video/video.h>

#include "jnr_nvmm.h"

#define PACKAGE "jnrhwenc"
#define VERSION "1.0"
#ifndef HELPER /* another program only in the PC test (host_test.sh) */
#define HELPER "/opt/nvidia-gfx-r32/libexec/jnr-hwenc"
#endif
#define RECORD_MAGIC 0x3145484au /* "JHE1" */
#define MAX_RECORD (64u << 20)
#define STALL_MS 10000 /* no byte taken, or at the end no access unit given, for this long: the program hangs */
#define CONTROL_FD 3
#define MIN_BITRATE 10000u
#define MAX_BITRATE 200000000u

GST_DEBUG_CATEGORY_STATIC(jnr_hwenc_debug);
#define GST_CAT_DEFAULT jnr_hwenc_debug

typedef struct {
  GstVideoEncoder parent;
  GstVideoCodecState *in;
  gboolean nvmm;
  JnrNvmm lib;
  JnrNvmmReader reader;
  /* the running program */
  pid_t pid;
  int fd, control;
  GThread *thread;
  gint draining, discard, pushing; /* atomic */
  gint ended;                      /* atomic: the reader thread has seen the end of the output */
  gint units;                      /* atomic: access units read so far */
  GstFlowReturn flow;              /* stream lock */
  guint8 *raw;
  gsize raw_size; /* one frame without row padding */
  /* properties (object lock) */
  guint bitrate, peak, iframe, idr, vbv;
  gint profile, rate, preset;
  gboolean maxperf, twopass, headers;
} GstJnrHwEnc;
typedef struct {
  GstVideoEncoderClass parent_class;
  gboolean h265;
  void (*force_idr)(GstJnrHwEnc *);
} GstJnrHwEncClass;

typedef GstJnrHwEnc GstJnrHwEnc264;
typedef GstJnrHwEncClass GstJnrHwEnc264Class;
typedef GstJnrHwEnc GstJnrHwEnc265;
typedef GstJnrHwEncClass GstJnrHwEnc265Class;
G_DEFINE_ABSTRACT_TYPE(GstJnrHwEnc, gst_jnr_hw_enc, GST_TYPE_VIDEO_ENCODER)
G_DEFINE_TYPE(GstJnrHwEnc264, gst_jnr_hw_enc_264, gst_jnr_hw_enc_get_type())
G_DEFINE_TYPE(GstJnrHwEnc265, gst_jnr_hw_enc_265, gst_jnr_hw_enc_get_type())
#define IS_H265(e) (((GstJnrHwEncClass *)G_OBJECT_GET_CLASS(e))->h265)

enum {
  PROP_0, PROP_BITRATE, PROP_PEAK, PROP_IFRAME, PROP_IDR, PROP_VBV, PROP_PROFILE, PROP_RATE, PROP_PRESET, PROP_MAXPERF,
  PROP_TWOPASS, PROP_HEADERS
};

static const GEnumValue PROFILES_264[] = {{0, "Baseline", "baseline"}, {2, "Main", "main"}, {4, "High", "high"}, {0, NULL, NULL}};
static const GEnumValue PROFILES_265[] = {{0, "Main", "main"}, {0, NULL, NULL}};
static const GEnumValue RATES[] = {{0, "Variable bit rate", "variable_bitrate"}, {1, "Constant bit rate", "constant_bitrate"},
                                   {0, NULL, NULL}};
static const GEnumValue PRESETS[] = {{0, "No preset", "DisablePreset"}, {1, "Fastest", "UltraFastPreset"}, {2, "Fast", "FastPreset"},
                                     {3, "Medium", "MediumPreset"}, {4, "Slow", "SlowPreset"}, {0, NULL, NULL}};
static const char *const PRESET_ARG[] = {"disable", "ultrafast", "fast", "medium", "slow"};

#define SINK_FIELDS "format=(string){ I420, NV12 }, width=(int)[32,4096,2], height=(int)[32,4096,2], framerate=(fraction)[0/1,MAX]"
static GstStaticPadTemplate sink_tmpl = GST_STATIC_PAD_TEMPLATE("sink", GST_PAD_SINK, GST_PAD_ALWAYS,
    GST_STATIC_CAPS("video/x-raw, " SINK_FIELDS "; video/x-raw(" JNR_NVMM_FEATURE "), " SINK_FIELDS));
static GstStaticPadTemplate src_264 = GST_STATIC_PAD_TEMPLATE("src", GST_PAD_SRC, GST_PAD_ALWAYS,
    GST_STATIC_CAPS("video/x-h264, stream-format=(string)byte-stream, alignment=(string)au, profile=(string){ baseline, main, high }"));
static GstStaticPadTemplate src_265 = GST_STATIC_PAD_TEMPLATE("src", GST_PAD_SRC, GST_PAD_ALWAYS,
    GST_STATIC_CAPS("video/x-h265, stream-format=(string)byte-stream, alignment=(string)au, profile=(string)main"));

/* ------------------------------------------------------------------ the program */
static const char *exit_text(int st) {
  if (!WIFEXITED(st)) return "ended by a signal";
  switch (WEXITSTATUS(st)) {
    case 0: return "ended too early";
    case 64: return "refused its options";
    case 65: return "found libraries of another driver generation in its process";
    case 66: return "did not find the R32 driver bundle";
    default: return "failed; its messages are on the standard error output";
  }
}

/* waits up to 2 s after the output has ended, then kills it; returns the wait status */
static int reap(pid_t pid) {
  int st = 0;
  for (int i = 0; i < 200; i++) {
    pid_t r = waitpid(pid, &st, WNOHANG);
    if (r == pid || (r < 0 && errno != EINTR)) return st;
    g_usleep(10000);
  }
  kill(pid, SIGKILL);
  while (waitpid(pid, &st, 0) < 0 && errno == EINTR) {}
  return st;
}

/* 1 = all read, 0 = end before the first byte, -1 = error or end inside */
static int read_all(int fd, void *p, size_t n) {
  size_t got = 0;
  while (got < n) {
    ssize_t r = recv(fd, (char *)p + got, n - got, 0);
    if (r < 0 && errno == EINTR) continue;
    if (r < 0) return -1;
    if (r == 0) return got ? -1 : 0;
    got += (size_t)r;
  }
  return 1;
}

static void take_unit(GstJnrHwEnc *s, guint8 *data, gsize size, gboolean key) {
  GstVideoEncoder *e = GST_VIDEO_ENCODER(s);
  GST_VIDEO_ENCODER_STREAM_LOCK(e);
  GstVideoCodecFrame *f = s->flow == GST_FLOW_OK && !g_atomic_int_get(&s->discard) ? gst_video_encoder_get_oldest_frame(e) : NULL;
  if (!f) {
    if (s->flow == GST_FLOW_OK && !g_atomic_int_get(&s->discard)) GST_WARNING_OBJECT(s, "access unit without a frame");
    g_free(data);
  } else {
    f->output_buffer = gst_buffer_new_wrapped(data, size);
    if (key) GST_VIDEO_CODEC_FRAME_SET_SYNC_POINT(f);
    g_atomic_int_set(&s->pushing, 1);
    s->flow = gst_video_encoder_finish_frame(e, f);
    g_atomic_int_set(&s->pushing, 0);
  }
  GST_VIDEO_ENCODER_STREAM_UNLOCK(e);
}

static gpointer reader_thread(gpointer p) {
  GstJnrHwEnc *s = p;
  guint32 h[4];
  int r;
  while ((r = read_all(s->fd, h, sizeof h)) == 1) {
    guint8 *d;
    if (h[0] != RECORD_MAGIC || !h[1] || h[1] > MAX_RECORD || !(d = g_try_malloc(h[1]))) { r = -1; break; }
    if (read_all(s->fd, d, h[1]) != 1) { g_free(d); r = -1; break; }
    g_atomic_int_inc(&s->units);
    take_unit(s, d, h[1], h[2] & 1);
  }
  g_atomic_int_set(&s->ended, 1);
  shutdown(s->fd, SHUT_RDWR); /* also wakes a write that waits */
  int st = reap(s->pid);
  gboolean bad = r != 0 || !g_atomic_int_get(&s->draining) || !WIFEXITED(st) || WEXITSTATUS(st);
  if (bad && !g_atomic_int_get(&s->discard)) {
    GST_ELEMENT_ERROR(s, STREAM, ENCODE, ("the hardware encoder program %s %s", HELPER, exit_text(st)),
                      ("wait status 0x%x, output %s", st, r ? "broken" : "ended"));
    GST_VIDEO_ENCODER_STREAM_LOCK(s);
    if (s->flow == GST_FLOW_OK) s->flow = GST_FLOW_ERROR;
    GST_VIDEO_ENCODER_STREAM_UNLOCK(s);
  } else if (!bad && !g_atomic_int_get(&s->discard)) {
    /* one frame in, one access unit out: a frame that is left means that the encoder dropped one, and the units after
     * it have the time of an earlier frame */
    GST_VIDEO_ENCODER_STREAM_LOCK(s);
    GList *left = s->flow == GST_FLOW_OK ? gst_video_encoder_get_frames(GST_VIDEO_ENCODER(s)) : NULL;
    GST_VIDEO_ENCODER_STREAM_UNLOCK(s);
    if (left)
      GST_ELEMENT_WARNING(s, STREAM, ENCODE, ("the hardware encoder returned %u frames fewer than it got; the times in "
                          "the output can be wrong", g_list_length(left)), (NULL));
    g_list_free_full(left, (GDestroyNotify)gst_video_codec_frame_unref);
  }
  return NULL;
}

static guint clamp_rate(guint v) { return CLAMP(v, MIN_BITRATE, MAX_BITRATE); }

static void add(GPtrArray *a, const char *k, guint64 v) {
  g_ptr_array_add(a, g_strdup(k));
  g_ptr_array_add(a, g_strdup_printf("%" G_GUINT64_FORMAT, v));
}
static void add_s(GPtrArray *a, const char *k, const char *v) {
  g_ptr_array_add(a, g_strdup(k));
  if (v) g_ptr_array_add(a, g_strdup(v));
}

/* called with the stream lock */
static gboolean start_program(GstJnrHwEnc *s) {
  const GstVideoInfo *vi = &s->in->info;
  gint fn = GST_VIDEO_INFO_FPS_N(vi), fd = GST_VIDEO_INFO_FPS_D(vi);
  int sv[2], ctl[2], e;
  extern char **environ;
  if (access(HELPER, X_OK)) {
    GST_ELEMENT_ERROR(s, RESOURCE, NOT_FOUND, ("the hardware encoder program %s is not installed", HELPER), (NULL));
    return FALSE;
  }
  if (fn <= 0 || fd <= 0) { /* unknown or variable: only the rate control needs a number */
    fn = 30;
    fd = 1;
  } else if (fn > 240000 || fd > 1001000) {
    fn = MAX(1, (gint)gst_util_uint64_scale_round(fn, 1, fd));
    fd = 1;
  }
  GPtrArray *a = g_ptr_array_new_with_free_func(g_free);
  add_s(a, "jnr-hwenc", NULL);
  add_s(a, "--framed", NULL);
  add(a, "--control-fd", CONTROL_FD);
  add_s(a, "--codec", IS_H265(s) ? "h265" : "h264");
  add_s(a, "--format", GST_VIDEO_INFO_FORMAT(vi) == GST_VIDEO_FORMAT_NV12 ? "nv12" : "i420");
  add(a, "--width", (guint64)GST_VIDEO_INFO_WIDTH(vi));
  add(a, "--height", (guint64)GST_VIDEO_INFO_HEIGHT(vi));
  g_ptr_array_add(a, g_strdup("--fps"));
  g_ptr_array_add(a, g_strdup_printf("%d/%d", fn, fd));
  GST_OBJECT_LOCK(s);
  add(a, "--bitrate", clamp_rate(s->bitrate));
  if (s->iframe) add(a, "--iframeinterval", MIN(s->iframe, 100000));
  if (s->idr) add(a, "--idrinterval", MIN(s->idr, 100000));
  add_s(a, "--profile", IS_H265(s) || s->profile == 2 ? "main" : s->profile == 4 ? "high" : "baseline");
  add_s(a, "--control-rate", s->rate ? "cbr" : "vbr");
  if (s->peak) add(a, "--peak-bitrate", clamp_rate(s->peak));
  if (s->preset != 1) add_s(a, "--preset", PRESET_ARG[s->preset]);
  if (s->vbv != 4000000 && s->vbv) add(a, "--vbv-size", MIN(s->vbv, 1000000000));
  if (s->twopass) add_s(a, "--twopass-cbr", NULL);
  if (s->maxperf) add_s(a, "--maxperf", NULL);
  GST_OBJECT_UNLOCK(s);
  g_ptr_array_add(a, NULL);
  if (socketpair(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0, sv)) goto no_fd;
  if (socketpair(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0, ctl)) { /* not a pipe: no SIGPIPE in the application */
    close(sv[0]);
    close(sv[1]);
    goto no_fd;
  }
  /* never one of 0..3 on our side of the file actions below */
  posix_spawn_file_actions_t fa;
  posix_spawnattr_t at;
  sigset_t set;
  int src = fcntl(sv[1], F_DUPFD_CLOEXEC, 10), csrc = fcntl(ctl[0], F_DUPFD_CLOEXEC, 10);
  posix_spawn_file_actions_init(&fa);
  posix_spawn_file_actions_adddup2(&fa, src, 0);
  posix_spawn_file_actions_adddup2(&fa, src, 1);
  posix_spawn_file_actions_adddup2(&fa, csrc, CONTROL_FD);
  posix_spawnattr_init(&at);
  posix_spawnattr_setflags(&at, POSIX_SPAWN_SETSIGMASK | POSIX_SPAWN_SETSIGDEF | POSIX_SPAWN_SETPGROUP);
  sigemptyset(&set);
  posix_spawnattr_setsigmask(&at, &set);
  sigaddset(&set, SIGPIPE);
  sigaddset(&set, SIGINT);
  posix_spawnattr_setsigdefault(&at, &set);
  posix_spawnattr_setpgroup(&at, 0); /* Ctrl-C reaches the application, which then ends the stream */
  e = src < 0 || csrc < 0 ? errno : posix_spawn(&s->pid, HELPER, &fa, &at, (char **)a->pdata, environ);
  posix_spawn_file_actions_destroy(&fa);
  posix_spawnattr_destroy(&at);
  g_ptr_array_unref(a);
  if (src >= 0) close(src);
  if (csrc >= 0) close(csrc);
  close(sv[1]);
  close(ctl[0]);
  if (e) {
    close(sv[0]);
    close(ctl[1]);
    s->pid = -1;
    GST_ELEMENT_ERROR(s, RESOURCE, FAILED, ("cannot start %s: %s", HELPER, g_strerror(e)), (NULL));
    return FALSE;
  }
  s->fd = sv[0];
  GST_OBJECT_LOCK(s);
  s->control = ctl[1];
  GST_OBJECT_UNLOCK(s);
  s->flow = GST_FLOW_OK;
  g_atomic_int_set(&s->draining, 0);
  g_atomic_int_set(&s->discard, 0);
  g_atomic_int_set(&s->ended, 0);
  s->thread = g_thread_new("jnrhwenc", reader_thread, s);
  return TRUE;
no_fd:
  g_ptr_array_unref(a);
  GST_ELEMENT_ERROR(s, RESOURCE, OPEN_READ_WRITE, ("no file descriptors"), ("%s", g_strerror(errno)));
  return FALSE;
}

/* Ends the input, waits for the last access units and for the program. Called with the stream lock, which is released
 * while it waits. */
static GstFlowReturn end_program(GstJnrHwEnc *s, gboolean discard) {
  if (!s->thread) return GST_FLOW_OK;
  if (discard) g_atomic_int_set(&s->discard, 1);
  g_atomic_int_set(&s->draining, 1);
  GThread *t = s->thread;
  shutdown(s->fd, SHUT_WR);
  GST_VIDEO_ENCODER_STREAM_UNLOCK(s);
  gint seen = g_atomic_int_get(&s->units), now;
  gint64 last = g_get_monotonic_time();
  while (!g_atomic_int_get(&s->ended)) {
    g_usleep(2000);
    if ((now = g_atomic_int_get(&s->units)) != seen || g_atomic_int_get(&s->pushing)) {
      seen = now;
      last = g_get_monotonic_time();
    } else if (g_get_monotonic_time() - last > STALL_MS * G_GINT64_CONSTANT(1000)) {
      GST_ERROR_OBJECT(s, "the encoder program does not end; it is stopped");
      if (!g_atomic_int_get(&s->ended)) kill(s->pid, SIGKILL); /* the reader thread reaps it */
      break;
    }
  }
  g_thread_join(t);
  GST_VIDEO_ENCODER_STREAM_LOCK(s);
  s->thread = NULL;
  close(s->fd);
  s->fd = -1;
  s->pid = -1;
  GST_OBJECT_LOCK(s);
  close(s->control);
  s->control = -1;
  GST_OBJECT_UNLOCK(s);
  return s->flow;
}

static void command(GstJnrHwEnc *s, const char *text) {
  GST_OBJECT_LOCK(s);
  if (s->control >= 0 && send(s->control, text, strlen(text), MSG_NOSIGNAL | MSG_DONTWAIT) < 0)
    GST_WARNING_OBJECT(s, "control command lost: %s", g_strerror(errno));
  GST_OBJECT_UNLOCK(s);
}

static void force_idr(GstJnrHwEnc *s) { command(s, "idr\n"); }

/* called without the stream lock */
static gboolean send_frame(GstJnrHwEnc *s, const guint8 *p, gsize n) {
  gint idle = 0;
  while (n) {
    ssize_t r = send(s->fd, p, n, MSG_NOSIGNAL | MSG_DONTWAIT);
    if (r > 0) {
      p += r;
      n -= (gsize)r;
      idle = 0;
      continue;
    }
    if (r < 0 && errno == EINTR) continue;
    if (r < 0 && errno != EAGAIN && errno != EWOULDBLOCK) return FALSE;
    struct pollfd f = {s->fd, POLLOUT, 0};
    if (poll(&f, 1, 100) == 0 && !g_atomic_int_get(&s->pushing) && (idle += 100) >= STALL_MS) {
      GST_ERROR_OBJECT(s, "the encoder program takes no data; it is stopped");
      if (!g_atomic_int_get(&s->ended)) kill(s->pid, SIGKILL); /* the reader thread reaps it after its output has ended */
      return FALSE;
    }
  }
  return TRUE;
}

/* ------------------------------------------------------------------ GstVideoEncoder */
static gboolean enc_stop(GstVideoEncoder *e) {
  GstJnrHwEnc *s = (GstJnrHwEnc *)e;
  GST_VIDEO_ENCODER_STREAM_LOCK(e);
  end_program(s, TRUE);
  GST_VIDEO_ENCODER_STREAM_UNLOCK(e);
  jnr_nvmm_reader_clear(&s->lib, &s->reader);
  g_clear_pointer(&s->in, gst_video_codec_state_unref);
  g_clear_pointer(&s->raw, g_free);
  return TRUE;
}

static GstFlowReturn enc_finish(GstVideoEncoder *e) { return end_program((GstJnrHwEnc *)e, FALSE); }

static gboolean enc_flush(GstVideoEncoder *e) {
  end_program((GstJnrHwEnc *)e, TRUE);
  return TRUE;
}

static gboolean enc_set_format(GstVideoEncoder *e, GstVideoCodecState *st) {
  GstJnrHwEnc *s = (GstJnrHwEnc *)e;
  const gint w = GST_VIDEO_INFO_WIDTH(&st->info), h = GST_VIDEO_INFO_HEIGHT(&st->info);
  end_program(s, FALSE); /* frames of the old format first */
  g_clear_pointer(&s->in, gst_video_codec_state_unref);
  s->in = gst_video_codec_state_ref(st);
  s->nvmm = jnr_caps_nvmm(st->caps);
  s->raw_size = (gsize)w * h * 3 / 2;
  g_free(s->raw);
  s->raw = g_malloc(s->raw_size);
  const char *prof = IS_H265(s) || s->profile == 2 ? "main" : s->profile == 4 ? "high" : "baseline";
  GstCaps *c = gst_caps_new_simple(IS_H265(s) ? "video/x-h265" : "video/x-h264", "stream-format", G_TYPE_STRING, "byte-stream",
                                   "alignment", G_TYPE_STRING, "au", "profile", G_TYPE_STRING, prof, NULL);
  gst_video_codec_state_unref(gst_video_encoder_set_output_state(e, c, st));
  if (GST_VIDEO_INFO_FPS_N(&st->info) > 0) { /* one frame in the encoder, one on its way */
    GstClockTime t = gst_util_uint64_scale(2 * GST_SECOND, (guint64)GST_VIDEO_INFO_FPS_D(&st->info), (guint64)GST_VIDEO_INFO_FPS_N(&st->info));
    gst_video_encoder_set_latency(e, t, t);
  }
  return gst_video_encoder_negotiate(e);
}

static void pack(GstJnrHwEnc *s, const JnrFrame *f) {
  const guint w = (guint)GST_VIDEO_INFO_WIDTH(&s->in->info), h = (guint)GST_VIDEO_INFO_HEIGHT(&s->in->info);
  const guint planes = GST_VIDEO_INFO_N_PLANES(&s->in->info);
  guint8 *d = s->raw;
  for (guint i = 0; i < planes; i++) {
    const guint bytes = i && planes == 3 ? w / 2 : w, rows = i ? h / 2 : h;
    jnr_copy_rows(d, bytes, f->data[i], f->stride[i], bytes, rows);
    d += (gsize)bytes * rows;
  }
}

static GstFlowReturn enc_handle_frame(GstVideoEncoder *e, GstVideoCodecFrame *f) {
  GstJnrHwEnc *s = (GstJnrHwEnc *)e;
  JnrFrame in;
  gboolean ok, started = s->thread != NULL;
  if (s->flow != GST_FLOW_OK && started) {
    GstFlowReturn r = s->flow;
    gst_video_codec_frame_unref(f);
    return r;
  }
  if (!started && !start_program(s)) {
    gst_video_codec_frame_unref(f);
    return GST_FLOW_ERROR;
  }
  const char *why = jnr_frame_get(&in, s->nvmm, &s->lib, &s->reader, f->input_buffer, &s->in->info);
  if (why) {
    GST_ELEMENT_ERROR(e, STREAM, ENCODE, ("cannot read the input frame: %s", why), (NULL));
    gst_video_codec_frame_unref(f);
    return GST_FLOW_ERROR;
  }
  pack(s, &in);
  jnr_frame_done(&in);
  /* the input is copied: give it back to its pool now */
  gst_buffer_replace(&f->input_buffer, NULL);
  if (started && GST_VIDEO_CODEC_FRAME_IS_FORCE_KEYFRAME(f)) force_idr(s);
  gst_video_codec_frame_unref(f); /* the base class keeps it until the reader thread finishes it */
  GST_VIDEO_ENCODER_STREAM_UNLOCK(e);
  ok = send_frame(s, s->raw, s->raw_size);
  if (!ok) g_thread_yield();
  GST_VIDEO_ENCODER_STREAM_LOCK(e);
  if (!ok && s->flow == GST_FLOW_OK) return end_program(s, FALSE) == GST_FLOW_OK ? GST_FLOW_ERROR : s->flow;
  return s->flow;
}

static gboolean enc_propose_allocation(GstVideoEncoder *e, GstQuery *q) {
  GstCaps *c = NULL;
  gst_query_parse_allocation(q, &c, NULL);
  if (jnr_caps_nvmm(c)) return TRUE; /* the producer makes its own surfaces */
  gst_query_add_allocation_meta(q, GST_VIDEO_META_API_TYPE, NULL);
  return GST_VIDEO_ENCODER_CLASS(gst_jnr_hw_enc_parent_class)->propose_allocation(e, q);
}

/* ------------------------------------------------------------------ properties */
static void enc_set_property(GObject *o, guint id, const GValue *v, GParamSpec *ps) {
  GstJnrHwEnc *s = (GstJnrHwEnc *)o;
  gboolean live = FALSE;
  GST_OBJECT_LOCK(s);
  switch (id) {
    case PROP_BITRATE: s->bitrate = g_value_get_uint(v); live = TRUE; break;
    case PROP_PEAK: s->peak = g_value_get_uint(v); break;
    case PROP_IFRAME: s->iframe = g_value_get_uint(v); break;
    case PROP_IDR: s->idr = g_value_get_uint(v); break;
    case PROP_VBV: s->vbv = g_value_get_uint(v); break;
    case PROP_PROFILE: s->profile = g_value_get_enum(v); break;
    case PROP_RATE: s->rate = g_value_get_enum(v); break;
    case PROP_PRESET: s->preset = g_value_get_enum(v); break;
    case PROP_MAXPERF: s->maxperf = g_value_get_boolean(v); break;
    case PROP_TWOPASS: s->twopass = g_value_get_boolean(v); break;
    case PROP_HEADERS: s->headers = g_value_get_boolean(v); break;
    default: G_OBJECT_WARN_INVALID_PROPERTY_ID(o, id, ps);
  }
  GST_OBJECT_UNLOCK(s);
  if (live) {
    char *t = g_strdup_printf("bitrate %u\n", clamp_rate(g_value_get_uint(v)));
    command(s, t);
    g_free(t);
  }
}

static void enc_get_property(GObject *o, guint id, GValue *v, GParamSpec *ps) {
  GstJnrHwEnc *s = (GstJnrHwEnc *)o;
  GST_OBJECT_LOCK(s);
  switch (id) {
    case PROP_BITRATE: g_value_set_uint(v, s->bitrate); break;
    case PROP_PEAK: g_value_set_uint(v, s->peak); break;
    case PROP_IFRAME: g_value_set_uint(v, s->iframe); break;
    case PROP_IDR: g_value_set_uint(v, s->idr); break;
    case PROP_VBV: g_value_set_uint(v, s->vbv); break;
    case PROP_PROFILE: g_value_set_enum(v, s->profile); break;
    case PROP_RATE: g_value_set_enum(v, s->rate); break;
    case PROP_PRESET: g_value_set_enum(v, s->preset); break;
    case PROP_MAXPERF: g_value_set_boolean(v, s->maxperf); break;
    case PROP_TWOPASS: g_value_set_boolean(v, s->twopass); break;
    case PROP_HEADERS: g_value_set_boolean(v, s->headers); break;
    default: G_OBJECT_WARN_INVALID_PROPERTY_ID(o, id, ps);
  }
  GST_OBJECT_UNLOCK(s);
}

static void enc_finalize(GObject *o) {
  g_free(((GstJnrHwEnc *)o)->raw);
  G_OBJECT_CLASS(gst_jnr_hw_enc_parent_class)->finalize(o);
}

#define RW (G_PARAM_READWRITE | G_PARAM_STATIC_STRINGS)
#define RW_READY (RW | GST_PARAM_MUTABLE_READY)
static void prop_uint(GObjectClass *oc, guint id, const char *name, const char *text, guint def, GParamFlags fl) {
  g_object_class_install_property(oc, id, g_param_spec_uint(name, name, text, 0, G_MAXUINT, def, fl));
}
static void prop_bool(GObjectClass *oc, guint id, const char *name, const char *text, gboolean def) {
  g_object_class_install_property(oc, id, g_param_spec_boolean(name, name, text, def, RW_READY));
}

static void gst_jnr_hw_enc_class_init(GstJnrHwEncClass *k) {
  GObjectClass *oc = G_OBJECT_CLASS(k);
  GstVideoEncoderClass *vc = GST_VIDEO_ENCODER_CLASS(k);
  oc->set_property = enc_set_property;
  oc->get_property = enc_get_property;
  oc->finalize = enc_finalize;
  k->force_idr = force_idr;
  prop_uint(oc, PROP_BITRATE, "bitrate", "Bit rate in bits per second (10000 to 200000000)", 4000000, RW | GST_PARAM_MUTABLE_PLAYING);
  prop_uint(oc, PROP_PEAK, "peak-bitrate", "Peak bit rate for the variable bit rate mode (0 = 1.2 times the bit rate)", 0, RW_READY);
  prop_uint(oc, PROP_IFRAME, "iframeinterval", "Frames between two I frames", 30, RW_READY);
  prop_uint(oc, PROP_IDR, "idrinterval", "Frames between two IDR frames", 256, RW_READY);
  prop_uint(oc, PROP_VBV, "vbv-size", "Virtual buffer size", 4000000, RW_READY);
  g_object_class_install_property(oc, PROP_RATE, g_param_spec_enum("control-rate", "control-rate", "Rate control mode",
      g_enum_register_static("GstJnrHwEncRate", RATES), 1, RW_READY));
  g_object_class_install_property(oc, PROP_PRESET, g_param_spec_enum("preset-level", "preset-level", "Hardware preset",
      g_enum_register_static("GstJnrHwEncPreset", PRESETS), 1, RW_READY));
  prop_bool(oc, PROP_MAXPERF, "maxperf-enable", "Maximum performance mode of the encoder", FALSE);
  prop_bool(oc, PROP_TWOPASS, "EnableTwopassCBR", "Two-pass constant bit rate", FALSE);
  prop_bool(oc, PROP_HEADERS, "insert-sps-pps", "Kept for existing pipelines: SPS and PPS always come before every IDR frame", TRUE);
  g_signal_new("force-IDR", G_TYPE_FROM_CLASS(k), G_SIGNAL_RUN_LAST | G_SIGNAL_ACTION, G_STRUCT_OFFSET(GstJnrHwEncClass, force_idr),
               NULL, NULL, NULL, G_TYPE_NONE, 0);
  gst_element_class_add_static_pad_template(GST_ELEMENT_CLASS(k), &sink_tmpl);
  vc->stop = enc_stop;
  vc->finish = enc_finish;
  vc->flush = enc_flush;
  vc->set_format = enc_set_format;
  vc->handle_frame = enc_handle_frame;
  vc->propose_allocation = enc_propose_allocation;
}

static void gst_jnr_hw_enc_init(GstJnrHwEnc *s) {
  s->pid = -1;
  s->fd = s->control = -1;
  s->bitrate = 4000000;
  s->iframe = 30;
  s->idr = 256;
  s->vbv = 4000000;
  s->rate = s->preset = 1;
  s->headers = TRUE;
}

static void subclass(GstJnrHwEncClass *k, gboolean h265, const char *tname, const GEnumValue *profiles, GstStaticPadTemplate *src) {
  GstElementClass *ec = GST_ELEMENT_CLASS(k);
  k->h265 = h265;
  G_OBJECT_CLASS(k)->set_property = enc_set_property; /* GObject does not pass these two on to a subclass */
  G_OBJECT_CLASS(k)->get_property = enc_get_property;
  g_object_class_install_property(G_OBJECT_CLASS(k), PROP_PROFILE, g_param_spec_enum("profile", "profile", "Encoder profile",
      g_enum_register_static(tname, profiles), 0, RW_READY));
  gst_element_class_add_static_pad_template(ec, src);
  gst_element_class_set_static_metadata(ec, h265 ? "Hardware H.265 encoder" : "Hardware H.264 encoder",
      "Codec/Encoder/Video/Hardware", "Encodes with the R32.7.6 drivers in the separate program jnr-hwenc", "Nano Reborn");
}
static void gst_jnr_hw_enc_264_class_init(GstJnrHwEnc264Class *k) { subclass(k, FALSE, "GstJnrHwEnc264Profile", PROFILES_264, &src_264); }
static void gst_jnr_hw_enc_265_class_init(GstJnrHwEnc265Class *k) { subclass(k, TRUE, "GstJnrHwEnc265Profile", PROFILES_265, &src_265); }
static void gst_jnr_hw_enc_264_init(GstJnrHwEnc264 *s) { (void)s; }
static void gst_jnr_hw_enc_265_init(GstJnrHwEnc265 *s) { (void)s; }

static gboolean plugin_init(GstPlugin *p) {
  GST_DEBUG_CATEGORY_INIT(jnr_hwenc_debug, "jnrhwenc", 0, "hardware H.264/H.265 encoder in a separate program");
  return gst_element_register(p, "nvv4l2h264enc", GST_RANK_PRIMARY + 1, gst_jnr_hw_enc_264_get_type()) &&
         gst_element_register(p, "nvv4l2h265enc", GST_RANK_PRIMARY + 1, gst_jnr_hw_enc_265_get_type()) &&
         gst_element_register(p, "jnrh264enc", GST_RANK_NONE, gst_jnr_hw_enc_264_get_type()) &&
         gst_element_register(p, "jnrh265enc", GST_RANK_NONE, gst_jnr_hw_enc_265_get_type());
}

GST_PLUGIN_DEFINE(GST_VERSION_MAJOR, GST_VERSION_MINOR, jnrhwenc, "Hardware H.264 and H.265 encoders (R32.7.6 drivers in a separate program)",
                  plugin_init, VERSION, "MIT/X11", "nano-reborn", "https://nano-reborn.invalid/")
