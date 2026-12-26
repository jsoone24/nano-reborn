/* SPDX-License-Identifier: MIT
 * Nano Reborn: VK_LAYER_JNR_wsi -- Vulkan window-system integration for the R36 NVIDIA ICD on T210.
 *
 * The R36 ICD (540.4.0) renders and computes on the Nano's GM20B, but does not present there: on Wayland, Xcb and
 * VK_KHR_display, vkGetPhysicalDeviceSurfaceFormatsKHR returned VK_ERROR_INITIALIZATION_FAILED (observed).  This implicit
 * layer takes over VK_KHR_surface, VK_KHR_wayland_surface, VK_KHR_xcb_surface, VK_KHR_xlib_surface and
 * VK_KHR_swapchain and never calls the ICD's own WSI.  Swapchain images are ordinary ICD images; a present copies
 * the image on the GPU and hands the result to the window system:
 *
 *   direct  (Wayland, first)    the swapchain images themselves are exported dma-buf images with a DRM format
 *                               modifier common to the ICD and the compositor (no copy).
 *   linear  (Wayland, second)   GPU copy into an exportable dma-buf VkBuffer (pitch-linear, DRM_FORMAT_MOD_LINEAR),
 *                               sent through zwp_linux_dmabuf_v1.  The compositor imports a buffer whose layout is
 *                               known exactly, and the layer can read back the very bytes it reads (dump).
 *   shm     (Wayland, last)     GPU copy into host-visible memory, CPU copy into a wl_shm buffer.
 *   xcb     (X11/Xwayland)      GPU copy into host-visible memory, xcb_put_image.
 *
 * Synchronisation: the present waits for the application's semaphores on the GPU and for the copy on the CPU
 * (fence) before wl_surface.commit, so neither implicit nor explicit compositor sync is needed.  An image is
 * returned by vkAcquireNextImageKHR only after the compositor released its buffer.
 *
 * Environment: JNR_VKWSI_DISABLE=1 (manifest disable_environment), JNR_VKWSI_MODE=auto|linear|direct|shm,
 * JNR_VKWSI_LOG=1, JNR_VKWSI_STATS=<file>, JNR_VKWSI_DUMP=<file.ppm, "%d" = frame> with JNR_VKWSI_DUMP_FRAME=<n[,n..]>
 * (default 30), /etc/jnr-vkwsi.conf "mode=<m>" (used when JNR_VKWSI_MODE is unset),
 * JNR_VKWSI_DUMP_VIA=vkmap (linear mode: read the dump through vkMapMemory instead of mmap of the dma-buf),
 * JNR_VKWSI_FORCE=1 (take over on any ICD, for tests on a PC), JNR_VKWSI_TEST_HANDLE=opaque with JNR_VKWSI_TEST_OFFSET=<n>
 * (tests on a PC only: export OPAQUE_FD memory in linear mode, for ICDs without dma-buf export, whose fd shows the data
 * at byte offset n; lavapipe: 4096).
 */
#define _GNU_SOURCE
#define VK_USE_PLATFORM_WAYLAND_KHR
#define VK_USE_PLATFORM_XCB_KHR
#define VK_USE_PLATFORM_XLIB_KHR
#include <vulkan/vulkan.h>
#include <vulkan/vk_layer.h>
#include <wayland-client.h>
#include <xcb/xcb.h>
#include "linux-dmabuf-v1-client-protocol.h"
#include "presentation-time-client-protocol.h"
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <inttypes.h>
#include <poll.h>
#include <pthread.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <sys/sysmacros.h>
#include <sys/types.h>
#include <time.h>
#include <unistd.h>

#define EXPORT __attribute__((visibility("default")))
#define LAYER_NAME "VK_LAYER_JNR_wsi"
#define ARRAY_LEN(a) (sizeof(a) / sizeof((a)[0]))
#define FOURCC(a, b, c, d) ((uint32_t)(a) | ((uint32_t)(b) << 8) | ((uint32_t)(c) << 16) | ((uint32_t)(d) << 24))
#define DRM_XRGB8888 FOURCC('X', 'R', '2', '4')
#define DRM_ARGB8888 FOURCC('A', 'R', '2', '4')
#define DRM_XBGR8888 FOURCC('X', 'B', '2', '4')
#define DRM_ABGR8888 FOURCC('A', 'B', '2', '4')
#define MOD_LINEAR 0ull
#define MOD_INVALID 0x00ffffffffffffffull
#define LINEAR_PITCH_ALIGN 256u

struct dma_buf_sync_ { uint64_t flags; };
#define DMA_BUF_SYNC_READ_ (1 << 0)
#define DMA_BUF_SYNC_START_ (0 << 2)
#define DMA_BUF_SYNC_END_ (1 << 2)
#define DMA_BUF_IOCTL_SYNC_ _IOW('b', 0, struct dma_buf_sync_)

/* ------------------------------------------------------------------ logging and statistics */
static int g_log = -1;
static pthread_mutex_t g_lock = PTHREAD_MUTEX_INITIALIZER;

static void logf_(const char *fmt, ...)
{
	if (g_log < 0) {
		const char *e = getenv("JNR_VKWSI_LOG");
		g_log = e && *e && strcmp(e, "0");
	}
	if (!g_log)
		return;
	va_list ap;
	va_start(ap, fmt);
	fprintf(stderr, "jnr-vkwsi: ");
	vfprintf(stderr, fmt, ap);
	fputc('\n', stderr);
	va_end(ap);
}

static struct {
	uint64_t swapchains, presents, commits, fb_presented, fb_discarded, releases, frame_cb_timeouts, put_images;
	uint64_t acquire_import, acquire_submit, mode_fallbacks, errors;
	char mode[16], platform[16], last_error[160], dump_method[40], fallback_reason[160];
	char dmabuf_feedback[1100];
	uint32_t dmabuf_version;
	uint64_t t_fence_us, t_cpu_us, t_cpu_max_us, t_present_us, timed;
	uint32_t fourcc, stride, width, height, images;
	VkFormat format;
	uint64_t modifier;
	int dumped, dump_frame, dump_frames[4], ndump_frames, dump_parsed;
	char device[VK_MAX_PHYSICAL_DEVICE_NAME_SIZE];
	uint32_t vendor;
} st = { .dump_frame = -1 };

static void stats_write(void)
{
	const char *p = getenv("JNR_VKWSI_STATS");
	if (!p || !*p)
		return;
	char tmp[4096];
	snprintf(tmp, sizeof tmp, "%s.tmp%d", p, (int)getpid());
	FILE *f = fopen(tmp, "w");
	if (!f)
		return;
	fprintf(f, "layer=" LAYER_NAME "\npid=%d\ndevice=%s\nvendor=0x%04x\nplatform=%s\nmode=%s\nformat=%d\n"
		   "fourcc=0x%08x\nmodifier=0x%016" PRIx64 "\nstride=%u\nwidth=%u\nheight=%u\nimages=%u\n"
		   "swapchains=%" PRIu64 "\npresents=%" PRIu64 "\ncommits=%" PRIu64 "\nput_images=%" PRIu64 "\n"
		   "feedback_presented=%" PRIu64 "\nfeedback_discarded=%" PRIu64 "\nreleases=%" PRIu64 "\n"
		   "frame_cb_timeouts=%" PRIu64 "\nacquire_import=%" PRIu64 "\nacquire_submit=%" PRIu64 "\n"
		   "mode_fallbacks=%" PRIu64 "\nfallback_reason=%s\nerrors=%" PRIu64 "\nlast_error=%s\ndumped=%d\ndump_frame=%d\n"
		   "dump_method=%s\ndmabuf_version=%u\ndmabuf_feedback=%s\nfence_wait_us_avg=%" PRIu64 "\n"
		   "cpu_copy_us_avg=%" PRIu64 "\ncpu_copy_us_max=%" PRIu64 "\npresent_us_avg=%" PRIu64 "\n",
		(int)getpid(), st.device, st.vendor, st.platform, st.mode, (int)st.format, st.fourcc, st.modifier, st.stride,
		st.width, st.height, st.images, st.swapchains, st.presents, st.commits, st.put_images, st.fb_presented,
		st.fb_discarded, st.releases, st.frame_cb_timeouts, st.acquire_import, st.acquire_submit, st.mode_fallbacks,
		st.fallback_reason, st.errors, st.last_error, st.dumped, st.dump_frame, st.dump_method, st.dmabuf_version,
		st.dmabuf_feedback, st.timed ? st.t_fence_us / st.timed : 0, st.timed ? st.t_cpu_us / st.timed : 0,
		st.t_cpu_max_us, st.timed ? st.t_present_us / st.timed : 0);
	fclose(f);
	rename(tmp, p);
}

static void set_error(const char *fmt, ...)
{
	va_list ap;
	va_start(ap, fmt);
	vsnprintf(st.last_error, sizeof st.last_error, fmt, ap);
	va_end(ap);
	for (char *c = st.last_error; *c; c++)
		if (*c == '\n' || *c == ' ')
			*c = '_';
	st.errors++;
	logf_("error: %s", st.last_error);
}

/* ------------------------------------------------------------------ dispatch bookkeeping */
static void *key_of(const void *dispatchable) { return *(void **)dispatchable; }

struct inst {
	struct inst *next;
	void *key;
	VkInstance instance;
	int active;
	uint32_t api;
	PFN_vkGetInstanceProcAddr gipa;
	PFN_vkDestroyInstance DestroyInstance;
	PFN_vkEnumeratePhysicalDevices EnumeratePhysicalDevices;
	PFN_vkGetPhysicalDeviceProperties GetPhysicalDeviceProperties;
	PFN_vkGetPhysicalDeviceQueueFamilyProperties GetPhysicalDeviceQueueFamilyProperties;
	PFN_vkGetPhysicalDeviceMemoryProperties GetPhysicalDeviceMemoryProperties;
	PFN_vkGetPhysicalDeviceFormatProperties GetPhysicalDeviceFormatProperties;
	PFN_vkGetPhysicalDeviceFormatProperties2 GetPhysicalDeviceFormatProperties2;
	PFN_vkGetPhysicalDeviceImageFormatProperties2 GetPhysicalDeviceImageFormatProperties2;
	PFN_vkGetPhysicalDeviceExternalBufferProperties GetPhysicalDeviceExternalBufferProperties;
	PFN_vkGetPhysicalDeviceExternalSemaphoreProperties GetPhysicalDeviceExternalSemaphoreProperties;
	PFN_vkGetPhysicalDeviceExternalFenceProperties GetPhysicalDeviceExternalFenceProperties;
	PFN_vkEnumerateDeviceExtensionProperties EnumerateDeviceExtensionProperties;
	/* the ICD's own WSI, used only for surfaces this layer did not create */
	PFN_vkDestroySurfaceKHR DestroySurfaceKHR;
	PFN_vkGetPhysicalDeviceSurfaceSupportKHR GetPhysicalDeviceSurfaceSupportKHR;
	PFN_vkGetPhysicalDeviceSurfaceCapabilitiesKHR GetPhysicalDeviceSurfaceCapabilitiesKHR;
	PFN_vkGetPhysicalDeviceSurfaceFormatsKHR GetPhysicalDeviceSurfaceFormatsKHR;
	PFN_vkGetPhysicalDeviceSurfacePresentModesKHR GetPhysicalDeviceSurfacePresentModesKHR;
	PFN_vkGetPhysicalDeviceSurfaceCapabilities2KHR GetPhysicalDeviceSurfaceCapabilities2KHR;
	PFN_vkGetPhysicalDeviceSurfaceFormats2KHR GetPhysicalDeviceSurfaceFormats2KHR;
	PFN_vkGetPhysicalDevicePresentRectanglesKHR GetPhysicalDevicePresentRectanglesKHR;
};

struct qinfo { VkQueue q; uint32_t family; };

struct dev {
	struct dev *next;
	void *key;
	VkDevice device;
	VkPhysicalDevice pd;
	struct inst *in;
	int active;
	int has_dmabuf, has_modifier, has_sem_fd, has_fence_fd, sem_import_syncfd, fence_import_syncfd;
	VkPhysicalDeviceMemoryProperties memprops;
	uint32_t max_dim;
	struct qinfo queues[16];
	uint32_t nqueues;
	pthread_mutex_t qlock;
	PFN_vkGetDeviceProcAddr gdpa;
	PFN_vkSetDeviceLoaderData set_loader_data;
#define DEVFN(n) PFN_vk##n n;
#define DEV_FUNCS                                                                                                     \
	DEVFN(DestroyDevice) DEVFN(GetDeviceQueue) DEVFN(GetDeviceQueue2) DEVFN(CreateImage) DEVFN(DestroyImage)          \
	DEVFN(GetImageMemoryRequirements) DEVFN(AllocateMemory) DEVFN(FreeMemory) DEVFN(BindImageMemory)                 \
	DEVFN(CreateBuffer) DEVFN(DestroyBuffer) DEVFN(GetBufferMemoryRequirements) DEVFN(BindBufferMemory)              \
	DEVFN(MapMemory) DEVFN(UnmapMemory) DEVFN(InvalidateMappedMemoryRanges) DEVFN(CreateCommandPool)                  \
	DEVFN(DestroyCommandPool) DEVFN(AllocateCommandBuffers) DEVFN(FreeCommandBuffers) DEVFN(BeginCommandBuffer)       \
	DEVFN(EndCommandBuffer) DEVFN(ResetCommandBuffer) DEVFN(CmdPipelineBarrier) DEVFN(CmdCopyImageToBuffer)            \
	DEVFN(CreateFence) DEVFN(DestroyFence) DEVFN(WaitForFences) DEVFN(ResetFences) DEVFN(QueueSubmit)                 \
	DEVFN(GetImageSubresourceLayout) DEVFN(DeviceWaitIdle) DEVFN(GetMemoryFdKHR) DEVFN(ImportSemaphoreFdKHR)          \
	DEVFN(ImportFenceFdKHR) DEVFN(GetImageDrmFormatModifierPropertiesEXT) DEVFN(CreateSwapchainKHR)                   \
	DEVFN(DestroySwapchainKHR) DEVFN(GetSwapchainImagesKHR) DEVFN(AcquireNextImageKHR) DEVFN(AcquireNextImage2KHR)    \
	DEVFN(QueuePresentKHR)
	DEV_FUNCS
#undef DEVFN
};

static struct inst *g_insts;
static struct dev *g_devs;

static struct inst *inst_of(const void *dispatchable)
{
	pthread_mutex_lock(&g_lock);
	struct inst *i = g_insts;
	void *k = key_of(dispatchable);
	while (i && i->key != k)
		i = i->next;
	pthread_mutex_unlock(&g_lock);
	return i;
}

static struct dev *dev_of(const void *dispatchable)
{
	pthread_mutex_lock(&g_lock);
	struct dev *d = g_devs;
	void *k = key_of(dispatchable);
	while (d && d->key != k)
		d = d->next;
	pthread_mutex_unlock(&g_lock);
	return d;
}

/* ------------------------------------------------------------------ surfaces */
enum { PLAT_WAYLAND = 1, PLAT_XCB, PLAT_XLIB };
#define SURF_MAGIC 0x4a4e5257u /* "JNRW" */

struct fmtmod { uint32_t fourcc; uint64_t modifier; };

