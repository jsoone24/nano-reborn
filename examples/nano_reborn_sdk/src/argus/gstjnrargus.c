/* SPDX-License-Identifier: MIT
 * gstjnrargus: the stock-named GStreamer element nvarguscamerasrc for Noble GStreamer 1.24 processes on the Nano Reborn
 * editions.
 *
 * The camera stack is R32.7.6 (nvargus-daemon and its libraries). The R32 and R36 driver packages have libraries of
 * the same names (libcuda.so.1, libnvrm.so, ...) that belong to different driver generations: the stock R32
 * plugin is never loaded into an edition process (one driver generation per process). This plugin links only
 * GLib/GStreamer. Each element instance starts one island helper through the island launcher (env -i, private
 * loader, R32 library path, LD_AUDIT guard that refuses R36 objects):
 *
 *   jnr-argus-run gst-launch-1.0 -q -e --no-fault nvarguscamerasrc ... ! video/x-raw(memory:NVMM),... ! nvvidconv
 *       ! video/x-raw,format=F ! jnrfdsink fd=3 capture-data=true
 *
 * and reads fixed-size raw frames from fd 3 (one GstVideoInfo-sized frame per buffer, then its struct
 * jnr_capture: exposure time, ISO value, camera name and so on, which goes on the buffer as the meta of
 * jnr_capture_meta.h; nvjpegenc writes it into the EXIF block of a photo). The helper's stdout/stderr
 * (the stock "GST_ARGUS:" lines) go to this process's stderr. The helper's frame sink is the island's jnrfdsink
 * (jnrfdsink.c), not fdsink: a closed read end ends the helper with EOS, not ERROR.
 * --no-fault: without it gst-launch's own SIGSEGV handler prints "Caught SIGSEGV ... Spinning" and keeps a crashed
 * helper (and fd 3) alive, so the client would hang until it is stopped. With it the helper dies by the signal at once,
 * fd 3 reaches EOF and src_create posts "Argus island helper died (signal N)".
 *
 * Elements:
 *   nvarguscamerasrc  GstBin with one ghost src pad. Output video/x-raw (NV12, I420, BGRx, RGBA, GRAY8) or, when the
 *                     downstream peer accepts only memory:NVMM, the same frames uploaded by the edition's own
 *                     (R36) nvvidconv inside the bin, so stock pipelines "nvarguscamerasrc ! video/x-raw(memory:NVMM)
 *                     ,... ! nvvidconv ! ..." keep working. The choice is made at READY->PAUSED from the peer caps.
 *   jnrargussrc       the raw live push source alone (no NVMM).
 * Properties follow the stock R32 element (sensor-id, sensor-mode, wbmode, saturation, exposurecompensation, aelock,
 * awblock, tnr-mode, tnr-strength, ee-mode, ee-strength, aeantibanding, exposuretimerange, gainrange,
 * ispdigitalgainrange, timeout, silent, num-buffers); only values that differ from the stock default are passed on.
 * Rank NONE (stock R32: PRIMARY; nothing auto-plugs a camera source by rank).
 */
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <signal.h>
#include <spawn.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

#include <gst/gst.h>
#include <gst/base/gstpushsrc.h>
#include <gst/video/video.h>

#include "jnr_capture_meta.h"

#define PACKAGE "jnrargus"
#define VERSION "1.0"
#ifndef ARGUS_RUN /* overridden only by the protocol test on a PC (argus_host_test.sh) */
#define ARGUS_RUN "/opt/nano-reborn/sdk-kit/argus-r32/libexec/jnr-argus-run"
#endif
#ifndef HELPER_ENV /* coreutils env (>= 8.31: --ignore-signal); overridable only for tests on a PC */
#define HELPER_ENV "/usr/bin/env"
#endif
#define FRAME_FD 3
/* the helper's frame sink; argus_host_test.sh builds a negative control with -DFRAME_SINK=\"fdsink\" and overrides
 * FRAME_SINK_SO */
#ifndef FRAME_SINK
#define FRAME_SINK "jnrfdsink"
#endif
#ifndef FRAME_SINK_SO
#define FRAME_SINK_SO "/opt/nano-reborn/sdk-kit/argus-r32/gst/libgstjnrfdsink.so"
#endif
/* jnrfdsink writes the capture data of each frame after it */
#define CAPTURE_DATA (!strcmp(FRAME_SINK, "jnrfdsink"))
/* gst-launch --no-fault (no SIGSEGV/SIGQUIT spin handler); argus_host_test.sh builds a negative control with 0 */
#ifndef HELPER_NO_FAULT
#define HELPER_NO_FAULT 1
#endif
/* helper_stop deadlines (CLOCK_MONOTONIC, ms). T_PRE has to cover the helper's start up to its first frame */
#define T_PRE_MS 10000
#define T_EOS_MS 5000
#define T_EPIPE_MS 2000
/* no byte from the helper for this long is an error. The lowest frame rate of the caps is 1/s; the start of another camera
 * program can delay the first frame by 15 s. The helper's own limits (3 s without an event; 15 s for the other program and
 * then 30 s to the first frame) are shorter, so its message comes first; this one is for a helper that hangs. */
#ifndef T_DATA_MS
#define T_DATA_MS 50000
#endif

extern char **environ;

GST_DEBUG_CATEGORY_STATIC(jnr_argus_debug);
#define GST_CAT_DEFAULT jnr_argus_debug

#define RAW_FORMATS "{ NV12, I420, BGRx, RGBA, GRAY8 }"
#define NVMM_FORMATS "{ NV12, I420, RGBA }"
#define DIMS "width = (int) [ 1, 8192 ], height = (int) [ 1, 8192 ], framerate = (fraction) [ 1/1, 240/1 ]"
#define RAW_CAPS "video/x-raw, format = (string) " RAW_FORMATS ", " DIMS
#define NVMM_CAPS "video/x-raw(memory:NVMM), format = (string) " NVMM_FORMATS ", " DIMS

/* ------------------------------------------------------------------ shared property set */
enum {
  PROP_0, PROP_SENSOR_ID, PROP_SENSOR_MODE, PROP_WBMODE, PROP_SATURATION, PROP_EXPCOMP, PROP_AELOCK, PROP_AWBLOCK,
  PROP_TNR_MODE, PROP_TNR_STRENGTH, PROP_EE_MODE, PROP_EE_STRENGTH, PROP_AEANTIBANDING, PROP_EXPRANGE, PROP_GAINRANGE,
  PROP_DGAINRANGE, PROP_TIMEOUT, PROP_SILENT, PROP_NUM_BUFFERS_BIN, PROP_LAST
};

