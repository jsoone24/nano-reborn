// Nano Reborn SDK kit: CUPTI activity probe (kernel + memcpy records with start < end).
//
// The few stable CUPTI prototypes are declared here, so it builds without CUPTI headers. It checks the CUDA results
// and prints one JSON line, JSDK_CUPTI={...}, with every CUPTI result and the record counts. Exit 0 only on PASS.
// PASS: cuptiActivityFlushAll == 0, >= 1 kernel record with start < end, >= 2 memcpy records with start < end, data OK.
// Record layout (CUPTI activity API, stable since CUDA 6): kind at 0, start at 16, end at 24 for CUpti_ActivityKernel*
// (CONCURRENT_KERNEL = 10, KERNEL = 3) and CUpti_ActivityMemcpy* (MEMCPY = 1).
#include <cstdio>
#include <cstdlib>
#include <cstdint>
#include <cuda.h>
extern "C" {
typedef int CUptiResult;
typedef void (*BufReq)(uint8_t **, size_t *, size_t *);
typedef void (*BufComp)(CUcontext, uint32_t, uint8_t *, size_t, size_t);
CUptiResult cuptiActivityEnable(int kind);
CUptiResult cuptiActivityRegisterCallbacks(BufReq, BufComp);
CUptiResult cuptiActivityFlushAll(uint32_t flag);
CUptiResult cuptiActivityGetNextRecord(uint8_t *buffer, size_t valid, void **record);
CUptiResult cuptiGetResultString(CUptiResult, const char **);
}
static int nk, nm, nr, kok, mok, other;
static void req(uint8_t **b, size_t *s, size_t *m) { *s = 1 << 20; *b = (uint8_t *)aligned_alloc(8, *s); *m = 0; }
static void comp(CUcontext, uint32_t, uint8_t *b, size_t, size_t valid) {
	void *r = 0;
	while (cuptiActivityGetNextRecord(b, valid, &r) == 0) {
		uint32_t kind = *(uint32_t *)r;
		uint64_t st = *(uint64_t *)((char *)r + 16), en = *(uint64_t *)((char *)r + 24);
		if (kind == 10 || kind == 3) { nk++; if (st && en > st) kok++; }
		else if (kind == 1) { nm++; if (st && en > st) mok++; }
		else if (kind == 5) nr++;
		else other++;
	}
	free(b);
}
static const char *rs(CUptiResult r) { const char *s = "?"; cuptiGetResultString(r, &s); return s; }
__global__ void k(int *p) { p[threadIdx.x + blockIdx.x * blockDim.x] *= 2; }
int main() {
	int ks[] = { 10, 1, 5 }, en[3];
	for (int i = 0; i < 3; i++) { en[i] = cuptiActivityEnable(ks[i]); printf("cuptiActivityEnable(%d) = %d %s\n", ks[i], en[i], rs(en[i])); }
	CUptiResult rc = cuptiActivityRegisterCallbacks(req, comp);
	printf("RegisterCallbacks = %d %s\n", rc, rs(rc));
	static int h[4096];
	int *d = 0, bad = 0;
	for (int i = 0; i < 4096; i++) h[i] = i;
	cudaMalloc(&d, sizeof h);
	cudaMemcpy(d, h, sizeof h, cudaMemcpyHostToDevice);
	k<<<16, 256>>>(d);
	cudaMemcpy(h, d, sizeof h, cudaMemcpyDeviceToHost);
	cudaError_t e = cudaDeviceSynchronize();
	for (int i = 0; i < 4096; i++) bad += h[i] != 2 * i;
	printf("cuda=%s wrong=%d\n", cudaGetErrorName(e), bad);
	CUptiResult rf = cuptiActivityFlushAll(1);
	printf("cuptiActivityFlushAll = %d %s\n", rf, rs(rf));
	printf("records kernel=%d (start<end %d) memcpy=%d (start<end %d) runtime=%d other=%d\n", nk, kok, nm, mok, nr, other);
	int pass = rf == 0 && e == cudaSuccess && !bad && kok >= 1 && mok >= 2;
	printf("JSDK_CUPTI={\"pass\":%s,\"enable\":[%d,%d,%d],\"register\":%d,\"flush\":%d,\"flush_name\":\"%s\",\"cuda\":\"%s\","
	       "\"wrong\":%d,\"kernel\":%d,\"kernel_start_lt_end\":%d,\"memcpy\":%d,\"memcpy_start_lt_end\":%d,\"runtime\":%d,\"other\":%d}\n",
	       pass ? "true" : "false", en[0], en[1], en[2], rc, rf, rs(rf), cudaGetErrorName(e), bad, nk, kok, nm, mok, nr, other);
	printf("CUPTI_PROBE=%s\n", pass ? "PASS" : "FAIL");
	return !pass;
}
