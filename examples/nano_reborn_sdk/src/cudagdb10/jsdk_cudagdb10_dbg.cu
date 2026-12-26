// SPDX-License-Identifier: MIT
// Nano Reborn SDK kit: test program for the cuda-gdb of CUDA 10.2.
// CUDA 10.2, nvcc -g -G -arch=sm_53, 1 block of 32 threads.  The kernel's line numbers are part of the test
// (jsdk-cudagdb10-build prints them as JSDK_DBG_LINES); keep the kernel at the top of the file.
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <cuda_runtime.h>

__global__ void k(int *o)
{
	int t = threadIdx.x;
	o[t] = t * 2;
	__syncthreads();
	o[32 + t] = o[t] + 1;
}

static int libcuda_maps(void)
{
	/* every mapped libcuda (G1: only the R32 libcuda.so.1.1 of /opt/nvidia-gfx-r32 may be mapped) */
	FILE *f = fopen("/proc/self/maps", "r");
	char line[4096], last[4096] = "";
	int n = 0;
	if (!f)
		return -1;
	while (fgets(line, sizeof(line), f)) {
		char *p = strchr(line, '/');
		if (!p || !strstr(p, "libcuda.so"))
			continue;
		p[strcspn(p, "\n")] = 0;
		if (strcmp(p, last)) {
			printf("JSDK_DBG_LIBCUDA=%s\n", p);
			strncpy(last, p, sizeof(last) - 1);
			n++;
		}
	}
	fclose(f);
	return n;
}

int main(int argc, char **argv)
{
	int h[64], *d = NULL, bad = 0, i;
	cudaError_t e;

	memset(h, 0, sizeof(h));
	e = cudaMalloc((void **)&d, sizeof(h));
	if (e != cudaSuccess) {
		printf("JSDK_DBG_ERROR=cudaMalloc_%d_%s\n", (int)e, cudaGetErrorString(e));
		return 2;
	}
	cudaMemset(d, 0, sizeof(h));
	k<<<1, 32>>>(d);
	e = cudaDeviceSynchronize();
	if (e == cudaSuccess)
		e = cudaMemcpy(h, d, sizeof(h), cudaMemcpyDeviceToHost);
	if (e != cudaSuccess) {
		printf("JSDK_DBG_ERROR=kernel_%d_%s\n", (int)e, cudaGetErrorString(e));
		return 3;
	}
	for (i = 0; i < 32; i++)
		bad += h[i] != 2 * i || h[32 + i] != 2 * i + 1;
	printf("JSDK_DBG_PID=%d\n", (int)getpid());
	printf("JSDK_DBG_LIBCUDA_COUNT=%d\n", libcuda_maps());
	printf("JSDK_DBG_RESULT=%s o31=%d o63=%d\n", bad ? "FAIL" : "PASS", h[31], h[63]);
	fflush(stdout);
	if (argc > 2 && !strcmp(argv[1], "--pause"))
		sleep((unsigned)atoi(argv[2]));
	cudaFree(d);
	return bad ? 1 : 0;
}