typedef struct {
  gint sensor_id, sensor_mode, wbmode, tnr_mode, ee_mode, aeantibanding, timeout;
  gdouble saturation, expcomp, tnr_strength, ee_strength;
  gboolean aelock, awblock, silent;
  gchar *exprange, *gainrange, *dgainrange;
} ArgusProps;

static void props_init(ArgusProps *p) {
  memset(p, 0, sizeof(*p));
  p->sensor_mode = -1;
  p->wbmode = 1;
  p->tnr_mode = 1;
  p->ee_mode = 1;
  p->aeantibanding = 1;
  p->saturation = 1.0;
  p->tnr_strength = -1.0;
  p->ee_strength = -1.0;
  p->silent = TRUE;
}

static void props_clear(ArgusProps *p) {
  g_clear_pointer(&p->exprange, g_free);
  g_clear_pointer(&p->gainrange, g_free);
  g_clear_pointer(&p->dgainrange, g_free);
}

static void install_props(GObjectClass *oc) {
  const GParamFlags f = G_PARAM_READWRITE | G_PARAM_STATIC_STRINGS | GST_PARAM_MUTABLE_READY;
  g_object_class_install_property(oc, PROP_SENSOR_ID, g_param_spec_int("sensor-id", "Sensor ID", "Camera index (CAM0 = 0)", 0, 255, 0, f));
  g_object_class_install_property(oc, PROP_SENSOR_MODE, g_param_spec_int("sensor-mode", "Sensor mode", "Sensor mode index (-1: Argus picks)", -1, 255, -1, f));
  g_object_class_install_property(oc, PROP_WBMODE, g_param_spec_int("wbmode", "White balance mode", "0 off, 1 auto, 2 incandescent, 3 fluorescent, 4 warm-fluorescent, 5 daylight, 6 cloudy-daylight, 7 twilight, 8 shade, 9 manual", 0, 9, 1, f));
  g_object_class_install_property(oc, PROP_SATURATION, g_param_spec_double("saturation", "Saturation", "0..2", 0.0, 2.0, 1.0, f));
  g_object_class_install_property(oc, PROP_EXPCOMP, g_param_spec_double("exposurecompensation", "Exposure compensation", "-2..2 EV", -2.0, 2.0, 0.0, f));
  g_object_class_install_property(oc, PROP_AELOCK, g_param_spec_boolean("aelock", "AE lock", "Auto-exposure lock", FALSE, f));
  g_object_class_install_property(oc, PROP_AWBLOCK, g_param_spec_boolean("awblock", "AWB lock", "Auto white balance lock", FALSE, f));
  g_object_class_install_property(oc, PROP_TNR_MODE, g_param_spec_int("tnr-mode", "TNR mode", "0 off, 1 fast, 2 high quality", 0, 2, 1, f));
  g_object_class_install_property(oc, PROP_TNR_STRENGTH, g_param_spec_double("tnr-strength", "TNR strength", "-1..1", -1.0, 1.0, -1.0, f));
  g_object_class_install_property(oc, PROP_EE_MODE, g_param_spec_int("ee-mode", "Edge enhancement mode", "0 off, 1 fast, 2 high quality", 0, 2, 1, f));
  g_object_class_install_property(oc, PROP_EE_STRENGTH, g_param_spec_double("ee-strength", "Edge enhancement strength", "-1..1", -1.0, 1.0, -1.0, f));
  g_object_class_install_property(oc, PROP_AEANTIBANDING, g_param_spec_int("aeantibanding", "AE antibanding", "0 off, 1 auto, 2 50 Hz, 3 60 Hz", 0, 3, 1, f));
  g_object_class_install_property(oc, PROP_EXPRANGE, g_param_spec_string("exposuretimerange", "Exposure time range", "\"low high\" in ns", NULL, f));
  g_object_class_install_property(oc, PROP_GAINRANGE, g_param_spec_string("gainrange", "Gain range", "\"low high\"", NULL, f));
  g_object_class_install_property(oc, PROP_DGAINRANGE, g_param_spec_string("ispdigitalgainrange", "ISP digital gain range", "\"low high\"", NULL, f));
  g_object_class_install_property(oc, PROP_TIMEOUT, g_param_spec_int("timeout", "Timeout", "Capture duration in s (0: unlimited)", 0, G_MAXINT, 0, f));
  g_object_class_install_property(oc, PROP_SILENT, g_param_spec_boolean("silent", "Silent", "Quiet helper", TRUE, f));
}

/* a range is two decimal numbers; nothing else may reach the helper's pipeline description */
static gboolean range_ok(const gchar *s, gboolean integer) {
  gchar *end;
  if (!s)
    return TRUE;
  for (int i = 0; i < 2; i++) {
    while (*s == ' ')
      s++;
    if (integer)
      (void)g_ascii_strtoll(s, &end, 10);
    else
      (void)g_ascii_strtod(s, &end);
    if (end == s)
      return FALSE;
    s = end;
  }
  while (*s == ' ')
    s++;
  return *s == 0;
}

static gboolean props_set(ArgusProps *p, guint id, const GValue *v) {
  const gchar *s;
  switch (id) {
  case PROP_SENSOR_ID: p->sensor_id = g_value_get_int(v); break;
  case PROP_SENSOR_MODE: p->sensor_mode = g_value_get_int(v); break;
  case PROP_WBMODE: p->wbmode = g_value_get_int(v); break;
  case PROP_SATURATION: p->saturation = g_value_get_double(v); break;
  case PROP_EXPCOMP: p->expcomp = g_value_get_double(v); break;
  case PROP_AELOCK: p->aelock = g_value_get_boolean(v); break;
  case PROP_AWBLOCK: p->awblock = g_value_get_boolean(v); break;
  case PROP_TNR_MODE: p->tnr_mode = g_value_get_int(v); break;
  case PROP_TNR_STRENGTH: p->tnr_strength = g_value_get_double(v); break;
  case PROP_EE_MODE: p->ee_mode = g_value_get_int(v); break;
  case PROP_EE_STRENGTH: p->ee_strength = g_value_get_double(v); break;
  case PROP_AEANTIBANDING: p->aeantibanding = g_value_get_int(v); break;
  case PROP_TIMEOUT: p->timeout = g_value_get_int(v); break;
  case PROP_SILENT: p->silent = g_value_get_boolean(v); break;
  case PROP_EXPRANGE: case PROP_GAINRANGE: case PROP_DGAINRANGE:
    s = g_value_get_string(v);
    if (!range_ok(s, id == PROP_EXPRANGE)) {
      g_warning("nvarguscamerasrc: ignoring malformed range \"%s\"", s);
      break;
    }
    if (id == PROP_EXPRANGE) { g_free(p->exprange); p->exprange = g_strdup(s); }
    else if (id == PROP_GAINRANGE) { g_free(p->gainrange); p->gainrange = g_strdup(s); }
    else { g_free(p->dgainrange); p->dgainrange = g_strdup(s); }
    break;
  default: return FALSE;
  }
  return TRUE;
}