struct swapchain;
struct surf {
	uint32_t magic;
	struct surf *next;
	int platform;
	VkInstance instance;
	/* wayland */
	struct wl_display *dpy;
	struct wl_surface *wsurf;
	struct wl_event_queue *queue;
	struct wl_display *dpy_wrap;
	struct wl_surface *surf_wrap;
	struct wl_registry *registry;
	struct wl_shm *shm;
	struct zwp_linux_dmabuf_v1 *dmabuf;
	struct wp_presentation *presentation;
	uint32_t shm_formats; /* bit0 ARGB8888 bit1 XRGB8888 bit2 ABGR8888 bit3 XBGR8888 */
	struct fmtmod *mods;
	uint32_t nmods, capmods;
	uint32_t dmabuf_version;
	/* linux-dmabuf v4 feedback */
	struct zwp_linux_dmabuf_feedback_v1 *feedback;
	const uint8_t *fb_table;
	uint32_t fb_table_size;
	dev_t fb_main, fb_target;
	uint32_t fb_flags, fb_tranches, fb_tr_n, fb_tr_ours;
	int fb_done;
	char fb_tr_mods[512];
	char fb_summary[1024];
	int wl_ready;
	struct wl_list feedbacks; /* outstanding wp_presentation_feedback proxies */
	/* x11 */
	xcb_connection_t *xc;
	xcb_window_t xwin;
	struct swapchain *current;
};
static struct surf *g_surfs;
static pthread_mutex_t g_surf_lock = PTHREAD_MUTEX_INITIALIZER;

static struct surf *our_surface(VkSurfaceKHR h)
{
	if (h == VK_NULL_HANDLE)
		return NULL;
	pthread_mutex_lock(&g_surf_lock);
	struct surf *s = g_surfs;
	while (s && (VkSurfaceKHR)(uintptr_t)s != h)
		s = s->next;
	pthread_mutex_unlock(&g_surf_lock);
	return s && s->magic == SURF_MAGIC ? s : NULL;
}

static void dmabuf_format(void *data, struct zwp_linux_dmabuf_v1 *z, uint32_t format) { (void)data; (void)z; (void)format; }
static void dmabuf_modifier(void *data, struct zwp_linux_dmabuf_v1 *z, uint32_t format, uint32_t hi, uint32_t lo)
{
	(void)z;
	struct surf *s = data;
	if (s->nmods == s->capmods) {
		s->capmods = s->capmods ? 2 * s->capmods : 64;
		s->mods = realloc(s->mods, s->capmods * sizeof *s->mods);
	}
	s->mods[s->nmods].fourcc = format;
	s->mods[s->nmods].modifier = ((uint64_t)hi << 32) | lo;
	s->nmods++;
}
static const struct zwp_linux_dmabuf_v1_listener dmabuf_listener = { dmabuf_format, dmabuf_modifier };

static void shm_format(void *data, struct wl_shm *shm, uint32_t format)
{
	(void)shm;
	struct surf *s = data;
	if (format == WL_SHM_FORMAT_ARGB8888) s->shm_formats |= 1;
	if (format == WL_SHM_FORMAT_XRGB8888) s->shm_formats |= 2;
	if (format == WL_SHM_FORMAT_ABGR8888) s->shm_formats |= 4;
	if (format == WL_SHM_FORMAT_XBGR8888) s->shm_formats |= 8;
}
static const struct wl_shm_listener shm_listener = { shm_format };

static void add_pair(struct surf *s, uint32_t format, uint64_t mod)
{
	for (uint32_t i = 0; i < s->nmods; i++)
		if (s->mods[i].fourcc == format && s->mods[i].modifier == mod)
			return;
	dmabuf_modifier(s, NULL, format, (uint32_t)(mod >> 32), (uint32_t)mod);
}
static void fbl_done(void *data, struct zwp_linux_dmabuf_feedback_v1 *f) { (void)f; ((struct surf *)data)->fb_done = 1; }
static void fbl_table(void *data, struct zwp_linux_dmabuf_feedback_v1 *f, int32_t fd, uint32_t size)
{
	(void)f;
	struct surf *s = data;
	void *m = mmap(NULL, size, PROT_READ, MAP_PRIVATE, fd, 0);
	close(fd);
	if (m == MAP_FAILED)
		return;
	if (s->fb_table)
		munmap((void *)s->fb_table, s->fb_table_size);
	s->fb_table = m;
	s->fb_table_size = size;
}
static dev_t fb_dev(struct wl_array *a)
{
	dev_t d = 0;
	if (a->size >= sizeof d)
		memcpy(&d, a->data, sizeof d);
	return d;
}
static void fbl_main(void *data, struct zwp_linux_dmabuf_feedback_v1 *f, struct wl_array *dev)
{
	(void)f;
	((struct surf *)data)->fb_main = fb_dev(dev);
}
static void fbl_tranche_done(void *data, struct zwp_linux_dmabuf_feedback_v1 *f)
{
	(void)f;
	struct surf *s = data;
	size_t sl = strlen(s->fb_summary);
	snprintf(s->fb_summary + sl, sizeof s->fb_summary - sl, "%st%u_dev%u:%u_flags%u_pairs%u_rgb32:%s", sl ? ";" : "",
		 s->fb_tranches, major(s->fb_target), minor(s->fb_target), s->fb_flags, s->fb_tr_n,
		 s->fb_tr_ours ? s->fb_tr_mods : "none");
	logf_("dmabuf feedback tranche %u: target %u:%u flags 0x%x, %u pairs; 32-bit RGB pairs: %s", s->fb_tranches,
	      major(s->fb_target), minor(s->fb_target), s->fb_flags, s->fb_tr_n, s->fb_tr_ours ? s->fb_tr_mods : "none");
	s->fb_tranches++;
	s->fb_flags = s->fb_tr_n = s->fb_tr_ours = 0;
	s->fb_tr_mods[0] = 0;
}
static void fbl_target(void *data, struct zwp_linux_dmabuf_feedback_v1 *f, struct wl_array *dev)
{
	(void)f;
	((struct surf *)data)->fb_target = fb_dev(dev);
}
static void fbl_formats(void *data, struct zwp_linux_dmabuf_feedback_v1 *f, struct wl_array *idx)
{
	(void)f;
	struct surf *s = data;
	if (!s->fb_table)
		return;
	uint16_t *ip;
	wl_array_for_each(ip, idx) {
		if ((size_t)*ip * 16 + 16 > s->fb_table_size)
			continue;
		uint32_t fmt;
		uint64_t mod;
		memcpy(&fmt, s->fb_table + (size_t)*ip * 16, 4);
		memcpy(&mod, s->fb_table + (size_t)*ip * 16 + 8, 8);
		add_pair(s, fmt, mod);
		s->fb_tr_n++;
		if (fmt == DRM_XRGB8888 || fmt == DRM_ARGB8888 || fmt == DRM_XBGR8888 || fmt == DRM_ABGR8888) {
			s->fb_tr_ours++;
			size_t ml = strlen(s->fb_tr_mods);
			if (ml < sizeof s->fb_tr_mods - 40)
				snprintf(s->fb_tr_mods + ml, sizeof s->fb_tr_mods - ml, "%s%.4s:%" PRIx64, ml ? "," : "",
					 (const char *)&fmt, mod);
		}
	}
}
static void fbl_flags(void *data, struct zwp_linux_dmabuf_feedback_v1 *f, uint32_t flags)
{
	(void)f;
	((struct surf *)data)->fb_flags = flags;
}
static const struct zwp_linux_dmabuf_feedback_v1_listener fb_feedback_listener = {
	fbl_done, fbl_table, fbl_main, fbl_tranche_done, fbl_target, fbl_formats, fbl_flags };

static void reg_global(void *data, struct wl_registry *r, uint32_t name, const char *iface, uint32_t version)
{
	struct surf *s = data;
	if (!strcmp(iface, wl_shm_interface.name) && !s->shm) {
		s->shm = wl_registry_bind(r, name, &wl_shm_interface, 1);
		wl_shm_add_listener(s->shm, &shm_listener, s);
	} else if (!strcmp(iface, zwp_linux_dmabuf_v1_interface.name) && version >= 3 && !s->dmabuf) {
		/* v4: per-surface feedback (format table + tranches for the main/scan-out devices) says what the compositor
		 * imports; v3: the format/modifier events (mutter sends no modifier events to v4 clients) */
		s->dmabuf_version = version >= 4 ? 4 : 3;
		s->dmabuf = wl_registry_bind(r, name, &zwp_linux_dmabuf_v1_interface, s->dmabuf_version);
		zwp_linux_dmabuf_v1_add_listener(s->dmabuf, &dmabuf_listener, s);
	} else if (!strcmp(iface, wp_presentation_interface.name) && !s->presentation) {
		s->presentation = wl_registry_bind(r, name, &wp_presentation_interface, 1);
	}
}
static void reg_remove(void *data, struct wl_registry *r, uint32_t name) { (void)data; (void)r; (void)name; }
static const struct wl_registry_listener reg_listener = { reg_global, reg_remove };

/* dispatch our private queue; timeout_ms < 0 blocks.  Returns -1 on a display error, 0 on timeout, 1 otherwise. */
static int wl_dispatch_timeout(struct surf *s, int timeout_ms)
{
	if (wl_display_dispatch_queue_pending(s->dpy, s->queue) < 0)
		return -1;
	while (wl_display_prepare_read_queue(s->dpy, s->queue) != 0)
		if (wl_display_dispatch_queue_pending(s->dpy, s->queue) < 0)
			return -1;
	if (wl_display_flush(s->dpy) < 0 && errno != EAGAIN) {
		wl_display_cancel_read(s->dpy);
		return -1;
	}
	struct pollfd p = { wl_display_get_fd(s->dpy), POLLIN, 0 };
	int r;
	do
		r = poll(&p, 1, timeout_ms);
	while (r < 0 && errno == EINTR);
	if (r <= 0) {
		wl_display_cancel_read(s->dpy);
		return r < 0 ? -1 : 0;
	}
	if (wl_display_read_events(s->dpy) < 0)
		return -1;
	return wl_display_dispatch_queue_pending(s->dpy, s->queue) < 0 ? -1 : 1;
}

static int surf_wl_init(struct surf *s)
{
	if (s->wl_ready)
		return s->wl_ready > 0 ? 0 : -1;
	wl_list_init(&s->feedbacks);
	s->queue = wl_display_create_queue(s->dpy);
	s->dpy_wrap = wl_proxy_create_wrapper(s->dpy);
	s->surf_wrap = wl_proxy_create_wrapper(s->wsurf);
	if (!s->queue || !s->dpy_wrap || !s->surf_wrap) {
		s->wl_ready = -1;
		return -1;
	}
	wl_proxy_set_queue((struct wl_proxy *)s->dpy_wrap, s->queue);
	wl_proxy_set_queue((struct wl_proxy *)s->surf_wrap, s->queue);
	s->registry = wl_display_get_registry(s->dpy_wrap);
	wl_registry_add_listener(s->registry, &reg_listener, s);
	/* two round trips: globals, then the shm formats and dmabuf modifiers they announce */
	if (wl_display_roundtrip_queue(s->dpy, s->queue) < 0 || wl_display_roundtrip_queue(s->dpy, s->queue) < 0) {
		s->wl_ready = -1;
		return -1;
	}
	if (s->dmabuf && s->dmabuf_version >= 4) {
		s->feedback = zwp_linux_dmabuf_v1_get_surface_feedback(s->dmabuf, s->surf_wrap);
		zwp_linux_dmabuf_feedback_v1_add_listener(s->feedback, &fb_feedback_listener, s);
		for (int i = 0; i < 50 && !s->fb_done; i++)
			if (wl_display_roundtrip_queue(s->dpy, s->queue) < 0)
				break;
		snprintf(st.dmabuf_feedback, sizeof st.dmabuf_feedback, "main%u:%u;%s", major(s->fb_main), minor(s->fb_main),
			 s->fb_summary);
		logf_("dmabuf feedback: main device %u:%u, %u tranches, done=%d", major(s->fb_main), minor(s->fb_main),
		      s->fb_tranches, s->fb_done);
	}
	st.dmabuf_version = s->dmabuf ? s->dmabuf_version : 0;
	logf_("wayland: shm=%d (formats 0x%x) linux-dmabuf=v%u (%u format/modifier pairs) presentation=%d", !!s->shm,
	      s->shm_formats, s->dmabuf ? s->dmabuf_version : 0, s->nmods, !!s->presentation);
	s->wl_ready = 1;
	return 0;
}

static int compositor_has(struct surf *s, uint32_t fourcc, uint64_t mod)
{
	for (uint32_t i = 0; i < s->nmods; i++)
		if (s->mods[i].fourcc == fourcc && s->mods[i].modifier == mod)
			return 1;
	return 0;
}

struct fb { struct wl_list link; struct wp_presentation_feedback *f; };
static void fb_drop_all(struct surf *s)
{
	if (s->platform != PLAT_WAYLAND || s->wl_ready <= 0)
		return;
	struct fb *x, *t;
	wl_list_for_each_safe(x, t, &s->feedbacks, link) {
		wp_presentation_feedback_destroy(x->f);
		wl_list_remove(&x->link);
		free(x);
	}
}

static void surf_free(struct surf *s)
{
	fb_drop_all(s);
	if (s->feedback) zwp_linux_dmabuf_feedback_v1_destroy(s->feedback);
	if (s->fb_table) munmap((void *)s->fb_table, s->fb_table_size);
	if (s->platform == PLAT_WAYLAND && s->wl_ready > 0) {
		if (s->presentation) wp_presentation_destroy(s->presentation);
		if (s->dmabuf) zwp_linux_dmabuf_v1_destroy(s->dmabuf);
		if (s->shm) wl_shm_destroy(s->shm);
		if (s->registry) wl_registry_destroy(s->registry);
	}
	if (s->surf_wrap) wl_proxy_wrapper_destroy(s->surf_wrap);
	if (s->dpy_wrap) wl_proxy_wrapper_destroy(s->dpy_wrap);
	if (s->queue) wl_event_queue_destroy(s->queue);
	free(s->mods);
	s->magic = 0;
	free(s);
}

/* ------------------------------------------------------------------ formats */
static const struct {
	VkFormat vk;
	uint32_t opaque, alpha;
	int rgba; /* byte order R,G,B,A in memory (else B,G,R,A) */
} FORMATS[] = {
	{ VK_FORMAT_B8G8R8A8_UNORM, DRM_XRGB8888, DRM_ARGB8888, 0 },
	{ VK_FORMAT_B8G8R8A8_SRGB, DRM_XRGB8888, DRM_ARGB8888, 0 },
	{ VK_FORMAT_R8G8B8A8_UNORM, DRM_XBGR8888, DRM_ABGR8888, 1 },
	{ VK_FORMAT_R8G8B8A8_SRGB, DRM_XBGR8888, DRM_ABGR8888, 1 },
};

static int format_index(VkFormat f)
{
	for (unsigned i = 0; i < ARRAY_LEN(FORMATS); i++)
		if (FORMATS[i].vk == f)
			return (int)i;
	return -1;
}

static int format_usable(struct inst *in, VkPhysicalDevice pd, VkFormat f)
{
	VkFormatProperties fp;
	in->GetPhysicalDeviceFormatProperties(pd, f, &fp);
	return (fp.optimalTilingFeatures & VK_FORMAT_FEATURE_COLOR_ATTACHMENT_BIT) &&
	       (fp.optimalTilingFeatures & VK_FORMAT_FEATURE_TRANSFER_SRC_BIT);
}

/* ------------------------------------------------------------------ instance level */
static PFN_vkVoidFunction next_proc(struct inst *in, const char *name)
{
	return in->gipa(in->instance, name);
}

static PFN_vkVoidFunction next_proc2(struct inst *in, const char *core, const char *khr)
{
	PFN_vkVoidFunction f = next_proc(in, core);
	return f ? f : next_proc(in, khr);
}

