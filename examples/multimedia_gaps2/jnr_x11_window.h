/* SPDX-License-Identifier: MIT
 * Copyright (c) 2026 Nano Reborn contributors
 *
 * The X11 window of nv3dsink: a GstNvVideoWindow (window.h of gst-plugins-nv-video-sinks) on an Xlib window. */
#ifndef JNR_X11_WINDOW_H
#define JNR_X11_WINDOW_H

#include "window.h"

G_BEGIN_DECLS

/* A window object without an X window. create_window makes one; set_handle takes the window of the application. */
GstNvVideoWindow *jnr_x11_window_new(void);

G_END_DECLS

#endif