static gboolean props_get(ArgusProps *p, guint id, GValue *v) {
  switch (id) {
  case PROP_SENSOR_ID: g_value_set_int(v, p->sensor_id); break;
  case PROP_SENSOR_MODE: g_value_set_int(v, p->sensor_mode); break;
  case PROP_WBMODE: g_value_set_int(v, p->wbmode); break;
  case PROP_SATURATION: g_value_set_double(v, p->saturation); break;
  case PROP_EXPCOMP: g_value_set_double(v, p->expcomp); break;
  case PROP_AELOCK: g_value_set_boolean(v, p->aelock); break;
  case PROP_AWBLOCK: g_value_set_boolean(v, p->awblock); break;
  case PROP_TNR_MODE: g_value_set_int(v, p->tnr_mode); break;
  case PROP_TNR_STRENGTH: g_value_set_double(v, p->tnr_strength); break;
  case PROP_EE_MODE: g_value_set_int(v, p->ee_mode); break;
  case PROP_EE_STRENGTH: g_value_set_double(v, p->ee_strength); break;
  case PROP_AEANTIBANDING: g_value_set_int(v, p->aeantibanding); break;
  case PROP_TIMEOUT: g_value_set_int(v, p->timeout); break;
  case PROP_SILENT: g_value_set_boolean(v, p->silent); break;
  case PROP_EXPRANGE: g_value_set_string(v, p->exprange); break;
  case PROP_GAINRANGE: g_value_set_string(v, p->gainrange); break;
  case PROP_DGAINRANGE: g_value_set_string(v, p->dgainrange); break;
  default: return FALSE;
  }
  return TRUE;
}

/* ------------------------------------------------------------------ jnrargussrc: the raw push source */
typedef struct {
  GstPushSrc parent;
  ArgusProps p;
  GstVideoInfo info;
  gboolean have_info;
  pid_t pid;
  int fd, wake[2];
  guint64 frames;
  gboolean flushing, started;
  gboolean got_bytes; /* any byte read from the helper since helper_start (=> its SIGINT watch is installed) */
} JnrArgusSrc;
typedef struct {
  GstPushSrcClass parent_class;
} JnrArgusSrcClass;

GType jnr_argus_src_get_type(void);
G_DEFINE_TYPE(JnrArgusSrc, jnr_argus_src, GST_TYPE_PUSH_SRC)

static GstStaticPadTemplate raw_src_tmpl = GST_STATIC_PAD_TEMPLATE("src", GST_PAD_SRC, GST_PAD_ALWAYS, GST_STATIC_CAPS(RAW_CAPS));

static void src_set_property(GObject *o, guint id, const GValue *v, GParamSpec *ps) {
  JnrArgusSrc *s = (JnrArgusSrc *)o;
  GST_OBJECT_LOCK(s);
  gboolean ok = props_set(&s->p, id, v);
  GST_OBJECT_UNLOCK(s);
  if (!ok)
    G_OBJECT_WARN_INVALID_PROPERTY_ID(o, id, ps);
}

static void src_get_property(GObject *o, guint id, GValue *v, GParamSpec *ps) {
  JnrArgusSrc *s = (JnrArgusSrc *)o;
  GST_OBJECT_LOCK(s);
  gboolean ok = props_get(&s->p, id, v);
  GST_OBJECT_UNLOCK(s);
  if (!ok)
    G_OBJECT_WARN_INVALID_PROPERTY_ID(o, id, ps);
}

static void src_finalize(GObject *o) {
  JnrArgusSrc *s = (JnrArgusSrc *)o;
  props_clear(&s->p);
  if (s->wake[0] >= 0) close(s->wake[0]);
  if (s->wake[1] >= 0) close(s->wake[1]);
  G_OBJECT_CLASS(jnr_argus_src_parent_class)->finalize(o);
}

static GstCaps *src_fixate(GstBaseSrc *bs, GstCaps *caps) {
  /* stock default: 1920x1080 at 30 fps, NV12 */
  caps = gst_caps_make_writable(caps);
  caps = gst_caps_truncate(caps);
  GstStructure *st = gst_caps_get_structure(caps, 0);
  gst_structure_fixate_field_nearest_int(st, "width", 1920);
  gst_structure_fixate_field_nearest_int(st, "height", 1080);
  gst_structure_fixate_field_nearest_fraction(st, "framerate", 30, 1);
  gst_structure_fixate_field_string(st, "format", "NV12");
  return GST_BASE_SRC_CLASS(jnr_argus_src_parent_class)->fixate(bs, caps);
}

static gboolean src_set_caps(GstBaseSrc *bs, GstCaps *caps) {
  JnrArgusSrc *s = (JnrArgusSrc *)bs;
  GstVideoInfo info;
  if (!gst_video_info_from_caps(&info, caps) || GST_VIDEO_INFO_FPS_N(&info) <= 0)
    return FALSE;
  if (s->pid > 0 && (!s->have_info || !gst_video_info_is_equal(&info, &s->info))) {
    GST_ERROR_OBJECT(s, "caps change while the island helper runs is not supported");
    return FALSE;
  }
  s->info = info;
  s->have_info = TRUE;
  return TRUE;
}

static void add_arg(GPtrArray *a, gchar *s) { g_ptr_array_add(a, s); }

