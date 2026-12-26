/* SPDX-License-Identifier: MIT
 * Nano Reborn: mock Wayland compositor for the WSI layer tests on the build computer (not part of the kit).
 *
 *   jnr-mockcomp --socket NAME --ppm OUT.ppm [--timeout S] [--no-dmabuf] [--no-presentation] [--dmabuf-v4]
 *                [--modifier HEX]
 *
 * Globals: wl_compositor 4, wl_shm (ARGB8888/XRGB8888 only, so RGBA swapchains exercise the layer's swizzle),
 * xdg_wm_base 1, zwp_linux_dmabuf_v1 3 (ARGB/XRGB/ABGR/XBGR with DRM_FORMAT_MOD_LINEAR only; a dma-buf buffer is
 * accepted when its fd can be mapped for offset + stride * height bytes), wp_presentation 1.
 * --dmabuf-v4 advertises version 4 and answers get_default/surface_feedback with a format table (main device 226:0,
 * one tranche) instead of modifier events, the way mutter does. --modifier advertises that modifier instead of LINEAR
 * (for example NVIDIA block-linear 0x0300000000606015), so the layer has to leave linear.
 * Every commit reads the attached buffer through the CPU, the way a compositor's import would see it, compares it
 * with the jnr-vkclear four-quadrant pattern, releases the buffer and sends frame-done and presented events.
 * Exits when the first client that committed disconnects; prints one MOCKCOMP line and writes the last frame.
 */
#define _GNU_SOURCE
#include <wayland-server.h>
#include "xdg-shell-server-protocol.h"
#include "linux-dmabuf-v1-server-protocol.h"
#include <sys/mman.h>
#include <sys/sysmacros.h>
#include <unistd.h>
#include "presentation-time-server-protocol.h"
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <time.h>
#include <unistd.h>

#define FOURCC(a, b, c, d) ((uint32_t)(a) | ((uint32_t)(b) << 8) | ((uint32_t)(c) << 16) | ((uint32_t)(d) << 24))
static const uint32_t DMABUF_FORMATS[] = { FOURCC('A', 'R', '2', '4'), FOURCC('X', 'R', '2', '4'),
					   FOURCC('A', 'B', '2', '4'), FOURCC('X', 'B', '2', '4') };
static const uint8_t Q[4][3] = { { 255, 0, 0 }, { 0, 255, 0 }, { 0, 0, 255 }, { 0x20, 0x40, 0x80 } };

static struct wl_display *D;
static struct {
	int commits, shm_commits, dmabuf_commits, matched, presented_sent, releases_sent, frames_done;
	uint32_t last_fourcc, last_w, last_h, last_stride;
	long last_mismatch;
	uint8_t *last;
	int done;
	int dmabuf_created, dmabuf_failed;
} S = { .last_mismatch = -1 };
static const char *ppm_path;

struct dmabuf_buf { int fd; uint32_t offset, stride, w, h, fourcc; uint64_t modifier; };
struct params { int fd; uint32_t offset, stride; uint64_t modifier; int used; };
struct surface {
	struct wl_resource *res, *pending, *current;
	struct wl_list frames;   /* wl_callback resources (link via user data list) */
	struct wl_list feedback; /* wp_presentation_feedback resources */
	int committed;
};

static const struct wl_buffer_interface dmabuf_buffer_impl;

static void resource_destroy(struct wl_client *c, struct wl_resource *r) { (void)c; wl_resource_destroy(r); }

/* ---- pixel check ---- */
static void check_pixels(const uint8_t *px, uint32_t w, uint32_t h, uint32_t stride, uint32_t fourcc)
{
	int rgba = fourcc == FOURCC('A', 'B', '2', '4') || fourcc == FOURCC('X', 'B', '2', '4');
	long bad = 0;
	free(S.last);
	S.last = malloc((size_t)w * h * 3);
	for (uint32_t y = 0; y < h; y++)
		for (uint32_t x = 0; x < w; x++) {
			const uint8_t *p = px + (size_t)y * stride + 4 * x;
			uint8_t r = rgba ? p[0] : p[2], g = p[1], b = rgba ? p[2] : p[0];
			const uint8_t *e = Q[(y >= h / 2) * 2 + (x >= w / 2)];
			if (r != e[0] || g != e[1] || b != e[2])
				bad++;
			uint8_t *o = S.last + ((size_t)y * w + x) * 3;
			o[0] = r, o[1] = g, o[2] = b;
		}
	S.last_mismatch = bad;
	S.last_w = w, S.last_h = h, S.last_stride = stride, S.last_fourcc = fourcc;
	if (!bad)
		S.matched++;
}

