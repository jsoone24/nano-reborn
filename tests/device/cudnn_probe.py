"""Direct FP32 NCHW 3x3 cross-correlation via cuDNN; no CPU execution fallback."""
import ctypes as C
import sys
from common import CUDA,Blocked,entry

def probe():
    lib=None
    for name in ('libcudnn.so.9','libcudnn.so.8'):
        try:lib=C.CDLL(name);break
        except OSError:pass
    if lib is None:raise Blocked('cuDNN 8/9 library unavailable')
    P=C.c_void_p;I=C.c_int
    signatures={'cudnnCreate':[C.POINTER(P)],'cudnnDestroy':[P], 'cudnnCreateTensorDescriptor':[C.POINTER(P)],'cudnnDestroyTensorDescriptor':[P], 'cudnnSetTensor4dDescriptor':[P]+[I]*6,'cudnnCreateFilterDescriptor':[C.POINTER(P)],'cudnnDestroyFilterDescriptor':[P],'cudnnSetFilter4dDescriptor':[P]+[I]*6,'cudnnCreateConvolutionDescriptor':[C.POINTER(P)],'cudnnDestroyConvolutionDescriptor':[P],'cudnnSetConvolution2dDescriptor':[P]+[I]*8,'cudnnGetConvolutionForwardWorkspaceSize':[P,P,P,P,P,I,C.POINTER(C.c_size_t)],'cudnnConvolutionForward':[P,P,P,P,P,P,P,I,P,C.c_size_t,P,P,P]}
    for name,args in signatures.items():getattr(lib,name).argtypes=args;getattr(lib,name).restype=I
    lib.cudnnGetVersion.restype=C.c_size_t;lib.cudnnGetVersion.argtypes=[]
    def call(name,*args):
        rc=getattr(lib,name)(*args)
        if rc:raise RuntimeError(name+' cuDNN error '+str(rc))
    with CUDA() as gpu:
        handles=[]
        def create(kind):
            h=P();call('cudnnCreate'+kind,C.byref(h));handles.append((kind,h));return h
        try:
            h=create('');xdesc=create('TensorDescriptor');ydesc=create('TensorDescriptor');wdesc=create('FilterDescriptor');conv=create('ConvolutionDescriptor')
            # Format NCHW=0, FP32=0, cross-correlation=1, implicit GEMM=0.
            call('cudnnSetTensor4dDescriptor',xdesc,0,0,1,1,5,5)
            call('cudnnSetTensor4dDescriptor',ydesc,0,0,1,1,3,3)
            call('cudnnSetFilter4dDescriptor',wdesc,0,0,1,1,3,3)
            call('cudnnSetConvolution2dDescriptor',conv,0,0,1,1,1,1,1,0)
            x=(C.c_float*25)(*range(25));w=(C.c_float*9)(*([1]*9));y=(C.c_float*9)()
            xp,wp,yp=[gpu.alloc(C.sizeof(v)) for v in (x,w,y)]
            gpu.call('cuMemcpyHtoD_v2',xp,x,C.sizeof(x));gpu.call('cuMemcpyHtoD_v2',wp,w,C.sizeof(w))
            size=C.c_size_t();call('cudnnGetConvolutionForwardWorkspaceSize',h,xdesc,wdesc,conv,ydesc,0,C.byref(size))
            workspace=gpu.alloc(size.value) if size.value else C.c_uint64(0)
            alpha,beta=C.c_float(1),C.c_float(0)
            call('cudnnConvolutionForward',h,C.byref(alpha),xdesc,P(xp.value),wdesc,P(wp.value),conv,0,P(workspace.value),size,C.byref(beta),ydesc,P(yp.value))
            gpu.call('cuCtxSynchronize');gpu.call('cuMemcpyDtoH_v2',y,yp,C.sizeof(y))
            expected=[sum((r+dr)*5+c+dc for dr in range(3) for dc in range(3)) for r in range(3) for c in range(3)]
            if any(abs(y[i]-expected[i])>1e-4 for i in range(9)):raise RuntimeError('cuDNN convolution mismatch')
            return dict(gpu.info,cudnn_version=lib.cudnnGetVersion(),output=list(y),expected=expected)
        finally:
            codes=[getattr(lib,'cudnnDestroy'+kind)(handle) for kind,handle in reversed(handles)]
            if any(codes) and sys.exc_info()[0] is None:raise RuntimeError('cuDNN cleanup failed '+str(codes))
if __name__=='__main__':raise SystemExit(entry('cudnn',probe))