static GPtrArray *helper_argv(JnrArgusSrc *s) {
  GPtrArray *a = g_ptr_array_new_with_free_func(g_free);
  ArgusProps *p = &s->p;
  gchar d[G_ASCII_DTOSTR_BUF_SIZE];
  gint64 nb = GST_BASE_SRC(s)->num_buffers;
  /* env sets these to SIG_IGN, then execs the runner (see helper_start); SIGINT is deliberately not ignored */
  add_arg(a, g_strdup("env"));
  add_arg(a, g_strdup("--ignore-signal=PIPE"));
  add_arg(a, g_strdup("--ignore-signal=TERM"));
  add_arg(a, g_strdup("--ignore-signal=HUP"));
  add_arg(a, g_strdup(ARGUS_RUN));
  add_arg(a, g_strdup("gst-launch-1.0"));
  add_arg(a, g_strdup("-q"));
  add_arg(a, g_strdup("-e"));
  if (HELPER_NO_FAULT) /* a crashed helper dies at once instead of spinning with fd 3 open */
    add_arg(a, g_strdup("--no-fault"));
  add_arg(a, g_strdup("nvarguscamerasrc"));
  add_arg(a, g_strdup_printf("sensor-id=%d", p->sensor_id));
  if (p->sensor_mode >= 0) add_arg(a, g_strdup_printf("sensor-mode=%d", p->sensor_mode));
  if (p->wbmode != 1) add_arg(a, g_strdup_printf("wbmode=%d", p->wbmode));
  if (p->saturation != 1.0) add_arg(a, g_strdup_printf("saturation=%s", g_ascii_dtostr(d, sizeof(d), p->saturation)));
  if (p->expcomp != 0.0) add_arg(a, g_strdup_printf("exposurecompensation=%s", g_ascii_dtostr(d, sizeof(d), p->expcomp)));
  if (p->aelock) add_arg(a, g_strdup("aelock=true"));
  if (p->awblock) add_arg(a, g_strdup("awblock=true"));
  if (p->tnr_mode != 1) add_arg(a, g_strdup_printf("tnr-mode=%d", p->tnr_mode));
  if (p->tnr_strength != -1.0) add_arg(a, g_strdup_printf("tnr-strength=%s", g_ascii_dtostr(d, sizeof(d), p->tnr_strength)));
  if (p->ee_mode != 1) add_arg(a, g_strdup_printf("ee-mode=%d", p->ee_mode));
  if (p->ee_strength != -1.0) add_arg(a, g_strdup_printf("ee-strength=%s", g_ascii_dtostr(d, sizeof(d), p->ee_strength)));
  if (p->aeantibanding != 1) add_arg(a, g_strdup_printf("aeantibanding=%d", p->aeantibanding));
  if (p->exprange) add_arg(a, g_strdup_printf("exposuretimerange=\"%s\"", p->exprange));
  if (p->gainrange) add_arg(a, g_strdup_printf("gainrange=\"%s\"", p->gainrange));
  if (p->dgainrange) add_arg(a, g_strdup_printf("ispdigitalgainrange=\"%s\"", p->dgainrange));
  if (p->timeout > 0) add_arg(a, g_strdup_printf("timeout=%d", p->timeout));
  if (!p->silent) add_arg(a, g_strdup("silent=false"));
  if (nb > 0) add_arg(a, g_strdup_printf("num-buffers=%" G_GINT64_FORMAT, nb));
  add_arg(a, g_strdup("!"));
  add_arg(a, g_strdup_printf("video/x-raw(memory:NVMM),format=NV12,width=%d,height=%d,framerate=%d/%d",
                             GST_VIDEO_INFO_WIDTH(&s->info), GST_VIDEO_INFO_HEIGHT(&s->info),
                             GST_VIDEO_INFO_FPS_N(&s->info), GST_VIDEO_INFO_FPS_D(&s->info)));
  add_arg(a, g_strdup("!"));
  add_arg(a, g_strdup("nvvidconv"));
  add_arg(a, g_strdup("!"));
  add_arg(a, g_strdup_printf("video/x-raw,format=%s,width=%d,height=%d", GST_VIDEO_INFO_NAME(&s->info),
                             GST_VIDEO_INFO_WIDTH(&s->info), GST_VIDEO_INFO_HEIGHT(&s->info)));
  add_arg(a, g_strdup("!"));
  add_arg(a, g_strdup(FRAME_SINK)); /* EOS on EPIPE */
  add_arg(a, g_strdup_printf("fd=%d", FRAME_FD));
  add_arg(a, g_strdup("sync=false"));
  if (CAPTURE_DATA) add_arg(a, g_strdup("capture-data=true"));
  g_ptr_array_add(a, NULL);
  return a;
}

static gboolean helper_start(JnrArgusSrc *s) {
  int fds[2];
  posix_spawn_file_actions_t fa;
  /* env would turn a missing runner into exit 127 and "0 frames"; keep the explicit start error */
  if (access(ARGUS_RUN, X_OK) < 0) {
    int e = errno;
    GST_ELEMENT_ERROR(s, RESOURCE, OPEN_READ, ("cannot start the Argus island helper %s", ARGUS_RUN), ("%s", g_strerror(e)));
    return FALSE;
  }
  /* without the island frame sink the helper's pipeline is "erroneous" and the stream ends with 0 frames */
  if (!strcmp(FRAME_SINK, "jnrfdsink") && access(FRAME_SINK_SO, R_OK) < 0) {
    int e = errno;
    GST_ELEMENT_ERROR(s, RESOURCE, OPEN_READ, ("cannot start the Argus island helper: frame sink plugin %s missing", FRAME_SINK_SO),
                      ("%s", g_strerror(e)));
    return FALSE;
  }
  if (pipe2(fds, O_CLOEXEC) < 0)
    return FALSE;
  GPtrArray *argv = helper_argv(s);
  gchar *cmd = g_strjoinv(" ", (gchar **)argv->pdata);
  GST_INFO_OBJECT(s, "island helper: %s", cmd);
  g_free(cmd);
  posix_spawn_file_actions_init(&fa);
  posix_spawn_file_actions_adddup2(&fa, fds[1], FRAME_FD); /* dup2 clears FD_CLOEXEC on the copy */
  posix_spawn_file_actions_addopen(&fa, 0, "/dev/null", O_RDONLY, 0);
  posix_spawn_file_actions_adddup2(&fa, 2, 1); /* "GST_ARGUS:" lines on stdout never mix with the frames */
  /* The helper gets its own session and process group (POSIX_SPAWN_SETSID), so a terminal Ctrl-C or any killpg() of the
   * client's group does not reach it: the client-side stop (src_stop -> helper_stop) sends the only SIGINT it gets.
   * gst-launch-1.0 1.24 handles exactly one SIGINT (its GLib watch is removed after the first and SIG_DFL restored); a
   * second one while the -e EOS is pending would kill it.
   *   SETSIGMASK (empty): a host thread that blocks SIGINT (sigwait designs) would pass that mask on, and the helper's
   *        SIGINT watch could never run.
   *   SETSIGDEF SIGINT/SIGTERM: an inherited SIG_IGN is not passed on.
   * The program spawned is HELPER_ENV --ignore-signal=PIPE,TERM,HUP ARGUS_RUN gst-launch-1.0 ...; the attributes above
   * apply to env, which then sets the three ignores. They survive the execs of the runner (sh -> env -i -> loader ->
   * gst-launch), and the pid stays the helper's pid.
   *   PIPE ignored: an orphaned helper (client killed or crashed) gets EPIPE from the frame sink instead of dying by
   *        SIGPIPE with its camera session open. helper_stop uses the same path when it closes the read end. jnrfdsink
   *        returns EOS on EPIPE: the pipeline goes to NULL and the helper exits 0. If that EOS does not reach the sink
   *        within 1 s, jnrfdsink posts an ERROR: NULL and exit 1.
   *   TERM ignored: a SIGTERM to the whole cgroup (systemctl stop) does not kill the helper; the client's own stop or
   *        EPIPE ends it. gst-launch 1.24 has no SIGTERM watch, so this is permanent: stop a helper by hand with
   *        `kill -INT <helper>` (EOS through -e) or SIGKILL.
   *   HUP ignored: a SIGHUP before gst-launch installs its SIGHUP watch does not kill it; later gst-launch's own handler
   *        (a dot dump) replaces the ignore.
   *   INT not ignored: gst-launch's watch replaces the default, and helper_stop never sends SIGINT before the first byte,
   *        that is before the watch exists.
   * No PR_SET_PDEATHSIG: it fires when the spawning (streaming) thread exits, not the process. */
  posix_spawnattr_t at;
  sigset_t none, dfl;
  sigemptyset(&none);
  sigemptyset(&dfl);
  sigaddset(&dfl, SIGINT);
  sigaddset(&dfl, SIGTERM);
  int rc = posix_spawnattr_init(&at);
  if (!rc) {
    rc = posix_spawnattr_setflags(&at, POSIX_SPAWN_SETSID | POSIX_SPAWN_SETSIGMASK | POSIX_SPAWN_SETSIGDEF);
    if (!rc) rc = posix_spawnattr_setsigmask(&at, &none);
    if (!rc) rc = posix_spawnattr_setsigdefault(&at, &dfl);
    /* the launcher builds the island environment itself (env -i); nothing of this process's environment is used */
    if (!rc) rc = posix_spawn(&s->pid, HELPER_ENV, &fa, &at, (char *const *)argv->pdata, environ);
    posix_spawnattr_destroy(&at);
  }
  posix_spawn_file_actions_destroy(&fa);
  g_ptr_array_unref(argv);
  close(fds[1]);
  if (rc) {
    close(fds[0]);
    s->pid = 0;
    /* the program spawned here is HELPER_ENV, not ARGUS_RUN (which access() checked above) */
    GST_ELEMENT_ERROR(s, RESOURCE, OPEN_READ, ("cannot spawn %s for the Argus island helper %s", HELPER_ENV, ARGUS_RUN),
                      ("%s", g_strerror(rc)));
    return FALSE;
  }
  s->fd = fds[0];
  s->frames = 0;
  s->got_bytes = FALSE;
  s->started = TRUE;
  return TRUE;
}