/* ---- wl_surface ---- */
static void surf_attach(struct wl_client *c, struct wl_resource *r, struct wl_resource *buffer, int32_t x, int32_t y)
{
	(void)c; (void)x; (void)y;
	struct surface *s = wl_resource_get_user_data(r);
	s->pending = buffer;
}
static void surf_damage(struct wl_client *c, struct wl_resource *r, int32_t x, int32_t y, int32_t w, int32_t h)
{ (void)c; (void)r; (void)x; (void)y; (void)w; (void)h; }
static void cb_unlink(struct wl_resource *r) { wl_list_remove(wl_resource_get_link(r)); }
static void surf_frame(struct wl_client *c, struct wl_resource *r, uint32_t id)
{
	struct surface *s = wl_resource_get_user_data(r);
	struct wl_resource *cb = wl_resource_create(c, &wl_callback_interface, 1, id);
	wl_resource_set_implementation(cb, NULL, NULL, cb_unlink);
	wl_list_insert(s->frames.prev, wl_resource_get_link(cb));
}
static void surf_region(struct wl_client *c, struct wl_resource *r, struct wl_resource *g) { (void)c; (void)r; (void)g; }
static void surf_commit(struct wl_client *c, struct wl_resource *r)
{
	(void)c;
	struct surface *s = wl_resource_get_user_data(r);
	struct wl_resource *b = s->pending;
	s->pending = NULL;
	if (b) {
		struct wl_shm_buffer *shm = wl_shm_buffer_get(b);
		if (shm) {
			wl_shm_buffer_begin_access(shm);
			uint32_t f = wl_shm_buffer_get_format(shm);
			uint32_t fourcc = f == WL_SHM_FORMAT_ARGB8888 ? FOURCC('A', 'R', '2', '4') :
					  f == WL_SHM_FORMAT_XRGB8888 ? FOURCC('X', 'R', '2', '4') : f;
			check_pixels(wl_shm_buffer_get_data(shm), (uint32_t)wl_shm_buffer_get_width(shm),
				     (uint32_t)wl_shm_buffer_get_height(shm), (uint32_t)wl_shm_buffer_get_stride(shm), fourcc);
			wl_shm_buffer_end_access(shm);
			S.shm_commits++;
		} else if (wl_resource_instance_of(b, &wl_buffer_interface, &dmabuf_buffer_impl)) {
			struct dmabuf_buf *d = wl_resource_get_user_data(b);
			size_t len = (size_t)d->offset + (size_t)d->stride * d->h;
			uint8_t *m = mmap(NULL, len, PROT_READ, MAP_SHARED, d->fd, 0);
			if (m != MAP_FAILED) {
				check_pixels(m + d->offset, d->w, d->h, d->stride, d->fourcc);
				munmap(m, len);
			}
			S.dmabuf_commits++;
		}
		/* the content was consumed (copied): release at once */
		wl_buffer_send_release(b);
		S.releases_sent++;
		s->committed = 1;
		S.commits++;
	}
	struct timespec t;
	clock_gettime(CLOCK_MONOTONIC, &t);
	struct wl_resource *cb, *tmp;
	wl_resource_for_each_safe(cb, tmp, &s->frames) {
		wl_callback_send_done(cb, (uint32_t)(t.tv_sec * 1000 + t.tv_nsec / 1000000));
		wl_resource_destroy(cb);
		S.frames_done++;
	}
	wl_resource_for_each_safe(cb, tmp, &s->feedback) {
		uint64_t sec = (uint64_t)t.tv_sec;
		wp_presentation_feedback_send_presented(cb, (uint32_t)(sec >> 32), (uint32_t)sec, (uint32_t)t.tv_nsec, 16666666,
							0, (uint32_t)S.commits, WP_PRESENTATION_FEEDBACK_KIND_VSYNC);
		wl_resource_destroy(cb);
		S.presented_sent++;
	}
}
static void surf_int(struct wl_client *c, struct wl_resource *r, int32_t v) { (void)c; (void)r; (void)v; }
static const struct wl_surface_interface surf_impl = { resource_destroy, surf_attach, surf_damage, surf_frame,
						       surf_region, surf_region, surf_commit, surf_int, surf_int, surf_damage };
