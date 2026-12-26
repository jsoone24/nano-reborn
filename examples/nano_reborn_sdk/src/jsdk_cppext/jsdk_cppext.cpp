// SPDX-License-Identifier: MIT
// Nano Reborn SDK kit: a minimal torch C++/CUDA extension (torch.utils.cpp_extension), the stock
// "write your own op" path.  Tensors cross the pybind11 boundary both ways, so a pybind11 that does not match the
// one libtorch_python was built with fails here (type caster / internals mismatch), not only at compile time.
#include <torch/extension.h>

torch::Tensor add_one_cuda(const torch::Tensor &x);

torch::Tensor add_one_cpu(const torch::Tensor &x)
{
	TORCH_CHECK(x.device().is_cpu(), "add_one_cpu: CPU tensor expected");
	return x + 1;
}

torch::Tensor add_one(const torch::Tensor &x)
{
	return x.is_cuda() ? add_one_cuda(x) : add_one_cpu(x);
}

std::string build_info()
{
	std::string s = "pybind11 " + std::to_string(PYBIND11_VERSION_MAJOR) + "." + std::to_string(PYBIND11_VERSION_MINOR) + "." +
			std::to_string(PYBIND11_VERSION_PATCH) + " internals " + std::to_string(PYBIND11_INTERNALS_VERSION);
	s += " cxx11_abi " + std::to_string(_GLIBCXX_USE_CXX11_ABI);
	return s;
}

PYBIND11_MODULE(TORCH_EXTENSION_NAME, m)
{
	m.def("add_one", &add_one, "x + 1 (CPU or CUDA)");
	m.def("add_one_cpu", &add_one_cpu, "x + 1 on the CPU");
	m.def("add_one_cuda", &add_one_cuda, "x + 1 by a CUDA kernel");
	m.def("build_info", &build_info, "pybind11 and C++ ABI of this build");
}