static gint64 now_ms(void) {
  struct timespec ts;
  clock_gettime(CLOCK_MONOTONIC, &ts);
  return (gint64)ts.tv_sec * 1000 + ts.tv_nsec / 1000000;
}

/* SigCgt bit of SIGINT in /proc/PID/status: 1 caught (gst-launch's GLib watch installed and not yet consumed), 0 not
 * caught (no watch yet, or the one-shot watch already fired and GLib restored SIG_DFL), -1 unreadable */
static int sigint_caught(pid_t pid) {
  char path[64], line[256];
  int res = -1;
  snprintf(path, sizeof(path), "/proc/%d/status", (int)pid);
  FILE *f = fopen(path, "re");
  if (!f)
    return -1;
  while (fgets(line, sizeof(line), f)) {
    if (!strncmp(line, "SigCgt:", 7)) {
      char *end;
      errno = 0;
      guint64 m = g_ascii_strtoull(line + 7, &end, 16);
      if (!errno && end != line + 7)
        res = (int)((m >> (SIGINT - 1)) & 1);
      break;
    }
  }
  fclose(f);
  return res;
}

/* TRUE once the helper is gone: *st = its wait status (-1 if a host SIGCHLD=SIG_IGN reaped it: status unknown; it is
 * never signalled again) */
static gboolean helper_reaped(JnrArgusSrc *s, int *st) {
  pid_t r;
  do
    r = waitpid(s->pid, st, WNOHANG);
  while (r < 0 && errno == EINTR);
  if (r < 0 && errno == ECHILD)
    *st = -1;
  return r == s->pid || (r < 0 && errno == ECHILD);
}

/* one read from the helper; FALSE at EOF/error (read end closed then) */
static gboolean drain_once(JnrArgusSrc *s, char *buf, gsize n) {
  ssize_t r = read(s->fd, buf, n);
  if (r > 0)
    s->got_bytes = TRUE;
  if (r > 0 || (r < 0 && (errno == EINTR || errno == EAGAIN)))
    return TRUE;
  close(s->fd);
  s->fd = -1;
  return FALSE;
}

/* until DEADLINE (monotonic ms): keep draining the read end while it is open (a blocked write of the helper can finish; EOF
 * closes it), and wait for the helper. TRUE when it was reaped (*st) */
static gboolean wait_until(JnrArgusSrc *s, gint64 deadline, int *st) {
  char buf[65536]; /* contents discarded */
  for (;;) {
    if (helper_reaped(s, st))
      return TRUE;
    gint64 left = deadline - now_ms();
    if (left <= 0)
      return FALSE;
    int to = left < 10 ? (int)left : 10;
    if (s->fd >= 0) {
      struct pollfd pf = {s->fd, POLLIN, 0};
      if (poll(&pf, 1, to) > 0)
        drain_once(s, buf, sizeof(buf));
    } else {
      struct timespec ts = {0, to * 1000000L};
      nanosleep(&ts, NULL);
    }
  }
}

/* returns the helper's wait status, or -1 when it had to be killed. CLOCK_MONOTONIC deadlines, at most one SIGINT, never
 * before the first byte, and closing the read end (EPIPE) as the last graceful step before SIGKILL.
 *   reaped already (src_create EOF/error path): return its status.
 *   pre-stream (no byte read yet, none waiting): gst-launch may not have its SIGINT watch yet, and a SIGINT between the
 *     watch and PLAYING makes -e hang before the first buffer. So no signal: close the read end and wait T_PRE for the
 *     first write to fail; then SIGKILL.
 *   streaming: first data implies PLAYING, implies the watch. If SigCgt shows SIGINT not caught, someone already fired
 *     the one-shot watch (a second SIGINT would hit SIG_DFL): send none; else (or unreadable) one SIGINT. Drain until
 *     T_EOS; then close the read end and wait T_EPIPE; then SIGKILL.
 * A closed read end ends the helper through jnrfdsink: EOS, NULL, exit 0, or exit 1 from the sink's 1 s fallback. */
