/* SPDX-License-Identifier: MIT
 * Stand-in for the edition's R36 nvvidconv (argus_host_test.sh only): video/x-raw in, the same bytes out as
 * video/x-raw(memory:NVMM) (passthrough), so the bridge bin's NVMM path can be exercised without NVIDIA code. */
#include <gst/gst.h>
#include <gst/base/gstbasetransform.h>
#define PACKAGE "mocknvvidconv"
typedef struct { GstBaseTransform parent; } MockConv;
typedef struct { GstBaseTransformClass parent_class; } MockConvClass;
GType mock_conv_get_type(void);
G_DEFINE_TYPE(MockConv, mock_conv, GST_TYPE_BASE_TRANSFORM)
static GstStaticPadTemplate sink_t = GST_STATIC_PAD_TEMPLATE("sink", GST_PAD_SINK, GST_PAD_ALWAYS, GST_STATIC_CAPS("video/x-raw"));
static GstStaticPadTemplate src_t = GST_STATIC_PAD_TEMPLATE("src", GST_PAD_SRC, GST_PAD_ALWAYS, GST_STATIC_CAPS("video/x-raw(memory:NVMM)"));
static GstCaps *tcaps(GstBaseTransform *t, GstPadDirection d, GstCaps *caps, GstCaps *filter) {
  GstCaps *r = gst_caps_copy(caps);
  for (guint i = 0; i < gst_caps_get_size(r); i++)
    gst_caps_set_features(r, i, d == GST_PAD_SINK ? gst_caps_features_new("memory:NVMM", NULL) : gst_caps_features_new(GST_CAPS_FEATURE_MEMORY_SYSTEM_MEMORY, NULL));
  if (filter) { GstCaps *x = gst_caps_intersect(r, filter); gst_caps_unref(r); r = x; }
  return r;
}
static GstFlowReturn ip(GstBaseTransform *t, GstBuffer *b) { return GST_FLOW_OK; }
static void mock_conv_class_init(MockConvClass *k) {
  gst_element_class_add_static_pad_template(GST_ELEMENT_CLASS(k), &sink_t);
  gst_element_class_add_static_pad_template(GST_ELEMENT_CLASS(k), &src_t);
  gst_element_class_set_static_metadata(GST_ELEMENT_CLASS(k), "mock nvvidconv", "Filter/Converter/Video", "PC test only", "test");
  GST_BASE_TRANSFORM_CLASS(k)->transform_caps = tcaps;
  GST_BASE_TRANSFORM_CLASS(k)->transform_ip = ip;
}
static void mock_conv_init(MockConv *c) {}
static gboolean init(GstPlugin *p) { return gst_element_register(p, "nvvidconv", GST_RANK_NONE, mock_conv_get_type()); }
GST_PLUGIN_DEFINE(GST_VERSION_MAJOR, GST_VERSION_MINOR, mocknvvidconv, "PC test", init, "1.0", "MIT/X11", "test", "test")