static void surf_free(struct wl_resource *r)
{
	struct surface *s = wl_resource_get_user_data(r);
	struct wl_resource *x, *t;
	wl_resource_for_each_safe(x, t, &s->frames) wl_resource_destroy(x);
	wl_resource_for_each_safe(x, t, &s->feedback) wl_resource_destroy(x);
	free(s);
}

static void region_op(struct wl_client *c, struct wl_resource *r, int32_t x, int32_t y, int32_t w, int32_t h)
{ (void)c; (void)r; (void)x; (void)y; (void)w; (void)h; }
static const struct wl_region_interface region_impl = { resource_destroy, region_op, region_op };

static void comp_create_surface(struct wl_client *c, struct wl_resource *r, uint32_t id)
{
	struct surface *s = calloc(1, sizeof *s);
	wl_list_init(&s->frames);
	wl_list_init(&s->feedback);
	s->res = wl_resource_create(c, &wl_surface_interface, wl_resource_get_version(r), id);
	wl_resource_set_implementation(s->res, &surf_impl, s, surf_free);
}
static void comp_create_region(struct wl_client *c, struct wl_resource *r, uint32_t id)
{
	struct wl_resource *g = wl_resource_create(c, &wl_region_interface, wl_resource_get_version(r), id);
	wl_resource_set_implementation(g, &region_impl, NULL, NULL);
}
static const struct wl_compositor_interface comp_impl = { comp_create_surface, comp_create_region };
static void comp_bind(struct wl_client *c, void *data, uint32_t v, uint32_t id)
{
	(void)data;
	struct wl_resource *r = wl_resource_create(c, &wl_compositor_interface, v, id);
	wl_resource_set_implementation(r, &comp_impl, NULL, NULL);
}

/* ---- xdg-shell (just enough for one toplevel) ---- */
static uint32_t serial = 1;
static void top_noop(struct wl_client *c, struct wl_resource *r) { (void)c; (void)r; }
static void top_parent(struct wl_client *c, struct wl_resource *r, struct wl_resource *p) { (void)c; (void)r; (void)p; }
static void top_str(struct wl_client *c, struct wl_resource *r, const char *s) { (void)c; (void)r; (void)s; }
static void top_menu(struct wl_client *c, struct wl_resource *r, struct wl_resource *s, uint32_t se, int32_t x, int32_t y)
{ (void)c; (void)r; (void)s; (void)se; (void)x; (void)y; }
static void top_move(struct wl_client *c, struct wl_resource *r, struct wl_resource *s, uint32_t se) { (void)c; (void)r; (void)s; (void)se; }
static void top_resize(struct wl_client *c, struct wl_resource *r, struct wl_resource *s, uint32_t se, uint32_t e)
{ (void)c; (void)r; (void)s; (void)se; (void)e; }
static void top_size(struct wl_client *c, struct wl_resource *r, int32_t w, int32_t h) { (void)c; (void)r; (void)w; (void)h; }
static void top_fs(struct wl_client *c, struct wl_resource *r, struct wl_resource *o) { (void)c; (void)r; (void)o; }
static const struct xdg_toplevel_interface top_impl = { resource_destroy, top_parent, top_str, top_str, top_menu,
							top_move, top_resize, top_size, top_size, top_noop, top_noop,
							top_fs, top_noop, top_noop };
