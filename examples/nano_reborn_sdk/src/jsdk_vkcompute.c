/* Nano Reborn SDK kit: Vulkan compute and transfer correctness on the NVIDIA ICD.
 *
 * A hand-assembled SPIR-V 1.0 shader (no glslc needed) writes d[gid.x] = gid.x*3+7 over 65536 uints in a
 * host-visible buffer; vkCmdCopyBuffer + vkCmdFillBuffer are the transfer check.
 * - the physical device must be the NVIDIA one (vendorID 0x10de, not a CPU device), not simply the first listed;
 * - both buffers are pre-filled with a marker (0xABABABAB) and the elements still holding it are counted;
 * - the mapped Vulkan driver objects are read from /proc/self/maps (NVIDIA ICD present, no Mesa/lavapipe);
 * - one JSON result line, JSDK_VKCOMPUTE={...}; exit 0 only on PASS.  VKCOMPUTE=PASS|FAIL is printed too.
 * PC test only: -DJSDK_VK_HOST_TEST accepts any device, e.g. Mesa lavapipe, to check the
 * shader and the marker/transfer logic; the kit binary is built without it. */
#include <stdio.h>
#include <string.h>
#include <stdlib.h>
#include <vulkan/vulkan.h>
#define N 65536
#define MARKER 0xABABABABu
static int failed_at(const char *what, int r) {
	printf("FAIL %s = %d\nJSDK_VKCOMPUTE={\"pass\":false,\"error\":\"%s\",\"vkresult\":%d}\nVKCOMPUTE=FAIL\n", what, r, what, r);
	return 1;
}
#define CK(x) do { VkResult r_ = (x); if (r_ != VK_SUCCESS) return failed_at(#x, r_); } while (0)
static const uint32_t spv[] = {
 0x07230203,0x00010000,0,22,0,
 0x00020011,1, 0x0003000E,0,1, 0x0006000F,5,15,0x6E69616D,0,6, 0x00060010,15,17,64,1,1,
 0x00040047,6,11,28, 0x00040047,7,6,4, 0x00050048,8,0,35,0, 0x00030047,8,3, 0x00040047,10,34,0, 0x00040047,10,33,0,
 0x00020013,1, 0x00030021,2,1, 0x00040015,3,32,0, 0x00040017,4,3,3, 0x00040020,5,1,4, 0x0004003B,5,6,1,
 0x0003001D,7,3, 0x0003001E,8,7, 0x00040020,9,2,8, 0x0004003B,9,10,2, 0x00040020,11,2,3,
 0x0004002B,3,12,0, 0x0004002B,3,13,3, 0x0004002B,3,14,7,
 0x00050036,1,15,0,2, 0x000200F8,16, 0x0004003D,4,17,6, 0x00050051,3,18,17,0, 0x00050084,3,19,18,13,
 0x00050080,3,20,19,14, 0x00060041,11,21,10,12,18, 0x0003003E,21,20, 0x000100FD, 0x00010038 };

/* mapped Vulkan driver objects: NVIDIA (libnvidia-*, *_nvidia*) and software/Mesa ones (forbidden) */
static void maps_scan(int *nv, int *sw, char *nvname, size_t len) {
	FILE *f = fopen("/proc/self/maps", "r");
	char line[1024], last[512] = "";
	*nv = *sw = 0;
	if (!f) return;
	while (fgets(line, sizeof line, f)) {
		char *p = strchr(line, '/');
		if (!p) continue;
		p[strcspn(p, "\n")] = 0;
		if (!strcmp(p, last)) continue;
		snprintf(last, sizeof last, "%s", p);
		const char *b = strrchr(p, '/') + 1;
		if (!strncmp(b, "libnvidia-", 10) || strstr(b, "_nvidia")) {
			if (!*nv) snprintf(nvname, len, "%s", b);
			(*nv)++;
		}
		if (strstr(b, "lvp") || strstr(b, "mesa") || strstr(b, "gallium") || strstr(b, "LLVM") || strstr(b, "swrast"))
			(*sw)++;
	}
	fclose(f);
}

