/* PC test (host_test.sh): host_test_app MODE 'pipeline with an encoder named e, a caps filter named c and a fakesink named s'
 * Prints one line: frames, key frame positions, bytes per frame of both halves, child processes left. Exit 0 = as expected. */
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <gst/gst.h>

static const char *mode;
static GstElement *pipe_, *enc;
static int n, late, key[4096], nk;
static size_t half[2];
static GstClockTime last = GST_CLOCK_TIME_NONE;

static int children(int sig) {
  FILE *f = fopen("/proc/thread-self/children", "r");
  int pid, k = 0;
  char p[64];
  (void)p;
  if (f) fclose(f);
  GDir *d = g_dir_open("/proc/self/task", 0, NULL);
  const char *t;
  while (d && (t = g_dir_read_name(d))) {
    snprintf(p, sizeof p, "/proc/self/task/%s/children", t);
    if (!(f = fopen(p, "r"))) continue;
    while (fscanf(f, "%d", &pid) == 1) { k++; if (sig) kill(pid, sig); }
    fclose(f);
  }
  if (d) g_dir_close(d);
  return k;
}

static void got(GstElement *s, GstBuffer *b, GstPad *p, gpointer u) {
  if (!GST_BUFFER_FLAG_IS_SET(b, GST_BUFFER_FLAG_DELTA_UNIT) && nk < 4096) key[nk++] = n;
  if (GST_CLOCK_TIME_IS_VALID(last) && GST_BUFFER_PTS(b) <= last) late++;
  last = GST_BUFFER_PTS(b);
  half[n >= 60] += gst_buffer_get_size(b);
  n++;
  if (!strcmp(mode, "live") && n == 40) g_object_set(enc, "bitrate", 200000, NULL);
  if (!strcmp(mode, "live") && n == 50) g_signal_emit_by_name(enc, "force-IDR");
  if (!strcmp(mode, "kill") && n == 10) children(SIGKILL);
  if (!strcmp(mode, "hang") && n == 10) children(SIGSTOP);
  if (!strcmp(mode, "caps") && n == 20) {
    GstElement *c = gst_bin_get_by_name(GST_BIN(pipe_), "c");
    gst_util_set_object_arg(G_OBJECT(c), "caps", "video/x-raw,format=NV12,width=640,height=480");
    gst_object_unref(c);
  }
}

int main(int argc, char **argv) {
  GError *err = NULL;
  gst_init(&argc, &argv);
  mode = argv[1];
  pipe_ = gst_parse_launch(argv[2], &err);
  if (!pipe_ || err) { printf("PARSE %s\n", err->message); return 1; }
  enc = gst_bin_get_by_name(GST_BIN(pipe_), "e");
  GstElement *s = gst_bin_get_by_name(GST_BIN(pipe_), "s");
  g_object_set(s, "signal-handoffs", TRUE, NULL);
  g_signal_connect(s, "handoff", G_CALLBACK(got), NULL);
  GstBus *bus = gst_element_get_bus(pipe_);
  gst_element_set_state(pipe_, GST_STATE_PLAYING);
  int want = GST_MESSAGE_EOS;
  gint64 t0 = g_get_monotonic_time();
  if (!strcmp(mode, "stop")) {
    g_usleep(1000000);
  } else {
    if (!strcmp(mode, "pause")) {
      g_usleep(500000);
      gst_element_set_state(pipe_, GST_STATE_PAUSED);
      g_usleep(1000000);
      gst_element_set_state(pipe_, GST_STATE_PLAYING);
    }
    if (!strcmp(mode, "flush")) {
      g_usleep(700000);
      if (!gst_element_seek_simple(pipe_, GST_FORMAT_TIME, GST_SEEK_FLAG_FLUSH, GST_SECOND)) { printf("SEEK\n"); return 1; }
      last = GST_CLOCK_TIME_NONE;
    }
    if (!strcmp(mode, "kill") || !strcmp(mode, "hang")) want = GST_MESSAGE_ERROR;
    GstMessage *m = gst_bus_timed_pop_filtered(bus, 30 * GST_SECOND, GST_MESSAGE_EOS | GST_MESSAGE_ERROR);
    if (!m) { printf("TIMEOUT\n"); return 1; }
    if (GST_MESSAGE_TYPE(m) == GST_MESSAGE_ERROR) { char *d; gst_message_parse_error(m, &err, &d); printf("MESSAGE %s [%s] ", err->message, d); }
    if (GST_MESSAGE_TYPE(m) != (GstMessageType)want) { printf("UNEXPECTED %s\n", GST_MESSAGE_TYPE_NAME(m)); return 1; }
    gst_message_unref(m);
  }
  gint64 t1 = g_get_monotonic_time();
  gst_element_set_state(pipe_, GST_STATE_NULL);
  gint64 t2 = g_get_monotonic_time();
  guint br = 0;
  g_object_get(enc, "bitrate", &br, NULL);
  printf("frames=%d keys=", n);
  for (int i = 0; i < nk; i++) printf("%d,", key[i]);
  printf(" first60=%zu rest=%zu bitrate=%u backwards=%d children=%d run_ms=%d stop_ms=%d\n", half[0], half[1], br, late, children(0),
         (int)((t1 - t0) / 1000), (int)((t2 - t1) / 1000));
  return late || children(0);
}