static VkLayerInstanceCreateInfo *inst_chain(const VkInstanceCreateInfo *ci)
{
	VkLayerInstanceCreateInfo *c = (VkLayerInstanceCreateInfo *)ci->pNext;
	while (c && !(c->sType == VK_STRUCTURE_TYPE_LOADER_INSTANCE_CREATE_INFO && c->function == VK_LAYER_LINK_INFO))
		c = (VkLayerInstanceCreateInfo *)c->pNext;
	return c;
}

static VKAPI_ATTR VkResult VKAPI_CALL l_CreateInstance(const VkInstanceCreateInfo *ci, const VkAllocationCallbacks *a,
						       VkInstance *out)
{
	VkLayerInstanceCreateInfo *chain = inst_chain(ci);
	if (!chain)
		return VK_ERROR_INITIALIZATION_FAILED;
	PFN_vkGetInstanceProcAddr gipa = chain->u.pLayerInfo->pfnNextGetInstanceProcAddr;
	PFN_vkCreateInstance next_create = (PFN_vkCreateInstance)gipa(VK_NULL_HANDLE, "vkCreateInstance");
	chain->u.pLayerInfo = chain->u.pLayerInfo->pNext;

	/* The copy paths need Vulkan 1.1 core (external memory/semaphore/fence capabilities, *2 queries).  An
	 * application asking for 1.0 gets a 1.1 instance; it only ever calls 1.0 entry points. */
	VkInstanceCreateInfo c2 = *ci;
	VkApplicationInfo app = { VK_STRUCTURE_TYPE_APPLICATION_INFO };
	if (ci->pApplicationInfo)
		app = *ci->pApplicationInfo;
	uint32_t api = app.apiVersion ? app.apiVersion : VK_API_VERSION_1_0;
	if (api < VK_API_VERSION_1_1)
		app.apiVersion = VK_API_VERSION_1_1;
	c2.pApplicationInfo = &app;
	VkResult r = next_create(&c2, a, out);
	if (r != VK_SUCCESS)
		return r;

	struct inst *in = calloc(1, sizeof *in);
	in->key = key_of(*out);
	in->instance = *out;
	in->gipa = gipa;
	in->api = app.apiVersion;
#define IP(n) in->n = (PFN_vk##n)next_proc(in, "vk" #n)
	IP(DestroyInstance); IP(EnumeratePhysicalDevices); IP(GetPhysicalDeviceProperties);
	IP(GetPhysicalDeviceQueueFamilyProperties); IP(GetPhysicalDeviceMemoryProperties);
	IP(GetPhysicalDeviceFormatProperties); IP(EnumerateDeviceExtensionProperties); IP(DestroySurfaceKHR);
	IP(GetPhysicalDeviceSurfaceSupportKHR); IP(GetPhysicalDeviceSurfaceCapabilitiesKHR);
	IP(GetPhysicalDeviceSurfaceFormatsKHR); IP(GetPhysicalDeviceSurfacePresentModesKHR);
	IP(GetPhysicalDeviceSurfaceCapabilities2KHR); IP(GetPhysicalDeviceSurfaceFormats2KHR);
	IP(GetPhysicalDevicePresentRectanglesKHR);
#undef IP
	in->GetPhysicalDeviceFormatProperties2 = (PFN_vkGetPhysicalDeviceFormatProperties2)next_proc2(
		in, "vkGetPhysicalDeviceFormatProperties2", "vkGetPhysicalDeviceFormatProperties2KHR");
	in->GetPhysicalDeviceImageFormatProperties2 = (PFN_vkGetPhysicalDeviceImageFormatProperties2)next_proc2(
		in, "vkGetPhysicalDeviceImageFormatProperties2", "vkGetPhysicalDeviceImageFormatProperties2KHR");
	in->GetPhysicalDeviceExternalBufferProperties = (PFN_vkGetPhysicalDeviceExternalBufferProperties)next_proc2(
		in, "vkGetPhysicalDeviceExternalBufferProperties", "vkGetPhysicalDeviceExternalBufferPropertiesKHR");
	in->GetPhysicalDeviceExternalSemaphoreProperties = (PFN_vkGetPhysicalDeviceExternalSemaphoreProperties)next_proc2(
		in, "vkGetPhysicalDeviceExternalSemaphoreProperties", "vkGetPhysicalDeviceExternalSemaphorePropertiesKHR");
	in->GetPhysicalDeviceExternalFenceProperties = (PFN_vkGetPhysicalDeviceExternalFenceProperties)next_proc2(
		in, "vkGetPhysicalDeviceExternalFenceProperties", "vkGetPhysicalDeviceExternalFencePropertiesKHR");

	/* Take over when a physical device is the NVIDIA Tegra GPU (vendor 0x10de, "Tegra" in its name) or when
	 * JNR_VKWSI_FORCE=1; otherwise pass everything through.  Once active, the layer presents for every device of the
	 * instance (the copy paths use only core Vulkan 1.1 and optional dma-buf export). */
	const char *force = getenv("JNR_VKWSI_FORCE");
	uint32_t n = 0;
	in->EnumeratePhysicalDevices(*out, &n, NULL);
	VkPhysicalDevice pds[16];
	if (n > 16) n = 16;
	in->EnumeratePhysicalDevices(*out, &n, pds);
	int tegra = 0;
	for (uint32_t i = 0; i < n; i++) {
		VkPhysicalDeviceProperties p;
		in->GetPhysicalDeviceProperties(pds[i], &p);
		if (p.vendorID == 0x10de && strstr(p.deviceName, "Tegra"))
			tegra = 1;
		if (i == 0) {
			snprintf(st.device, sizeof st.device, "%s", p.deviceName);
			st.vendor = p.vendorID;
		}
	}
	in->active = (force && !strcmp(force, "1")) || tegra;
	logf_("instance: %u device(s), first \"%s\" vendor 0x%04x, api %u.%u -> %s", n, st.device, st.vendor,
	      VK_API_VERSION_MAJOR(in->api), VK_API_VERSION_MINOR(in->api), in->active ? "layer WSI active" : "pass-through");
	pthread_mutex_lock(&g_lock);
	in->next = g_insts;
	g_insts = in;
	pthread_mutex_unlock(&g_lock);
	return VK_SUCCESS;
}

static VKAPI_ATTR void VKAPI_CALL l_DestroyInstance(VkInstance instance, const VkAllocationCallbacks *a)
{
	struct inst *in = inst_of(instance);
	if (!in)
		return;
	pthread_mutex_lock(&g_lock);
	for (struct inst **p = &g_insts; *p; p = &(*p)->next)
		if (*p == in) {
			*p = in->next;
			break;
		}
	pthread_mutex_unlock(&g_lock);
	in->DestroyInstance(instance, a);
	free(in);
}

static VkResult new_surface(VkInstance instance, struct surf *s, VkSurfaceKHR *out)
{
	s->magic = SURF_MAGIC;
	s->instance = instance;
	pthread_mutex_lock(&g_surf_lock);
	s->next = g_surfs;
	g_surfs = s;
	pthread_mutex_unlock(&g_surf_lock);
	*out = (VkSurfaceKHR)(uintptr_t)s;
	return VK_SUCCESS;
}

static PFN_vkVoidFunction l_GetInstanceProcAddr_impl(VkInstance instance, const char *name);

static VKAPI_ATTR VkResult VKAPI_CALL l_CreateWaylandSurfaceKHR(VkInstance instance, const VkWaylandSurfaceCreateInfoKHR *ci,
								  const VkAllocationCallbacks *a, VkSurfaceKHR *out)
{
	struct inst *in = inst_of(instance);
	if (!in->active)
		return ((PFN_vkCreateWaylandSurfaceKHR)next_proc(in, "vkCreateWaylandSurfaceKHR"))(instance, ci, a, out);
	struct surf *s = calloc(1, sizeof *s);
	s->platform = PLAT_WAYLAND;
	s->dpy = ci->display;
	s->wsurf = ci->surface;
	return new_surface(instance, s, out);
}

static VKAPI_ATTR VkResult VKAPI_CALL l_CreateXcbSurfaceKHR(VkInstance instance, const VkXcbSurfaceCreateInfoKHR *ci,
							      const VkAllocationCallbacks *a, VkSurfaceKHR *out)
{
	struct inst *in = inst_of(instance);
	if (!in->active)
		return ((PFN_vkCreateXcbSurfaceKHR)next_proc(in, "vkCreateXcbSurfaceKHR"))(instance, ci, a, out);
	struct surf *s = calloc(1, sizeof *s);
	s->platform = PLAT_XCB;
	s->xc = ci->connection;
	s->xwin = ci->window;
	return new_surface(instance, s, out);
}

typedef xcb_connection_t *(*PFN_XGetXCBConnection)(Display *);
static VKAPI_ATTR VkResult VKAPI_CALL l_CreateXlibSurfaceKHR(VkInstance instance, const VkXlibSurfaceCreateInfoKHR *ci,
							       const VkAllocationCallbacks *a, VkSurfaceKHR *out)
{
	struct inst *in = inst_of(instance);
	if (!in->active)
		return ((PFN_vkCreateXlibSurfaceKHR)next_proc(in, "vkCreateXlibSurfaceKHR"))(instance, ci, a, out);
	void *h = dlopen("libX11-xcb.so.1", RTLD_NOW | RTLD_GLOBAL);
	PFN_XGetXCBConnection get = h ? (PFN_XGetXCBConnection)dlsym(h, "XGetXCBConnection") : NULL;
	if (!get) {
		set_error("xlib_surface_needs_libX11-xcb.so.1");
		return VK_ERROR_INITIALIZATION_FAILED;
	}
	struct surf *s = calloc(1, sizeof *s);
	s->platform = PLAT_XLIB;
	s->xc = get(ci->dpy);
	s->xwin = (xcb_window_t)ci->window;
	return new_surface(instance, s, out);
}

static VKAPI_ATTR void VKAPI_CALL l_DestroySurfaceKHR(VkInstance instance, VkSurfaceKHR surface, const VkAllocationCallbacks *a)
{
	struct surf *s = our_surface(surface);
	if (!s) {
		struct inst *in = inst_of(instance);
		if (in && in->DestroySurfaceKHR && surface)
			in->DestroySurfaceKHR(instance, surface, a);
		return;
	}
	pthread_mutex_lock(&g_surf_lock);
	for (struct surf **p = &g_surfs; *p; p = &(*p)->next)
		if (*p == s) {
			*p = s->next;
			break;
		}
	pthread_mutex_unlock(&g_surf_lock);
	surf_free(s);
}

static VKAPI_ATTR VkResult VKAPI_CALL l_GetPhysicalDeviceSurfaceSupportKHR(VkPhysicalDevice pd, uint32_t qf,
									    VkSurfaceKHR surface, VkBool32 *sup)
{
	struct inst *in = inst_of(pd);
	if (!our_surface(surface))
		return in->GetPhysicalDeviceSurfaceSupportKHR(pd, qf, surface, sup);
	uint32_t n = 0;
	in->GetPhysicalDeviceQueueFamilyProperties(pd, &n, NULL);
	VkQueueFamilyProperties qp[16];
	if (n > 16) n = 16;
	in->GetPhysicalDeviceQueueFamilyProperties(pd, &n, qp);
	*sup = qf < n && (qp[qf].queueFlags & (VK_QUEUE_GRAPHICS_BIT | VK_QUEUE_COMPUTE_BIT | VK_QUEUE_TRANSFER_BIT));
	return VK_SUCCESS;
}

static VkResult x_geometry(struct surf *s, VkExtent2D *e, uint8_t *depth)
{
	xcb_get_geometry_reply_t *g = xcb_get_geometry_reply(s->xc, xcb_get_geometry(s->xc, s->xwin), NULL);
	if (!g)
		return VK_ERROR_SURFACE_LOST_KHR;
	e->width = g->width;
	e->height = g->height;
	if (depth)
		*depth = g->depth;
	free(g);
	return VK_SUCCESS;
}

static VkResult surface_caps(struct inst *in, VkPhysicalDevice pd, struct surf *s, VkSurfaceCapabilitiesKHR *c)
{
	VkPhysicalDeviceProperties p;
	in->GetPhysicalDeviceProperties(pd, &p);
	memset(c, 0, sizeof *c);
	c->minImageCount = 2;
	c->maxImageCount = 8;
	c->minImageExtent = (VkExtent2D){ 1, 1 };
	c->maxImageExtent = (VkExtent2D){ p.limits.maxImageDimension2D, p.limits.maxImageDimension2D };
	c->maxImageArrayLayers = 1;
	c->supportedTransforms = VK_SURFACE_TRANSFORM_IDENTITY_BIT_KHR;
	c->currentTransform = VK_SURFACE_TRANSFORM_IDENTITY_BIT_KHR;
	c->supportedUsageFlags = VK_IMAGE_USAGE_COLOR_ATTACHMENT_BIT | VK_IMAGE_USAGE_TRANSFER_SRC_BIT |
				 VK_IMAGE_USAGE_TRANSFER_DST_BIT | VK_IMAGE_USAGE_SAMPLED_BIT |
				 VK_IMAGE_USAGE_INPUT_ATTACHMENT_BIT;
	if (s->platform == PLAT_WAYLAND) {
		c->currentExtent = (VkExtent2D){ 0xFFFFFFFFu, 0xFFFFFFFFu };
		c->supportedCompositeAlpha = VK_COMPOSITE_ALPHA_OPAQUE_BIT_KHR | VK_COMPOSITE_ALPHA_PRE_MULTIPLIED_BIT_KHR |
					     VK_COMPOSITE_ALPHA_INHERIT_BIT_KHR;
		if (surf_wl_init(s))
			return VK_ERROR_SURFACE_LOST_KHR;
		return VK_SUCCESS;
	}
	c->supportedCompositeAlpha = VK_COMPOSITE_ALPHA_OPAQUE_BIT_KHR | VK_COMPOSITE_ALPHA_INHERIT_BIT_KHR;
	return x_geometry(s, &c->currentExtent, NULL);
}

static VKAPI_ATTR VkResult VKAPI_CALL l_GetPhysicalDeviceSurfaceCapabilitiesKHR(VkPhysicalDevice pd, VkSurfaceKHR surface,
										 VkSurfaceCapabilitiesKHR *c)
{
	struct inst *in = inst_of(pd);
	struct surf *s = our_surface(surface);
	if (!s)
		return in->GetPhysicalDeviceSurfaceCapabilitiesKHR(pd, surface, c);
	return surface_caps(in, pd, s, c);
}

static VKAPI_ATTR VkResult VKAPI_CALL l_GetPhysicalDeviceSurfaceCapabilities2KHR(VkPhysicalDevice pd,
										  const VkPhysicalDeviceSurfaceInfo2KHR *si,
										  VkSurfaceCapabilities2KHR *c)
{
	struct inst *in = inst_of(pd);
	struct surf *s = our_surface(si->surface);
	if (!s)
		return in->GetPhysicalDeviceSurfaceCapabilities2KHR(pd, si, c);
	VkResult r = surface_caps(in, pd, s, &c->surfaceCapabilities);
	for (VkBaseOutStructure *e = (VkBaseOutStructure *)c->pNext; e; e = e->pNext)
		if (e->sType == VK_STRUCTURE_TYPE_SURFACE_PROTECTED_CAPABILITIES_KHR)
			((VkSurfaceProtectedCapabilitiesKHR *)e)->supportsProtected = VK_FALSE;
	return r;
}

static uint32_t list_formats(struct inst *in, VkPhysicalDevice pd, VkSurfaceFormatKHR *out)
{
	uint32_t n = 0;
	for (unsigned i = 0; i < ARRAY_LEN(FORMATS); i++)
		if (format_usable(in, pd, FORMATS[i].vk)) {
			if (out) {
				out[n].format = FORMATS[i].vk;
				out[n].colorSpace = VK_COLOR_SPACE_SRGB_NONLINEAR_KHR;
			}
			n++;
		}
	return n;
}

