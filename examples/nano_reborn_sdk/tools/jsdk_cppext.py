#!/usr/bin/env python3
"""Nano Reborn SDK kit: build and run a minimal torch C++/CUDA extension with torch.utils.cpp_extension.

  jsdk_cppext.py SRC_DIR BUILD_DIR
SRC_DIR holds jsdk_cppext.cpp and jsdk_cppext_cuda.cu; BUILD_DIR is emptied first (no cached build).  The build is
the stock JIT path, cpp_extension.load(), with the edition defaults (CUDA_HOME, TORCH_CUDA_ARCH_LIST=5.3, c++, nvcc).
Prints JSDK_CPPEXT={json}; exit 0 when every check passes.  Checks: the build; pybind11 interoperation with
libtorch_python (a torch.Tensor in and out); the C++ ABI equals torch's; on a GPU, the CUDA kernel equals the CPU
result.  Without a GPU (QEMU) the CUDA run is reported as not run and is not required.
"""
import json
import os
import shutil
import sys


def main(a):
    src, bdir = os.path.abspath(a[1]), os.path.abspath(a[2])
    shutil.rmtree(bdir, ignore_errors=True)
    os.makedirs(bdir)
    import torch
    from torch.utils import cpp_extension
    res = {'torch': torch.__version__, 'cuda': torch.version.cuda, 'torch_cxx11_abi': bool(torch._C._GLIBCXX_USE_CXX11_ABI),
           'cuda_home': cpp_extension.CUDA_HOME, 'arch_list': os.environ.get('TORCH_CUDA_ARCH_LIST'),
           'include_pybind11': os.path.isdir(os.path.join(os.path.dirname(torch.__file__), 'include', 'pybind11'))}
    try:
        m = cpp_extension.load(name='jsdk_cppext', sources=[os.path.join(src, 'jsdk_cppext.cpp'), os.path.join(src, 'jsdk_cppext_cuda.cu')],
                               build_directory=bdir, verbose=True)
    except Exception as e:  # noqa: BLE001
        res.update(build=False, error=f'{type(e).__name__}: {e}'[-3000:], **{'pass': False})
        print('JSDK_CPPEXT=' + json.dumps(res, sort_keys=True))
        return 1
    res['build'] = True
    res['module'] = m.__file__
    res['build_info'] = m.build_info()
    res['abi_matches_torch'] = ('cxx11_abi %d' % int(torch._C._GLIBCXX_USE_CXX11_ABI)) in res['build_info']
    x = torch.arange(1000, dtype=torch.float32)
    y = m.add_one(x)
    res['tensor_roundtrip_cpu'] = isinstance(y, torch.Tensor) and torch.equal(y, x + 1)
    if torch.cuda.is_available():
        g = m.add_one(x.cuda())
        torch.cuda.synchronize()
        res['cuda_run'] = bool(g.is_cuda and torch.equal(g.cpu(), x + 1))
        res['device'] = torch.cuda.get_device_name(0)
    else:
        res['cuda_run'] = None
    res['pass'] = bool(res['build'] and res['abi_matches_torch'] and res['tensor_roundtrip_cpu'] and res['cuda_run'] is not False)
    print('JSDK_CPPEXT=' + json.dumps(res, sort_keys=True))
    return 0 if res['pass'] else 1


if __name__ == '__main__':
    sys.exit(main(sys.argv))