static void xs_get_toplevel(struct wl_client *c, struct wl_resource *r, uint32_t id)
{
	struct wl_resource *t = wl_resource_create(c, &xdg_toplevel_interface, wl_resource_get_version(r), id);
	wl_resource_set_implementation(t, &top_impl, NULL, NULL);
	struct wl_array states;
	wl_array_init(&states);
	xdg_toplevel_send_configure(t, 0, 0, &states);
	wl_array_release(&states);
	xdg_surface_send_configure(r, serial++);
}
static void xs_popup(struct wl_client *c, struct wl_resource *r, uint32_t id, struct wl_resource *p, struct wl_resource *q)
{ (void)c; (void)r; (void)id; (void)p; (void)q; }
static void xs_geom(struct wl_client *c, struct wl_resource *r, int32_t x, int32_t y, int32_t w, int32_t h)
{ (void)c; (void)r; (void)x; (void)y; (void)w; (void)h; }
static void xs_ack(struct wl_client *c, struct wl_resource *r, uint32_t s) { (void)c; (void)r; (void)s; }
static const struct xdg_surface_interface xs_impl = { resource_destroy, xs_get_toplevel, xs_popup, xs_geom, xs_ack };
static void wm_positioner(struct wl_client *c, struct wl_resource *r, uint32_t id) { (void)c; (void)r; (void)id; }
static void wm_get_xs(struct wl_client *c, struct wl_resource *r, uint32_t id, struct wl_resource *surf)
{
	(void)surf;
	struct wl_resource *x = wl_resource_create(c, &xdg_surface_interface, wl_resource_get_version(r), id);
	wl_resource_set_implementation(x, &xs_impl, NULL, NULL);
}
static void wm_pong(struct wl_client *c, struct wl_resource *r, uint32_t s) { (void)c; (void)r; (void)s; }
static const struct xdg_wm_base_interface wm_impl = { resource_destroy, wm_positioner, wm_get_xs, wm_pong };
static void wm_bind(struct wl_client *c, void *data, uint32_t v, uint32_t id)
{
	(void)data;
	struct wl_resource *r = wl_resource_create(c, &xdg_wm_base_interface, v, id);
	wl_resource_set_implementation(r, &wm_impl, NULL, NULL);
}

/* ---- linux-dmabuf v3/v4 ---- */
static uint64_t ADV_MOD = 0;
static int DMABUF_V = 3;
static int feedbacks_sent;
static void dbuf_free(struct wl_resource *r)
{
	struct dmabuf_buf *d = wl_resource_get_user_data(r);
	close(d->fd);
	free(d);
}
static const struct wl_buffer_interface dmabuf_buffer_impl = { resource_destroy };

static void params_add(struct wl_client *c, struct wl_resource *r, int32_t fd, uint32_t plane, uint32_t offset,
		       uint32_t stride, uint32_t hi, uint32_t lo)
{
	(void)c;
	struct params *p = wl_resource_get_user_data(r);
	if (plane != 0 || p->fd >= 0) {
		close(fd);
		wl_resource_post_error(r, ZWP_LINUX_BUFFER_PARAMS_V1_ERROR_PLANE_IDX, "only one plane");
		return;
	}
	p->fd = fd, p->offset = offset, p->stride = stride, p->modifier = ((uint64_t)hi << 32) | lo;
}
static struct wl_resource *params_make(struct wl_client *c, struct wl_resource *r, uint32_t id, int32_t w, int32_t h,
				       uint32_t format)
{
	struct params *p = wl_resource_get_user_data(r);
	int ok = p->fd >= 0 && p->modifier == ADV_MOD && w > 0 && h > 0 && p->stride >= (uint32_t)w * 4;
	int known = 0;
	for (unsigned i = 0; i < 4; i++)
		known |= DMABUF_FORMATS[i] == format;
	ok = ok && known;
	if (ok) {
		size_t len = (size_t)p->offset + (size_t)p->stride * (uint32_t)h;
		void *m = mmap(NULL, len, PROT_READ, MAP_SHARED, p->fd, 0);
		ok = m != MAP_FAILED;
		if (ok)
			munmap(m, len);
	}
	if (!ok) {
		S.dmabuf_failed++;
		return NULL;
	}
	struct dmabuf_buf *d = calloc(1, sizeof *d);
	*d = (struct dmabuf_buf){ p->fd, p->offset, p->stride, (uint32_t)w, (uint32_t)h, format, p->modifier };
	p->fd = -1;
	struct wl_resource *b = wl_resource_create(c, &wl_buffer_interface, 1, id);
	wl_resource_set_implementation(b, &dmabuf_buffer_impl, d, dbuf_free);
	S.dmabuf_created++;
	return b;
}
static void params_create(struct wl_client *c, struct wl_resource *r, int32_t w, int32_t h, uint32_t f, uint32_t flags)
{
	(void)flags;
	struct wl_resource *b = params_make(c, r, 0, w, h, f);
	if (b)
		zwp_linux_buffer_params_v1_send_created(r, b);
	else
		zwp_linux_buffer_params_v1_send_failed(r);
}
static void params_create_immed(struct wl_client *c, struct wl_resource *r, uint32_t id, int32_t w, int32_t h, uint32_t f,
				uint32_t flags)
{
	(void)flags;
	if (!params_make(c, r, id, w, h, f))
		wl_resource_post_error(r, ZWP_LINUX_BUFFER_PARAMS_V1_ERROR_INVALID_WL_BUFFER, "import failed");
}
static const struct zwp_linux_buffer_params_v1_interface params_impl = { resource_destroy, params_add, params_create,
									  params_create_immed };
