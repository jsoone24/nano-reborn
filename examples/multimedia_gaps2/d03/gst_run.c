/* PC test runner: gst_run 'pipeline' -> exit 0 on EOS, 1 on ERROR (message printed); gst_run --rank FEATURE */
#include <gst/gst.h>
#include <stdio.h>
#include <string.h>
int main(int argc, char **argv) {
    gst_init(&argc, &argv);
    if (argc == 3 && !strcmp(argv[1], "--rank")) {
        GstPluginFeature *f = gst_registry_lookup_feature(gst_registry_get(), argv[2]);
        if (!f) { printf("NOFEATURE %s\n", argv[2]); return 2; }
        GstPlugin *p = gst_plugin_feature_get_plugin(f);
        printf("FEATURE %s rank=%u plugin=%s file=%s\n", argv[2], gst_plugin_feature_get_rank(f),
               p ? gst_plugin_get_name(p) : "?", p ? gst_plugin_get_filename(p) : "?");
        return 0;
    }
    GError *err = NULL;
    GstElement *pl = gst_parse_launch(argv[1], &err);
    if (!pl) { printf("PARSE ERROR %s\n", err->message); return 1; }
    gst_element_set_state(pl, GST_STATE_PLAYING);
    GstMessage *m = gst_bus_timed_pop_filtered(gst_element_get_bus(pl), 30 * GST_SECOND, GST_MESSAGE_EOS | GST_MESSAGE_ERROR);
    int rc = 1;
    if (m && GST_MESSAGE_TYPE(m) == GST_MESSAGE_EOS) rc = 0;
    else if (m) { gchar *dbg; gst_message_parse_error(m, &err, &dbg); printf("ERROR %s (%s)\n", err->message, dbg ? dbg : ""); }
    else printf("TIMEOUT\n");
    gst_element_set_state(pl, GST_STATE_NULL);
    return rc;
}
