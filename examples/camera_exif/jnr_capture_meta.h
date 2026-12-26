/* SPDX-License-Identifier: MIT
 * Copyright (c) 2026 Nano Reborn contributors
 *
 * jnr_capture_meta.h: capture data on GStreamer buffers, for C and C++ (GStreamer 1.20 or later).
 *
 * The camera source adds a custom meta "JnrCaptureMeta" to each frame. The meta has no tags, so converters and encoders
 * copy it to their output. The JPEG encoder or the camera application makes the EXIF block of a photo from it. Another
 * program can read it with gst_buffer_get_custom_meta(buffer, "JnrCaptureMeta"). Fields of its structure; a field that is
 * not known is missing:
 *
 *   wall-time-us         gint64    time of day when the frame was received, microseconds since 1970 UTC
 *   sensor-timestamp-ns  guint64   Argus ICaptureMetadata::getSensorTimestamp
 *   exposure-time-ns     guint64   getSensorExposureTime
 *   iso                  guint     getSensorSensitivity
 *   analog-gain          gdouble   getSensorAnalogGain
 *   isp-digital-gain     gdouble   getIspDigitalGain
 *   scene-lux            gdouble   getSceneLux
 *   camera               string    ICameraProperties::getModelName
 */
#ifndef JNR_CAPTURE_META_H
#define JNR_CAPTURE_META_H

#include <gst/gst.h>

#include "jnr_exif.h"

#define JNR_CAPTURE_META "JnrCaptureMeta"

/* Call it in plugin_init of each plugin that adds the meta. GStreamer runs one plugin_init at a time. */
static inline void jnr_capture_meta_register(void) {
  static const gchar *no_tags[] = {NULL};
  if (!gst_meta_get_info(JNR_CAPTURE_META))
    gst_meta_register_custom(JNR_CAPTURE_META, no_tags, NULL, NULL, NULL);
}

/* Set the capture data of a writable buffer. Buffers of a pool come back with an old meta: it is replaced. */
static inline gboolean jnr_capture_meta_set(GstBuffer *buf, const struct jnr_capture *c) {
  GstCustomMeta *m;
  GstStructure *s;
  if (!gst_buffer_is_writable(buf) || !gst_meta_get_info(JNR_CAPTURE_META))
    return FALSE;
  while ((m = gst_buffer_get_custom_meta(buf, JNR_CAPTURE_META)))
    if (!gst_buffer_remove_meta(buf, &m->meta))
      return FALSE;
  m = gst_buffer_add_custom_meta(buf, JNR_CAPTURE_META);
  if (!m)
    return FALSE;
  s = gst_custom_meta_get_structure(m);
  if (c->wall_us > 0)
    gst_structure_set(s, "wall-time-us", G_TYPE_INT64, (gint64)c->wall_us, NULL);
  if (c->sensor_ns)
    gst_structure_set(s, "sensor-timestamp-ns", G_TYPE_UINT64, (guint64)c->sensor_ns, NULL);
  if (c->exposure_ns)
    gst_structure_set(s, "exposure-time-ns", G_TYPE_UINT64, (guint64)c->exposure_ns, NULL);
  if (c->iso)
    gst_structure_set(s, "iso", G_TYPE_UINT, (guint)c->iso, NULL);
  if (c->analog_gain > 0)
    gst_structure_set(s, "analog-gain", G_TYPE_DOUBLE, (gdouble)c->analog_gain, NULL);
  if (c->isp_gain > 0)
    gst_structure_set(s, "isp-digital-gain", G_TYPE_DOUBLE, (gdouble)c->isp_gain, NULL);
  if (c->lux > 0)
    gst_structure_set(s, "scene-lux", G_TYPE_DOUBLE, (gdouble)c->lux, NULL);
  if (c->camera[0])
    gst_structure_set(s, "camera", G_TYPE_STRING, c->camera, NULL);
  return TRUE;
}

/* The capture data of a buffer. FALSE if it has none. */
static inline gboolean jnr_capture_meta_get(GstBuffer *buf, struct jnr_capture *c) {
  GstCustomMeta *m = gst_buffer_get_custom_meta(buf, JNR_CAPTURE_META);
  GstStructure *s;
  const gchar *name;
  gint64 wall = 0;
  guint64 sensor = 0, exposure = 0;
  guint iso = 0;
  gdouble again = 0, dgain = 0, lux = 0;
  jnr_capture_init(c);
  if (!m)
    return FALSE;
  s = gst_custom_meta_get_structure(m);
  gst_structure_get_int64(s, "wall-time-us", &wall);
  gst_structure_get_uint64(s, "sensor-timestamp-ns", &sensor);
  gst_structure_get_uint64(s, "exposure-time-ns", &exposure);
  gst_structure_get_uint(s, "iso", &iso);
  gst_structure_get_double(s, "analog-gain", &again);
  gst_structure_get_double(s, "isp-digital-gain", &dgain);
  gst_structure_get_double(s, "scene-lux", &lux);
  name = gst_structure_get_string(s, "camera");
  c->wall_us = wall;
  c->sensor_ns = sensor;
  c->exposure_ns = exposure;
  c->iso = iso;
  c->analog_gain = (float)again;
  c->isp_gain = (float)dgain;
  c->lux = (float)lux;
  if (name)
    g_strlcpy(c->camera, name, sizeof(c->camera));
  return TRUE;
}

/* Put an EXIF block into the JPEG file in jpeg (a writable buffer), with the capture data c. The image data is not copied:
 * the SOI marker and the EXIF block become a memory of their own in front of it. FALSE leaves the buffer as it was: it is
 * no JPEG file or has an EXIF block. */
static inline gboolean jnr_exif_prepend(GstBuffer *jpeg, const struct jnr_capture *c, const gchar *software) {
  static gsize once = 0;
  static char board[128];
  guint8 *seg;
  unsigned w = 0, h = 0;
  int has = 0, ok;
  gsize n;
  GstMapInfo map;
  if (!gst_buffer_map(jpeg, &map, GST_MAP_READ))
    return FALSE;
  ok = jnr_jpeg_info(map.data, map.size, &w, &h, &has);
  gst_buffer_unmap(jpeg, &map);
  if (!ok || has)
    return FALSE;
  if (g_once_init_enter(&once)) {
    jnr_board_name(board, sizeof(board));
    g_once_init_leave(&once, 1);
  }
  seg = (guint8 *)g_malloc(2 + JNR_EXIF_MAX);
  n = jnr_exif_app1(c, board, software, w, h, seg + 2, JNR_EXIF_MAX);
  if (!n) {
    g_free(seg);
    return FALSE;
  }
  seg[0] = 0xff;
  seg[1] = 0xd8;
  gst_buffer_resize(jpeg, 2, -1);
  gst_buffer_prepend_memory(jpeg, gst_memory_new_wrapped((GstMemoryFlags)0, seg, 2 + JNR_EXIF_MAX, 0, 2 + n, seg, g_free));
  return TRUE;
}

#endif
