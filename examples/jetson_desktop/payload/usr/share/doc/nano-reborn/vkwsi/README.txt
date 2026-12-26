VK_LAYER_JNR_wsi - Vulkan presentation for the Jetson Nano (Nano Reborn)
==============================================================================

The R36 NVIDIA Vulkan driver (libGLX_nvidia 540.4.0) renders and computes on the Nano's GPU. Without this
layer, vkcube-wayland aborted in our test on the Nano when it created its swapchain.

This implicit layer (/usr/share/vulkan/implicit_layer.d/VkLayer_jnr_wsi.json) implements VK_KHR_surface,
VK_KHR_wayland_surface, VK_KHR_xcb_surface, VK_KHR_xlib_surface and VK_KHR_swapchain itself:

  Wayland  the swapchain images are given to the compositor as dma-bufs without a copy (zwp_linux_dmabuf_v1). If that
           is not possible, each present copies the image on the GPU into a pitch-linear dma-buf, or into shared
           memory (wl_shm).
  X11      each present copies the image into host memory and sends it with xcb_put_image (Xwayland).

The present waits until the GPU has finished, so no compositor synchronisation protocol is needed. FIFO
presents one frame per compositor frame callback (at most 250 ms wait, so a hidden window does not hang the program).

Settings: /etc/jnr-vkwsi.conf (mode=auto|linear|shm|direct).  Environment: JNR_VKWSI_MODE, JNR_VKWSI_DISABLE=1,
JNR_VKWSI_LOG=1 (log to stderr), JNR_VKWSI_STATS=<file> (counters), JNR_VKWSI_DUMP=<file.ppm> with
JNR_VKWSI_DUMP_FRAME=<n[,n]> (write the presented frame as the window system receives it).

Test: jnr-vkclear --wsi wayland|xcb --frames 120 shows a four-colour test image (red, green / blue, dark blue).
      vkcube-wayland, vkcube (X11) from vulkan-tools.

Limits: one extra GPU copy per frame (Wayland, mode linear) or a CPU copy (wl_shm, X11); no VK_KHR_display (no direct scan-out);
the layer is active only when an NVIDIA Tegra GPU is present (JNR_VKWSI_FORCE=1 forces it).
Source: examples/jetson_desktop/vkwsi in the Nano Reborn repository (MIT).
