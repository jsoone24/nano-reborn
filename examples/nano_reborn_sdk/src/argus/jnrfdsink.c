/* SPDX-License-Identifier: MIT
 * jnrfdsink: the frame sink of the Argus island helper.
 *
 * The bridge (gstjnrargus.c) runs, through jnr-argus-run, Noble gst-launch-1.0 1.24:
 *
 *   gst-launch-1.0 -q -e --no-fault nvarguscamerasrc ... ! nvvidconv ! video/x-raw,... ! jnrfdsink fd=3 sync=false
 *
 * and reads the frames from the other end of the fd 3 pipe. With fdsink there, a reader that goes away (the client was
 * killed, crashed, or helper_stop closed the read end on purpose) makes the next write fail with EPIPE (the helper
 * ignores SIGPIPE). fdsink then posts "Could not write to resource ... Broken pipe" and the source "Internal data stream
 * error ... (-5)": two gst-launch ERROR blocks on the helper's stderr, which is the (possibly dead) client's stderr, a
 * terminal or a unit log.
 *
 * jnrfdsink writes as fdsink does (wait for writability on a GstPoll, write the whole mapped buffer, retry on
 * EINTR/EAGAIN, continue after short writes; unlock/unlock_stop set/clear the poll's flushing state), except:
 *   EPIPE  "no reader": nothing is posted; render returns GST_FLOW_EOS, so the source pushes EOS, gst-launch -e gets EOS,
 *          sets the pipeline to NULL (the camera session is closed normally) and exits 0. Every later render returns
 *          GST_FLOW_EOS at once. A GST_INFO line "reader gone (EPIPE): EOS" (category jnrfdsink) names the path.
 *          Fallback: that end depends on the EOS event reaching this sink. If it has not arrived JNR_EOS_FALLBACK_MS
 *          after the first EPIPE, a GThread posts an element ERROR ("reader gone and no EOS within ... ms"), so a
 *          stalled EOS still ends in gst-launch's ERROR -> NULL -> exit 1, visible and attributable. The thread is
 *          cancelled by the EOS event or stop() and joined in stop() (and finalize).
 *   other  errors are posted as fdsink posts them (RESOURCE WRITE "Could not write to resource.", debug "Error
 *          while writing to file descriptor N: <strerror>"; ENOSPC as RESOURCE NO_SPACE_LEFT) and return
 *          GST_FLOW_ERROR.
 * With capture-data=true a struct jnr_capture (jnr_exif.h) follows each buffer: the capture data that the island's
 * nvarguscamerasrc put on the frame (jnr_capture_meta.h), or a block that says "not known". The bridge puts it on its frame.
 * The fd's file status flags are left alone (no O_NONBLOCK); SIGPIPE must be ignored by the process (the bridge starts
 * the helper that way), otherwise the write kills it before EPIPE is seen.
 */
#include <errno.h>
#include <string.h>
#include <unistd.h>

#include <gst/gst.h>
#include <gst/base/gstbasesink.h>

#include "jnr_capture_meta.h"

#define PACKAGE "jnrfdsink"
#define VERSION "1.0"
/* below gstjnrargus.c T_EPIPE_MS (2000) and T_PRE_MS (10000): helper_stop's EPIPE rungs still see the helper's own end */
#define JNR_EOS_FALLBACK_MS 1000

GST_DEBUG_CATEGORY_STATIC(jnr_fd_sink_debug);
#define GST_CAT_DEFAULT jnr_fd_sink_debug

typedef struct {
  GstBaseSink parent;
  gint fd;
  GstPoll *poll;
  GstPollFD pfd;
  gboolean capture_data;
  gboolean gone; /* streaming thread (render) and start() only */
  GMutex lock;   /* the fallback state below */
  GCond cond;
  GThread *fallback;
  gboolean eos_seen, cancel;
} JnrFdSink;
typedef struct {
  GstBaseSinkClass parent_class;
} JnrFdSinkClass;

GType jnr_fd_sink_get_type(void);
G_DEFINE_TYPE(JnrFdSink, jnr_fd_sink, GST_TYPE_BASE_SINK)

enum { PROP_0, PROP_FD, PROP_CAPTURE_DATA };

static GstStaticPadTemplate sink_tmpl = GST_STATIC_PAD_TEMPLATE("sink", GST_PAD_SINK, GST_PAD_ALWAYS, GST_STATIC_CAPS_ANY);

static gpointer fallback_main(gpointer data) {
  JnrFdSink *s = data;
  gint64 end = g_get_monotonic_time() + (gint64)JNR_EOS_FALLBACK_MS * G_TIME_SPAN_MILLISECOND;
  g_mutex_lock(&s->lock);
  while (!s->eos_seen && !s->cancel)
    if (!g_cond_wait_until(&s->cond, &s->lock, end))
      break;
  gboolean fire = !s->eos_seen && !s->cancel;
  g_mutex_unlock(&s->lock);
  if (fire)
    GST_ELEMENT_ERROR(s, RESOURCE, WRITE, (NULL), ("jnrfdsink: reader gone and no EOS within %d ms", JNR_EOS_FALLBACK_MS));
  else
    GST_DEBUG_OBJECT(s, "EOS fallback cancelled");
  return NULL;
}

