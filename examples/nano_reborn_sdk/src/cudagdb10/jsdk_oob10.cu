// SPDX-License-Identifier: MIT
// Nano Reborn SDK kit: a CUDA 10.2 sm_53 program with one deliberate out-of-bounds
// global store, for cuda-memcheck 10.2 (jsdk-cuda-memcheck10) to report.  An R32-island process like jsdk_matmul10
// (DT_RPATH = the R32 G3 bundle, then the island's CUDA 10.2 lib64).  Without the checker the stray store lands in the
// allocation slack and the program prints JSDK_OOB10=done; under memcheck: "Invalid __global__ write of size 4".
// It first prints its own pid (JSDK_OOB10_PID=), so that a test can attribute the GPU fault the stopped
// kernel leaves in the kernel log (dmesg_clean, tools/jsdk_dmesg.py) to this process only.
#include <stdio.h>
#include <unistd.h>
#include <cuda_runtime.h>

#define N 256

__global__ void oob(int *o, int n)
{
	int i = blockIdx.x * blockDim.x + threadIdx.x;
	o[i] = i;
	if (i == 0)
		o[n + 64] = 1;   /* deliberate: 64 elements past the end of the n-element buffer */
}

int main(void)
{
	int *d = 0;
	printf("JSDK_OOB10_PID=%d\n", (int)getpid());
	fflush(stdout);
	cudaError_t e = cudaMalloc(&d, N * sizeof(int));
	if (e != cudaSuccess) {
		printf("JSDK_OOB10=cudaMalloc:%s\n", cudaGetErrorString(e));
		return 2;
	}
	oob<<<1, N>>>(d, N);
	e = cudaDeviceSynchronize();
	printf("JSDK_OOB10=%s\n", e == cudaSuccess ? "done" : cudaGetErrorString(e));
	cudaFree(d);
	return 0;
}
