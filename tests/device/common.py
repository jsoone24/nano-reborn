"""Python 3.6-compatible Nano probes. Target guard runs before importing GPU libraries."""
import argparse,ctypes as C,json,platform,sys,time
from pathlib import Path

class Blocked(Exception): pass

def identity(serial):
    if platform.machine()!='aarch64':raise Blocked('Physical aarch64 Nano required')
    def read(name):return (Path('/proc/device-tree')/name).read_bytes().rstrip(b'\0').decode()
    model,compat,actual=read('model'),read('compatible').split('\0'),read('serial-number')
    if not model.lower().startswith('nvidia jetson nano') or 'nvidia,tegra210' not in compat or actual!=serial:
        raise Blocked('Nano/Tegra210 identity mismatch')
    return dict(model=model,serial=actual)

def entry(name,probe):
    p=argparse.ArgumentParser();p.add_argument('--serial',required=True);a=p.parse_args()
    result=dict(probe=name,status='NOT_RUN',evidence_class='REAL_NANO',started_unix=time.time())
    try:
        result['identity']=identity(a.serial)
        result['measurement']=probe();result['status']='PASS'
    except (Blocked,ImportError) as e:result.update(status='BLOCKED',reason=str(e))
    except Exception as e:result.update(status='FAIL',reason=type(e).__name__+': '+str(e))
    result['finished_unix']=time.time();print(json.dumps(result,sort_keys=True))
    if result['status']=='PASS':print('DEVICE_PROBE_PASS '+name)
    return {'PASS':0,'FAIL':1,'BLOCKED':2,'NOT_RUN':3}[result['status']]

class CUDA:
    """Driver API context and allocations, always checked and freed."""
    def __init__(self, expected_cc=(5,3), library="libcuda.so.1"):
        try:self.lib=C.CDLL(library)
        except OSError as e:raise Blocked('libcuda.so.1 unavailable') from e
        self.ctx=C.c_void_p();self.buffers=[];self.modules=[]
        specs={'cuInit':[C.c_uint],'cuDriverGetVersion':[C.POINTER(C.c_int)],'cuDeviceGet':[C.POINTER(C.c_int),C.c_int],'cuDeviceGetName':[C.c_void_p,C.c_int,C.c_int],'cuDeviceComputeCapability':[C.POINTER(C.c_int),C.POINTER(C.c_int),C.c_int], 'cuCtxCreate_v2':[C.POINTER(C.c_void_p),C.c_uint,C.c_int],'cuCtxDestroy_v2':[C.c_void_p],'cuMemAlloc_v2':[C.POINTER(C.c_uint64),C.c_size_t],'cuMemFree_v2':[C.c_uint64],'cuMemcpyHtoD_v2':[C.c_uint64,C.c_void_p,C.c_size_t],'cuMemcpyDtoH_v2':[C.c_void_p,C.c_uint64,C.c_size_t],'cuCtxSynchronize':[],'cuModuleLoadData':[C.POINTER(C.c_void_p),C.c_void_p],'cuModuleUnload':[C.c_void_p],'cuModuleGetFunction':[C.POINTER(C.c_void_p),C.c_void_p,C.c_char_p],'cuLaunchKernel':[C.c_void_p]+[C.c_uint]*7+[C.c_void_p,C.POINTER(C.c_void_p),C.POINTER(C.c_void_p)]}
        for name,args in specs.items():getattr(self.lib,name).argtypes=args;getattr(self.lib,name).restype=C.c_int
        self.call('cuInit',0);device=C.c_int();self.call('cuDeviceGet',C.byref(device),0)
        major,minor,version=C.c_int(),C.c_int(),C.c_int();name=C.create_string_buffer(256)
        self.call('cuDeviceComputeCapability',C.byref(major),C.byref(minor),device)
        self.call('cuDeviceGetName',name,256,device);self.call('cuDriverGetVersion',C.byref(version))
        if (major.value,minor.value)!=expected_cc:raise Blocked('Unexpected GPU compute capability')
        self.info=dict(device=name.value.decode(),compute_capability=[major.value,minor.value],driver_api_version=version.value)
        self.call('cuCtxCreate_v2',C.byref(self.ctx),0,device)
    def call(self,name,*args):
        code=getattr(self.lib,name)(*args)
        if code:raise RuntimeError(name+' CUDA error '+str(code))
    def alloc(self,size):
        if not 0<size<=64*1024*1024:raise ValueError('Probe allocation budget exceeded')
        ptr=C.c_uint64();self.call('cuMemAlloc_v2',C.byref(ptr),size);self.buffers.append(ptr);return ptr
    def module(self,data):
        m=C.c_void_p();buf=C.create_string_buffer(data);self.call('cuModuleLoadData',C.byref(m),C.cast(buf,C.c_void_p));self.modules.append(m);return m
    def __enter__(self):return self
    def __exit__(self,*exc):
        codes=[self.lib.cuMemFree_v2(p) for p in self.buffers]
        codes += [self.lib.cuModuleUnload(m) for m in self.modules]
        if self.ctx.value:codes.append(self.lib.cuCtxDestroy_v2(self.ctx))
        if any(codes) and not exc[0]:raise RuntimeError('CUDA cleanup failed '+str(codes))
