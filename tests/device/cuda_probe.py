import ctypes as C
from pathlib import Path
from common import CUDA,entry

def probe(cuda_factory=CUDA, ptx_path=None):
    with cuda_factory() as gpu:
        module=gpu.module((Path(ptx_path) if ptx_path else Path(__file__).with_name('vector_add.ptx')).read_bytes())
        kernel=C.c_void_p();gpu.call('cuModuleGetFunction',C.byref(kernel),module,b'vector_add')
        n=65537;array=C.c_uint32*n;a=array(*range(n));b=array(*(3*i+7 for i in range(n)));output=array()
        pointers=[gpu.alloc(C.sizeof(a)) for _ in range(3)];count=C.c_uint(n)
        args=(C.c_void_p*4)(*[C.cast(C.byref(v),C.c_void_p) for v in pointers+[count]])
        for iteration in range(20):
            a[0]=iteration
            gpu.call('cuMemcpyHtoD_v2',pointers[0],a,C.sizeof(a));gpu.call('cuMemcpyHtoD_v2',pointers[1],b,C.sizeof(b))
            gpu.call('cuLaunchKernel',kernel,(n+255)//256,1,1,256,1,1,0,None,args,None)
            gpu.call('cuCtxSynchronize');gpu.call('cuMemcpyDtoH_v2',output,pointers[2],C.sizeof(output))
            if any(output[i]!=a[i]+b[i] for i in range(n)):raise RuntimeError('CUDA numerical mismatch')
        return dict(gpu.info,elements=n,iterations=20,copy_and_kernel_verified=True)
if __name__=='__main__':raise SystemExit(entry('cuda',probe))
