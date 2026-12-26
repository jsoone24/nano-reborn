/* SPDX-License-Identifier: MIT
 * PC test runner (argus_host_test.sh): gst_run [--timeout S] 'pipeline' -> 0 on EOS, 1 on ERROR, 3 on timeout
 * (then the pipeline is stopped normally: the test measures the stop path); gst_run --rank FEATURE;
 * gst_run --props FEATURE prints the property names.
 * Options before the pipeline:
 *   --sigint         a SIGINT stops the pipeline to NULL like an interactive client: exit 4
 *   --sigterm        a SIGTERM stops the pipeline to NULL like a service client with a TERM handler: exit 4
 *   --ignore-sigint  SIGINT and SIGTERM set to SIG_IGN, inherited by children
 *   --block-sigint   SIGINT blocked in every thread created from here on, as sigwait-style hosts do
 *   --nodump         PR_SET_DUMPABLE 0: a crash-signal test of the client leaves no core dump on the host */
#include <gst/gst.h>
#include <signal.h>
#include <sys/prctl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
static volatile sig_atomic_t got_int;
static void on_int(int sig) { (void)sig; got_int = 1; }
int main(int argc, char **argv) {
  gst_init(&argc, &argv);
  int to = 30, on = 0;
  for (;;) {
    if (argc >= 3 && !strcmp(argv[1], "--timeout")) { to = atoi(argv[2]); argv += 2; argc -= 2; }
    else if (argc >= 2 && !strcmp(argv[1], "--sigint")) {
      struct sigaction sa;
      memset(&sa, 0, sizeof(sa));
      sa.sa_handler = on_int;
      sigaction(SIGINT, &sa, NULL);
      on = 1; argv++; argc--;
    } else if (argc >= 2 && !strcmp(argv[1], "--sigterm")) {
      struct sigaction sa;
      memset(&sa, 0, sizeof(sa));
      sa.sa_handler = on_int;
      sigaction(SIGTERM, &sa, NULL);
      on = 1; argv++; argc--;
    } else if (argc >= 2 && !strcmp(argv[1], "--ignore-sigint")) {
      signal(SIGINT, SIG_IGN);
      signal(SIGTERM, SIG_IGN);
      argv++; argc--;
    } else if (argc >= 2 && !strcmp(argv[1], "--nodump")) {
      prctl(PR_SET_DUMPABLE, 0, 0, 0, 0);
      argv++; argc--;
    } else if (argc >= 2 && !strcmp(argv[1], "--block-sigint")) {
      sigset_t m;
      sigemptyset(&m);
      sigaddset(&m, SIGINT);
      pthread_sigmask(SIG_BLOCK, &m, NULL);
      argv++; argc--;
    } else break;
  }
  if (argc == 3 && !strcmp(argv[1], "--rank")) {
    GstPluginFeature *f = gst_registry_lookup_feature(gst_registry_get(), argv[2]);
    if (!f) { printf("NOFEATURE %s\n", argv[2]); return 2; }
    GstPlugin *p = gst_plugin_feature_get_plugin(f);
    printf("FEATURE %s rank=%u plugin=%s\n", argv[2], gst_plugin_feature_get_rank(f), p ? gst_plugin_get_name(p) : "?");
    return 0;
  }
  if (argc == 3 && !strcmp(argv[1], "--props")) {
    GstElement *e = gst_element_factory_make(argv[2], NULL);
    if (!e) return 2;
    guint n; GParamSpec **ps = g_object_class_list_properties(G_OBJECT_GET_CLASS(e), &n);
    for (guint i = 0; i < n; i++) printf("%s\n", ps[i]->name);
    return 0;
  }
  GError *err = NULL;
  GstElement *pl = gst_parse_launch(argv[1], &err);
  if (!pl) { printf("PARSE ERROR %s\n", err->message); return 1; }
  if (gst_element_set_state(pl, GST_STATE_PLAYING) == GST_STATE_CHANGE_FAILURE) printf("STATE FAILURE\n");
  GstBus *bus = gst_element_get_bus(pl);
  gint64 end = g_get_monotonic_time() + (gint64)to * G_USEC_PER_SEC;
  GstMessage *m = NULL;
  while (!m && !got_int && g_get_monotonic_time() < end) /* 20 ms slices: a SIGINT (--sigint) is seen promptly */
    m = gst_bus_timed_pop_filtered(bus, 20 * GST_MSECOND, GST_MESSAGE_EOS | GST_MESSAGE_ERROR);
  int rc = 1;
  if (m && GST_MESSAGE_TYPE(m) == GST_MESSAGE_EOS) rc = 0;
  else if (m) { gchar *dbg; gst_message_parse_error(m, &err, &dbg); printf("ERROR %s (%s)\n", err->message, dbg ? dbg : ""); }
  else if (got_int && on) { printf("SIGINT\n"); rc = 4; } /* also a --sigterm SIGTERM */
  else { printf("TIMEOUT\n"); rc = 3; }
  fflush(stdout);
  gst_element_set_state(pl, GST_STATE_NULL);
  return rc;
}