static VKAPI_ATTR VkResult VKAPI_CALL l_GetPhysicalDeviceSurfaceFormatsKHR(VkPhysicalDevice pd, VkSurfaceKHR surface,
									    uint32_t *count, VkSurfaceFormatKHR *f)
{
	struct inst *in = inst_of(pd);
	struct surf *s = our_surface(surface);
	if (!s)
		return in->GetPhysicalDeviceSurfaceFormatsKHR(pd, surface, count, f);
	if (s->platform == PLAT_WAYLAND && surf_wl_init(s))
		return VK_ERROR_SURFACE_LOST_KHR;
	VkSurfaceFormatKHR all[ARRAY_LEN(FORMATS)];
	uint32_t n = list_formats(in, pd, all);
	if (!f) {
		*count = n;
		return VK_SUCCESS;
	}
	uint32_t k = *count < n ? *count : n;
	memcpy(f, all, k * sizeof *f);
	*count = k;
	return k < n ? VK_INCOMPLETE : VK_SUCCESS;
}

static VKAPI_ATTR VkResult VKAPI_CALL l_GetPhysicalDeviceSurfaceFormats2KHR(VkPhysicalDevice pd,
									     const VkPhysicalDeviceSurfaceInfo2KHR *si,
									     uint32_t *count, VkSurfaceFormat2KHR *f)
{
	struct inst *in = inst_of(pd);
	struct surf *s = our_surface(si->surface);
	if (!s)
		return in->GetPhysicalDeviceSurfaceFormats2KHR(pd, si, count, f);
	VkSurfaceFormatKHR all[ARRAY_LEN(FORMATS)];
	uint32_t n = list_formats(in, pd, all);
	if (!f) {
		*count = n;
		return VK_SUCCESS;
	}
	uint32_t k = *count < n ? *count : n;
	for (uint32_t i = 0; i < k; i++)
		f[i].surfaceFormat = all[i];
	*count = k;
	return k < n ? VK_INCOMPLETE : VK_SUCCESS;
}

static VKAPI_ATTR VkResult VKAPI_CALL l_GetPhysicalDeviceSurfacePresentModesKHR(VkPhysicalDevice pd, VkSurfaceKHR surface,
										 uint32_t *count, VkPresentModeKHR *m)
{
	struct inst *in = inst_of(pd);
	struct surf *s = our_surface(surface);
	if (!s)
		return in->GetPhysicalDeviceSurfacePresentModesKHR(pd, surface, count, m);
	static const VkPresentModeKHR wl[] = { VK_PRESENT_MODE_FIFO_KHR, VK_PRESENT_MODE_MAILBOX_KHR,
					       VK_PRESENT_MODE_IMMEDIATE_KHR };
	static const VkPresentModeKHR x[] = { VK_PRESENT_MODE_FIFO_KHR, VK_PRESENT_MODE_IMMEDIATE_KHR };
	const VkPresentModeKHR *all = s->platform == PLAT_WAYLAND ? wl : x;
	uint32_t n = s->platform == PLAT_WAYLAND ? ARRAY_LEN(wl) : ARRAY_LEN(x);
	if (!m) {
		*count = n;
		return VK_SUCCESS;
	}
	uint32_t k = *count < n ? *count : n;
	memcpy(m, all, k * sizeof *m);
	*count = k;
	return k < n ? VK_INCOMPLETE : VK_SUCCESS;
}

static VKAPI_ATTR VkResult VKAPI_CALL l_GetPhysicalDevicePresentRectanglesKHR(VkPhysicalDevice pd, VkSurfaceKHR surface,
									       uint32_t *count, VkRect2D *r)
{
	struct inst *in = inst_of(pd);
	struct surf *s = our_surface(surface);
	if (!s)
		return in->GetPhysicalDevicePresentRectanglesKHR(pd, surface, count, r);
	if (!r) {
		*count = 1;
		return VK_SUCCESS;
	}
	if (*count < 1)
		return VK_INCOMPLETE;
	VkExtent2D e = { 0xFFFFFFFFu, 0xFFFFFFFFu };
	if (s->platform != PLAT_WAYLAND)
		x_geometry(s, &e, NULL);
	r[0] = (VkRect2D){ { 0, 0 }, e };
	*count = 1;
	return VK_SUCCESS;
}

static VKAPI_ATTR VkBool32 VKAPI_CALL l_GetPhysicalDeviceWaylandPresentationSupportKHR(VkPhysicalDevice pd, uint32_t qf,
											struct wl_display *d)
{
	(void)pd; (void)qf; (void)d;
	return VK_TRUE;
}
static VKAPI_ATTR VkBool32 VKAPI_CALL l_GetPhysicalDeviceXcbPresentationSupportKHR(VkPhysicalDevice pd, uint32_t qf,
										    xcb_connection_t *c, xcb_visualid_t v)
{
	(void)pd; (void)qf; (void)c; (void)v;
	return VK_TRUE;
}
static VKAPI_ATTR VkBool32 VKAPI_CALL l_GetPhysicalDeviceXlibPresentationSupportKHR(VkPhysicalDevice pd, uint32_t qf,
										     Display *d, VisualID v)
{
	(void)pd; (void)qf; (void)d; (void)v;
	return VK_TRUE;
}

/* ------------------------------------------------------------------ device level */
static int ext_listed(const VkExtensionProperties *e, uint32_t n, const char *name)
{
	for (uint32_t i = 0; i < n; i++)
		if (!strcmp(e[i].extensionName, name))
			return 1;
	return 0;
}

static VKAPI_ATTR VkResult VKAPI_CALL l_CreateDevice(VkPhysicalDevice pd, const VkDeviceCreateInfo *ci,
						     const VkAllocationCallbacks *a, VkDevice *out)
{
	struct inst *in = inst_of(pd);
	VkLayerDeviceCreateInfo *chain = (VkLayerDeviceCreateInfo *)ci->pNext;
	while (chain && !(chain->sType == VK_STRUCTURE_TYPE_LOADER_DEVICE_CREATE_INFO && chain->function == VK_LAYER_LINK_INFO))
		chain = (VkLayerDeviceCreateInfo *)chain->pNext;
	if (!chain || !in)
		return VK_ERROR_INITIALIZATION_FAILED;
	PFN_vkGetInstanceProcAddr gipa = chain->u.pLayerInfo->pfnNextGetInstanceProcAddr;
	PFN_vkGetDeviceProcAddr gdpa = chain->u.pLayerInfo->pfnNextGetDeviceProcAddr;
	PFN_vkCreateDevice next_create = (PFN_vkCreateDevice)gipa(in->instance, "vkCreateDevice");
	chain->u.pLayerInfo = chain->u.pLayerInfo->pNext;
	PFN_vkSetDeviceLoaderData set_loader_data = NULL;
	for (VkLayerDeviceCreateInfo *c = (VkLayerDeviceCreateInfo *)ci->pNext; c; c = (VkLayerDeviceCreateInfo *)c->pNext)
		if (c->sType == VK_STRUCTURE_TYPE_LOADER_DEVICE_CREATE_INFO && c->function == VK_LOADER_DATA_CALLBACK)
			set_loader_data = c->u.pfnSetDeviceLoaderData;

	/* add the extensions the copy and export paths use, when the ICD has them and the app did not enable them */
	static const char *const want[] = {
		VK_KHR_EXTERNAL_MEMORY_FD_EXTENSION_NAME,     VK_EXT_EXTERNAL_MEMORY_DMA_BUF_EXTENSION_NAME,
		VK_KHR_IMAGE_FORMAT_LIST_EXTENSION_NAME,      VK_EXT_IMAGE_DRM_FORMAT_MODIFIER_EXTENSION_NAME,
		VK_KHR_EXTERNAL_SEMAPHORE_FD_EXTENSION_NAME,  VK_KHR_EXTERNAL_FENCE_FD_EXTENSION_NAME,
	};
	uint32_t ne = 0;
	in->EnumerateDeviceExtensionProperties(pd, NULL, &ne, NULL);
	VkExtensionProperties *avail = calloc(ne ? ne : 1, sizeof *avail);
	in->EnumerateDeviceExtensionProperties(pd, NULL, &ne, avail);
	const char **names = calloc(ci->enabledExtensionCount + ARRAY_LEN(want), sizeof *names);
	uint32_t nn = 0;
	for (uint32_t i = 0; i < ci->enabledExtensionCount; i++)
		names[nn++] = ci->ppEnabledExtensionNames[i];
	int have[ARRAY_LEN(want)] = { 0 };
	for (unsigned w = 0; w < ARRAY_LEN(want); w++) {
		int on = 0;
		for (uint32_t i = 0; i < nn; i++)
			if (!strcmp(names[i], want[w]))
				on = 1;
		if (!on && in->active && ext_listed(avail, ne, want[w])) {
			names[nn++] = want[w];
			on = 1;
		}
		have[w] = on;
	}
	VkDeviceCreateInfo c2 = *ci;
	c2.enabledExtensionCount = nn;
	c2.ppEnabledExtensionNames = names;
	VkResult r = next_create(pd, &c2, a, out);
	free(names);
	free(avail);
	if (r != VK_SUCCESS)
		return r;

	struct dev *d = calloc(1, sizeof *d);
	d->key = key_of(*out);
	d->device = *out;
	d->pd = pd;
	d->in = in;
	d->active = in->active;
	d->gdpa = gdpa;
	d->set_loader_data = set_loader_data;
	pthread_mutex_init(&d->qlock, NULL);
#define DEVFN(n) d->n = (PFN_vk##n)gdpa(*out, "vk" #n);
	DEV_FUNCS
#undef DEVFN
	if (!d->GetDeviceQueue2)
		d->GetDeviceQueue2 = (PFN_vkGetDeviceQueue2)gdpa(*out, "vkGetDeviceQueue2KHR");
	d->has_dmabuf = have[0] && have[1] && d->GetMemoryFdKHR;
	d->has_modifier = have[2] && have[3] && d->GetImageDrmFormatModifierPropertiesEXT;
	d->has_sem_fd = have[4] && d->ImportSemaphoreFdKHR;
	d->has_fence_fd = have[5] && d->ImportFenceFdKHR;
	in->GetPhysicalDeviceMemoryProperties(pd, &d->memprops);
	VkPhysicalDeviceProperties p;
	in->GetPhysicalDeviceProperties(pd, &p);
	d->max_dim = p.limits.maxImageDimension2D;
	if (d->has_sem_fd && in->GetPhysicalDeviceExternalSemaphoreProperties) {
		VkPhysicalDeviceExternalSemaphoreInfo si = { VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_EXTERNAL_SEMAPHORE_INFO, NULL,
							      VK_EXTERNAL_SEMAPHORE_HANDLE_TYPE_SYNC_FD_BIT };
		VkExternalSemaphoreProperties sp = { VK_STRUCTURE_TYPE_EXTERNAL_SEMAPHORE_PROPERTIES };
		in->GetPhysicalDeviceExternalSemaphoreProperties(pd, &si, &sp);
		d->sem_import_syncfd = !!(sp.externalSemaphoreFeatures & VK_EXTERNAL_SEMAPHORE_FEATURE_IMPORTABLE_BIT);
	}
	if (d->has_fence_fd && in->GetPhysicalDeviceExternalFenceProperties) {
		VkPhysicalDeviceExternalFenceInfo fi = { VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_EXTERNAL_FENCE_INFO, NULL,
							  VK_EXTERNAL_FENCE_HANDLE_TYPE_SYNC_FD_BIT };
		VkExternalFenceProperties fp = { VK_STRUCTURE_TYPE_EXTERNAL_FENCE_PROPERTIES };
		in->GetPhysicalDeviceExternalFenceProperties(pd, &fi, &fp);
		d->fence_import_syncfd = !!(fp.externalFenceFeatures & VK_EXTERNAL_FENCE_FEATURE_IMPORTABLE_BIT);
	}
	logf_("device: active=%d dmabuf=%d modifier=%d sem_syncfd_import=%d fence_syncfd_import=%d", d->active,
	      d->has_dmabuf, d->has_modifier, d->sem_import_syncfd, d->fence_import_syncfd);
	pthread_mutex_lock(&g_lock);
	d->next = g_devs;
	g_devs = d;
	pthread_mutex_unlock(&g_lock);
	return VK_SUCCESS;
}

static VKAPI_ATTR void VKAPI_CALL l_DestroyDevice(VkDevice device, const VkAllocationCallbacks *a)
{
	struct dev *d = dev_of(device);
	if (!d)
		return;
	pthread_mutex_lock(&g_lock);
	for (struct dev **p = &g_devs; *p; p = &(*p)->next)
		if (*p == d) {
			*p = d->next;
			break;
		}
	pthread_mutex_unlock(&g_lock);
	d->DestroyDevice(device, a);
	free(d);
}

static void note_queue(struct dev *d, VkQueue q, uint32_t family)
{
	pthread_mutex_lock(&d->qlock);
	uint32_t i;
	for (i = 0; i < d->nqueues; i++)
		if (d->queues[i].q == q)
			break;
	if (i == d->nqueues && i < ARRAY_LEN(d->queues)) {
		d->queues[i].q = q;
		d->queues[i].family = family;
		d->nqueues++;
	}
	pthread_mutex_unlock(&d->qlock);
}

static VKAPI_ATTR void VKAPI_CALL l_GetDeviceQueue(VkDevice device, uint32_t family, uint32_t index, VkQueue *q)
{
	struct dev *d = dev_of(device);
	d->GetDeviceQueue(device, family, index, q);
	if (*q)
		note_queue(d, *q, family);
}

static VKAPI_ATTR void VKAPI_CALL l_GetDeviceQueue2(VkDevice device, const VkDeviceQueueInfo2 *qi, VkQueue *q)
{
	struct dev *d = dev_of(device);
	d->GetDeviceQueue2(device, qi, q);
	if (*q)
		note_queue(d, *q, qi->queueFamilyIndex);
}

static int queue_family(struct dev *d, VkQueue q, uint32_t *family)
{
	pthread_mutex_lock(&d->qlock);
	int ok = 0;
	for (uint32_t i = 0; i < d->nqueues; i++)
		if (d->queues[i].q == q) {
			*family = d->queues[i].family;
			ok = 1;
		}
	pthread_mutex_unlock(&d->qlock);
	return ok;
}

static int mem_type(struct dev *d, uint32_t bits, VkMemoryPropertyFlags want, VkMemoryPropertyFlags avoid)
{
	for (uint32_t i = 0; i < d->memprops.memoryTypeCount; i++)
		if ((bits & (1u << i)) && (d->memprops.memoryTypes[i].propertyFlags & want) == want &&
		    !(d->memprops.memoryTypes[i].propertyFlags & avoid))
			return (int)i;
	return -1;
}

/* ------------------------------------------------------------------ swapchain */
enum { MODE_LINEAR = 1, MODE_DIRECT, MODE_SHM, MODE_XCB };
static const char *mode_name(int m)
{
	return m == MODE_LINEAR ? "linear" : m == MODE_DIRECT ? "direct" : m == MODE_SHM ? "shm" : m == MODE_XCB ? "xcb" : "none";
}

struct img {
	VkImage image;
	VkDeviceMemory mem;
	VkBuffer buf; /* linear: exported dma-buf; shm/xcb: host-visible staging */
	VkDeviceMemory buf_mem;
	void *buf_map;
	int fd; /* exported memory fd (linear, direct) */
	struct wl_buffer *wlbuf;
	void *shm_map; /* this image's part of the shm pool */
	VkCommandBuffer cmd;
	VkFence fence;
	int busy;     /* compositor holds the buffer */
	int acquired; /* owned by the application */
	struct swapchain *sc;
};

