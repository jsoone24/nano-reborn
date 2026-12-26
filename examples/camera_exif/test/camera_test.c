/* SPDX-License-Identifier: MIT
 * Copyright (c) 2026 Nano Reborn contributors
 *
 * camera_test PIPELINE: run it to the end and print the capture data on each buffer that the element "s" receives. */
#include <stdio.h>
#include <stdlib.h>
#include <gst/gst.h>
#include "jnr_capture_meta.h"

static GstPadProbeReturn look(GstPad *pad, GstPadProbeInfo *info, gpointer data) {
  struct jnr_capture c;
  (void)pad;
  (void)data;
  if (!jnr_capture_meta_get(GST_PAD_PROBE_INFO_BUFFER(info), &c))
    printf("FRAME none\n");
  else
    printf("FRAME sensor=%llu exposure=%llu iso=%u analog=%.3f isp=%.3f lux=%.1f wall=%d camera=%s\n", (unsigned long long)c.sensor_ns,
           (unsigned long long)c.exposure_ns, c.iso, (double)c.analog_gain, (double)c.isp_gain, (double)c.lux,
           ABS(g_get_real_time() - (gint64)c.wall_us) < 2 * G_USEC_PER_SEC, c.camera);
  return GST_PAD_PROBE_OK;
}

int main(int argc, char **argv) {
  gst_init(&argc, &argv);
  GError *e = NULL;
  GstElement *p = gst_parse_launch(argc > 1 ? argv[1] : "", &e);
  if (!p || e) {
    printf("PARSE %s\n", e ? e->message : "?");
    return 3;
  }
  GstElement *sink = gst_bin_get_by_name(GST_BIN(p), "s");
  gst_pad_add_probe(gst_element_get_static_pad(sink, "sink"), GST_PAD_PROBE_TYPE_BUFFER, look, NULL, NULL);
  gst_element_set_state(p, GST_STATE_PLAYING);
  GstMessage *m = gst_bus_timed_pop_filtered(gst_element_get_bus(p), 20 * GST_SECOND, GST_MESSAGE_EOS | GST_MESSAGE_ERROR);
  int rc = m && GST_MESSAGE_TYPE(m) == GST_MESSAGE_EOS ? 0 : 1;
  gst_element_set_state(p, GST_STATE_NULL);
  printf("END %d\n", rc);
  fflush(stdout);
  _Exit(rc);
}
