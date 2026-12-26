from common import Blocked,entry

def probe():
    import torch
    if not torch.cuda.is_available():raise Blocked('PyTorch CUDA unavailable; CPU fallback forbidden')
    if torch.cuda.get_device_capability(0)!=(5,3):raise Blocked('Expected Nano sm_53')
    x=torch.arange(256,dtype=torch.float32,device='cuda').reshape(16,16).requires_grad_()
    y=x@torch.eye(16,device='cuda');loss=(y*y).sum();loss.backward();torch.cuda.synchronize()
    if not y.is_cuda or not x.grad.is_cuda:raise RuntimeError('Non-CUDA output')
    expected=torch.arange(256,dtype=torch.float32).reshape(16,16)
    if not torch.equal(y.detach().cpu(),expected) or not torch.equal(x.grad.cpu(),2*expected):raise RuntimeError('PyTorch CUDA numerical mismatch')
    return dict(torch=torch.__version__,cuda=torch.version.cuda,cudnn=torch.backends.cudnn.version(),device=torch.cuda.get_device_name(0),matmul_and_autograd=True)
if __name__=='__main__':raise SystemExit(entry('pytorch',probe))