struct swapchain {
	struct dev *d;
	struct surf *s;
	int mode;
	int retired;
	VkFormat format;
	int fidx;
	uint32_t fourcc;
	uint64_t modifier;
	VkExtent2D extent;
	VkPresentModeKHR present_mode;
	uint32_t stride; /* bytes per row of what the window system reads */
	uint64_t plane_offset;
	uint32_t count;
	struct img *imgs;
	VkCommandPool pool;
	uint32_t pool_family;
	int pool_valid;
	int shm_fd;
	void *shm_pool_map;
	size_t shm_pool_size;
	struct wl_shm_pool *shm_pool;
	struct wl_callback *frame_cb;
	int frame_pending;
	xcb_gcontext_t gc;
	uint8_t xdepth;
	uint32_t xmax_bytes;
	uint64_t frames;
	int params_result; /* 1 created, -1 failed, 0 waiting */
	struct wl_buffer *params_buffer;
};

static void buffer_release(void *data, struct wl_buffer *b)
{
	(void)b;
	struct img *im = data;
	im->busy = 0;
	st.releases++;
}
static const struct wl_buffer_listener buffer_listener = { buffer_release };

static void params_created(void *data, struct zwp_linux_buffer_params_v1 *p, struct wl_buffer *b)
{
	(void)p;
	struct swapchain *sc = data;
	sc->params_buffer = b;
	sc->params_result = 1;
}
static void params_failed(void *data, struct zwp_linux_buffer_params_v1 *p)
{
	(void)p;
	struct swapchain *sc = data;
	sc->params_result = -1;
}
static const struct zwp_linux_buffer_params_v1_listener params_listener = { params_created, params_failed };

static void frame_done(void *data, struct wl_callback *cb, uint32_t t)
{
	(void)t;
	struct swapchain *sc = data;
	wl_callback_destroy(cb);
	if (sc->frame_cb == cb) {
		sc->frame_cb = NULL;
		sc->frame_pending = 0;
	}
}
static const struct wl_callback_listener frame_listener = { frame_done };

static void fb_sync_output(void *data, struct wp_presentation_feedback *f, struct wl_output *o) { (void)data; (void)f; (void)o; }
static void fb_finish(struct fb *x)
{
	wp_presentation_feedback_destroy(x->f);
	wl_list_remove(&x->link);
	free(x);
}
static void fb_presented(void *data, struct wp_presentation_feedback *f, uint32_t sh, uint32_t sl, uint32_t ns,
			 uint32_t rh, uint32_t sqh, uint32_t sql, uint32_t flags)
{
	(void)f; (void)sh; (void)sl; (void)ns; (void)rh; (void)sqh; (void)sql; (void)flags;
	st.fb_presented++;
	fb_finish(data);
}
static void fb_discarded(void *data, struct wp_presentation_feedback *f)
{
	(void)f;
	st.fb_discarded++;
	fb_finish(data);
}
static const struct wp_presentation_feedback_listener fb_listener = { fb_sync_output, fb_presented, fb_discarded };

static void sc_free_images(struct swapchain *sc)
{
	struct dev *d = sc->d;
	VkDevice dv = d->device;
	for (uint32_t i = 0; sc->imgs && i < sc->count; i++) {
		struct img *im = &sc->imgs[i];
		if (im->fence) d->WaitForFences(dv, 1, &im->fence, VK_TRUE, 2000000000ull);
		if (im->wlbuf) wl_buffer_destroy(im->wlbuf);
		if (im->fd >= 0) close(im->fd);
		if (im->buf_map) d->UnmapMemory(dv, im->buf_mem);
		if (im->buf) d->DestroyBuffer(dv, im->buf, NULL);
		if (im->buf_mem) d->FreeMemory(dv, im->buf_mem, NULL);
		if (im->image) d->DestroyImage(dv, im->image, NULL);
		if (im->mem) d->FreeMemory(dv, im->mem, NULL);
		if (im->fence) d->DestroyFence(dv, im->fence, NULL);
	}
	if (sc->pool_valid) {
		d->DestroyCommandPool(dv, sc->pool, NULL);
		sc->pool_valid = 0;
	}
	if (sc->shm_pool) wl_shm_pool_destroy(sc->shm_pool);
	if (sc->shm_pool_map) munmap(sc->shm_pool_map, sc->shm_pool_size);
	if (sc->shm_fd >= 0) close(sc->shm_fd);
	sc->shm_pool = NULL;
	sc->shm_pool_map = NULL;
	sc->shm_fd = -1;
	free(sc->imgs);
	sc->imgs = NULL;
}

static VkResult alloc_bind_image(struct dev *d, struct img *im, int exportable)
{
	VkMemoryRequirements mr;
	d->GetImageMemoryRequirements(d->device, im->image, &mr);
	VkMemoryDedicatedAllocateInfo ded = { VK_STRUCTURE_TYPE_MEMORY_DEDICATED_ALLOCATE_INFO, NULL, im->image, VK_NULL_HANDLE };
	VkExportMemoryAllocateInfo ex = { VK_STRUCTURE_TYPE_EXPORT_MEMORY_ALLOCATE_INFO, &ded,
					  VK_EXTERNAL_MEMORY_HANDLE_TYPE_DMA_BUF_BIT_EXT };
	int t = mem_type(d, mr.memoryTypeBits, VK_MEMORY_PROPERTY_DEVICE_LOCAL_BIT, 0);
	if (t < 0)
		t = mem_type(d, mr.memoryTypeBits, 0, 0);
	VkMemoryAllocateInfo ai = { VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO, exportable ? (void *)&ex : (void *)&ded,
				    mr.size, (uint32_t)t };
	VkResult r = d->AllocateMemory(d->device, &ai, NULL, &im->mem);
	if (r != VK_SUCCESS)
		return r;
	return d->BindImageMemory(d->device, im->image, im->mem, 0);
}

static VkResult create_staging(struct dev *d, struct img *im, VkDeviceSize size, int export_dmabuf, int host)
{
	VkExternalMemoryHandleTypeFlagBits ht = VK_EXTERNAL_MEMORY_HANDLE_TYPE_DMA_BUF_BIT_EXT;
	const char *th = getenv("JNR_VKWSI_TEST_HANDLE");
	if (th && !strcmp(th, "opaque"))
		ht = VK_EXTERNAL_MEMORY_HANDLE_TYPE_OPAQUE_FD_BIT;
	VkExternalMemoryBufferCreateInfo eb = { VK_STRUCTURE_TYPE_EXTERNAL_MEMORY_BUFFER_CREATE_INFO, NULL, ht };
	VkBufferCreateInfo bi = { VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO, export_dmabuf ? &eb : NULL, 0, size,
				  VK_BUFFER_USAGE_TRANSFER_DST_BIT | VK_BUFFER_USAGE_TRANSFER_SRC_BIT,
				  VK_SHARING_MODE_EXCLUSIVE, 0, NULL };
	VkResult r = d->CreateBuffer(d->device, &bi, NULL, &im->buf);
	if (r != VK_SUCCESS)
		return r;
	VkMemoryRequirements mr;
	d->GetBufferMemoryRequirements(d->device, im->buf, &mr);
	int t = -1;
	if (host) {
		t = mem_type(d, mr.memoryTypeBits, VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT | VK_MEMORY_PROPERTY_HOST_CACHED_BIT, 0);
		if (t < 0)
			t = mem_type(d, mr.memoryTypeBits, VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT, 0);
	} else {
		t = mem_type(d, mr.memoryTypeBits, VK_MEMORY_PROPERTY_DEVICE_LOCAL_BIT, 0);
		if (t < 0)
			t = mem_type(d, mr.memoryTypeBits, 0, 0);
	}
	if (t < 0)
		return VK_ERROR_OUT_OF_DEVICE_MEMORY;
	VkMemoryDedicatedAllocateInfo ded = { VK_STRUCTURE_TYPE_MEMORY_DEDICATED_ALLOCATE_INFO, NULL, VK_NULL_HANDLE, im->buf };
	VkExportMemoryAllocateInfo ex = { VK_STRUCTURE_TYPE_EXPORT_MEMORY_ALLOCATE_INFO, &ded, ht };
	VkMemoryAllocateInfo ai = { VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO, export_dmabuf ? (void *)&ex : (void *)&ded,
				    mr.size, (uint32_t)t };
	if ((r = d->AllocateMemory(d->device, &ai, NULL, &im->buf_mem)) != VK_SUCCESS)
		return r;
	if ((r = d->BindBufferMemory(d->device, im->buf, im->buf_mem, 0)) != VK_SUCCESS)
		return r;
	if (host && (r = d->MapMemory(d->device, im->buf_mem, 0, VK_WHOLE_SIZE, 0, &im->buf_map)) != VK_SUCCESS)
		return r;
	if (export_dmabuf) {
		VkMemoryGetFdInfoKHR gi = { VK_STRUCTURE_TYPE_MEMORY_GET_FD_INFO_KHR, NULL, im->buf_mem, ht };
		if ((r = d->GetMemoryFdKHR(d->device, &gi, &im->fd)) != VK_SUCCESS)
			return r;
	}
	return VK_SUCCESS;
}

/* wl_buffer from a dma-buf; waits for the compositor's created/failed answer */
static int make_dmabuf_buffer(struct swapchain *sc, struct img *im)
{
	struct surf *s = sc->s;
	struct zwp_linux_buffer_params_v1 *p = zwp_linux_dmabuf_v1_create_params(s->dmabuf);
	zwp_linux_buffer_params_v1_add_listener(p, &params_listener, sc);
	zwp_linux_buffer_params_v1_add(p, im->fd, 0, (uint32_t)sc->plane_offset, sc->stride, (uint32_t)(sc->modifier >> 32),
				       (uint32_t)(sc->modifier & 0xffffffffu));
	sc->params_result = 0;
	sc->params_buffer = NULL;
	zwp_linux_buffer_params_v1_create(p, (int32_t)sc->extent.width, (int32_t)sc->extent.height, sc->fourcc, 0);
	while (sc->params_result == 0)
		if (wl_dispatch_timeout(s, 5000) <= 0)
			break;
	zwp_linux_buffer_params_v1_destroy(p);
	if (sc->params_result != 1)
		return -1;
	im->wlbuf = sc->params_buffer;
	wl_buffer_add_listener(im->wlbuf, &buffer_listener, im);
	return 0;
}

static VkResult create_app_image(struct dev *d, struct swapchain *sc, struct img *im, const VkSwapchainCreateInfoKHR *ci,
				 const uint64_t *mods, uint32_t nmods)
{
	VkImageCreateInfo ii = { VK_STRUCTURE_TYPE_IMAGE_CREATE_INFO };
	ii.flags = ci->flags & VK_SWAPCHAIN_CREATE_MUTABLE_FORMAT_BIT_KHR ? VK_IMAGE_CREATE_MUTABLE_FORMAT_BIT : 0;
	ii.imageType = VK_IMAGE_TYPE_2D;
	ii.format = sc->format;
	ii.extent = (VkExtent3D){ sc->extent.width, sc->extent.height, 1 };
	ii.mipLevels = 1;
	ii.arrayLayers = ci->imageArrayLayers ? ci->imageArrayLayers : 1;
	ii.samples = VK_SAMPLE_COUNT_1_BIT;
	ii.tiling = VK_IMAGE_TILING_OPTIMAL;
	ii.usage = ci->imageUsage | VK_IMAGE_USAGE_TRANSFER_SRC_BIT;
	ii.sharingMode = ci->imageSharingMode;
	ii.queueFamilyIndexCount = ci->queueFamilyIndexCount;
	ii.pQueueFamilyIndices = ci->pQueueFamilyIndices;
	ii.initialLayout = VK_IMAGE_LAYOUT_UNDEFINED;
	const void *chain = NULL;
	for (const VkBaseInStructure *e = ci->pNext; e; e = e->pNext)
		if (e->sType == VK_STRUCTURE_TYPE_IMAGE_FORMAT_LIST_CREATE_INFO)
			chain = e; /* mutable-format list; only this one struct is passed on (its pNext is the app's) */
	VkImageDrmFormatModifierListCreateInfoEXT ml = { VK_STRUCTURE_TYPE_IMAGE_DRM_FORMAT_MODIFIER_LIST_CREATE_INFO_EXT,
							 NULL, nmods, mods };
	VkExternalMemoryImageCreateInfo ei = { VK_STRUCTURE_TYPE_EXTERNAL_MEMORY_IMAGE_CREATE_INFO, &ml,
					       VK_EXTERNAL_MEMORY_HANDLE_TYPE_DMA_BUF_BIT_EXT };
	if (sc->mode == MODE_DIRECT) {
		ii.tiling = VK_IMAGE_TILING_DRM_FORMAT_MODIFIER_EXT;
		ml.pNext = chain;
		ii.pNext = &ei;
	} else {
		ii.pNext = chain;
	}
	VkResult r = d->CreateImage(d->device, &ii, NULL, &im->image);
	if (r != VK_SUCCESS)
		return r;
	return alloc_bind_image(d, im, sc->mode == MODE_DIRECT);
}

/* direct mode: modifiers that the ICD can export for this format/usage and that the compositor imports */
static uint32_t direct_modifiers(struct dev *d, struct swapchain *sc, const VkSwapchainCreateInfoKHR *ci, uint64_t *out,
				 uint32_t max)
{
	struct inst *in = d->in;
	if (!d->has_modifier || !d->has_dmabuf || !in->GetPhysicalDeviceFormatProperties2 ||
	    !in->GetPhysicalDeviceImageFormatProperties2)
		return 0;
	VkDrmFormatModifierPropertiesEXT mp[64];
	VkDrmFormatModifierPropertiesListEXT ml = { VK_STRUCTURE_TYPE_DRM_FORMAT_MODIFIER_PROPERTIES_LIST_EXT, NULL, 64, mp };
	VkFormatProperties2 fp = { VK_STRUCTURE_TYPE_FORMAT_PROPERTIES_2, &ml };
	in->GetPhysicalDeviceFormatProperties2(d->pd, sc->format, &fp);
	uint32_t n = 0;
	for (uint32_t i = 0; i < ml.drmFormatModifierCount && i < 64 && n < max; i++) {
		logf_("ICD modifier 0x%016" PRIx64 " planes %u features 0x%x compositor=%d", mp[i].drmFormatModifier,
		      mp[i].drmFormatModifierPlaneCount, mp[i].drmFormatModifierTilingFeatures,
		      compositor_has(sc->s, sc->fourcc, mp[i].drmFormatModifier));
		if (mp[i].drmFormatModifierPlaneCount != 1 || !compositor_has(sc->s, sc->fourcc, mp[i].drmFormatModifier))
			continue;
		VkPhysicalDeviceImageDrmFormatModifierInfoEXT mi = {
			VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_IMAGE_DRM_FORMAT_MODIFIER_INFO_EXT, NULL, mp[i].drmFormatModifier,
			VK_SHARING_MODE_EXCLUSIVE, 0, NULL };
		VkPhysicalDeviceExternalImageFormatInfo xi = { VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_EXTERNAL_IMAGE_FORMAT_INFO, &mi,
							       VK_EXTERNAL_MEMORY_HANDLE_TYPE_DMA_BUF_BIT_EXT };
		VkPhysicalDeviceImageFormatInfo2 fi = { VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_IMAGE_FORMAT_INFO_2, &xi, sc->format,
							VK_IMAGE_TYPE_2D, VK_IMAGE_TILING_DRM_FORMAT_MODIFIER_EXT,
							ci->imageUsage | VK_IMAGE_USAGE_TRANSFER_SRC_BIT, 0 };
		VkExternalImageFormatProperties xp = { VK_STRUCTURE_TYPE_EXTERNAL_IMAGE_FORMAT_PROPERTIES };
		VkImageFormatProperties2 ip = { VK_STRUCTURE_TYPE_IMAGE_FORMAT_PROPERTIES_2, &xp };
		if (in->GetPhysicalDeviceImageFormatProperties2(d->pd, &fi, &ip) != VK_SUCCESS)
			continue;
		if (!(xp.externalMemoryProperties.externalMemoryFeatures & VK_EXTERNAL_MEMORY_FEATURE_EXPORTABLE_BIT))
			continue;
		out[n++] = mp[i].drmFormatModifier;
	}
	return n;
}

