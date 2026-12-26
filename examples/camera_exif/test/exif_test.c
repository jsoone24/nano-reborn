/* SPDX-License-Identifier: MIT
 * exif_test: capture data -> frame -> encoder -> JPEG file with EXIF, for the tests.
 *   exif_test block FILE           a JPEG head with a full block; checks the limits of jnr_exif.h
 *   exif_test pipe FILE ELEMENTS   videotestsrc (capture data on each frame) ! ELEMENTS ! JPEG file FILE
 *   exif_test plain FILE ELEMENTS  the same, and the program adds the EXIF block when the encoder did not */
#include "../jnr_capture_meta.h"

#undef NDEBUG
#include <assert.h>

static void sample(struct jnr_capture *c) {
  jnr_capture_init(c);
  c->wall_us = 1766466245678901; /* 2025-12-23 05:04:05.678901 UTC */
  c->sensor_ns = 123456789012;
  c->exposure_ns = 16666667;
  c->iso = 200;
  c->analog_gain = 2.0f;
  c->isp_gain = 1.25f;
  c->lux = 133.0f;
  strcpy(c->camera, "imx219_rear");
}

static int block(const char *file) {
  static const uint8_t jpeg[] = {0xff, 0xd8, 0xff, 0xe0, 0, 4, 0, 0, 0xff, 0xc0, 0, 11, 8, 4, 0x38, 7, 0x80, 1, 1, 0x11, 0,
                                 0xff, 0xda, 0, 2, 0xff, 0xd9};
  struct jnr_capture c, none;
  uint8_t b[JNR_EXIF_MAX + 8];
  unsigned w, h;
  int has;
  char longname[200];
  sample(&c);
  assert(jnr_capture_valid(&c));
  assert(jnr_jpeg_info(jpeg, sizeof(jpeg), &w, &h, &has) && w == 1920 && h == 1080 && !has);
  assert(!jnr_jpeg_info(jpeg + 1, 10, &w, &h, &has));
  /* a block never passes the end of its space, whatever the space is */
  memset(longname, 'x', sizeof(longname) - 1);
  longname[sizeof(longname) - 1] = 0;
  for (size_t cap = 0; cap <= JNR_EXIF_MAX; cap++) {
    memset(b, 0xa5, sizeof(b));
    size_t n = jnr_exif_app1(&c, longname, longname, 1, 1, b, cap);
    assert(n <= cap);
    for (size_t i = cap; i < sizeof(b); i++)
      assert(b[i] == 0xa5);
    assert(cap < JNR_EXIF_MAX || n > 0);
  }
  /* the largest numbers do not pass the end of the text field */
  struct jnr_capture big = c;
  big.analog_gain = big.isp_gain = big.lux = 3.4e38f;
  big.sensor_ns = UINT64_MAX;
  assert(jnr_exif_app1(&big, NULL, NULL, 1, 1, b, JNR_EXIF_MAX) > 0);
  /* nothing known: still a correct block; it states no time, camera or exposure */
  jnr_capture_init(&none);
  assert(jnr_exif_app1(&none, NULL, NULL, 0, 0, b, JNR_EXIF_MAX) > 0);
  assert(jnr_exif_app1(NULL, NULL, NULL, 0, 0, b, JNR_EXIF_MAX) > 0);
  c.exposure_ns = 2500000000; /* 2.5 s */
  strcpy(c.camera, "caf\xc3\xa9 cam  ");
  size_t n = jnr_exif_app1(&c, "NVIDIA Jetson Nano Developer Kit", "test", 1920, 1080, b, JNR_EXIF_MAX);
  FILE *f = fopen(file, "wb");
  assert(f && fwrite(jpeg, 1, 2, f) == 2 && fwrite(b, 1, n, f) == n && fwrite(jpeg + 2, 1, sizeof(jpeg) - 2, f) == sizeof(jpeg) - 2);
  fclose(f);
  return 0;
}

static GstPadProbeReturn add_meta(GstPad *pad, GstPadProbeInfo *info, gpointer data) {
  struct jnr_capture c;
  (void)pad;
  (void)data;
  GstBuffer *b = gst_buffer_make_writable(GST_PAD_PROBE_INFO_BUFFER(info));
  info->data = b;
  sample(&c);
  c.iso = 1;
  assert(jnr_capture_meta_set(b, &c));
  c.iso = 200; /* the second call replaces the first */
  assert(jnr_capture_meta_set(b, &c));
  return GST_PAD_PROBE_OK;
}

static int pipe_test(const char *file, char **el, gboolean own) {
  gchar *mid = g_strjoinv(" ", el);
  gchar *d = g_strdup_printf("videotestsrc name=s num-buffers=1 ! video/x-raw,format=I420,width=320,height=240 ! %s ! fakesink name=k "
                             "signal-handoffs=true enable-last-sample=true",
                             mid);
  GError *e = NULL;
  jnr_capture_meta_register();
  jnr_capture_meta_register();
  GstElement *p = gst_parse_launch(d, &e);
  if (!p || e) {
    g_printerr("%s\n", e ? e->message : "no pipeline");
    return 1;
  }
  GstElement *s = gst_bin_get_by_name(GST_BIN(p), "s"), *k = gst_bin_get_by_name(GST_BIN(p), "k");
  GstPad *pad = gst_element_get_static_pad(s, "src");
  gst_pad_add_probe(pad, GST_PAD_PROBE_TYPE_BUFFER, add_meta, NULL, NULL);
  gst_element_set_state(p, GST_STATE_PLAYING);
  GstBus *bus = gst_element_get_bus(p);
  GstMessage *m = gst_bus_timed_pop_filtered(bus, 60 * GST_SECOND, GST_MESSAGE_EOS | GST_MESSAGE_ERROR);
  assert(m && GST_MESSAGE_TYPE(m) == GST_MESSAGE_EOS);
  GstSample *smp = NULL;
  g_object_get(k, "last-sample", &smp, NULL);
  assert(smp);
  GstBuffer *b = gst_buffer_copy(gst_sample_get_buffer(smp));
  if (own) {
    struct jnr_capture c;
    assert(jnr_capture_meta_get(b, &c) && c.iso == 200 && c.exposure_ns == 16666667 && !strcmp(c.camera, "imx219_rear"));
    assert(jnr_exif_prepend(b, &c, "exif_test"));
    assert(!jnr_exif_prepend(b, &c, "exif_test")); /* never twice */
  }
  GstMapInfo map;
  assert(gst_buffer_map(b, &map, GST_MAP_READ));
  assert(g_file_set_contents(file, (gchar *)map.data, map.size, NULL));
  gst_element_set_state(p, GST_STATE_NULL);
  return 0;
}

int main(int argc, char **argv) {
  gst_init(NULL, NULL);
  if (argc == 3 && !strcmp(argv[1], "block"))
    return block(argv[2]);
  if (argc > 3 && (!strcmp(argv[1], "pipe") || !strcmp(argv[1], "plain")))
    return pipe_test(argv[2], argv + 3, !strcmp(argv[1], "plain"));
  return 64;
}
