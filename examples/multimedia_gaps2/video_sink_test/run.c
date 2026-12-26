/* SPDX-License-Identifier: MIT
 * Copyright (c) 2026 Nano Reborn contributors
 *
 * run [--seek] [--restart] PIPELINE: play to the end; with --seek play the first half second, two times, with a seek to the
 * start between; with --restart go to NULL and play again. Exit 0 at the end of the stream, 1 with an error message, 2 when nothing happens for 20 s. */
#include <gst/gst.h>
#include <string.h>

static int wait_end(GstElement *p) {
  GstBus *bus = gst_element_get_bus(p);
  GstMessage *m = gst_bus_timed_pop_filtered(bus, 20 * GST_SECOND, GST_MESSAGE_EOS | GST_MESSAGE_ERROR);
  int rc = 2;
  if (m && GST_MESSAGE_TYPE(m) == GST_MESSAGE_EOS) {
    rc = 0;
  } else if (m) {
    GError *e = NULL;
    gchar *d = NULL;
    gst_message_parse_error(m, &e, &d);
    g_print("ERROR %s | %s\n", e->message, d ? d : "");
    rc = 1;
  } else {
    g_print("TIMEOUT\n");
  }
  if (m)
    gst_message_unref(m);
  gst_object_unref(bus);
  return rc;
}

static gboolean half_second(GstElement *p) {
  return gst_element_seek(p, 1.0, GST_FORMAT_TIME, GST_SEEK_FLAG_FLUSH, GST_SEEK_TYPE_SET, 0, GST_SEEK_TYPE_SET, GST_SECOND / 2);
}

int main(int argc, char **argv) {
  gboolean seek = FALSE, restart = FALSE;
  gst_init(&argc, &argv);
  for (; argc > 2; argc--, argv++) {
    seek |= !strcmp(argv[1], "--seek");
    restart |= !strcmp(argv[1], "--restart");
  }
  GError *e = NULL;
  GstElement *p = gst_parse_launch(argv[1], &e);
  if (!p || e) {
    g_print("PARSE %s\n", e ? e->message : "?");
    return 3;
  }
  if (seek) {
    gst_element_set_state(p, GST_STATE_PAUSED);
    gst_element_get_state(p, NULL, NULL, 20 * GST_SECOND);
    if (!half_second(p))
      g_print("SEEK refused\n");
  }
  gst_element_set_state(p, GST_STATE_PLAYING);
  int rc = wait_end(p);
  if (!rc && seek) {
    g_print("AGAIN\n");
    if (!half_second(p))
      g_print("SEEK refused\n");
    rc = wait_end(p);
  }
  if (!rc && restart) {
    gst_element_set_state(p, GST_STATE_NULL);
    gst_element_set_state(p, GST_STATE_PLAYING);
    rc = wait_end(p);
  }
  if (gst_element_set_state(p, GST_STATE_NULL) == GST_STATE_CHANGE_FAILURE)
    rc = 4;
  gst_object_unref(p);
  return rc;
}