/* JNR_VKWSI_MODE, else "mode=<m>" in /etc/jnr-vkwsi.conf (for the whole system) */
static char conf_mode[16];
static int env_mode(void)
{
	const char *m = getenv("JNR_VKWSI_MODE");
	if (!m || !*m) {
		FILE *f = fopen("/etc/jnr-vkwsi.conf", "r");
		char line[128];
		while (f && fgets(line, sizeof line, f))
			if (sscanf(line, " mode = %15[a-z]", conf_mode) == 1)
				m = conf_mode;
		if (f)
			fclose(f);
	}
	if (!m || !*m || !strcmp(m, "auto")) return 0;
	if (!strcmp(m, "linear")) return MODE_LINEAR;
	if (!strcmp(m, "direct")) return MODE_DIRECT;
	if (!strcmp(m, "shm")) return MODE_SHM;
	return 0;
}

static int linear_exportable(struct dev *d)
{
	const char *th = getenv("JNR_VKWSI_TEST_HANDLE");
	VkExternalMemoryHandleTypeFlagBits ht = th && !strcmp(th, "opaque") ? VK_EXTERNAL_MEMORY_HANDLE_TYPE_OPAQUE_FD_BIT :
					       VK_EXTERNAL_MEMORY_HANDLE_TYPE_DMA_BUF_BIT_EXT;
	if (!d->in->GetPhysicalDeviceExternalBufferProperties)
		return 0;
	VkPhysicalDeviceExternalBufferInfo bi = { VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_EXTERNAL_BUFFER_INFO, NULL, 0,
						   VK_BUFFER_USAGE_TRANSFER_DST_BIT | VK_BUFFER_USAGE_TRANSFER_SRC_BIT, ht };
	VkExternalBufferProperties bp = { VK_STRUCTURE_TYPE_EXTERNAL_BUFFER_PROPERTIES };
	d->in->GetPhysicalDeviceExternalBufferProperties(d->pd, &bi, &bp);
	logf_("dma-buf buffer export features 0x%x", bp.externalMemoryProperties.externalMemoryFeatures);
	return !!(bp.externalMemoryProperties.externalMemoryFeatures & VK_EXTERNAL_MEMORY_FEATURE_EXPORTABLE_BIT);
}

static VkResult build_mode(struct swapchain *sc, const VkSwapchainCreateInfoKHR *ci)
{
	struct dev *d = sc->d;
	struct surf *s = sc->s;
	VkResult r = VK_SUCCESS;
	uint64_t mods[64];
	uint32_t nmods = 0;
	int opaque = ci->compositeAlpha == VK_COMPOSITE_ALPHA_OPAQUE_BIT_KHR;
	sc->fourcc = opaque ? FORMATS[sc->fidx].opaque : FORMATS[sc->fidx].alpha;
	sc->modifier = MOD_INVALID;
	sc->plane_offset = 0;
	if (sc->mode == MODE_LINEAR) {
		if (!s->dmabuf) {
			snprintf(st.fallback_reason, sizeof st.fallback_reason, "linear:compositor_has_no_linux_dmabuf_v3");
			return VK_ERROR_FEATURE_NOT_PRESENT;
		}
		if (s->nmods && !compositor_has(s, sc->fourcc, MOD_LINEAR)) {
			snprintf(st.fallback_reason, sizeof st.fallback_reason,
				 "linear:compositor_does_not_advertise_fourcc_0x%08x_LINEAR", sc->fourcc);
			return VK_ERROR_FEATURE_NOT_PRESENT;
		}
		if (!d->has_dmabuf || !linear_exportable(d)) {
			snprintf(st.fallback_reason, sizeof st.fallback_reason, "linear:icd_cannot_export_dma_buf_buffer");
			return VK_ERROR_FEATURE_NOT_PRESENT;
		}
		sc->modifier = MOD_LINEAR;
		sc->stride = (sc->extent.width * 4 + LINEAR_PITCH_ALIGN - 1) & ~(LINEAR_PITCH_ALIGN - 1);
		const char *th = getenv("JNR_VKWSI_TEST_HANDLE"), *to = getenv("JNR_VKWSI_TEST_OFFSET");
		if (th && !strcmp(th, "opaque") && to) /* tests on a PC: lavapipe's OPAQUE_FD file starts with a 4 KiB header */
			sc->plane_offset = strtoull(to, NULL, 0);
	} else if (sc->mode == MODE_DIRECT) {
		if (!s->dmabuf || !(nmods = direct_modifiers(d, sc, ci, mods, 64))) {
			snprintf(st.fallback_reason, sizeof st.fallback_reason, "direct:%s",
				 !s->dmabuf ? "compositor_has_no_linux_dmabuf_v3" :
				 !d->has_modifier ? "icd_has_no_drm_format_modifier" : "no_common_exportable_modifier");
			return VK_ERROR_FEATURE_NOT_PRESENT;
		}
	} else if (sc->mode == MODE_SHM) {
		if (!s->shm) {
			snprintf(st.fallback_reason, sizeof st.fallback_reason, "shm:compositor_has_no_wl_shm");
			return VK_ERROR_FEATURE_NOT_PRESENT;
		}
		sc->stride = sc->extent.width * 4;
		/* wl_shm: ARGB8888 = 0, XRGB8888 = 1, others = fourcc */
		uint32_t bit = sc->fourcc == DRM_ARGB8888 ? 1 : sc->fourcc == DRM_XRGB8888 ? 2 : sc->fourcc == DRM_ABGR8888 ? 4 : 8;
		if (!(s->shm_formats & bit)) /* every compositor has ARGB/XRGB: swizzle RGBA there */
			sc->fourcc = opaque ? DRM_XRGB8888 : DRM_ARGB8888;
	} else { /* xcb */
		sc->stride = sc->extent.width * 4;
	}
	sc->imgs = calloc(sc->count, sizeof *sc->imgs);
	for (uint32_t i = 0; i < sc->count; i++) {
		sc->imgs[i].fd = -1;
		sc->imgs[i].sc = sc;
	}
	if (sc->mode == MODE_SHM) {
		sc->shm_pool_size = (size_t)sc->stride * sc->extent.height * sc->count;
		sc->shm_fd = memfd_create("jnr-vkwsi-shm", MFD_CLOEXEC);
		if (sc->shm_fd < 0 || ftruncate(sc->shm_fd, (off_t)sc->shm_pool_size) < 0)
			return VK_ERROR_OUT_OF_HOST_MEMORY;
		sc->shm_pool_map = mmap(NULL, sc->shm_pool_size, PROT_READ | PROT_WRITE, MAP_SHARED, sc->shm_fd, 0);
		if (sc->shm_pool_map == MAP_FAILED) {
			sc->shm_pool_map = NULL;
			return VK_ERROR_OUT_OF_HOST_MEMORY;
		}
		sc->shm_pool = wl_shm_create_pool(s->shm, sc->shm_fd, (int32_t)sc->shm_pool_size);
		wl_proxy_set_queue((struct wl_proxy *)sc->shm_pool, s->queue);
	}
	for (uint32_t i = 0; i < sc->count; i++) {
		struct img *im = &sc->imgs[i];
		if ((r = create_app_image(d, sc, im, ci, mods, nmods)) != VK_SUCCESS)
			return r;
		VkFenceCreateInfo fci = { VK_STRUCTURE_TYPE_FENCE_CREATE_INFO, NULL, VK_FENCE_CREATE_SIGNALED_BIT };
		if ((r = d->CreateFence(d->device, &fci, NULL, &im->fence)) != VK_SUCCESS)
			return r;
		if (sc->mode == MODE_LINEAR) {
			if ((r = create_staging(d, im, (VkDeviceSize)sc->stride * sc->extent.height, 1, 0)) != VK_SUCCESS)
				return r;
			if (make_dmabuf_buffer(sc, im)) {
				snprintf(st.fallback_reason, sizeof st.fallback_reason, "%s:compositor_%s_buffer_fourcc_0x%08x_mod_0x%" PRIx64,
					 mode_name(sc->mode), sc->params_result < 0 ? "failed" : "no_answer_for", sc->fourcc, sc->modifier);
				return VK_ERROR_FEATURE_NOT_PRESENT;
			}
		} else if (sc->mode == MODE_DIRECT) {
			VkImageDrmFormatModifierPropertiesEXT mp = { VK_STRUCTURE_TYPE_IMAGE_DRM_FORMAT_MODIFIER_PROPERTIES_EXT };
			if ((r = d->GetImageDrmFormatModifierPropertiesEXT(d->device, im->image, &mp)) != VK_SUCCESS)
				return r;
			VkImageSubresource sub = { VK_IMAGE_ASPECT_MEMORY_PLANE_0_BIT_EXT, 0, 0 };
			VkSubresourceLayout lay;
			d->GetImageSubresourceLayout(d->device, im->image, &sub, &lay);
			sc->modifier = mp.drmFormatModifier;
			sc->stride = (uint32_t)lay.rowPitch;
			sc->plane_offset = lay.offset;
			VkMemoryGetFdInfoKHR gi = { VK_STRUCTURE_TYPE_MEMORY_GET_FD_INFO_KHR, NULL, im->mem,
						    VK_EXTERNAL_MEMORY_HANDLE_TYPE_DMA_BUF_BIT_EXT };
			if ((r = d->GetMemoryFdKHR(d->device, &gi, &im->fd)) != VK_SUCCESS)
				return r;
			if (make_dmabuf_buffer(sc, im)) {
				snprintf(st.fallback_reason, sizeof st.fallback_reason, "%s:compositor_%s_buffer_fourcc_0x%08x_mod_0x%" PRIx64,
					 mode_name(sc->mode), sc->params_result < 0 ? "failed" : "no_answer_for", sc->fourcc, sc->modifier);
				return VK_ERROR_FEATURE_NOT_PRESENT;
			}
		} else {
			if ((r = create_staging(d, im, (VkDeviceSize)sc->stride * sc->extent.height, 0, 1)) != VK_SUCCESS)
				return r;
			if (sc->mode == MODE_SHM) {
				im->shm_map = (char *)sc->shm_pool_map + (size_t)i * sc->stride * sc->extent.height;
				uint32_t wf = sc->fourcc == DRM_ARGB8888 ? WL_SHM_FORMAT_ARGB8888 :
					      sc->fourcc == DRM_XRGB8888 ? WL_SHM_FORMAT_XRGB8888 : sc->fourcc;
				im->wlbuf = wl_shm_pool_create_buffer(sc->shm_pool, (int32_t)(i * sc->stride * sc->extent.height),
								      (int32_t)sc->extent.width, (int32_t)sc->extent.height,
								      (int32_t)sc->stride, wf);
				wl_buffer_add_listener(im->wlbuf, &buffer_listener, im);
			}
		}
	}
	return VK_SUCCESS;
}

static VKAPI_ATTR VkResult VKAPI_CALL l_CreateSwapchainKHR(VkDevice device, const VkSwapchainCreateInfoKHR *ci,
							   const VkAllocationCallbacks *a, VkSwapchainKHR *out)
{
	struct dev *d = dev_of(device);
	struct surf *s = our_surface(ci->surface);
	if (!s)
		return d->CreateSwapchainKHR(device, ci, a, out);
	int fidx = format_index(ci->imageFormat);
	if (fidx < 0) {
		set_error("unsupported_format_%d", (int)ci->imageFormat);
		return VK_ERROR_INITIALIZATION_FAILED;
	}
	if (ci->oldSwapchain) {
		struct swapchain *old = (struct swapchain *)(uintptr_t)ci->oldSwapchain;
		old->retired = 1;
	}
	struct swapchain *sc = calloc(1, sizeof *sc);
	sc->d = d;
	sc->s = s;
	sc->format = ci->imageFormat;
	sc->fidx = fidx;
	sc->extent = ci->imageExtent;
	sc->present_mode = ci->presentMode;
	sc->count = ci->minImageCount < 2 ? 2 : ci->minImageCount;
	sc->shm_fd = -1;
	VkResult r = VK_ERROR_INITIALIZATION_FAILED;
	char reasons[480] = "";
	if (s->platform == PLAT_WAYLAND) {
		if (surf_wl_init(s)) {
			free(sc);
			return VK_ERROR_SURFACE_LOST_KHR;
		}
		int forced = env_mode();
		/* direct (zero copy) first, only when the compositor advertises a modifier the ICD can export for this
		 * format/usage.  In our test on the Nano, mutter advertised LINEAR but refused the exported linear buffer,
		 * while direct with NVIDIA block-linear 0x03000000000fe014 was accepted and showed the right picture */
		int order[4] = { MODE_DIRECT, MODE_LINEAR, MODE_SHM, 0 };
		if (forced) {
			order[0] = forced;
			order[1] = 0;
		}
		for (int k = 0; order[k]; k++) {
			sc->mode = order[k];
			r = build_mode(sc, ci);
			if (r == VK_SUCCESS)
				break;
			logf_("mode %s unavailable (VkResult %d, %s); %s", mode_name(sc->mode), r, st.fallback_reason,
			      order[k + 1] ? "trying next" : "no mode left");
			if (r != VK_ERROR_FEATURE_NOT_PRESENT || !order[k + 1])
				set_error("mode_%s_failed_%d", mode_name(sc->mode), r);
			if (r != VK_ERROR_FEATURE_NOT_PRESENT)
				snprintf(st.fallback_reason, sizeof st.fallback_reason, "%s:vkresult_%d", mode_name(sc->mode), r);
			size_t rl = strlen(reasons);
			snprintf(reasons + rl, sizeof reasons - rl, "%s%s", rl ? "," : "", st.fallback_reason);
			st.mode_fallbacks++;
			sc_free_images(sc);
		}
	} else {
		sc->mode = MODE_XCB;
		sc->extent = ci->imageExtent;
		VkExtent2D e;
		if (x_geometry(s, &e, &sc->xdepth) == VK_SUCCESS) {
			r = build_mode(sc, ci);
			sc->gc = xcb_generate_id(s->xc);
			xcb_create_gc(s->xc, sc->gc, s->xwin, 0, NULL);
			uint32_t maxreq = xcb_get_maximum_request_length(s->xc);
			sc->xmax_bytes = maxreq > (1u << 20) ? (1u << 22) : maxreq * 4u;
		} else
			r = VK_ERROR_SURFACE_LOST_KHR;
	}
	if (r != VK_SUCCESS) {
		sc_free_images(sc);
		free(sc);
		return r;
	}
	if (s->platform == PLAT_WAYLAND && reasons[0]) /* every mode that was passed over, in order */
		snprintf(st.fallback_reason, sizeof st.fallback_reason, "%s", reasons);
	s->current = sc;
	st.swapchains++;
	snprintf(st.mode, sizeof st.mode, "%s", mode_name(sc->mode));
	snprintf(st.platform, sizeof st.platform, "%s", s->platform == PLAT_WAYLAND ? "wayland" : s->platform == PLAT_XCB ? "xcb" : "xlib");
	st.format = sc->format;
	st.fourcc = sc->fourcc;
	st.modifier = sc->modifier;
	st.stride = sc->stride;
	st.width = sc->extent.width;
	st.height = sc->extent.height;
	st.images = sc->count;
	logf_("swapchain %ux%u format %d x%u images, mode %s fourcc 0x%08x modifier 0x%016" PRIx64 " stride %u present_mode %d",
	      sc->extent.width, sc->extent.height, sc->format, sc->count, mode_name(sc->mode), sc->fourcc, sc->modifier,
	      sc->stride, sc->present_mode);
	stats_write();
	*out = (VkSwapchainKHR)(uintptr_t)sc;
	return VK_SUCCESS;
}

