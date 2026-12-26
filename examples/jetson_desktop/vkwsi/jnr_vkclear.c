/* SPDX-License-Identifier: MIT
 * Nano Reborn: jnr-vkclear -- minimal Vulkan presentation test with a known image.
 *
 *   jnr-vkclear [--wsi wayland|xcb] [--frames N] [--format bgra|rgba] [--size WxH] [--present fifo|mailbox|immediate]
 *               [--recreate K]
 *
 * Opens a window (xdg-shell toplevel or X11 window), creates a swapchain and presents N frames.  Every frame is the
 * same four-quadrant pattern uploaded with vkCmdCopyBufferToImage (no shader): top-left red, top-right green,
 * bottom-left blue, bottom-right (0x20,0x40,0x80).  A copy of what the window system received (the WSI layer's
 * dump, or a compositor readback) can then be checked pixel-exactly, including channel order and orientation.
 * --recreate K replaces the swapchain at frame K (oldSwapchain path).  On X11 the window content is read back from
 * the X server after the last frame (xcb_get_image) and compared with the pattern: readback_mismatch=<pixels>.
 * Prints one line "VKCLEAR ... result=ok|fail" and exits 0 only when every frame was acquired and presented (and,
 * on X11, the readback matched).  JNR_VKCLEAR_MAPS=<file>: copy of /proc/self/maps after the last frame (before
 * teardown), for checks of which driver and layer objects were loaded.
 */
#define _GNU_SOURCE
#define VK_USE_PLATFORM_WAYLAND_KHR
#define VK_USE_PLATFORM_XCB_KHR
#include <vulkan/vulkan.h>
#include <wayland-client.h>
#include <xcb/xcb.h>
#include "xdg-shell-client-protocol.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

static const uint8_t Q[4][3] = { { 255, 0, 0 }, { 0, 255, 0 }, { 0, 0, 255 }, { 0x20, 0x40, 0x80 } };

struct wl {
	struct wl_display *d;
	struct wl_compositor *comp;
	struct xdg_wm_base *wm;
	struct wl_surface *surf;
	struct xdg_surface *xs;
	struct xdg_toplevel *top;
	int configured, closed;
};

static void wm_ping(void *data, struct xdg_wm_base *wm, uint32_t serial) { (void)data; xdg_wm_base_pong(wm, serial); }
static const struct xdg_wm_base_listener wm_listener = { wm_ping };
static void xs_configure(void *data, struct xdg_surface *xs, uint32_t serial)
{
	struct wl *w = data;
	xdg_surface_ack_configure(xs, serial);
	w->configured = 1;
}
static const struct xdg_surface_listener xs_listener = { xs_configure };
static void top_configure(void *data, struct xdg_toplevel *t, int32_t w, int32_t h, struct wl_array *s)
{
	(void)data; (void)t; (void)w; (void)h; (void)s; /* fixed size: the pattern check needs known dimensions */
}
static void top_close(void *data, struct xdg_toplevel *t) { (void)t; ((struct wl *)data)->closed = 1; }
static void top_bounds(void *data, struct xdg_toplevel *t, int32_t w, int32_t h) { (void)data; (void)t; (void)w; (void)h; }
static void top_caps(void *data, struct xdg_toplevel *t, struct wl_array *c) { (void)data; (void)t; (void)c; }
static const struct xdg_toplevel_listener top_listener = { top_configure, top_close, top_bounds, top_caps };
static void reg_global(void *data, struct wl_registry *r, uint32_t name, const char *iface, uint32_t v)
{
	struct wl *w = data;
	if (!strcmp(iface, wl_compositor_interface.name))
		w->comp = wl_registry_bind(r, name, &wl_compositor_interface, v < 4 ? v : 4);
	else if (!strcmp(iface, xdg_wm_base_interface.name)) {
		w->wm = wl_registry_bind(r, name, &xdg_wm_base_interface, 1);
		xdg_wm_base_add_listener(w->wm, &wm_listener, w);
	}
}
static void reg_remove(void *data, struct wl_registry *r, uint32_t n) { (void)data; (void)r; (void)n; }
static const struct wl_registry_listener reg_listener = { reg_global, reg_remove };

