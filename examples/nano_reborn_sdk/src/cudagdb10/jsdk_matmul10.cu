// SPDX-License-Identifier: MIT
// Nano Reborn SDK kit: a CUDA 10.2 sm_53 workload that checks its own
// result.  An R32-island process: DT_RPATH = the R32 G3 bundle, then the island's CUDA 10.2
// lib64, so the R32 libcuda 10.2 (never the edition's R36 one) is loaded.
//   jsdk_matmul10 [ITER]   N x N SGEMM-style kernel (shared-memory tiles), ITER launches (default 50), cudaEvent timed,
//                          checked against a CPU reference on 64 sampled elements.
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <cuda_runtime.h>

#define N 256
#define T 16

__global__ void sgemm(const float *a, const float *b, float *c)
{
	__shared__ float sa[T][T], sb[T][T];
	int r = blockIdx.y * T + threadIdx.y, col = blockIdx.x * T + threadIdx.x;
	float acc = 0.f;
	for (int k0 = 0; k0 < N; k0 += T) {
		sa[threadIdx.y][threadIdx.x] = a[r * N + k0 + threadIdx.x];
		sb[threadIdx.y][threadIdx.x] = b[(k0 + threadIdx.y) * N + col];
		__syncthreads();
		for (int k = 0; k < T; k++)
			acc += sa[threadIdx.y][k] * sb[k][threadIdx.x];
		__syncthreads();
	}
	c[r * N + col] = acc;
}

static int libcuda_maps(void)
{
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
			printf("JSDK_MM10_LIBCUDA=%s\n", p);
			strncpy(last, p, sizeof(last) - 1);
			n++;
		}
	}
	fclose(f);
	return n;
}

#define CK(x) do { cudaError_t e_ = (x); if (e_ != cudaSuccess) { \
	printf("JSDK_MM10_ERROR=%s_%d_%s\n", #x, (int)e_, cudaGetErrorString(e_)); return 2; } } while (0)

int main(int argc, char **argv)
{
	int iter = argc > 1 ? atoi(argv[1]) : 50, i, bad = 0;
	size_t sz = (size_t)N * N * sizeof(float);
	float *a = (float *)malloc(sz), *b = (float *)malloc(sz), *c = (float *)malloc(sz), *da, *db, *dc, ms = 0;
	cudaEvent_t e0, e1;

	if (!a || !b || !c || iter < 1)
		return 64;
	for (i = 0; i < N * N; i++) {
		a[i] = (float)((i * 7) % 13) / 13.f - 0.5f;
		b[i] = (float)((i * 11) % 17) / 17.f - 0.5f;
	}
	CK(cudaMalloc((void **)&da, sz));
	CK(cudaMalloc((void **)&db, sz));
	CK(cudaMalloc((void **)&dc, sz));
	CK(cudaMemcpy(da, a, sz, cudaMemcpyHostToDevice));
	CK(cudaMemcpy(db, b, sz, cudaMemcpyHostToDevice));
	CK(cudaMemset(dc, 0, sz));
	CK(cudaEventCreate(&e0));
	CK(cudaEventCreate(&e1));
	CK(cudaEventRecord(e0, 0));
	for (i = 0; i < iter; i++)
		sgemm<<<dim3(N / T, N / T), dim3(T, T)>>>(da, db, dc);
	CK(cudaGetLastError());
	CK(cudaEventRecord(e1, 0));
	CK(cudaEventSynchronize(e1));
	CK(cudaEventElapsedTime(&ms, e0, e1));
	CK(cudaMemcpy(c, dc, sz, cudaMemcpyDeviceToHost));
	for (i = 0; i < 64; i++) {
		int r = (i * 37) % N, col = (i * 91) % N, k;
		double ref = 0;
		for (k = 0; k < N; k++)
			ref += (double)a[r * N + k] * b[k * N + col];
		bad += fabs(ref - c[r * N + col]) > 1e-3 * (1 + fabs(ref));
	}
	printf("JSDK_MM10_LIBCUDA_COUNT=%d\n", libcuda_maps());
	printf("JSDK_MM10_RESULT=%s n=%d iter=%d event_ms=%.3f per_launch_ms=%.4f bad=%d\n", bad ? "FAIL" : "PASS", N, iter,
	       ms, ms / iter, bad);
	cudaFree(da);
	cudaFree(db);
	cudaFree(dc);
	return bad ? 1 : 0;
}