static VKAPI_ATTR void VKAPI_CALL l_DestroySwapchainKHR(VkDevice device, VkSwapchainKHR h, const VkAllocationCallbacks *a)
{
	if (!h)
		return;
	struct dev *d = dev_of(device);
	if (!d->active) {
		d->DestroySwapchainKHR(device, h, a);
		return;
	}
	struct swapchain *sc = (struct swapchain *)(uintptr_t)h;
	struct surf *s = sc->s;
	if (s->platform == PLAT_WAYLAND) {
		/* collect outstanding presentation feedback and releases for the statistics */
		wl_display_roundtrip_queue(s->dpy, s->queue);
		if (sc->frame_cb) {
			wl_callback_destroy(sc->frame_cb);
			sc->frame_cb = NULL;
		}
	} else if (sc->gc) {
		xcb_free_gc(s->xc, sc->gc);
		xcb_flush(s->xc);
	}
	sc_free_images(sc);
	if (s->current == sc)
		s->current = NULL;
	stats_write();
	free(sc);
}

static VKAPI_ATTR VkResult VKAPI_CALL l_GetSwapchainImagesKHR(VkDevice device, VkSwapchainKHR h, uint32_t *count, VkImage *imgs)
{
	struct dev *d = dev_of(device);
	if (!d->active)
		return d->GetSwapchainImagesKHR(device, h, count, imgs);
	struct swapchain *sc = (struct swapchain *)(uintptr_t)h;
	if (!imgs) {
		*count = sc->count;
		return VK_SUCCESS;
	}
	uint32_t k = *count < sc->count ? *count : sc->count;
	for (uint32_t i = 0; i < k; i++)
		imgs[i] = sc->imgs[i].image;
	*count = k;
	return k < sc->count ? VK_INCOMPLETE : VK_SUCCESS;
}

static VkResult signal_acquire(struct dev *d, VkSemaphore sem, VkFence fence)
{
	VkResult r = VK_SUCCESS;
	int need_submit = 0;
	if (sem) {
		VkImportSemaphoreFdInfoKHR ii = { VK_STRUCTURE_TYPE_IMPORT_SEMAPHORE_FD_INFO_KHR, NULL, sem,
						  VK_SEMAPHORE_IMPORT_TEMPORARY_BIT, VK_EXTERNAL_SEMAPHORE_HANDLE_TYPE_SYNC_FD_BIT, -1 };
		if (!(d->sem_import_syncfd && d->ImportSemaphoreFdKHR(d->device, &ii) == VK_SUCCESS))
			need_submit = 1;
	}
	if (fence && !need_submit) {
		VkImportFenceFdInfoKHR fi = { VK_STRUCTURE_TYPE_IMPORT_FENCE_FD_INFO_KHR, NULL, fence,
					      VK_FENCE_IMPORT_TEMPORARY_BIT, VK_EXTERNAL_FENCE_HANDLE_TYPE_SYNC_FD_BIT, -1 };
		if (!(d->fence_import_syncfd && d->ImportFenceFdKHR(d->device, &fi) == VK_SUCCESS))
			need_submit = 1;
	}
	if (!need_submit) {
		st.acquire_import++;
		return VK_SUCCESS;
	}
	/* fallback: an empty submission on a queue the application created (the image is already idle) */
	pthread_mutex_lock(&d->qlock);
	VkQueue q = d->nqueues ? d->queues[0].q : VK_NULL_HANDLE;
	pthread_mutex_unlock(&d->qlock);
	if (!q) {
		set_error("acquire_without_any_queue");
		return VK_ERROR_INITIALIZATION_FAILED;
	}
	VkSubmitInfo si = { VK_STRUCTURE_TYPE_SUBMIT_INFO };
	si.signalSemaphoreCount = sem ? 1 : 0;
	si.pSignalSemaphores = &sem;
	r = d->QueueSubmit(q, 1, &si, fence);
	st.acquire_submit++;
	return r;
}

static uint64_t now_ns(void)
{
	struct timespec t;
	clock_gettime(CLOCK_MONOTONIC, &t);
	return (uint64_t)t.tv_sec * 1000000000ull + (uint64_t)t.tv_nsec;
}

static VkResult acquire(struct dev *d, struct swapchain *sc, uint64_t timeout, VkSemaphore sem, VkFence fence, uint32_t *idx)
{
	if (sc->retired)
		return VK_ERROR_OUT_OF_DATE_KHR;
	uint64_t end = timeout == UINT64_MAX ? UINT64_MAX : now_ns() + timeout;
	for (;;) {
		if (sc->mode != MODE_XCB && wl_display_dispatch_queue_pending(sc->s->dpy, sc->s->queue) < 0)
			return VK_ERROR_SURFACE_LOST_KHR;
		for (uint32_t i = 0; i < sc->count; i++) {
			struct img *im = &sc->imgs[i];
			if (!im->busy && !im->acquired) {
				im->acquired = 1;
				*idx = i;
				return signal_acquire(d, sem, fence);
			}
		}
		if (sc->mode == MODE_XCB) /* never busy after put_image: every image acquired by the application */
			return timeout ? VK_TIMEOUT : VK_NOT_READY;
		uint64_t t = now_ns();
		if (timeout == 0)
			return VK_NOT_READY;
		if (end != UINT64_MAX && t >= end)
			return VK_TIMEOUT;
		int ms = end == UINT64_MAX ? 1000 : (int)((end - t) / 1000000ull) + 1;
		if (wl_dispatch_timeout(sc->s, ms) < 0)
			return VK_ERROR_SURFACE_LOST_KHR;
	}
}

static VKAPI_ATTR VkResult VKAPI_CALL l_AcquireNextImageKHR(VkDevice device, VkSwapchainKHR h, uint64_t timeout,
							    VkSemaphore sem, VkFence fence, uint32_t *idx)
{
	struct dev *d = dev_of(device);
	if (!d->active)
		return d->AcquireNextImageKHR(device, h, timeout, sem, fence, idx);
	return acquire(d, (struct swapchain *)(uintptr_t)h, timeout, sem, fence, idx);
}

static VKAPI_ATTR VkResult VKAPI_CALL l_AcquireNextImage2KHR(VkDevice device, const VkAcquireNextImageInfoKHR *ai, uint32_t *idx)
{
	struct dev *d = dev_of(device);
	if (!d->active)
		return d->AcquireNextImage2KHR(device, ai, idx);
	return acquire(d, (struct swapchain *)(uintptr_t)ai->swapchain, ai->timeout, ai->semaphore, ai->fence, idx);
}

static VkResult ensure_pool(struct swapchain *sc, uint32_t family)
{
	struct dev *d = sc->d;
	if (sc->pool_valid && sc->pool_family == family)
		return VK_SUCCESS;
	if (sc->pool_valid) {
		d->DeviceWaitIdle(d->device);
		d->DestroyCommandPool(d->device, sc->pool, NULL);
		sc->pool_valid = 0;
	}
	VkCommandPoolCreateInfo pci = { VK_STRUCTURE_TYPE_COMMAND_POOL_CREATE_INFO, NULL,
					VK_COMMAND_POOL_CREATE_RESET_COMMAND_BUFFER_BIT, family };
	VkResult r = d->CreateCommandPool(d->device, &pci, NULL, &sc->pool);
	if (r != VK_SUCCESS)
		return r;
	sc->pool_valid = 1;
	sc->pool_family = family;
	for (uint32_t i = 0; i < sc->count; i++) {
		VkCommandBufferAllocateInfo ai = { VK_STRUCTURE_TYPE_COMMAND_BUFFER_ALLOCATE_INFO, NULL, sc->pool,
						   VK_COMMAND_BUFFER_LEVEL_PRIMARY, 1 };
		if ((r = d->AllocateCommandBuffers(d->device, &ai, &sc->imgs[i].cmd)) != VK_SUCCESS)
			return r;
		/* dispatchable object created below the loader trampoline: let the loader set its dispatch data */
		if (d->set_loader_data)
			d->set_loader_data(d->device, sc->imgs[i].cmd);
		else
			*(void **)sc->imgs[i].cmd = *(void **)d->device;
	}
	return VK_SUCCESS;
}

/* record: image (PRESENT_SRC) -> buffer (row length = stride/4), image back to PRESENT_SRC */
static VkResult record_copy(struct swapchain *sc, struct img *im, VkBuffer dst)
{
	struct dev *d = sc->d;
	VkCommandBuffer cb = im->cmd;
	d->ResetCommandBuffer(cb, 0);
	VkCommandBufferBeginInfo bi = { VK_STRUCTURE_TYPE_COMMAND_BUFFER_BEGIN_INFO, NULL,
					VK_COMMAND_BUFFER_USAGE_ONE_TIME_SUBMIT_BIT, NULL };
	VkResult r = d->BeginCommandBuffer(cb, &bi);
	if (r != VK_SUCCESS)
		return r;
	VkImageMemoryBarrier b = { VK_STRUCTURE_TYPE_IMAGE_MEMORY_BARRIER };
	b.srcAccessMask = VK_ACCESS_MEMORY_WRITE_BIT;
	b.dstAccessMask = VK_ACCESS_TRANSFER_READ_BIT;
	b.oldLayout = VK_IMAGE_LAYOUT_PRESENT_SRC_KHR;
	b.newLayout = VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL;
	b.srcQueueFamilyIndex = b.dstQueueFamilyIndex = VK_QUEUE_FAMILY_IGNORED;
	b.image = im->image;
	b.subresourceRange = (VkImageSubresourceRange){ VK_IMAGE_ASPECT_COLOR_BIT, 0, 1, 0, 1 };
	d->CmdPipelineBarrier(cb, VK_PIPELINE_STAGE_ALL_COMMANDS_BIT, VK_PIPELINE_STAGE_TRANSFER_BIT, 0, 0, NULL, 0, NULL, 1, &b);
	VkBufferImageCopy c = { 0 };
	c.bufferRowLength = sc->stride / 4;
	c.imageSubresource = (VkImageSubresourceLayers){ VK_IMAGE_ASPECT_COLOR_BIT, 0, 0, 1 };
	c.imageExtent = (VkExtent3D){ sc->extent.width, sc->extent.height, 1 };
	d->CmdCopyImageToBuffer(cb, im->image, VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL, dst, 1, &c);
	b.srcAccessMask = VK_ACCESS_TRANSFER_READ_BIT;
	b.dstAccessMask = 0;
	b.oldLayout = VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL;
	b.newLayout = VK_IMAGE_LAYOUT_PRESENT_SRC_KHR;
	VkBufferMemoryBarrier bb = { VK_STRUCTURE_TYPE_BUFFER_MEMORY_BARRIER, NULL, VK_ACCESS_TRANSFER_WRITE_BIT,
				     VK_ACCESS_HOST_READ_BIT | VK_ACCESS_MEMORY_READ_BIT, VK_QUEUE_FAMILY_IGNORED,
				     VK_QUEUE_FAMILY_IGNORED, dst, 0, VK_WHOLE_SIZE };
	d->CmdPipelineBarrier(cb, VK_PIPELINE_STAGE_TRANSFER_BIT, VK_PIPELINE_STAGE_HOST_BIT | VK_PIPELINE_STAGE_BOTTOM_OF_PIPE_BIT,
			      0, 0, NULL, 1, &bb, 1, &b);
	return d->EndCommandBuffer(cb);
}

/* PPM (RGB) of what the window system reads; bgra: byte order B,G,R,A (else R,G,B,A) */
static void dump_ppm(const char *path, const uint8_t *px, uint32_t w, uint32_t h, uint32_t stride, int rgba)
{
	char tmp[4096];
	snprintf(tmp, sizeof tmp, "%s.tmp%d", path, (int)getpid());
	FILE *f = fopen(tmp, "wb");
	if (!f)
		return;
	fprintf(f, "P6\n%u %u\n255\n", w, h);
	uint8_t *row = malloc((size_t)w * 3);
	for (uint32_t y = 0; y < h; y++) {
		const uint8_t *s = px + (size_t)y * stride;
		for (uint32_t x = 0; x < w; x++) {
			row[3 * x + 0] = rgba ? s[4 * x + 0] : s[4 * x + 2];
			row[3 * x + 1] = s[4 * x + 1];
			row[3 * x + 2] = rgba ? s[4 * x + 2] : s[4 * x + 0];
		}
		fwrite(row, 1, (size_t)w * 3, f);
	}
	free(row);
	fclose(f);
	rename(tmp, path);
}

/* JNR_VKWSI_DUMP_FRAME: up to four frame numbers ("60,240"); a "%d" in JNR_VKWSI_DUMP becomes the frame number */
static char dump_path_buf[4096];
static const char *dump_due(struct swapchain *sc)
{
	const char *p = getenv("JNR_VKWSI_DUMP");
	if (!p || !*p)
		return NULL;
	if (!st.dump_parsed) {
		const char *n = getenv("JNR_VKWSI_DUMP_FRAME");
		char *e;
		for (n = n && *n ? n : "30"; *n && st.ndump_frames < 4; n = *e ? e + 1 : e) {
			long v = strtol(n, &e, 10);
			if (e == n)
				break;
			st.dump_frames[st.ndump_frames++] = (int)v;
		}
		st.dump_frame = st.ndump_frames ? st.dump_frames[0] : -1;
		st.dump_parsed = 1;
	}
	for (int i = 0; i < st.ndump_frames; i++)
		if (sc->frames == (uint64_t)st.dump_frames[i]) {
			const char *pc = strstr(p, "%d");
			if (pc)
				snprintf(dump_path_buf, sizeof dump_path_buf, "%.*s%d%s", (int)(pc - p), p, st.dump_frames[i], pc + 2);
			else
				snprintf(dump_path_buf, sizeof dump_path_buf, "%s", p);
			return dump_path_buf;
		}
	return NULL;
}

static void dump_linear(struct swapchain *sc, struct img *im, const char *path)
{
	size_t size = (size_t)sc->plane_offset + (size_t)sc->stride * sc->extent.height;
	int rgba = sc->fourcc == DRM_XBGR8888 || sc->fourcc == DRM_ABGR8888;
	const char *via = getenv("JNR_VKWSI_DUMP_VIA"); /* "vkmap": read through vkMapMemory instead of the fd */
	void *m = via && !strcmp(via, "vkmap") ? MAP_FAILED : mmap(NULL, size, PROT_READ, MAP_SHARED, im->fd, 0);
	if (m != MAP_FAILED) {
		struct dma_buf_sync_ s = { DMA_BUF_SYNC_START_ | DMA_BUF_SYNC_READ_ };
		int sync = ioctl(im->fd, DMA_BUF_IOCTL_SYNC_, &s) == 0;
		dump_ppm(path, (uint8_t *)m + sc->plane_offset, sc->extent.width, sc->extent.height, sc->stride, rgba);
		s.flags = DMA_BUF_SYNC_END_ | DMA_BUF_SYNC_READ_;
		if (sync)
			ioctl(im->fd, DMA_BUF_IOCTL_SYNC_, &s);
		munmap(m, size);
		snprintf(st.dump_method, sizeof st.dump_method, sync ? "dmabuf_mmap_sync" : "dmabuf_mmap");
		st.dumped++;
		return;
	}
	void *vm = NULL;
	if (sc->d->MapMemory(sc->d->device, im->buf_mem, 0, VK_WHOLE_SIZE, 0, &vm) == VK_SUCCESS) {
		dump_ppm(path, vm, sc->extent.width, sc->extent.height, sc->stride, rgba);
		sc->d->UnmapMemory(sc->d->device, im->buf_mem);
		snprintf(st.dump_method, sizeof st.dump_method, "vk_map_of_exported_memory");
		st.dumped++;
		return;
	}
	snprintf(st.dump_method, sizeof st.dump_method, "unavailable_mmap_errno_%d", errno);
}