#define CHECK(x)                                                                                                      \
	do {                                                                                                          \
		VkResult r_ = (x);                                                                                    \
		if (r_ != VK_SUCCESS) {                                                                               \
			printf("VKCLEAR step=%s vkresult=%d result=fail\n", #x, r_);                                  \
			return 1;                                                                                     \
		}                                                                                                     \
	} while (0)

int main(int argc, char **argv)
{
	const char *wsi = "wayland", *fmt = "bgra", *pm = "fifo";
	int frames = 120, recreate = -1;
	uint32_t W = 256, H = 192;
	for (int i = 1; i + 1 < argc; i += 2) {
		if (!strcmp(argv[i], "--wsi")) wsi = argv[i + 1];
		else if (!strcmp(argv[i], "--frames")) frames = atoi(argv[i + 1]);
		else if (!strcmp(argv[i], "--format")) fmt = argv[i + 1];
		else if (!strcmp(argv[i], "--present")) pm = argv[i + 1];
		else if (!strcmp(argv[i], "--recreate")) recreate = atoi(argv[i + 1]);
		else if (!strcmp(argv[i], "--size")) sscanf(argv[i + 1], "%ux%u", &W, &H);
		else {
			fprintf(stderr, "usage: %s [--wsi wayland|xcb] [--frames N] [--format bgra|rgba] [--size WxH] [--present fifo|mailbox|immediate]\n", argv[0]);
			return 2;
		}
	}
	int xcb = !strcmp(wsi, "xcb");
	VkFormat want = !strcmp(fmt, "rgba") ? VK_FORMAT_R8G8B8A8_UNORM : VK_FORMAT_B8G8R8A8_UNORM;
	VkPresentModeKHR mode = !strcmp(pm, "mailbox") ? VK_PRESENT_MODE_MAILBOX_KHR :
				!strcmp(pm, "immediate") ? VK_PRESENT_MODE_IMMEDIATE_KHR : VK_PRESENT_MODE_FIFO_KHR;

	struct wl w = { 0 };
	xcb_connection_t *xc = NULL;
	xcb_window_t xwin = 0;
	if (xcb) {
		xc = xcb_connect(NULL, NULL);
		if (xcb_connection_has_error(xc)) {
			printf("VKCLEAR step=xcb_connect result=fail\n");
			return 1;
		}
		xcb_screen_t *scr = xcb_setup_roots_iterator(xcb_get_setup(xc)).data;
		xwin = xcb_generate_id(xc);
		uint32_t vals[] = { scr->black_pixel, XCB_EVENT_MASK_STRUCTURE_NOTIFY | XCB_EVENT_MASK_EXPOSURE };
		xcb_create_window(xc, XCB_COPY_FROM_PARENT, xwin, scr->root, 0, 0, (uint16_t)W, (uint16_t)H, 0,
				  XCB_WINDOW_CLASS_INPUT_OUTPUT, scr->root_visual, XCB_CW_BACK_PIXEL | XCB_CW_EVENT_MASK, vals);
		xcb_change_property(xc, XCB_PROP_MODE_REPLACE, xwin, XCB_ATOM_WM_NAME, XCB_ATOM_STRING, 8, 11, "jnr-vkclear");
		xcb_map_window(xc, xwin);
		xcb_flush(xc);
		for (xcb_generic_event_t *ev; (ev = xcb_wait_for_event(xc));) { /* draw only into a viewable window */
			int mapped = (ev->response_type & 0x7f) == XCB_MAP_NOTIFY;
			free(ev);
			if (mapped)
				break;
		}
	} else {
		w.d = wl_display_connect(NULL);
		if (!w.d) {
			printf("VKCLEAR step=wl_display_connect result=fail\n");
			return 1;
		}
		struct wl_registry *reg = wl_display_get_registry(w.d);
		wl_registry_add_listener(reg, &reg_listener, &w);
		wl_display_roundtrip(w.d);
		if (!w.comp || !w.wm) {
			printf("VKCLEAR step=wayland_globals result=fail\n");
			return 1;
		}
		w.surf = wl_compositor_create_surface(w.comp);
		w.xs = xdg_wm_base_get_xdg_surface(w.wm, w.surf);
		xdg_surface_add_listener(w.xs, &xs_listener, &w);
		w.top = xdg_surface_get_toplevel(w.xs);
		xdg_toplevel_add_listener(w.top, &top_listener, &w);
		xdg_toplevel_set_title(w.top, "jnr-vkclear");
		xdg_toplevel_set_app_id(w.top, "jnr-vkclear");
		xdg_toplevel_set_min_size(w.top, (int32_t)W, (int32_t)H);
		xdg_toplevel_set_max_size(w.top, (int32_t)W, (int32_t)H);
		wl_surface_commit(w.surf);
		while (!w.configured && wl_display_dispatch(w.d) >= 0)
			;
	}

	const char *iext[] = { VK_KHR_SURFACE_EXTENSION_NAME,
			       xcb ? VK_KHR_XCB_SURFACE_EXTENSION_NAME : VK_KHR_WAYLAND_SURFACE_EXTENSION_NAME };
	VkApplicationInfo app = { VK_STRUCTURE_TYPE_APPLICATION_INFO, NULL, "jnr-vkclear", 1, NULL, 0, VK_API_VERSION_1_0 };
	VkInstanceCreateInfo ici = { VK_STRUCTURE_TYPE_INSTANCE_CREATE_INFO, NULL, 0, &app, 0, NULL, 2, iext };
	VkInstance inst;
	CHECK(vkCreateInstance(&ici, NULL, &inst));
	VkSurfaceKHR surf;
	if (xcb) {
		VkXcbSurfaceCreateInfoKHR sci = { VK_STRUCTURE_TYPE_XCB_SURFACE_CREATE_INFO_KHR, NULL, 0, xc, xwin };
		CHECK(vkCreateXcbSurfaceKHR(inst, &sci, NULL, &surf));
	} else {
		VkWaylandSurfaceCreateInfoKHR sci = { VK_STRUCTURE_TYPE_WAYLAND_SURFACE_CREATE_INFO_KHR, NULL, 0, w.d, w.surf };
		CHECK(vkCreateWaylandSurfaceKHR(inst, &sci, NULL, &surf));
	}
	uint32_t n = 1;
	VkPhysicalDevice pd;
	VkResult er = vkEnumeratePhysicalDevices(inst, &n, &pd);
	if ((er != VK_SUCCESS && er != VK_INCOMPLETE) || n < 1) {
		printf("VKCLEAR step=enumerate_physical_devices result=fail\n");
		return 1;
	}
	VkPhysicalDeviceProperties props;
	vkGetPhysicalDeviceProperties(pd, &props);
	VkBool32 sup = 0;
	CHECK(vkGetPhysicalDeviceSurfaceSupportKHR(pd, 0, surf, &sup));
	if (!sup) {
		printf("VKCLEAR step=surface_support result=fail\n");
		return 1;
	}
	VkSurfaceCapabilitiesKHR caps;
	CHECK(vkGetPhysicalDeviceSurfaceCapabilitiesKHR(pd, surf, &caps));
	uint32_t nf = 0;
	CHECK(vkGetPhysicalDeviceSurfaceFormatsKHR(pd, surf, &nf, NULL));
	VkSurfaceFormatKHR sf[32];
	if (nf > 32) nf = 32;
	CHECK(vkGetPhysicalDeviceSurfaceFormatsKHR(pd, surf, &nf, sf));
	int found = 0;
	for (uint32_t i = 0; i < nf; i++)
		if (sf[i].format == want)
			found = 1;
	if (!found) {
		printf("VKCLEAR step=format_%s_not_offered formats=%u result=fail\n", fmt, nf);
		return 1;
	}
	if (caps.currentExtent.width != 0xFFFFFFFFu) {
		W = caps.currentExtent.width;
		H = caps.currentExtent.height;
	}
	float prio = 1.0f;
	VkDeviceQueueCreateInfo qci = { VK_STRUCTURE_TYPE_DEVICE_QUEUE_CREATE_INFO, NULL, 0, 0, 1, &prio };
	const char *dext[] = { VK_KHR_SWAPCHAIN_EXTENSION_NAME };
	VkDeviceCreateInfo dci = { VK_STRUCTURE_TYPE_DEVICE_CREATE_INFO, NULL, 0, 1, &qci, 0, NULL, 1, dext, NULL };
	VkDevice dev;
	CHECK(vkCreateDevice(pd, &dci, NULL, &dev));
	VkQueue q;
	vkGetDeviceQueue(dev, 0, 0, &q);

	uint32_t count = caps.minImageCount + 1;
	if (caps.maxImageCount && count > caps.maxImageCount)
		count = caps.maxImageCount;
	VkSwapchainCreateInfoKHR sci = { VK_STRUCTURE_TYPE_SWAPCHAIN_CREATE_INFO_KHR };
	sci.surface = surf;
	sci.minImageCount = count;
	sci.imageFormat = want;
	sci.imageColorSpace = VK_COLOR_SPACE_SRGB_NONLINEAR_KHR;
	sci.imageExtent = (VkExtent2D){ W, H };
	sci.imageArrayLayers = 1;
	sci.imageUsage = VK_IMAGE_USAGE_TRANSFER_DST_BIT | VK_IMAGE_USAGE_COLOR_ATTACHMENT_BIT;
	sci.imageSharingMode = VK_SHARING_MODE_EXCLUSIVE;
	sci.preTransform = VK_SURFACE_TRANSFORM_IDENTITY_BIT_KHR;
	sci.compositeAlpha = VK_COMPOSITE_ALPHA_OPAQUE_BIT_KHR;
	sci.presentMode = mode;
	sci.clipped = VK_TRUE;
	VkSwapchainKHR sc;
	CHECK(vkCreateSwapchainKHR(dev, &sci, NULL, &sc));
	uint32_t ni = 16;
	VkImage imgs[16];
	CHECK(vkGetSwapchainImagesKHR(dev, sc, &ni, imgs));
	int recreated = 0;

	/* host buffer with the pattern in the swapchain format's byte order */
	VkDeviceSize size = (VkDeviceSize)W * H * 4;
	VkBufferCreateInfo bci = { VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO, NULL, 0, size, VK_BUFFER_USAGE_TRANSFER_SRC_BIT,
				   VK_SHARING_MODE_EXCLUSIVE, 0, NULL };
	VkBuffer buf;
	CHECK(vkCreateBuffer(dev, &bci, NULL, &buf));
	VkMemoryRequirements mr;
	vkGetBufferMemoryRequirements(dev, buf, &mr);
	VkPhysicalDeviceMemoryProperties mp;
	vkGetPhysicalDeviceMemoryProperties(pd, &mp);
	uint32_t mt = 0;
	for (uint32_t i = 0; i < mp.memoryTypeCount; i++)
		if ((mr.memoryTypeBits & (1u << i)) &&
		    (mp.memoryTypes[i].propertyFlags & (VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT | VK_MEMORY_PROPERTY_HOST_COHERENT_BIT)) ==
			    (VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT | VK_MEMORY_PROPERTY_HOST_COHERENT_BIT)) {
			mt = i;
			break;
		}
	VkMemoryAllocateInfo mai = { VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO, NULL, mr.size, mt };
	VkDeviceMemory mem;
	CHECK(vkAllocateMemory(dev, &mai, NULL, &mem));
	CHECK(vkBindBufferMemory(dev, buf, mem, 0));
	uint8_t *px;
	CHECK(vkMapMemory(dev, mem, 0, VK_WHOLE_SIZE, 0, (void **)&px));
	int rgba = want == VK_FORMAT_R8G8B8A8_UNORM;
	for (uint32_t y = 0; y < H; y++)
		for (uint32_t x = 0; x < W; x++) {
			const uint8_t *c = Q[(y >= H / 2) * 2 + (x >= W / 2)];
			uint8_t *p = px + ((size_t)y * W + x) * 4;
			p[0] = rgba ? c[0] : c[2];
			p[1] = c[1];
			p[2] = rgba ? c[2] : c[0];
			p[3] = 255;
		}

	VkCommandPoolCreateInfo pci = { VK_STRUCTURE_TYPE_COMMAND_POOL_CREATE_INFO, NULL,
					VK_COMMAND_POOL_CREATE_RESET_COMMAND_BUFFER_BIT, 0 };
	VkCommandPool pool;
	CHECK(vkCreateCommandPool(dev, &pci, NULL, &pool));
	VkCommandBuffer cb;
	VkCommandBufferAllocateInfo cai = { VK_STRUCTURE_TYPE_COMMAND_BUFFER_ALLOCATE_INFO, NULL, pool,
					    VK_COMMAND_BUFFER_LEVEL_PRIMARY, 1 };
	CHECK(vkAllocateCommandBuffers(dev, &cai, &cb));
	VkSemaphoreCreateInfo semci = { VK_STRUCTURE_TYPE_SEMAPHORE_CREATE_INFO };
	VkSemaphore acq, done;
	CHECK(vkCreateSemaphore(dev, &semci, NULL, &acq));
	CHECK(vkCreateSemaphore(dev, &semci, NULL, &done));
	VkFenceCreateInfo fci = { VK_STRUCTURE_TYPE_FENCE_CREATE_INFO, NULL, 0 };
	VkFence fence;
	CHECK(vkCreateFence(dev, &fci, NULL, &fence));

	int presented = 0;
	for (int f = 0; f < frames; f++) {
		if (!xcb) {
			if (wl_display_dispatch_pending(w.d) < 0 || w.closed)
				break;
		}
		if (f == recreate) {
			CHECK(vkQueueWaitIdle(q));
			sci.oldSwapchain = sc;
			VkSwapchainKHR nsc;
			CHECK(vkCreateSwapchainKHR(dev, &sci, NULL, &nsc));
			vkDestroySwapchainKHR(dev, sc, NULL);
			sc = nsc;
			ni = 16;
			CHECK(vkGetSwapchainImagesKHR(dev, sc, &ni, imgs));
			recreated = 1;
		}
		uint32_t idx;
		CHECK(vkAcquireNextImageKHR(dev, sc, 5000000000ull, acq, VK_NULL_HANDLE, &idx));
		CHECK(vkResetCommandBuffer(cb, 0));
		VkCommandBufferBeginInfo bi = { VK_STRUCTURE_TYPE_COMMAND_BUFFER_BEGIN_INFO, NULL,
						VK_COMMAND_BUFFER_USAGE_ONE_TIME_SUBMIT_BIT, NULL };
		CHECK(vkBeginCommandBuffer(cb, &bi));
		VkImageMemoryBarrier b = { VK_STRUCTURE_TYPE_IMAGE_MEMORY_BARRIER, NULL, 0, VK_ACCESS_TRANSFER_WRITE_BIT,
					   VK_IMAGE_LAYOUT_UNDEFINED, VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL,
					   VK_QUEUE_FAMILY_IGNORED, VK_QUEUE_FAMILY_IGNORED, imgs[idx],
					   { VK_IMAGE_ASPECT_COLOR_BIT, 0, 1, 0, 1 } };
		vkCmdPipelineBarrier(cb, VK_PIPELINE_STAGE_TOP_OF_PIPE_BIT, VK_PIPELINE_STAGE_TRANSFER_BIT, 0, 0, NULL, 0,
				     NULL, 1, &b);
		VkBufferImageCopy c = { 0, 0, 0, { VK_IMAGE_ASPECT_COLOR_BIT, 0, 0, 1 }, { 0, 0, 0 }, { W, H, 1 } };
		vkCmdCopyBufferToImage(cb, buf, imgs[idx], VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL, 1, &c);
		b.srcAccessMask = VK_ACCESS_TRANSFER_WRITE_BIT;
		b.dstAccessMask = 0;
		b.oldLayout = VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL;
		b.newLayout = VK_IMAGE_LAYOUT_PRESENT_SRC_KHR;
		vkCmdPipelineBarrier(cb, VK_PIPELINE_STAGE_TRANSFER_BIT, VK_PIPELINE_STAGE_BOTTOM_OF_PIPE_BIT, 0, 0, NULL,
				     0, NULL, 1, &b);
		CHECK(vkEndCommandBuffer(cb));
		VkPipelineStageFlags ws = VK_PIPELINE_STAGE_TRANSFER_BIT;
		VkSubmitInfo si = { VK_STRUCTURE_TYPE_SUBMIT_INFO, NULL, 1, &acq, &ws, 1, &cb, 1, &done };
		CHECK(vkQueueSubmit(q, 1, &si, fence));
		VkPresentInfoKHR pi = { VK_STRUCTURE_TYPE_PRESENT_INFO_KHR, NULL, 1, &done, 1, &sc, &idx, NULL };
		CHECK(vkQueuePresentKHR(q, &pi));
		CHECK(vkWaitForFences(dev, 1, &fence, VK_TRUE, 5000000000ull));
		CHECK(vkResetFences(dev, 1, &fence));
		presented++;
	}
	vkDeviceWaitIdle(dev);
	const char *mp_out = getenv("JNR_VKCLEAR_MAPS"); /* own mapped objects while the ICD and layer are loaded */
	if (mp_out && *mp_out) {
		FILE *in = fopen("/proc/self/maps", "r"), *out = fopen(mp_out, "w");
		char line[1024];
		while (in && out && fgets(line, sizeof line, in))
			fputs(line, out);
		if (in) fclose(in);
		if (out) fclose(out);
	}
	long rb_bad = -1;
	if (xcb) { /* the X server's copy of the window (what Xwayland hands to the compositor) */
		xcb_get_image_reply_t *gi = NULL;
		for (int t = 0; t < 20 && !gi; t++) { /* BadMatch while the window is not viewable: retry briefly */
			gi = xcb_get_image_reply(
				xc, xcb_get_image(xc, XCB_IMAGE_FORMAT_Z_PIXMAP, xwin, 0, 0, (uint16_t)W, (uint16_t)H, ~0u), NULL);
			if (!gi)
				nanosleep(&(struct timespec){ 0, 50000000 }, NULL);
		}
		if (gi && xcb_get_image_data_length(gi) >= (int)(W * H * 4)) {
			const uint8_t *d = xcb_get_image_data(gi);
			uint32_t stride = (uint32_t)xcb_get_image_data_length(gi) / H;
			rb_bad = 0;
			for (uint32_t y = 0; y < H; y++)
				for (uint32_t x = 0; x < W; x++) {
					const uint8_t *p = d + (size_t)y * stride + 4 * x, *e = Q[(y >= H / 2) * 2 + (x >= W / 2)];
					if (p[2] != e[0] || p[1] != e[1] || p[0] != e[2])
						rb_bad++;
				}
		}
		free(gi);
	}
	vkDestroySwapchainKHR(dev, sc, NULL);
	vkDestroyFence(dev, fence, NULL);
	vkDestroySemaphore(dev, acq, NULL);
	vkDestroySemaphore(dev, done, NULL);
	vkDestroyCommandPool(dev, pool, NULL);
	vkUnmapMemory(dev, mem);
	vkDestroyBuffer(dev, buf, NULL);
	vkFreeMemory(dev, mem, NULL);
	vkDestroyDevice(dev, NULL);
	vkDestroySurfaceKHR(inst, surf, NULL);
	vkDestroyInstance(inst, NULL);
	int ok = presented == frames && (!xcb || rb_bad == 0);
	printf("VKCLEAR wsi=%s device=\"%s\" vendor=0x%04x format=%s size=%ux%u images=%u frames=%d presented=%d "
	       "recreated=%d readback_mismatch=%ld result=%s\n",
	       wsi, props.deviceName, props.vendorID, fmt, W, H, ni, frames, presented, recreated, rb_bad, ok ? "ok" : "fail");
	if (xc)
		xcb_disconnect(xc);
	if (w.d)
		wl_display_disconnect(w.d);
	return ok ? 0 : 1;
}