static int helper_stop(JnrArgusSrc *s) {
  char buf[4096];
  int st = -1;
  if (s->pid <= 0)
    return 0;
  gint64 t0 = now_ms();
  if (helper_reaped(s, &st))
    goto done;
  if (!s->got_bytes && s->fd >= 0) { /* bytes already waiting: the stream has started */
    struct pollfd pf = {s->fd, POLLIN, 0};
    if (poll(&pf, 1, 0) > 0)
      drain_once(s, buf, sizeof(buf));
  }
  if (!s->got_bytes) {
    GST_INFO_OBJECT(s, "helper_stop: pre-stream, no signal, closing the read end (T_PRE %d ms)", T_PRE_MS);
    if (s->fd >= 0) {
      close(s->fd);
      s->fd = -1;
    }
    if (wait_until(s, t0 + T_PRE_MS, &st))
      goto done;
  } else {
    int c = sigint_caught(s->pid);
    GST_INFO_OBJECT(s, "helper_stop: streaming, SigCgt SIGINT %d: %s", c, c ? "one SIGINT" : "no SIGINT (watch consumed)");
    /* the SigCgt read and the kill are not atomic: an external SIGINT, or a helper that finished num-buffers on its own
     * and removes its watch in between, then meets SIG_DFL */
    if (c != 0) /* gst-launch -e: EOS, the R32 source closes its capture session in the daemon */
      kill(s->pid, SIGINT);
    if (wait_until(s, t0 + T_EOS_MS, &st))
      goto done;
    GST_INFO_OBJECT(s, "helper_stop: no exit within T_EOS %d ms, closing the read end (T_EPIPE %d ms)", T_EOS_MS, T_EPIPE_MS);
    if (s->fd >= 0) {
      close(s->fd);
      s->fd = -1;
    }
    if (wait_until(s, now_ms() + T_EPIPE_MS, &st))
      goto done;
  }
  GST_WARNING_OBJECT(s, "helper_stop: island helper %d still running, SIGKILL", (int)s->pid);
  kill(s->pid, SIGKILL);
  /* unbounded: a helper in uninterruptible sleep (D state) blocks src_stop until it leaves it */
  while (waitpid(s->pid, NULL, 0) < 0 && errno == EINTR) {}
  st = -1;
done:
  if (s->fd >= 0)
    close(s->fd);
  s->fd = -1;
  s->pid = 0;
  return st;
}

static gboolean src_start(GstBaseSrc *bs) {
  JnrArgusSrc *s = (JnrArgusSrc *)bs;
  s->pid = 0;
  s->fd = -1;
  s->have_info = FALSE;
  s->flushing = FALSE;
  s->started = FALSE;
  return TRUE;
}

static gboolean src_stop(GstBaseSrc *bs) {
  JnrArgusSrc *s = (JnrArgusSrc *)bs;
  int st = helper_stop(s);
  GST_INFO_OBJECT(s, "island helper stopped, status 0x%x, %" G_GUINT64_FORMAT " frames", st, s->frames);
  return TRUE;
}

static gboolean src_unlock(GstBaseSrc *bs) {
  JnrArgusSrc *s = (JnrArgusSrc *)bs;
  s->flushing = TRUE;
  if (write(s->wake[1], "x", 1) < 0) { /* pipe full: already signalled */ }
  return TRUE;
}

static gboolean src_unlock_stop(GstBaseSrc *bs) {
  JnrArgusSrc *s = (JnrArgusSrc *)bs;
  char b[64];
  while (read(s->wake[0], b, sizeof(b)) > 0) {}
  s->flushing = FALSE;
  return TRUE;
}

/* 1: full frame, 0: EOF at a frame boundary, -1: error, -2: flushing, -3: no data for T_DATA_MS */
static int read_frame(JnrArgusSrc *s, guint8 *p, gsize n) {
  gsize done = 0;
  gint64 until = g_get_monotonic_time() + T_DATA_MS * (gint64)1000;
  while (done < n) {
    gint64 left = MAX((until - g_get_monotonic_time()) / 1000, 0);
    struct pollfd pf[2] = {{s->fd, POLLIN, 0}, {s->wake[0], POLLIN, 0}};
    int k = poll(pf, 2, (int)left);
    if (k < 0) {
      if (errno == EINTR)
        continue;
      return -1;
    }
    if (k == 0 && left == 0)
      return -3;
    if (k == 0)
      continue;
    if (pf[1].revents || s->flushing)
      return -2;
    ssize_t r = read(s->fd, p + done, n - done);
    if (r < 0 && (errno == EINTR || errno == EAGAIN))
      continue;
    if (r < 0)
      return -1;
    if (r == 0)
      return done == 0 ? 0 : -1;
    s->got_bytes = TRUE;
    done += r;
    until = g_get_monotonic_time() + T_DATA_MS * (gint64)1000;
  }
  return 1;
}

static GstFlowReturn src_create(GstPushSrc *ps, GstBuffer **out) {
  JnrArgusSrc *s = (JnrArgusSrc *)ps;
  GstMapInfo m;
  if (!s->have_info)
    return GST_FLOW_NOT_NEGOTIATED;
  if (!s->started && !helper_start(s))
    return GST_FLOW_ERROR;
  if (s->fd < 0)
    return GST_FLOW_EOS;
  GstBuffer *b = gst_buffer_new_allocate(NULL, GST_VIDEO_INFO_SIZE(&s->info), NULL);
  gst_buffer_map(b, &m, GST_MAP_WRITE);
  int r = read_frame(s, m.data, m.size);
  gst_buffer_unmap(b, &m);
  if (r == 1 && CAPTURE_DATA) {
    struct jnr_capture c;
    r = read_frame(s, (guint8 *)&c, sizeof(c));
    if (r == 1 && jnr_capture_valid(&c))
      jnr_capture_meta_set(b, &c);
    else if (r != -2)
      r = -1; /* a frame without its capture data, or something else in its place */
  }
  if (r == 1) {
    s->frames++;
    *out = b;
    return GST_FLOW_OK;
  }
  gst_buffer_unref(b);
  if (r == -2)
    return GST_FLOW_FLUSHING;
  int st = helper_stop(s);
  if (r == -3) {
    GST_ELEMENT_ERROR(s, RESOURCE, READ, ("The camera gave no data for %d seconds. The stream has ended after %" G_GUINT64_FORMAT " frames.", T_DATA_MS / 1000, s->frames),
                      ("wait status 0x%x; see: journalctl -u nvargus-daemon", st));
    return GST_FLOW_ERROR;
  }
  if (r == 0 && s->frames > 0 && st >= 0 && WIFEXITED(st) && WEXITSTATUS(st) == 0)
    return GST_FLOW_EOS;
  /* exit 125-127 is env (bad option, e.g. an env without --ignore-signal) or the runner failing to exec */
  gboolean nostart = st >= 0 && WIFEXITED(st) && WEXITSTATUS(st) >= 125 && WEXITSTATUS(st) <= 127 && !s->got_bytes;
  if (st >= 0 && WIFSIGNALED(st)) { /* e.g. SIGSEGV in the island (with --no-fault the helper does not spin) */
    GST_ELEMENT_ERROR(s, RESOURCE, READ, ("Argus island helper died (signal %d) after %" G_GUINT64_FORMAT " frames", WTERMSIG(st), s->frames),
                      ("wait status 0x%x (%s); is nvargus-daemon running (systemctl status nvargus-daemon)?", st,
                       r == 0 ? "end of stream" : "partial frame"));
    return GST_FLOW_ERROR;
  }
  GST_ELEMENT_ERROR(s, RESOURCE, READ, ("Argus island helper ended after %" G_GUINT64_FORMAT " frames", s->frames),
                    ("wait status 0x%x (%s); %s", st, r == 0 ? "end of stream" : "partial frame",
                     nostart ? "exit 125-127: the helper did not start (check " HELPER_ENV " --ignore-signal and " ARGUS_RUN ")"
                             : "the helper's own message is above. Is nvargus-daemon running (systemctl status nvargus-daemon)? "
                               "After a crash of it: sudo jnr-camera-report --show"));
  return GST_FLOW_ERROR;
}

