// SPDX-License-Identifier: MIT
// Nano Reborn SDK kit: the CUDA half of the minimal torch extension (nvcc, TORCH_CUDA_ARCH_LIST=5.3).
#include <ATen/cuda/CUDAContext.h>
#include <c10/cuda/CUDAGuard.h>
#include <torch/types.h>

__global__ void add_one_kernel(const float *in, float *out, int64_t n)
{
	int64_t i = (int64_t)blockIdx.x * blockDim.x + threadIdx.x;
	if (i < n)
		out[i] = in[i] + 1.0f;
}

torch::Tensor add_one_cuda(const torch::Tensor &x)
{
	TORCH_CHECK(x.is_cuda() && x.scalar_type() == torch::kFloat32, "add_one_cuda: float32 CUDA tensor expected");
	const c10::cuda::CUDAGuard guard(x.device());
	auto in = x.contiguous();
	auto out = torch::empty_like(in);
	const int64_t n = in.numel();
	const int threads = 256;
	const int blocks = (int)((n + threads - 1) / threads);
	if (n > 0)
		add_one_kernel<<<blocks, threads, 0, at::cuda::getCurrentCUDAStream()>>>(in.data_ptr<float>(), out.data_ptr<float>(), n);
	C10_CUDA_KERNEL_LAUNCH_CHECK();
	return out;
}