static void params_free(struct wl_resource *r)
{
	struct params *p = wl_resource_get_user_data(r);
	if (p->fd >= 0)
		close(p->fd);
	free(p);
}
static void dmabuf_create_params(struct wl_client *c, struct wl_resource *r, uint32_t id)
{
	struct params *p = calloc(1, sizeof *p);
	p->fd = -1;
	struct wl_resource *pr = wl_resource_create(c, &zwp_linux_buffer_params_v1_interface, wl_resource_get_version(r), id);
	wl_resource_set_implementation(pr, &params_impl, p, params_free);
}
static const struct zwp_linux_dmabuf_feedback_v1_interface feedback_impl = { resource_destroy };
static void send_feedback(struct wl_client *c, struct wl_resource *r, uint32_t id)
{
	struct wl_resource *f = wl_resource_create(c, &zwp_linux_dmabuf_feedback_v1_interface, wl_resource_get_version(r), id);
	wl_resource_set_implementation(f, &feedback_impl, NULL, NULL);
	struct { uint32_t format, pad; uint64_t modifier; } table[4];
	for (unsigned i = 0; i < 4; i++)
		table[i].format = DMABUF_FORMATS[i], table[i].pad = 0, table[i].modifier = ADV_MOD;
	int fd = memfd_create("jnr-mock-format-table", MFD_CLOEXEC);
	if (fd < 0 || write(fd, table, sizeof table) != (ssize_t)sizeof table) {
		if (fd >= 0)
			close(fd);
		return;
	}
	zwp_linux_dmabuf_feedback_v1_send_format_table(f, fd, sizeof table);
	close(fd);
	dev_t dev = makedev(226, 0);
	struct wl_array a;
	wl_array_init(&a);
	memcpy(wl_array_add(&a, sizeof dev), &dev, sizeof dev);
	zwp_linux_dmabuf_feedback_v1_send_main_device(f, &a);
	zwp_linux_dmabuf_feedback_v1_send_tranche_target_device(f, &a);
	wl_array_release(&a);
	wl_array_init(&a);
	for (uint16_t i = 0; i < 4; i++)
		memcpy(wl_array_add(&a, sizeof i), &i, sizeof i);
	zwp_linux_dmabuf_feedback_v1_send_tranche_formats(f, &a);
	wl_array_release(&a);
	zwp_linux_dmabuf_feedback_v1_send_tranche_flags(f, 0);
	zwp_linux_dmabuf_feedback_v1_send_tranche_done(f);
	zwp_linux_dmabuf_feedback_v1_send_done(f);
	feedbacks_sent++;
}
static void dmabuf_feedback(struct wl_client *c, struct wl_resource *r, uint32_t id) { send_feedback(c, r, id); }
static void dmabuf_sfeedback(struct wl_client *c, struct wl_resource *r, uint32_t id, struct wl_resource *s)
{
	(void)s;
	send_feedback(c, r, id);
}
static const struct zwp_linux_dmabuf_v1_interface dmabuf_impl = { resource_destroy, dmabuf_create_params,
								   dmabuf_feedback, dmabuf_sfeedback };
static void dmabuf_bind(struct wl_client *c, void *data, uint32_t v, uint32_t id)
{
	(void)data;
	struct wl_resource *r = wl_resource_create(c, &zwp_linux_dmabuf_v1_interface, v, id);
	wl_resource_set_implementation(r, &dmabuf_impl, NULL, NULL);
	for (unsigned i = 0; i < 4; i++) {
		zwp_linux_dmabuf_v1_send_format(r, DMABUF_FORMATS[i]);
		if (v == 3)
			zwp_linux_dmabuf_v1_send_modifier(r, DMABUF_FORMATS[i], (uint32_t)(ADV_MOD >> 32), (uint32_t)ADV_MOD);
	}
}