static gboolean src_query(GstBaseSrc *bs, GstQuery *q) {
  JnrArgusSrc *s = (JnrArgusSrc *)bs;
  if (GST_QUERY_TYPE(q) == GST_QUERY_LATENCY && s->have_info) {
    GstClockTime l = gst_util_uint64_scale_int(GST_SECOND, GST_VIDEO_INFO_FPS_D(&s->info), GST_VIDEO_INFO_FPS_N(&s->info));
    gst_query_set_latency(q, TRUE, l, l);
    return TRUE;
  }
  return GST_BASE_SRC_CLASS(jnr_argus_src_parent_class)->query(bs, q);
}

static void jnr_argus_src_class_init(JnrArgusSrcClass *k) {
  GObjectClass *oc = G_OBJECT_CLASS(k);
  GstElementClass *ec = GST_ELEMENT_CLASS(k);
  GstBaseSrcClass *bc = GST_BASE_SRC_CLASS(k);
  oc->set_property = src_set_property;
  oc->get_property = src_get_property;
  oc->finalize = src_finalize;
  install_props(oc);
  gst_element_class_add_static_pad_template(ec, &raw_src_tmpl);
  gst_element_class_set_static_metadata(ec, "Argus camera source (R32 island, raw)", "Source/Video",
                                        "Frames from the R32.7.6 Argus island helper as system-memory video", "Nano Reborn");
  bc->start = src_start;
  bc->stop = src_stop;
  bc->set_caps = src_set_caps;
  bc->fixate = src_fixate;
  bc->unlock = src_unlock;
  bc->unlock_stop = src_unlock_stop;
  bc->query = src_query;
  GST_PUSH_SRC_CLASS(k)->create = src_create;
}

static void jnr_argus_src_init(JnrArgusSrc *s) {
  props_init(&s->p);
  s->pid = 0;
  s->fd = -1;
  if (pipe2(s->wake, O_CLOEXEC | O_NONBLOCK) < 0)
    s->wake[0] = s->wake[1] = -1;
  gst_base_src_set_live(GST_BASE_SRC(s), TRUE);
  gst_base_src_set_format(GST_BASE_SRC(s), GST_FORMAT_TIME);
  gst_base_src_set_do_timestamp(GST_BASE_SRC(s), TRUE);
}

/* ------------------------------------------------------------------ nvarguscamerasrc: bin + optional NVMM upload */
typedef struct {
  GstBin parent;
  GstElement *src, *filter, *conv;
  GstPad *ghost;
  GstPadQueryFunction ghost_query;
  gboolean configured;
} JnrArgusBin;
typedef struct {
  GstBinClass parent_class;
} JnrArgusBinClass;

GType jnr_argus_bin_get_type(void);
G_DEFINE_TYPE(JnrArgusBin, jnr_argus_bin, GST_TYPE_BIN)

static GstStaticPadTemplate bin_src_tmpl =
    GST_STATIC_PAD_TEMPLATE("src", GST_PAD_SRC, GST_PAD_ALWAYS, GST_STATIC_CAPS(RAW_CAPS "; " NVMM_CAPS));

static void bin_set_property(GObject *o, guint id, const GValue *v, GParamSpec *ps) {
  JnrArgusBin *b = (JnrArgusBin *)o;
  if (id == PROP_NUM_BUFFERS_BIN)
    g_object_set_property(G_OBJECT(b->src), "num-buffers", v);
  else if (id > PROP_0 && id < PROP_NUM_BUFFERS_BIN)
    g_object_set_property(G_OBJECT(b->src), ps->name, v);
  else
    G_OBJECT_WARN_INVALID_PROPERTY_ID(o, id, ps);
}

static void bin_get_property(GObject *o, guint id, GValue *v, GParamSpec *ps) {
  JnrArgusBin *b = (JnrArgusBin *)o;
  if (id == PROP_NUM_BUFFERS_BIN)
    g_object_get_property(G_OBJECT(b->src), "num-buffers", v);
  else if (id > PROP_0 && id < PROP_NUM_BUFFERS_BIN)
    g_object_get_property(G_OBJECT(b->src), ps->name, v);
  else
    G_OBJECT_WARN_INVALID_PROPERTY_ID(o, id, ps);
}

/* before configuration the ghost answers with the bin template, so a memory:NVMM capsfilter can link at parse time */
static gboolean bin_ghost_query(GstPad *pad, GstObject *parent, GstQuery *q) {
  JnrArgusBin *b = (JnrArgusBin *)g_object_get_data(G_OBJECT(pad), "jnr-argus-bin");
  if (b && !b->configured && (GST_QUERY_TYPE(q) == GST_QUERY_CAPS || GST_QUERY_TYPE(q) == GST_QUERY_ACCEPT_CAPS)) {
    GstCaps *t = gst_static_pad_template_get_caps(&bin_src_tmpl);
    if (GST_QUERY_TYPE(q) == GST_QUERY_CAPS) {
      GstCaps *f = NULL;
      gst_query_parse_caps(q, &f);
      GstCaps *r = f ? gst_caps_intersect_full(f, t, GST_CAPS_INTERSECT_FIRST) : gst_caps_ref(t);
      gst_query_set_caps_result(q, r);
      gst_caps_unref(r);
    } else {
      GstCaps *c;
      gst_query_parse_accept_caps(q, &c);
      gst_query_set_accept_caps_result(q, gst_caps_can_intersect(c, t));
    }
    gst_caps_unref(t);
    return TRUE;
  }
  return b ? b->ghost_query(pad, parent, q) : gst_pad_query_default(pad, parent, q);
}