/* direct mode dump: GPU copy of the presented image into a temporary host buffer (layout-independent) */
static void dump_direct(struct swapchain *sc, struct img *im, VkQueue q, const char *path)
{
	struct dev *d = sc->d;
	struct img tmp = { 0 };
	tmp.fd = -1;
	uint32_t saved = sc->stride;
	sc->stride = sc->extent.width * 4;
	if (create_staging(d, &tmp, (VkDeviceSize)sc->stride * sc->extent.height, 0, 1) == VK_SUCCESS &&
	    record_copy(sc, im, tmp.buf) == VK_SUCCESS) {
		VkSubmitInfo si = { VK_STRUCTURE_TYPE_SUBMIT_INFO };
		si.commandBufferCount = 1;
		si.pCommandBuffers = &im->cmd;
		d->ResetFences(d->device, 1, &im->fence);
		if (d->QueueSubmit(q, 1, &si, im->fence) == VK_SUCCESS &&
		    d->WaitForFences(d->device, 1, &im->fence, VK_TRUE, 5000000000ull) == VK_SUCCESS) {
			VkMappedMemoryRange mr = { VK_STRUCTURE_TYPE_MAPPED_MEMORY_RANGE, NULL, tmp.buf_mem, 0, VK_WHOLE_SIZE };
			d->InvalidateMappedMemoryRanges(d->device, 1, &mr);
			dump_ppm(path, tmp.buf_map, sc->extent.width, sc->extent.height, sc->stride, FORMATS[sc->fidx].rgba);
			snprintf(st.dump_method, sizeof st.dump_method, "gpu_copy_of_presented_image");
			st.dumped++;
		}
	}
	sc->stride = saved;
	if (tmp.buf_map) d->UnmapMemory(d->device, tmp.buf_mem);
	if (tmp.buf) d->DestroyBuffer(d->device, tmp.buf, NULL);
	if (tmp.buf_mem) d->FreeMemory(d->device, tmp.buf_mem, NULL);
}

static void swizzle_copy(uint8_t *dst, const uint8_t *src, size_t n, int swap)
{
	if (!swap) {
		memcpy(dst, src, n);
		return;
	}
	for (size_t i = 0; i + 3 < n; i += 4) {
		dst[i + 0] = src[i + 2];
		dst[i + 1] = src[i + 1];
		dst[i + 2] = src[i + 0];
		dst[i + 3] = src[i + 3];
	}
}

/* CPU cost per present: fence wait (GPU copy), CPU copy/swizzle (shm, xcb; 0 for linear/direct) and the whole present
 * call (dump frames add their readback to the whole-present figure only) */
static void time_rec(uint64_t t0, uint64_t t1, uint64_t t2, uint64_t t3)
{
	uint64_t cpu = (t2 - t1) / 1000;
	st.t_fence_us += (t1 - t0) / 1000;
	st.t_cpu_us += cpu;
	if (cpu > st.t_cpu_max_us)
		st.t_cpu_max_us = cpu;
	st.t_present_us += (t3 - t0) / 1000;
	st.timed++;
}

static VkResult present_one(struct dev *d, VkQueue q, struct swapchain *sc, uint32_t idx, const VkSemaphore *waits,
			    uint32_t nwaits)
{
	struct surf *s = sc->s;
	if (idx >= sc->count || !sc->imgs[idx].acquired)
		return VK_ERROR_INITIALIZATION_FAILED;
	struct img *im = &sc->imgs[idx];
	uint32_t family = 0;
	if (!queue_family(d, q, &family))
		family = 0;
	VkResult r = ensure_pool(sc, family);
	if (r != VK_SUCCESS)
		return r;
	uint64_t t0 = now_ns(), t1, t2;
	int copy = sc->mode != MODE_DIRECT;
	if (copy && (r = record_copy(sc, im, im->buf)) != VK_SUCCESS)
		return r;
	VkPipelineStageFlags stages[16];
	for (uint32_t i = 0; i < nwaits && i < 16; i++)
		stages[i] = VK_PIPELINE_STAGE_ALL_COMMANDS_BIT;
	VkSubmitInfo si = { VK_STRUCTURE_TYPE_SUBMIT_INFO };
	si.waitSemaphoreCount = nwaits;
	si.pWaitSemaphores = waits;
	si.pWaitDstStageMask = stages;
	si.commandBufferCount = copy ? 1 : 0;
	si.pCommandBuffers = &im->cmd;
	d->ResetFences(d->device, 1, &im->fence);
	if ((r = d->QueueSubmit(q, 1, &si, im->fence)) != VK_SUCCESS)
		return r;
	/* the window system gets the buffer only after the GPU finished writing it */
	if ((r = d->WaitForFences(d->device, 1, &im->fence, VK_TRUE, 10000000000ull)) != VK_SUCCESS) {
		set_error("present_fence_wait_%d", r);
		return r == VK_TIMEOUT ? VK_ERROR_DEVICE_LOST : r;
	}
	im->acquired = 0;
	t1 = now_ns();
	const char *dump = dump_due(sc);
	if (copy && sc->mode != MODE_LINEAR) {
		VkMappedMemoryRange mr = { VK_STRUCTURE_TYPE_MAPPED_MEMORY_RANGE, NULL, im->buf_mem, 0, VK_WHOLE_SIZE };
		d->InvalidateMappedMemoryRanges(d->device, 1, &mr);
	}
	size_t bytes = (size_t)sc->stride * sc->extent.height;
	if (sc->mode == MODE_XCB) {
		int swap = FORMATS[sc->fidx].rgba;
		uint8_t *src = im->buf_map;
		if (swap) {
			uint8_t *t = malloc(bytes);
			swizzle_copy(t, src, bytes, 1);
			src = t;
		}
		uint32_t rows = sc->xmax_bytes > 64 ? (sc->xmax_bytes - 64) / sc->stride : 1;
		if (!rows)
			rows = 1;
		for (uint32_t y = 0; y < sc->extent.height; y += rows) {
			uint32_t n = sc->extent.height - y < rows ? sc->extent.height - y : rows;
			xcb_put_image(s->xc, XCB_IMAGE_FORMAT_Z_PIXMAP, s->xwin, sc->gc, (uint16_t)sc->extent.width,
				      (uint16_t)n, 0, (int16_t)y, 0, sc->xdepth ? sc->xdepth : 24, n * sc->stride,
				      src + (size_t)y * sc->stride);
		}
		xcb_flush(s->xc);
		if (dump) {
			dump_ppm(dump, src, sc->extent.width, sc->extent.height, sc->stride, 0);
			snprintf(st.dump_method, sizeof st.dump_method, "x_put_image_source");
			st.dumped++;
		}
		if (swap)
			free(src);
		t2 = now_ns();
		time_rec(t0, t1, t2, t2);
		st.put_images++;
		sc->frames++;
		/* a round trip now and then keeps the client from running far ahead of the X server */
		if ((sc->frames & 15) == 0)
			free(xcb_get_input_focus_reply(s->xc, xcb_get_input_focus(s->xc), NULL));
		return xcb_connection_has_error(s->xc) ? VK_ERROR_SURFACE_LOST_KHR : VK_SUCCESS;
	}
	if (sc->mode == MODE_SHM) {
		int swap = FORMATS[sc->fidx].rgba && !(sc->fourcc == DRM_ABGR8888 || sc->fourcc == DRM_XBGR8888);
		swizzle_copy(im->shm_map, im->buf_map, bytes, swap);
		t2 = now_ns();
		if (dump) {
			dump_ppm(dump, im->shm_map, sc->extent.width, sc->extent.height, sc->stride,
				 sc->fourcc == DRM_ABGR8888 || sc->fourcc == DRM_XBGR8888);
			snprintf(st.dump_method, sizeof st.dump_method, "wl_shm_memory");
			st.dumped++;
		}
	} else if ((t2 = now_ns()), dump) {
		if (sc->mode == MODE_LINEAR)
			dump_linear(sc, im, dump);
		else
			dump_direct(sc, im, q, dump);
	}
	/* FIFO: one commit per compositor frame (bounded wait, so a hidden window cannot hang the application) */
	if (sc->present_mode == VK_PRESENT_MODE_FIFO_KHR || sc->present_mode == VK_PRESENT_MODE_FIFO_RELAXED_KHR) {
		uint64_t end = now_ns() + 250000000ull;
		while (sc->frame_pending) {
			uint64_t t = now_ns();
			if (t >= end) {
				st.frame_cb_timeouts++;
				break;
			}
			if (wl_dispatch_timeout(s, (int)((end - t) / 1000000ull) + 1) < 0)
				return VK_ERROR_SURFACE_LOST_KHR;
		}
		if (sc->frame_cb) {
			wl_callback_destroy(sc->frame_cb);
			sc->frame_cb = NULL;
		}
		sc->frame_cb = wl_surface_frame(s->surf_wrap);
		wl_callback_add_listener(sc->frame_cb, &frame_listener, sc);
		sc->frame_pending = 1;
	}
	if (s->presentation) {
		struct fb *x = calloc(1, sizeof *x);
		x->f = wp_presentation_feedback(s->presentation, s->surf_wrap);
		wl_list_insert(&s->feedbacks, &x->link);
		wp_presentation_feedback_add_listener(x->f, &fb_listener, x);
	}
	im->busy = 1;
	wl_surface_attach(s->surf_wrap, im->wlbuf, 0, 0);
	wl_surface_damage_buffer(s->surf_wrap, 0, 0, INT32_MAX, INT32_MAX);
	wl_surface_commit(s->surf_wrap);
	if (wl_display_flush(s->dpy) < 0 && errno != EAGAIN)
		return VK_ERROR_SURFACE_LOST_KHR;
	time_rec(t0, t1, t2, now_ns());
	st.commits++;
	sc->frames++;
	return VK_SUCCESS;
}

static VKAPI_ATTR VkResult VKAPI_CALL l_QueuePresentKHR(VkQueue q, const VkPresentInfoKHR *pi)
{
	struct dev *d = dev_of(q);
	if (!d->active)
		return d->QueuePresentKHR(q, pi);
	VkResult all = VK_SUCCESS;
	for (uint32_t i = 0; i < pi->swapchainCount; i++) {
		struct swapchain *sc = (struct swapchain *)(uintptr_t)pi->pSwapchains[i];
		VkResult r = present_one(d, q, sc, pi->pImageIndices[i], i == 0 ? pi->pWaitSemaphores : NULL,
					 i == 0 ? pi->waitSemaphoreCount : 0);
		st.presents++;
		if (r == VK_SUCCESS && sc->retired)
			r = VK_ERROR_OUT_OF_DATE_KHR;
		if (pi->pResults)
			pi->pResults[i] = r;
		if (r != VK_SUCCESS && all == VK_SUCCESS)
			all = r;
		if ((st.presents % 60) == 0 || dump_due(sc) || st.presents < 3)
			stats_write();
	}
	return all;
}

/* ------------------------------------------------------------------ proc address tables */
#define F(n) { "vk" #n, (PFN_vkVoidFunction)l_##n }
static const struct { const char *name; PFN_vkVoidFunction fn; } INST_FUNCS[] = {
	F(CreateInstance), F(DestroyInstance), F(CreateDevice), F(CreateWaylandSurfaceKHR), F(CreateXcbSurfaceKHR),
	F(CreateXlibSurfaceKHR), F(DestroySurfaceKHR), F(GetPhysicalDeviceSurfaceSupportKHR),
	F(GetPhysicalDeviceSurfaceCapabilitiesKHR), F(GetPhysicalDeviceSurfaceCapabilities2KHR),
	F(GetPhysicalDeviceSurfaceFormatsKHR), F(GetPhysicalDeviceSurfaceFormats2KHR),
	F(GetPhysicalDeviceSurfacePresentModesKHR), F(GetPhysicalDevicePresentRectanglesKHR),
	F(GetPhysicalDeviceWaylandPresentationSupportKHR), F(GetPhysicalDeviceXcbPresentationSupportKHR),
	F(GetPhysicalDeviceXlibPresentationSupportKHR),
};
static const struct { const char *name; PFN_vkVoidFunction fn; } DEV_FUNCS_TABLE[] = {
	F(DestroyDevice), F(GetDeviceQueue), F(GetDeviceQueue2), F(CreateSwapchainKHR), F(DestroySwapchainKHR),
	F(GetSwapchainImagesKHR), F(AcquireNextImageKHR), F(AcquireNextImage2KHR), F(QueuePresentKHR),
	{ "vkGetDeviceQueue2KHR", (PFN_vkVoidFunction)l_GetDeviceQueue2 },
};
#undef F

static PFN_vkVoidFunction dev_lookup(const char *name)
{
	for (unsigned i = 0; i < ARRAY_LEN(DEV_FUNCS_TABLE); i++)
		if (!strcmp(name, DEV_FUNCS_TABLE[i].name))
			return DEV_FUNCS_TABLE[i].fn;
	return NULL;
}

EXPORT VKAPI_ATTR PFN_vkVoidFunction VKAPI_CALL vkGetDeviceProcAddr(VkDevice device, const char *name)
{
	struct dev *d = dev_of(device);
	if (!d)
		return NULL;
	PFN_vkVoidFunction next = d->gdpa(device, name);
	PFN_vkVoidFunction own = dev_lookup(name);
	if (own && (next || !strcmp(name, "vkGetDeviceQueue") || !strcmp(name, "vkDestroyDevice")))
		return own; /* only for functions the device really has (extension enabled) */
	if (!strcmp(name, "vkGetDeviceProcAddr"))
		return (PFN_vkVoidFunction)vkGetDeviceProcAddr;
	return next;
}

static PFN_vkVoidFunction l_GetInstanceProcAddr_impl(VkInstance instance, const char *name)
{
	for (unsigned i = 0; i < ARRAY_LEN(INST_FUNCS); i++)
		if (!strcmp(name, INST_FUNCS[i].name))
			return INST_FUNCS[i].fn;
	if (!strcmp(name, "vkGetDeviceProcAddr"))
		return (PFN_vkVoidFunction)vkGetDeviceProcAddr;
	PFN_vkVoidFunction own = dev_lookup(name);
	if (own)
		return own;
	if (!instance)
		return NULL;
	struct inst *in = inst_of(instance);
	return in ? in->gipa(instance, name) : NULL;
}

EXPORT VKAPI_ATTR PFN_vkVoidFunction VKAPI_CALL vkGetInstanceProcAddr(VkInstance instance, const char *name)
{
	if (!strcmp(name, "vkGetInstanceProcAddr"))
		return (PFN_vkVoidFunction)vkGetInstanceProcAddr;
	return l_GetInstanceProcAddr_impl(instance, name);
}

EXPORT VKAPI_ATTR VkResult VKAPI_CALL vkNegotiateLoaderLayerInterfaceVersion(VkNegotiateLayerInterface *v)
{
	if (v->loaderLayerInterfaceVersion > 2)
		v->loaderLayerInterfaceVersion = 2;
	v->pfnGetInstanceProcAddr = vkGetInstanceProcAddr;
	v->pfnGetDeviceProcAddr = vkGetDeviceProcAddr;
	v->pfnGetPhysicalDeviceProcAddr = NULL;
	return VK_SUCCESS;
}