int main(void) {
	VkApplicationInfo ai = { VK_STRUCTURE_TYPE_APPLICATION_INFO, 0, "jsdk_vkcompute", 1, 0, 0, VK_API_VERSION_1_1 };
	VkInstanceCreateInfo ici = { VK_STRUCTURE_TYPE_INSTANCE_CREATE_INFO, 0, 0, &ai };
	VkInstance in; CK(vkCreateInstance(&ici, 0, &in));
	uint32_t n = 0; CK(vkEnumeratePhysicalDevices(in, &n, 0));
	VkPhysicalDevice pds[8]; if (n > 8) n = 8;
	VkResult er = vkEnumeratePhysicalDevices(in, &n, pds);
	if ((er != VK_SUCCESS && er != VK_INCOMPLETE) || !n) return failed_at("no_physical_device", er);
	VkPhysicalDevice pd = VK_NULL_HANDLE; VkPhysicalDeviceProperties pp;
	for (uint32_t i = 0; i < n; i++) {
		vkGetPhysicalDeviceProperties(pds[i], &pp);
		printf("physical_device[%u]=%s vendor=0x%04x type=%d\n", i, pp.deviceName, pp.vendorID, pp.deviceType);
#ifdef JSDK_VK_HOST_TEST
		if (pd == VK_NULL_HANDLE) pd = pds[i];
#else
		if (pp.vendorID == 0x10de && pp.deviceType != VK_PHYSICAL_DEVICE_TYPE_CPU && pd == VK_NULL_HANDLE) pd = pds[i];
#endif
	}
	if (pd == VK_NULL_HANDLE) return failed_at("no_nvidia_physical_device", 0);
	vkGetPhysicalDeviceProperties(pd, &pp);
	printf("device=%s api=%u.%u.%u driver=0x%08x\n", pp.deviceName, VK_API_VERSION_MAJOR(pp.apiVersion),
	       VK_API_VERSION_MINOR(pp.apiVersion), VK_API_VERSION_PATCH(pp.apiVersion), pp.driverVersion);
	uint32_t qn = 0; vkGetPhysicalDeviceQueueFamilyProperties(pd, &qn, 0); VkQueueFamilyProperties qf[16]; if (qn > 16) qn = 16;
	vkGetPhysicalDeviceQueueFamilyProperties(pd, &qn, qf); int q = -1; for (uint32_t i = 0; i < qn; i++) if (qf[i].queueFlags & VK_QUEUE_COMPUTE_BIT) { q = i; break; }
	if (q < 0) return failed_at("no_compute_queue", 0);
	float pr = 1; VkDeviceQueueCreateInfo qci = { VK_STRUCTURE_TYPE_DEVICE_QUEUE_CREATE_INFO, 0, 0, q, 1, &pr };
	VkDeviceCreateInfo dci = { VK_STRUCTURE_TYPE_DEVICE_CREATE_INFO, 0, 0, 1, &qci };
	VkDevice dv; CK(vkCreateDevice(pd, &dci, 0, &dv)); VkQueue qu; vkGetDeviceQueue(dv, q, 0, &qu);
	VkBuffer b[2]; VkDeviceMemory m[2]; uint32_t *p[2];
	VkPhysicalDeviceMemoryProperties mp; vkGetPhysicalDeviceMemoryProperties(pd, &mp);
	for (int k = 0; k < 2; k++) {
		VkBufferCreateInfo bci = { VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO, 0, 0, N * 4, VK_BUFFER_USAGE_STORAGE_BUFFER_BIT | VK_BUFFER_USAGE_TRANSFER_SRC_BIT | VK_BUFFER_USAGE_TRANSFER_DST_BIT };
		CK(vkCreateBuffer(dv, &bci, 0, &b[k])); VkMemoryRequirements mr; vkGetBufferMemoryRequirements(dv, b[k], &mr);
		int t = -1; for (uint32_t i = 0; i < mp.memoryTypeCount; i++) if ((mr.memoryTypeBits >> i & 1) && (mp.memoryTypes[i].propertyFlags & (VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT | VK_MEMORY_PROPERTY_HOST_COHERENT_BIT)) == (VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT | VK_MEMORY_PROPERTY_HOST_COHERENT_BIT)) { t = i; break; }
		if (t < 0) return failed_at("no_host_visible_coherent_memory", 0);
		VkMemoryAllocateInfo mai = { VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO, 0, mr.size, t };
		CK(vkAllocateMemory(dv, &mai, 0, &m[k])); CK(vkBindBufferMemory(dv, b[k], m[k], 0)); CK(vkMapMemory(dv, m[k], 0, N * 4, 0, (void **)&p[k]));
		memset(p[k], 0xAB, N * 4);   /* the marker: an element the GPU never wrote still reads MARKER */
	}
	VkShaderModuleCreateInfo smi = { VK_STRUCTURE_TYPE_SHADER_MODULE_CREATE_INFO, 0, 0, sizeof spv, spv }; VkShaderModule sm; CK(vkCreateShaderModule(dv, &smi, 0, &sm));
	VkDescriptorSetLayoutBinding lb = { 0, VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, 1, VK_SHADER_STAGE_COMPUTE_BIT, 0 };
	VkDescriptorSetLayoutCreateInfo dli = { VK_STRUCTURE_TYPE_DESCRIPTOR_SET_LAYOUT_CREATE_INFO, 0, 0, 1, &lb }; VkDescriptorSetLayout dl; CK(vkCreateDescriptorSetLayout(dv, &dli, 0, &dl));
	VkPipelineLayoutCreateInfo pli = { VK_STRUCTURE_TYPE_PIPELINE_LAYOUT_CREATE_INFO, 0, 0, 1, &dl, 0, 0 }; VkPipelineLayout pl; CK(vkCreatePipelineLayout(dv, &pli, 0, &pl));
	VkComputePipelineCreateInfo cpi = { VK_STRUCTURE_TYPE_COMPUTE_PIPELINE_CREATE_INFO, 0, 0, { VK_STRUCTURE_TYPE_PIPELINE_SHADER_STAGE_CREATE_INFO, 0, 0, VK_SHADER_STAGE_COMPUTE_BIT, sm, "main", 0 }, pl, 0, 0 };
	VkPipeline pi; CK(vkCreateComputePipelines(dv, 0, 1, &cpi, 0, &pi));
	VkDescriptorPoolSize ps = { VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, 1 }; VkDescriptorPoolCreateInfo dpi = { VK_STRUCTURE_TYPE_DESCRIPTOR_POOL_CREATE_INFO, 0, 0, 1, 1, &ps };
	VkDescriptorPool dp; CK(vkCreateDescriptorPool(dv, &dpi, 0, &dp)); VkDescriptorSetAllocateInfo dsa = { VK_STRUCTURE_TYPE_DESCRIPTOR_SET_ALLOCATE_INFO, 0, dp, 1, &dl };
	VkDescriptorSet ds; CK(vkAllocateDescriptorSets(dv, &dsa, &ds)); VkDescriptorBufferInfo dbi = { b[0], 0, N * 4 };
	VkWriteDescriptorSet w = { VK_STRUCTURE_TYPE_WRITE_DESCRIPTOR_SET, 0, ds, 0, 0, 1, VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, 0, &dbi, 0 }; vkUpdateDescriptorSets(dv, 1, &w, 0, 0);
	VkCommandPoolCreateInfo cpci = { VK_STRUCTURE_TYPE_COMMAND_POOL_CREATE_INFO, 0, 0, q }; VkCommandPool cp; CK(vkCreateCommandPool(dv, &cpci, 0, &cp));
	VkCommandBufferAllocateInfo cba = { VK_STRUCTURE_TYPE_COMMAND_BUFFER_ALLOCATE_INFO, 0, cp, VK_COMMAND_BUFFER_LEVEL_PRIMARY, 1 }; VkCommandBuffer cb; CK(vkAllocateCommandBuffers(dv, &cba, &cb));
	VkCommandBufferBeginInfo bi = { VK_STRUCTURE_TYPE_COMMAND_BUFFER_BEGIN_INFO, 0, 0, 0 }; CK(vkBeginCommandBuffer(cb, &bi));
	vkCmdBindPipeline(cb, VK_PIPELINE_BIND_POINT_COMPUTE, pi); vkCmdBindDescriptorSets(cb, VK_PIPELINE_BIND_POINT_COMPUTE, pl, 0, 1, &ds, 0, 0);
	vkCmdDispatch(cb, N / 64, 1, 1);
	VkMemoryBarrier mb = { VK_STRUCTURE_TYPE_MEMORY_BARRIER, 0, VK_ACCESS_SHADER_WRITE_BIT, VK_ACCESS_TRANSFER_READ_BIT | VK_ACCESS_HOST_READ_BIT };
	vkCmdPipelineBarrier(cb, VK_PIPELINE_STAGE_COMPUTE_SHADER_BIT, VK_PIPELINE_STAGE_TRANSFER_BIT | VK_PIPELINE_STAGE_HOST_BIT, 0, 1, &mb, 0, 0, 0, 0);
	VkBufferCopy bc = { 0, 0, N * 2 }; vkCmdCopyBuffer(cb, b[0], b[1], 1, &bc);
	vkCmdFillBuffer(cb, b[1], N * 2, N * 2, 0x5A5A5A5Au);
	VkMemoryBarrier mb2 = { VK_STRUCTURE_TYPE_MEMORY_BARRIER, 0, VK_ACCESS_TRANSFER_WRITE_BIT, VK_ACCESS_HOST_READ_BIT };
	vkCmdPipelineBarrier(cb, VK_PIPELINE_STAGE_TRANSFER_BIT, VK_PIPELINE_STAGE_HOST_BIT, 0, 1, &mb2, 0, 0, 0, 0);
	CK(vkEndCommandBuffer(cb));
	VkFenceCreateInfo fci = { VK_STRUCTURE_TYPE_FENCE_CREATE_INFO, 0, 0 }; VkFence f; CK(vkCreateFence(dv, &fci, 0, &f));
	VkSubmitInfo si = { VK_STRUCTURE_TYPE_SUBMIT_INFO, 0, 0, 0, 0, 1, &cb, 0, 0 }; CK(vkQueueSubmit(qu, 1, &si, f)); CK(vkWaitForFences(dv, 1, &f, 1, 5000000000ull));
	int bad0 = 0, bad1 = 0, mark0 = 0, mark1 = 0;
	for (uint32_t i = 0; i < N; i++) {
		if (p[0][i] == MARKER) mark0++;
		if (p[0][i] != i * 3 + 7) { if (bad0 < 3) printf("compute d[%u]=%08x want %08x\n", i, p[0][i], i * 3 + 7); bad0++; }
	}
	for (uint32_t i = 0; i < N; i++) {
		uint32_t want = i < N / 2 ? i * 3 + 7 : 0x5A5A5A5Au;
		if (p[1][i] == MARKER) mark1++;
		if (p[1][i] != want) { if (bad1 < 3) printf("transfer d[%u]=%08x want %08x\n", i, p[1][i], want); bad1++; }
	}
	int nv = 0, sw = 0; char nvname[256] = "";
	maps_scan(&nv, &sw, nvname, sizeof nvname);
#ifdef JSDK_VK_HOST_TEST
	int ok = !bad0 && !bad1;
#else
	int ok = !bad0 && !bad1 && nv > 0 && sw == 0;
#endif
	printf("compute_mismatch=%d transfer_mismatch=%d N=%d\n", bad0, bad1, N);
	printf("JSDK_VKCOMPUTE={\"pass\":%s,\"device\":\"%.200s\",\"vendor\":%u,\"api\":\"%u.%u.%u\",\"elements\":%d,"
	       "\"compute_mismatch\":%d,\"transfer_mismatch\":%d,\"marker_left_compute\":%d,\"marker_left_transfer\":%d,"
	       "\"nvidia_driver_objects\":%d,\"nvidia_driver_first\":\"%.200s\",\"software_driver_objects\":%d}\n",
	       ok ? "true" : "false", pp.deviceName, pp.vendorID, VK_API_VERSION_MAJOR(pp.apiVersion),
	       VK_API_VERSION_MINOR(pp.apiVersion), VK_API_VERSION_PATCH(pp.apiVersion), N, bad0, bad1, mark0, mark1, nv, nvname, sw);
	printf("VKCOMPUTE=%s\n", ok ? "PASS" : "FAIL");
	vkDestroyDevice(dv, 0); vkDestroyInstance(in, 0);
	return ok ? 0 : 1;
}