/* ---- presentation-time ---- */
static void fb_unlink(struct wl_resource *r) { wl_list_remove(wl_resource_get_link(r)); }
static void pres_feedback(struct wl_client *c, struct wl_resource *r, struct wl_resource *surf, uint32_t id)
{
	struct surface *s = wl_resource_get_user_data(surf);
	struct wl_resource *f = wl_resource_create(c, &wp_presentation_feedback_interface, 1, id);
	wl_resource_set_implementation(f, NULL, NULL, fb_unlink);
	wl_list_insert(s->feedback.prev, wl_resource_get_link(f));
	(void)r;
}
static const struct wp_presentation_interface pres_impl = { resource_destroy, pres_feedback };
static void pres_bind(struct wl_client *c, void *data, uint32_t v, uint32_t id)
{
	(void)data;
	struct wl_resource *r = wl_resource_create(c, &wp_presentation_interface, v, id);
	wl_resource_set_implementation(r, &pres_impl, NULL, NULL);
	wp_presentation_send_clock_id(r, CLOCK_MONOTONIC);
}

/* ---- clients ---- */
static void client_gone(struct wl_listener *l, void *data)
{
	(void)data;
	free(l);
	if (S.commits > 0) {
		S.done = 1;
		wl_display_terminate(D);
	}
}
static void client_created(struct wl_listener *l, void *data)
{
	(void)l;
	struct wl_listener *d = calloc(1, sizeof *d);
	d->notify = client_gone;
	wl_client_add_destroy_listener(data, d);
}
static struct wl_listener created_listener = { .notify = client_created };

static void on_alarm(int sig) { (void)sig; wl_display_terminate(D); }

int main(int argc, char **argv)
{
	const char *sock = NULL;
	int timeout = 60, dmabuf = 1, pres = 1;
	for (int i = 1; i < argc; i++) {
		if (!strcmp(argv[i], "--socket") && i + 1 < argc) sock = argv[++i];
		else if (!strcmp(argv[i], "--ppm") && i + 1 < argc) ppm_path = argv[++i];
		else if (!strcmp(argv[i], "--timeout") && i + 1 < argc) timeout = atoi(argv[++i]);
		else if (!strcmp(argv[i], "--no-dmabuf")) dmabuf = 0;
		else if (!strcmp(argv[i], "--no-presentation")) pres = 0;
		else if (!strcmp(argv[i], "--dmabuf-v4")) DMABUF_V = 4;
		else if (!strcmp(argv[i], "--modifier") && i + 1 < argc) ADV_MOD = strtoull(argv[++i], NULL, 0);
	}
	D = wl_display_create();
	if (!sock || wl_display_add_socket(D, sock)) {
		fprintf(stderr, "mockcomp: cannot add socket\n");
		return 2;
	}
	wl_display_init_shm(D);
	wl_global_create(D, &wl_compositor_interface, 4, NULL, comp_bind);
	wl_global_create(D, &xdg_wm_base_interface, 1, NULL, wm_bind);
	if (dmabuf)
		wl_global_create(D, &zwp_linux_dmabuf_v1_interface, DMABUF_V, NULL, dmabuf_bind);
	if (pres)
		wl_global_create(D, &wp_presentation_interface, 1, NULL, pres_bind);
	wl_display_add_client_created_listener(D, &created_listener);
	signal(SIGALRM, on_alarm);
	alarm((unsigned)timeout);
	printf("MOCKCOMP ready socket=%s\n", sock);
	fflush(stdout);
	wl_display_run(D);
	if (ppm_path && S.last) {
		FILE *f = fopen(ppm_path, "wb");
		fprintf(f, "P6\n%u %u\n255\n", S.last_w, S.last_h);
		fwrite(S.last, 1, (size_t)S.last_w * S.last_h * 3, f);
		fclose(f);
	}
	printf("MOCKCOMP commits=%d shm_commits=%d dmabuf_commits=%d dmabuf_created=%d dmabuf_failed=%d matched=%d "
	       "last_mismatch=%ld last_fourcc=0x%08x size=%ux%u stride=%u frames_done=%d presented_sent=%d releases_sent=%d "
	       "dmabuf_version=%d feedbacks_sent=%d advertised_modifier=0x%llx ended=%s\n",
	       S.commits, S.shm_commits, S.dmabuf_commits, S.dmabuf_created, S.dmabuf_failed, S.matched, S.last_mismatch,
	       S.last_fourcc, S.last_w, S.last_h, S.last_stride, S.frames_done, S.presented_sent, S.releases_sent,
	       dmabuf ? DMABUF_V : 0, feedbacks_sent, (unsigned long long)ADV_MOD, S.done ? "client_disconnect" : "timeout");
	wl_display_destroy(D);
	return 0;
}