static void fallback_start(JnrFdSink *s) {
  g_mutex_lock(&s->lock);
  if (!s->fallback && !s->eos_seen && !s->cancel)
    s->fallback = g_thread_new("jnrfdsink-eos", fallback_main, s);
  g_mutex_unlock(&s->lock);
}

/* cancel and join the fallback thread (never with the lock held: the thread takes it) */
static void fallback_stop(JnrFdSink *s) {
  g_mutex_lock(&s->lock);
  s->cancel = TRUE;
  g_cond_broadcast(&s->cond);
  GThread *t = s->fallback;
  s->fallback = NULL;
  g_mutex_unlock(&s->lock);
  if (t)
    g_thread_join(t);
}

static GstFlowReturn write_all(JnrFdSink *s, const guint8 *data, gsize size) {
  GstFlowReturn ret = GST_FLOW_OK;
  gsize done = 0;
  while (done < size) {
    /* a reader that went away shows as POLLERR, not as writable: write after any wake-up and decide on its errno */
    int pr = gst_poll_wait(s->poll, GST_CLOCK_TIME_NONE);
    if (pr < 0) {
      int e = errno;
      if (e == EINTR || e == EAGAIN)
        continue;
      if (e == EBUSY) { /* unlock(): flushing */
        GST_DEBUG_OBJECT(s, "flushing");
        ret = GST_FLOW_FLUSHING;
        break;
      }
      GST_ELEMENT_ERROR(s, RESOURCE, WRITE, (NULL), ("Error while waiting on file descriptor %d: %s", s->fd, g_strerror(e)));
      ret = GST_FLOW_ERROR;
      break;
    }
    ssize_t w = write(s->fd, data + done, size - done);
    if (w > 0) {
      done += (gsize)w;
      continue;
    }
    int e = w < 0 ? errno : EIO;
    if (w < 0 && (e == EINTR || e == EAGAIN))
      continue;
    if (e == EPIPE) {
      s->gone = TRUE;
      GST_INFO_OBJECT(s, "reader gone (EPIPE): EOS");
      fallback_start(s);
      ret = GST_FLOW_EOS;
    } else {
      if (e == ENOSPC)
        GST_ELEMENT_ERROR(s, RESOURCE, NO_SPACE_LEFT, (NULL), (NULL));
      else
        GST_ELEMENT_ERROR(s, RESOURCE, WRITE, (NULL), ("Error while writing to file descriptor %d: %s", s->fd, g_strerror(e)));
      ret = GST_FLOW_ERROR;
    }
    break;
  }
  return ret;
}

static GstFlowReturn jfs_render(GstBaseSink *bs, GstBuffer *buf) {
  JnrFdSink *s = (JnrFdSink *)bs;
  GstMapInfo m;
  struct jnr_capture c;
  if (s->gone)
    return GST_FLOW_EOS;
  if (!gst_buffer_map(buf, &m, GST_MAP_READ)) {
    GST_ELEMENT_ERROR(s, RESOURCE, READ, (NULL), ("jnrfdsink: cannot map the buffer"));
    return GST_FLOW_ERROR;
  }
  GstFlowReturn ret = write_all(s, m.data, m.size);
  gst_buffer_unmap(buf, &m);
  if (ret == GST_FLOW_OK && s->capture_data) {
    jnr_capture_meta_get(buf, &c);
    ret = write_all(s, (const guint8 *)&c, sizeof(c));
  }
  return ret;
}

static gboolean jfs_event(GstBaseSink *bs, GstEvent *ev) {
  JnrFdSink *s = (JnrFdSink *)bs;
  if (GST_EVENT_TYPE(ev) == GST_EVENT_EOS) {
    g_mutex_lock(&s->lock);
    s->eos_seen = TRUE;
    g_cond_broadcast(&s->cond);
    g_mutex_unlock(&s->lock);
    if (s->gone)
      GST_INFO_OBJECT(s, "EOS after the reader went away");
  }
  return GST_BASE_SINK_CLASS(jnr_fd_sink_parent_class)->event(bs, ev);
}

static gboolean jfs_start(GstBaseSink *bs) {
  JnrFdSink *s = (JnrFdSink *)bs;
  s->gone = FALSE;
  g_mutex_lock(&s->lock);
  s->eos_seen = FALSE;
  s->cancel = FALSE;
  g_mutex_unlock(&s->lock);
  s->poll = gst_poll_new(TRUE);
  if (!s->poll) {
    GST_ELEMENT_ERROR(s, RESOURCE, OPEN_WRITE, (NULL), ("jnrfdsink: gst_poll_new failed"));
    return FALSE;
  }
  gst_poll_fd_init(&s->pfd);
  s->pfd.fd = s->fd;
  gst_poll_add_fd(s->poll, &s->pfd);
  gst_poll_fd_ctl_write(s->poll, &s->pfd, TRUE);
  return TRUE;
}

