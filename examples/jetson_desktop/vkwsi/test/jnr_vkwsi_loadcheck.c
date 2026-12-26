/* SPDX-License-Identifier: MIT
 * Nano Reborn: load check for the WSI layer, run on the build computer, also under QEMU (not part of the kit).
 *
 *   jnr-vkwsi-loadcheck LAYER.so NAME...
 *
 * 1. The Vulkan loader linked into this program (Noble libvulkan1) lists the implicit layers it finds through
 *    XDG_DATA_HOME, and the instance extensions VK_LAYER_JNR_wsi declares (the manifest as the loader parses it).
 * 2. dlopen(LAYER, RTLD_NOW): every dynamic dependency and symbol resolves; the loader entry point negotiates
 *    interface version 2; vkGetInstanceProcAddr(NULL, NAME) returns the layer's own function for each NAME.
 * Prints LOADCHECK lines and exits 0 when everything holds.
 */
#define _GNU_SOURCE
#include <vulkan/vulkan.h>
#include <vulkan/vk_layer.h>
#include <dlfcn.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

int main(int argc, char **argv)
{
	if (argc < 2) {
		fprintf(stderr, "usage: %s LAYER.so [NAME...]\n", argv[0]);
		return 2;
	}
	int bad = 0, found = 0;
	uint32_t n = 0;
	vkEnumerateInstanceLayerProperties(&n, NULL);
	VkLayerProperties *lp = calloc(n ? n : 1, sizeof *lp);
	vkEnumerateInstanceLayerProperties(&n, lp);
	for (uint32_t i = 0; i < n; i++) {
		printf("LOADCHECK layer=%s spec=%u.%u.%u impl=%u\n", lp[i].layerName, VK_API_VERSION_MAJOR(lp[i].specVersion),
		       VK_API_VERSION_MINOR(lp[i].specVersion), VK_API_VERSION_PATCH(lp[i].specVersion),
		       lp[i].implementationVersion);
		if (!strcmp(lp[i].layerName, "VK_LAYER_JNR_wsi"))
			found = 1;
	}
	if (!found) {
		printf("LOADCHECK loader_does_not_list_VK_LAYER_JNR_wsi\n");
		bad++;
	}
	uint32_t ne = 0;
	vkEnumerateInstanceExtensionProperties("VK_LAYER_JNR_wsi", &ne, NULL);
	VkExtensionProperties *ep = calloc(ne ? ne : 1, sizeof *ep);
	vkEnumerateInstanceExtensionProperties("VK_LAYER_JNR_wsi", &ne, ep);
	for (uint32_t i = 0; i < ne; i++)
		printf("LOADCHECK layer_instance_extension=%s\n", ep[i].extensionName);
	if (ne != 4) {
		printf("LOADCHECK expected_4_instance_extensions_got_%u\n", ne);
		bad++;
	}
	void *h = dlopen(argv[1], RTLD_NOW | RTLD_LOCAL);
	if (!h) {
		printf("LOADCHECK dlopen_failed %s\n", dlerror());
		return 1;
	}
	PFN_vkNegotiateLoaderLayerInterfaceVersion neg =
		(PFN_vkNegotiateLoaderLayerInterfaceVersion)dlsym(h, "vkNegotiateLoaderLayerInterfaceVersion");
	PFN_vkGetInstanceProcAddr gipa = (PFN_vkGetInstanceProcAddr)dlsym(h, "vkGetInstanceProcAddr");
	if (!neg || !gipa) {
		printf("LOADCHECK missing_entry_points\n");
		return 1;
	}
	VkNegotiateLayerInterface v = { LAYER_NEGOTIATE_INTERFACE_STRUCT, NULL, 2, NULL, NULL, NULL };
	VkResult r = neg(&v);
	printf("LOADCHECK negotiate=%d version=%u gipa=%d gdpa=%d\n", r, v.loaderLayerInterfaceVersion,
	       v.pfnGetInstanceProcAddr != NULL, v.pfnGetDeviceProcAddr != NULL);
	if (r != VK_SUCCESS || v.loaderLayerInterfaceVersion != 2 || !v.pfnGetInstanceProcAddr || !v.pfnGetDeviceProcAddr)
		bad++;
	for (int i = 2; i < argc; i++) {
		PFN_vkVoidFunction f = gipa(VK_NULL_HANDLE, argv[i]);
		Dl_info di = { 0 };
		int own = f && dladdr((void *)f, &di) && di.dli_fname && strstr(di.dli_fname, "VkLayer_jnr_wsi");
		printf("LOADCHECK proc=%s own=%d\n", argv[i], own);
		if (!own)
			bad++;
	}
	printf("LOADCHECK result=%s\n", bad ? "fail" : "ok");
	return bad ? 1 : 0;
}