static gboolean bin_configure(JnrArgusBin *b) {
  GstCaps *peer = gst_pad_peer_query_caps(b->ghost, NULL);
  GstCaps *raw = gst_caps_from_string(RAW_CAPS);
  GstCaps *nvmm = gst_caps_from_string(NVMM_CAPS);
  gboolean need_nvmm = peer && !gst_caps_is_any(peer) && !gst_caps_can_intersect(peer, raw) && gst_caps_can_intersect(peer, nvmm);
  gboolean ok = TRUE;
  if (need_nvmm) {
    GstCaps *fc = gst_caps_new_simple("video/x-raw", "format", G_TYPE_STRING, "NV12", NULL);
    GstStructure *ps = gst_caps_get_structure(peer, 0), *fs = gst_caps_get_structure(fc, 0);
    const gchar *fields[] = {"width", "height", "framerate"};
    for (guint i = 0; i < G_N_ELEMENTS(fields); i++) {
      const GValue *v = gst_structure_get_value(ps, fields[i]);
      if (v && gst_value_is_fixed(v))
        gst_structure_set_value(fs, fields[i], v);
    }
    b->conv = gst_element_factory_make("nvvidconv", "upload");
    if (!b->conv) {
      GST_ELEMENT_ERROR(b, CORE, MISSING_PLUGIN, ("memory:NVMM output needs the edition's nvvidconv"),
                        ("no nvvidconv element; use video/x-raw caps"));
      ok = FALSE;
    } else {
      b->filter = gst_element_factory_make("capsfilter", "rawcaps");
      g_object_set(b->filter, "caps", fc, NULL);
      gst_bin_add_many(GST_BIN(b), b->filter, b->conv, NULL);
      /* retarget first: the island pad is linked to the ghost's internal pad until then */
      GstPad *cp = gst_element_get_static_pad(b->conv, "src");
      ok = gst_ghost_pad_set_target(GST_GHOST_PAD(b->ghost), cp);
      gst_object_unref(cp);
      ok = ok && gst_element_link_many(b->src, b->filter, b->conv, NULL);
      if (!ok)
        GST_ELEMENT_ERROR(b, CORE, NEGOTIATION, ("cannot insert nvvidconv for memory:NVMM output"), (NULL));
      gst_element_sync_state_with_parent(b->filter);
      gst_element_sync_state_with_parent(b->conv);
    }
    GST_INFO_OBJECT(b, "downstream wants memory:NVMM: island frames %" GST_PTR_FORMAT " -> nvvidconv", fc);
    gst_caps_unref(fc);
  }
  if (peer)
    gst_caps_unref(peer);
  gst_caps_unref(raw);
  gst_caps_unref(nvmm);
  b->configured = TRUE;
  return ok;
}

static void bin_unconfigure(JnrArgusBin *b) {
  if (b->conv) {
    GstPad *sp = gst_element_get_static_pad(b->src, "src");
    gst_element_set_state(b->conv, GST_STATE_NULL);
    gst_element_set_state(b->filter, GST_STATE_NULL);
    gst_element_unlink_many(b->src, b->filter, b->conv, NULL);
    gst_bin_remove_many(GST_BIN(b), b->filter, b->conv, NULL);
    gst_ghost_pad_set_target(GST_GHOST_PAD(b->ghost), sp);
    gst_object_unref(sp);
    b->conv = b->filter = NULL;
  }
  b->configured = FALSE;
}

static GstStateChangeReturn bin_change_state(GstElement *e, GstStateChange t) {
  JnrArgusBin *b = (JnrArgusBin *)e;
  if (t == GST_STATE_CHANGE_READY_TO_PAUSED && !b->configured && !bin_configure(b))
    return GST_STATE_CHANGE_FAILURE;
  GstStateChangeReturn r = GST_ELEMENT_CLASS(jnr_argus_bin_parent_class)->change_state(e, t);
  if (t == GST_STATE_CHANGE_PAUSED_TO_READY)
    bin_unconfigure(b);
  return r;
}

static void jnr_argus_bin_class_init(JnrArgusBinClass *k) {
  GObjectClass *oc = G_OBJECT_CLASS(k);
  GstElementClass *ec = GST_ELEMENT_CLASS(k);
  oc->set_property = bin_set_property;
  oc->get_property = bin_get_property;
  install_props(oc);
  g_object_class_install_property(oc, PROP_NUM_BUFFERS_BIN,
                                  g_param_spec_int("num-buffers", "num-buffers", "Number of buffers to output before EOS (-1 = unlimited)",
                                                   -1, G_MAXINT, -1, G_PARAM_READWRITE | G_PARAM_STATIC_STRINGS));
  gst_element_class_add_static_pad_template(ec, &bin_src_tmpl);
  gst_element_class_set_static_metadata(ec, "NvArgusCameraSrc (Nano Reborn R32 island bridge)", "Video/Capture",
                                        "Argus camera frames from the R32.7.6 island (nvargus-daemon); system memory or memory:NVMM via nvvidconv",
                                        "Nano Reborn");
  ec->change_state = bin_change_state;
}

static void jnr_argus_bin_init(JnrArgusBin *b) {
  b->src = g_object_new(jnr_argus_src_get_type(), "name", "island", NULL);
  gst_bin_add(GST_BIN(b), b->src);
  GstPad *sp = gst_element_get_static_pad(b->src, "src");
  GstPadTemplate *tmpl = gst_static_pad_template_get(&bin_src_tmpl);
  b->ghost = gst_ghost_pad_new_from_template("src", sp, tmpl);
  gst_object_unref(tmpl);
  gst_object_unref(sp);
  g_object_set_data(G_OBJECT(b->ghost), "jnr-argus-bin", b);
  b->ghost_query = GST_PAD_QUERYFUNC(b->ghost);
  gst_pad_set_query_function(b->ghost, bin_ghost_query);
  gst_element_add_pad(GST_ELEMENT(b), b->ghost);
  GST_OBJECT_FLAG_SET(b, GST_ELEMENT_FLAG_SOURCE);
}

static gboolean plugin_init(GstPlugin *plugin) {
  GST_DEBUG_CATEGORY_INIT(jnr_argus_debug, "jnrargus", 0, "Argus R32 island bridge");
  jnr_capture_meta_register();
  return gst_element_register(plugin, "nvarguscamerasrc", GST_RANK_NONE, jnr_argus_bin_get_type()) &&
         gst_element_register(plugin, "jnrargussrc", GST_RANK_NONE, jnr_argus_src_get_type());
}

GST_PLUGIN_DEFINE(GST_VERSION_MAJOR, GST_VERSION_MINOR, jnrargus, "nvarguscamerasrc through the R32.7.6 Argus island",
                  plugin_init, VERSION, "MIT/X11", "Nano Reborn", "Nano Reborn")