static gboolean jfs_stop(GstBaseSink *bs) {
  JnrFdSink *s = (JnrFdSink *)bs;
  fallback_stop(s);
  if (s->poll) {
    gst_poll_free(s->poll);
    s->poll = NULL;
  }
  return TRUE;
}

static gboolean jfs_unlock(GstBaseSink *bs) {
  JnrFdSink *s = (JnrFdSink *)bs;
  if (s->poll)
    gst_poll_set_flushing(s->poll, TRUE);
  return TRUE;
}

static gboolean jfs_unlock_stop(GstBaseSink *bs) {
  JnrFdSink *s = (JnrFdSink *)bs;
  if (s->poll)
    gst_poll_set_flushing(s->poll, FALSE);
  return TRUE;
}

static void jfs_set_property(GObject *o, guint id, const GValue *v, GParamSpec *ps) {
  JnrFdSink *s = (JnrFdSink *)o;
  if (id == PROP_FD)
    s->fd = g_value_get_int(v);
  else if (id == PROP_CAPTURE_DATA)
    s->capture_data = g_value_get_boolean(v);
  else
    G_OBJECT_WARN_INVALID_PROPERTY_ID(o, id, ps);
}

static void jfs_get_property(GObject *o, guint id, GValue *v, GParamSpec *ps) {
  JnrFdSink *s = (JnrFdSink *)o;
  if (id == PROP_FD)
    g_value_set_int(v, s->fd);
  else if (id == PROP_CAPTURE_DATA)
    g_value_set_boolean(v, s->capture_data);
  else
    G_OBJECT_WARN_INVALID_PROPERTY_ID(o, id, ps);
}

static void jfs_finalize(GObject *o) {
  JnrFdSink *s = (JnrFdSink *)o;
  fallback_stop(s);
  if (s->poll)
    gst_poll_free(s->poll);
  g_mutex_clear(&s->lock);
  g_cond_clear(&s->cond);
  G_OBJECT_CLASS(jnr_fd_sink_parent_class)->finalize(o);
}

static void jnr_fd_sink_class_init(JnrFdSinkClass *k) {
  GObjectClass *oc = G_OBJECT_CLASS(k);
  GstElementClass *ec = GST_ELEMENT_CLASS(k);
  GstBaseSinkClass *bc = GST_BASE_SINK_CLASS(k);
  oc->set_property = jfs_set_property;
  oc->get_property = jfs_get_property;
  oc->finalize = jfs_finalize;
  g_object_class_install_property(oc, PROP_FD, g_param_spec_int("fd", "fd", "An open file descriptor to write to", 0, G_MAXINT, 1,
                                                                G_PARAM_READWRITE | G_PARAM_STATIC_STRINGS | GST_PARAM_MUTABLE_READY));
  g_object_class_install_property(oc, PROP_CAPTURE_DATA, g_param_spec_boolean("capture-data", "capture-data",
                                                                              "Write the capture data of each frame after it", FALSE,
                                                                              G_PARAM_READWRITE | G_PARAM_STATIC_STRINGS | GST_PARAM_MUTABLE_READY));
  gst_element_class_add_static_pad_template(ec, &sink_tmpl);
  gst_element_class_set_static_metadata(ec, "Filedescriptor sink (EOS when the reader is gone)", "Sink/File",
                                        "Write data to a file descriptor; a closed reader (EPIPE) ends the stream with EOS",
                                        "Nano Reborn");
  bc->render = jfs_render;
  bc->event = jfs_event;
  bc->start = jfs_start;
  bc->stop = jfs_stop;
  bc->unlock = jfs_unlock;
  bc->unlock_stop = jfs_unlock_stop;
}

static void jnr_fd_sink_init(JnrFdSink *s) {
  s->fd = 1;
  s->poll = NULL;
  s->fallback = NULL;
  g_mutex_init(&s->lock);
  g_cond_init(&s->cond);
  gst_base_sink_set_sync(GST_BASE_SINK(s), TRUE);
}

static gboolean plugin_init(GstPlugin *p) {
  GST_DEBUG_CATEGORY_INIT(jnr_fd_sink_debug, "jnrfdsink", 0, "fd sink that ends with EOS when the reader is gone");
  return gst_element_register(p, "jnrfdsink", GST_RANK_NONE, jnr_fd_sink_get_type());
}

GST_PLUGIN_DEFINE(GST_VERSION_MAJOR, GST_VERSION_MINOR, jnrfdsink, "fd sink of the Argus island helper (EOS on EPIPE)", plugin_init,
                  VERSION, "MIT/X11", "Nano Reborn", "Nano Reborn")
