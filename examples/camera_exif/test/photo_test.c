/* SPDX-License-Identifier: MIT
 * Copyright (c) 2026 Nano Reborn contributors
 *
 * The photo path of the patched nvgstcapture-1.0, without its pipeline: photo_test IN.jpg meta|plain|usb DIR
 * calls the two functions that write photos. The files are DIR/photo_*.jpg and DIR/snapshot_*.jpg. */
#define main nvgstcapture_main
#include "nvgstcapture.c"
#undef main

int main(int argc, char **argv) {
  gchar *data;
  gsize n;
  struct jnr_capture c;
  if (argc != 4)
    return 64;
  gst_init(&argc, &argv);
  if (!g_file_get_contents(argv[1], &data, &n, NULL) || chdir(argv[3]))
    return 1;
  GstBuffer *b = gst_buffer_new_wrapped(data, n);
  app = &capp;
  app->lock = g_new0(GMutex, 1);
  app->cond = g_new0(GCond, 1);
  app->file_name = g_strdup("photo");
  app->cam_src = NV_CAM_SRC_CSI;
  if (!strcmp(argv[2], "usb")) {
    app->cam_src = NV_CAM_SRC_V4L2;
    app->vidcap_device = g_strdup("/dev/video-none");
  }
  if (!strcmp(argv[2], "meta")) {
    jnr_capture_meta_register();
    jnr_capture_init(&c);
    c.wall_us = 1700000000123456;
    c.exposure_ns = 8000000;
    c.iso = 200;
    c.analog_gain = 2.5f;
    c.isp_gain = 1.0f;
    c.lux = 100;
    strcpy(c.camera, "mock_imx219");
    if (!jnr_capture_meta_set(b, &c))
      return 1;
  }
  cam_image_captured(NULL, b, NULL, NULL);
  if (!app->cap_success)
    return 2;
  app->cap_success = FALSE;
  write_vsnap_buffer(NULL, b, NULL, NULL);
  int ok = app->cap_success && GST_MINI_OBJECT_REFCOUNT_VALUE(b) == 1 && gst_buffer_get_size(b) == n;
  gst_buffer_unref(b);
  return ok ? 0 : 3;
}
