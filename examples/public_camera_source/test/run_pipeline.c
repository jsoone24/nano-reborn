/* SPDX-License-Identifier: BSD-3-Clause
 * run_pipeline "PIPELINE" [LIMIT_S [RESTART]]: play a pipeline, print every error and the end, then stop it.
 * Exit 0 EOS, 1 ERROR, 3 neither within LIMIT_S seconds. RESTART=1: after the first end play it once more. */
#include <gst/gst.h>
#include "jnr_capture_meta.h"
#include <stdlib.h>
/* every buffer that leaves a camera source: does it have the capture data, and is it the data of its own frame? */
static gint n_all, n_meta, n_own, n_round;
static GstPadProbeReturn look(GstPad *pad, GstPadProbeInfo *info, gpointer last)
{
  struct jnr_capture x;
  guint64 *l = last;        /* sensor time of the last frame, round */
  if (l[1] != (guint64)n_round) { l[0] = 0; l[1] = n_round; }
  g_atomic_int_inc(&n_all);
  if (jnr_capture_meta_get(GST_PAD_PROBE_INFO_BUFFER(info), &x)) {
    g_atomic_int_inc(&n_meta);
    if (x.exposure_ns == 8000000 && (x.sensor_ns - 1000000000) / 33333333 == x.iso - 200 && (*l == 0 || x.sensor_ns > *l) && !strcmp(x.camera, "mock_imx219 A02"))
      g_atomic_int_inc(&n_own);
    *l = x.sensor_ns;
  }
  return GST_PAD_PROBE_OK;
}
static void probe(const GValue *v, gpointer d)
{
  GstElement *e = g_value_get_object(v);
  if (g_str_has_prefix(GST_OBJECT_NAME(e), "nvarguscamerasrc"))
    gst_pad_add_probe(gst_element_get_static_pad(e, "src"), GST_PAD_PROBE_TYPE_BUFFER, look, g_new0(guint64, 2), NULL);
}
int main(int c, char **v)
{
  gst_init(&c, &v);
  gint64 lim = c > 2 ? atoi(v[2]) : 30;
  int rounds = c > 3 && atoi(v[3]) ? 2 : 1, rc = 3;
  GError *e = NULL;
  GstElement *p = gst_parse_launch(v[1], &e);
  if (!p) { g_printerr("%s\n", e->message); return 64; }
  GstBus *b = gst_element_get_bus(p);
  gst_iterator_foreach(gst_bin_iterate_elements(GST_BIN(p)), probe, NULL);
  while (rounds--) {
    gint64 t0 = g_get_monotonic_time();
    n_round++;
    gst_element_set_state(p, GST_STATE_PLAYING);
    GstMessage *m = gst_bus_timed_pop_filtered(b, lim * GST_SECOND, GST_MESSAGE_ERROR | GST_MESSAGE_EOS);
    gint64 t1 = g_get_monotonic_time();
    if (!m) { g_print("RESULT none after %.1f s\n", (t1 - t0) / 1e6); rc = 3; }
    else if (GST_MESSAGE_TYPE(m) == GST_MESSAGE_EOS) { g_print("RESULT eos after %.1f s\n", (t1 - t0) / 1e6); rc = 0; }
    else {
      gchar *d; gst_message_parse_error(m, &e, &d);
      g_print("RESULT error after %.1f s: %s | %s\n", (t1 - t0) / 1e6, e->message, d); rc = 1;
    }
    if (m) gst_message_unref(m);
    gst_element_set_state(p, GST_STATE_NULL);
    g_print("META buffers=%d with_data=%d own_data=%d %s\n", n_all, n_meta, n_own, n_all == n_meta && n_all == n_own ? "PASS" : "FAIL");
    g_print("STOPPED in %.1f s\n", (g_get_monotonic_time() - t1) / 1e6);
    while ((m = gst_bus_pop(b))) gst_message_unref(m);
  }
  gst_object_unref(b); gst_object_unref(p);
  return rc;
}
