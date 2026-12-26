#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Nano Reborn SDK kit: the edition's OpenCV 5.1 CUDA modules on the GM20B (sm_53).

  jsdk_cv2cuda.py [--no-device]
Prints JSDK_CV2CUDA={json}; exit 0 on PASS.

Every GPU result is compared with the CPU (cv2) or a numpy reference; every output is a fresh, sentinel-filled buffer,
so an unwritten output (no sm_53 kernel, a silent no-op) FAILs.
- build: cv2 5.1, build information reports CUDA YES, GPU arch 53, no PTX arch, cuDNN YES;
- device: getCudaEnabledDeviceCount() >= 1, DeviceInfo(0) compute capability 5.3;
- upload/download (exact), cudaarithm add + gemm, cudafilters Gaussian, cudaimgproc cvtColor and equalizeHist;
- cudawarping resize: cv::cuda::resize INTER_LINEAR
  samples at src = dst * scale (no half-pixel centre, opencv_contrib cudawarping resize.cu), so it is compared with a
  numpy bilinear reference on that grid (2x down: exactly img[::2, ::2]); INTER_NEAREST and INTER_AREA against the CPU;
- NPP-backed cudawarping rotate (5.x signature rotate(src, dsize, angle[, dst[, xShift[, yShift...]]]): keyword
  arguments) and cudaarithm histEven (the NPP sm_53 code of the edition), exact;
- cudaoptflow Farneback against CPU calcOpticalFlowFarneback with the same parameters (a 2-pixel roll is not recovered
  exactly by Farneback on either device, so the known shift is not the reference; motion must point +x);
- dnn: a hand-encoded ONNX Conv3x3+Relu net (no model download) with DNN_BACKEND_CUDA in a child process with
  OPENCV_LOG_LEVEL=INFO: the output must equal numpy and the CPU backend, and the engine's per-op log must say
  "-> CUDA" for every op and none "-> CPU" (OpenCV 5 runs the whole graph on the CPU, logged, when an op has no CUDA
  exec); OpenCV 5.1 fuses Conv+Relu into one Conv2 op, so either Conv + Relu or one fused Conv* op is accepted (the
  Relu is proven by the numpy comparison: negatives are clipped).
--no-device (QEMU, no GPU): build checks, device count 0 without a crash, the dnn CPU backend equals numpy, and a CUDA
backend request is logged as switching to the CPU.  Never a GPU PASS.
"""
import json
import os
import struct
import subprocess
import sys

SENTINEL = 77


# ---------------- a minimal ONNX writer (protobuf wire format) ----------------
def _varint(n):
    out = bytearray()
    n &= (1 << 64) - 1
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def _key(field, wt):
    return _varint((field << 3) | wt)


def _ld(field, payload):
    if isinstance(payload, str):
        payload = payload.encode()
    return _key(field, 2) + _varint(len(payload)) + payload


def _vi(field, n):
    return _key(field, 0) + _varint(n)


def _tensor(name, dims, values):
    raw = struct.pack('<%df' % len(values), *values)
    return b''.join(_vi(1, d) for d in dims) + _vi(2, 1) + _ld(8, name) + _ld(9, raw)


def _value_info(name, dims):
    shape = b''.join(_ld(1, _vi(1, d)) for d in dims)
    tensor_type = _vi(1, 1) + _ld(2, shape)
    return _ld(1, name) + _ld(2, _ld(1, tensor_type))


def _attr_ints(name, ints):
    return _ld(1, name) + _vi(20, 7) + b''.join(_vi(8, i) for i in ints)


def _node(op, inputs, outputs, name, attrs=()):
    return (b''.join(_ld(1, i) for i in inputs) + b''.join(_ld(2, o) for o in outputs) + _ld(3, name) + _ld(4, op)
            + b''.join(_ld(5, a) for a in attrs))


def conv_relu_onnx(w, b, cin, cout, hw):
    """ONNX (ir 8, opset 13): Y = Relu(Conv(X, W, B, pads 1, 3x3))."""
    conv = _node('Conv', ['X', 'W', 'B'], ['C'], 'conv0', [_attr_ints('kernel_shape', [3, 3]), _attr_ints('pads', [1, 1, 1, 1])])
    relu = _node('Relu', ['C'], ['Y'], 'relu0')
    graph = (_ld(1, conv) + _ld(1, relu) + _ld(2, 'jsdk_conv_relu') + _ld(5, _tensor('W', [cout, cin, 3, 3], w))
             + _ld(5, _tensor('B', [cout], b)) + _ld(11, _value_info('X', [1, cin, hw, hw]))
             + _ld(12, _value_info('Y', [1, cout, hw, hw])))
    return _vi(1, 8) + _ld(2, 'jsdk_cv2cuda') + _ld(7, graph) + _ld(8, _ld(1, '') + _vi(2, 13))


def conv_relu_ref(x, w, b):
    import numpy as np
    _, cin, h, wd = x.shape
    p = np.pad(x[0].astype(np.float64), ((0, 0), (1, 1), (1, 1)))
    y = np.zeros((w.shape[0], h, wd))
    for o in range(w.shape[0]):
        acc = np.full((h, wd), float(b[o]))
        for c in range(cin):
            for dy in range(3):
                for dx in range(3):
                    acc += w[o, c, dy, dx] * p[c, dy:dy + h, dx:dx + wd]
        y[o] = acc
    return np.maximum(y, 0)[None]


def dnn_child(backend):
    """Child process body: prints JSDK_DNN={json}."""
    import cv2
    import numpy as np
    rng = np.random.default_rng(3)
    cin, cout, hw = 3, 8, 32
    w = rng.standard_normal((cout, cin, 3, 3)).astype(np.float32)
    b = rng.standard_normal(cout).astype(np.float32)
    x = rng.standard_normal((1, cin, hw, hw)).astype(np.float32)
    model = conv_relu_onnx(w.ravel().tolist(), b.tolist(), cin, cout, hw)
    net = cv2.dnn.readNetFromONNX(np.frombuffer(model, np.uint8))
    if backend == 'cuda':
        net.setPreferableBackend(cv2.dnn.DNN_BACKEND_CUDA)
        net.setPreferableTarget(cv2.dnn.DNN_TARGET_CUDA)
    else:
        net.setPreferableBackend(cv2.dnn.DNN_BACKEND_OPENCV)
        net.setPreferableTarget(cv2.dnn.DNN_TARGET_CPU)
    net.setInput(x)
    y = np.array(net.forward(), copy=True)
    ref = conv_relu_ref(x, w, b)
    d = float(np.abs(y.astype(np.float64) - ref).max()) if y.shape == ref.shape else None
    print('JSDK_DNN=' + json.dumps({'backend': backend, 'shape': list(y.shape), 'vs_numpy_max_diff': d,
                                    'std': float(y.std()), 'model_bytes': len(model)}), flush=True)


def run_dnn(backend):
    env = dict(os.environ, OPENCV_LOG_LEVEL='INFO')
    # JSDK_CV2CUDA_CHILD (QEMU host checks only): the JSON argv prefix that runs this interpreter (qemu + ld.so path)
    pre = json.loads(os.environ['JSDK_CV2CUDA_CHILD']) if os.environ.get('JSDK_CV2CUDA_CHILD') else [sys.executable]
    q = subprocess.run(pre + [os.path.abspath(__file__), '--dnn-child', backend], env=env,
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=600)
    line = next((l for l in q.stdout.splitlines() if l.startswith('JSDK_DNN=')), '')
    r = json.loads(line[len('JSDK_DNN='):]) if line else {'error': (q.stdout + q.stderr)[-400:]}
    log = q.stdout + q.stderr
    r['rc'] = q.returncode
    r['op_backends'] = sorted({l.split("' (", 1)[1].split(')')[0] + '->' + l.rsplit('-> ', 1)[1].strip()
                               for l in log.splitlines() if 'DNN/NewEngine: finalize op' in l and '-> ' in l and "' (" in l})
    r['switching_to_cpu'] = 'switching to CPU' in log
    r['whole_graph_on_cpu'] = 'running the whole graph on CPU' in log
    return r


def dnn_ops_on_cuda(ops):
    """every finalized op on CUDA, none on CPU; Conv + Relu, or OpenCV 5.1's fused Conv* (Conv2) op"""
    ops = set(ops)
    if not ops or any(not o.endswith('->CUDA') for o in ops):
        return False
    return {'Conv->CUDA', 'Relu->CUDA'} <= ops or any(o.startswith('Conv') for o in ops)


def cuda_grid_linear(src, dw, dh):
    """numpy model of opencv_contrib cudawarping resize_linear: src = dst * (src_size / dst_size), floor, +1 clamped to
    the last row/column, float weights, rounded to the nearest integer and saturated to 8 bits"""
    import numpy as np
    h, w = src.shape[:2]
    fx, fy = np.float32(w / dw), np.float32(h / dh)
    sx = np.arange(dw, dtype=np.float32) * fx
    sy = np.arange(dh, dtype=np.float32) * fy
    x1, y1 = np.floor(sx).astype(int), np.floor(sy).astype(int)
    x2, y2 = np.minimum(x1 + 1, w - 1), np.minimum(y1 + 1, h - 1)
    ax, ay = (sx - x1)[None, :], (sy - y1)[:, None]
    s = src.astype(np.float32)
    out = (s[np.ix_(y1, x1)] * (1 - ax) * (1 - ay) + s[np.ix_(y1, x2)] * ax * (1 - ay)
           + s[np.ix_(y2, x1)] * (1 - ax) * ay + s[np.ix_(y2, x2)] * ax * ay)
    return np.clip(np.rint(out), 0, 255).astype(np.uint8)


def main(a):
    nodev = '--no-device' in a
    res = {'sentinel': SENTINEL, 'mode': 'no_device' if nodev else 'card', 'checks': {}}
    C = res['checks']

    def chk(name, fn):
        try:
            ok, detail = fn()
            C[name] = {'pass': bool(ok), 'detail': detail}
        except Exception as e:  # noqa: BLE001
            C[name] = {'pass': False, 'error': f'{type(e).__name__}: {e}'[:400]}

    import cv2
    import numpy as np
    res.update(version=cv2.__version__, file=cv2.__file__, numpy=np.__version__)
    bi = cv2.getBuildInformation()
    lines = {l.split(':', 1)[0].strip(): l.split(':', 1)[1].strip() for l in bi.splitlines() if ':' in l}

    def build():
        d = {k: lines.get(k) for k in ('NVIDIA CUDA', 'NVIDIA GPU arch', 'NVIDIA PTX archs', 'cuDNN')}
        ok = (cv2.__version__.startswith('5.1.') and (d['NVIDIA CUDA'] or '').startswith('YES')
              and d['NVIDIA GPU arch'] == '53' and not d['NVIDIA PTX archs'] and (d['cuDNN'] or '').startswith('YES'))
        return ok, d
    chk('build_cuda_sm53_no_ptx_cudnn', build)
    try:
        n = cv2.cuda.getCudaEnabledDeviceCount()
    except Exception as e:  # noqa: BLE001
        n = f'{type(e).__name__}: {e}'[:200]
    res['cuda_devices'] = n
    rng = np.random.default_rng(0)
    H, W = 240, 320
    img = rng.integers(0, 256, (H, W), dtype=np.uint8)
    yy, xx = np.mgrid[0:H, 0:W]
    smooth = ((np.sin(xx / 11.0) + np.cos(yy / 8.0)) * 60 + 128).astype(np.uint8)
    bgr = np.dstack([smooth, img, ((img.astype(int) + smooth) // 2).astype(np.uint8)])

    if nodev:
        chk('no_device_count_zero', lambda: (n == 0 or isinstance(n, str), {'count': n}))
        cpu = run_dnn('cpu')
        chk('dnn_cpu_conv_relu_vs_numpy', lambda: (cpu.get('vs_numpy_max_diff') is not None and cpu['vs_numpy_max_diff'] < 1e-3
                                                   and cpu['rc'] == 0, cpu))
        cu = run_dnn('cuda')
        # without a device the CUDA request ends on CPU: OpenCV 5's engine either logs the switch or (seen under QEMU)
        # finalizes every op on CPU without that line; both are a CPU result, never a CUDA claim
        chk('dnn_cuda_request_without_device_ran_on_cpu', lambda: (cu['rc'] == 0 and (cu['switching_to_cpu'] or (
            cu['op_backends'] and all(o.endswith('->CPU') for o in cu['op_backends'])))
            and cu.get('vs_numpy_max_diff', 1) < 1e-3, cu))
        res['pass'] = all(v['pass'] for v in C.values())
        print('JSDK_CV2CUDA=' + json.dumps(res, sort_keys=True, default=str))
        return 0 if res['pass'] else 1

    def device():
        d = cv2.cuda.DeviceInfo(0)
        cc = (d.majorVersion(), d.minorVersion())
        # OpenCV 5's binding has no DeviceInfo.name(); the compute capability is the identity that matters
        return n >= 1 and cc == (5, 3), {'count': n, 'cc': cc, 'device_id': d.deviceID(), 'integrated': bool(d.integrated())}
    chk('device_sm53', device)

    def fresh(shape, dtype=np.uint8):
        g = cv2.cuda_GpuMat(*shape[:2], {(np.uint8, 1): cv2.CV_8UC1, (np.uint8, 3): cv2.CV_8UC3,
                                          (np.float32, 1): cv2.CV_32FC1}[(dtype, shape[2] if len(shape) > 2 else 1)])
        g.upload(np.full(shape, SENTINEL, dtype))
        return g

    def written(got, ref=None):
        sent = float((got == SENTINEL).mean())
        return {'sentinel_fraction': round(sent, 4), 'std': round(float(got.astype(np.float64).std()), 3),
                'max_diff': None if ref is None else float(np.abs(got.astype(np.float64) - ref.astype(np.float64)).max())}

    def roundtrip():
        g = cv2.cuda_GpuMat()
        g.upload(bgr)
        got = g.download()
        return bool((got == bgr).all()), {'shape': list(got.shape)}
    chk('upload_download_exact', roundtrip)

    def arith():
        a, b = cv2.cuda_GpuMat(), cv2.cuda_GpuMat()
        a.upload(img)
        b.upload(smooth)
        o = fresh((H, W))
        cv2.cuda.add(a, b, o)
        ref = cv2.add(img, smooth)
        w1 = written(o.download(), ref)
        A = rng.standard_normal((128, 96)).astype(np.float32)
        B = rng.standard_normal((96, 64)).astype(np.float32)
        ga, gb = cv2.cuda_GpuMat(), cv2.cuda_GpuMat()
        ga.upload(A)
        gb.upload(B)
        gc = cv2.cuda.gemm(ga, gb, 1.0, None, 0.0)
        e = float(np.abs(gc.download().astype(np.float64) - A.astype(np.float64) @ B.astype(np.float64)).max())
        return w1['max_diff'] == 0 and w1['sentinel_fraction'] < 0.2 and e < 1e-3, {'add': w1, 'gemm_max_err': e}
    chk('cudaarithm_add_gemm', arith)

    def gauss():
        f = cv2.cuda.createGaussianFilter(cv2.CV_8UC1, cv2.CV_8UC1, (5, 5), 1.5)
        g = cv2.cuda_GpuMat()
        g.upload(img)
        o = fresh((H, W))
        f.apply(g, o)
        ref = cv2.GaussianBlur(img, (5, 5), 1.5, borderType=cv2.BORDER_REFLECT_101)
        w = written(o.download()[4:-4, 4:-4], ref[4:-4, 4:-4])
        return w['max_diff'] <= 1 and w['std'] > 1, w
    chk('cudafilters_gaussian_vs_cpu', gauss)

    def resize():
        g = cv2.cuda_GpuMat()
        g.upload(img)
        r = {}
        for nm, interp in (('linear', cv2.INTER_LINEAR), ('nearest', cv2.INTER_NEAREST), ('area', cv2.INTER_AREA)):
            o = fresh((H // 2, W // 2))
            cv2.cuda.resize(g, (W // 2, H // 2), o, interpolation=interp)
            ref = cuda_grid_linear(img, W // 2, H // 2) if nm == 'linear' else cv2.resize(img, (W // 2, H // 2), interpolation=interp)
            r[nm] = written(o.download(), ref)
        r['linear']['reference'] = 'numpy bilinear, src = dst * scale (== img[::2, ::2])'
        r['linear']['equals_pick_even'] = bool((cuda_grid_linear(img, W // 2, H // 2) == img[::2, ::2]).all())
        o = fresh((H * 2, W * 2))   # informational: 2x up on the same grid
        cv2.cuda.resize(g, (W * 2, H * 2), o, interpolation=cv2.INTER_LINEAR)
        r['linear_up_info'] = written(o.download(), cuda_grid_linear(img, W * 2, H * 2))
        ok = (r['linear']['max_diff'] <= 1 and r['nearest']['max_diff'] == 0 and r['area']['max_diff'] <= 1
              and all(r[k]['sentinel_fraction'] < 0.2 for k in ('linear', 'nearest', 'area')))
        return ok, r
    chk('cudawarping_resize_vs_cpu_and_cuda_grid', resize)

    def imgproc():
        g = cv2.cuda_GpuMat()
        g.upload(bgr)
        o = fresh((H, W))
        cv2.cuda.cvtColor(g, cv2.COLOR_BGR2GRAY, o)
        ref = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
        w1 = written(o.download(), ref)
        g1 = cv2.cuda_GpuMat()
        g1.upload(smooth // 2)
        o2 = fresh((H, W))
        cv2.cuda.equalizeHist(g1, o2)
        ref2 = cv2.equalizeHist(smooth // 2)
        w2 = written(o2.download(), ref2)
        return w1['max_diff'] <= 1 and w2['max_diff'] <= 1 and w2['std'] > 1, {'cvtColor': w1, 'equalizeHist': w2}
    chk('cudaimgproc_cvtcolor_equalizehist_vs_cpu', imgproc)

    def npp():
        g = cv2.cuda_GpuMat()
        g.upload(img)
        o = fresh((W, H))
        # rotate by 90 degrees about the origin, shifted back into the frame: (x, y) -> (y, W-1-x); OpenCV 5 signature
        # rotate(src, dsize, angle[, dst[, xShift[, yShift[, interpolation[, stream]]]]]): keyword arguments
        out = cv2.cuda.rotate(src=g, dsize=(H, W), angle=90.0, dst=o, xShift=0.0, yShift=float(W - 1),
                              interpolation=cv2.INTER_NEAREST)
        got = (out if out is not None else o).download()
        ref = np.rot90(img)
        w1 = written(got, ref)
        hist = cv2.cuda.histEven(g, 16, 0, 256).download().ravel()
        href = np.histogram(img, bins=16, range=(0, 256))[0]
        return (w1['max_diff'] == 0 and bool((hist == href).all())), {'rotate': w1, 'histEven_equal': bool((hist == href).all())}
    chk('npp_rotate_histeven_exact', npp)

    def flow():
        shift = 2
        a = cv2.GaussianBlur(smooth, (0, 0), 2)
        b = np.roll(a, shift, axis=1)
        ga, gb = cv2.cuda_GpuMat(), cv2.cuda_GpuMat()
        ga.upload(a)
        gb.upload(b)
        fb = cv2.cuda.FarnebackOpticalFlow.create()
        p = {k: getattr(fb, 'get' + k)() for k in ('NumLevels', 'PyrScale', 'FastPyramids', 'WinSize', 'NumIters', 'PolyN',
                                                   'PolySigma', 'Flags')}
        f = fb.calc(ga, gb, None).download()
        c = cv2.calcOpticalFlowFarneback(a, b, None, p['PyrScale'], p['NumLevels'], p['WinSize'], p['NumIters'], p['PolyN'],
                                         p['PolySigma'], p['Flags'])
        inner, cin = f[20:-20, 20:-20], c[20:-20, 20:-20]
        mx, my = float(inner[..., 0].mean()), float(inner[..., 1].mean())
        d = float(np.abs(inner.astype(np.float64) - cin.astype(np.float64)).max())
        return (d <= 0.05 and mx > 0.5 and abs(my) < 0.3,
                {'cuda_vs_cpu_max': round(d, 5), 'mean_flow': [round(mx, 3), round(my, 3)],
                 'cpu_mean_flow': [round(float(cin[..., 0].mean()), 3), round(float(cin[..., 1].mean()), 3)],
                 'roll': [shift, 0], 'params': p})
    chk('cudaoptflow_farneback_vs_cpu', flow)

    cpu = run_dnn('cpu')
    cu = run_dnn('cuda')
    res['dnn'] = {'cpu': cpu, 'cuda': cu}

    def dnn():
        ok = (cu['rc'] == 0 and cpu['rc'] == 0 and cu.get('vs_numpy_max_diff') is not None and cu['vs_numpy_max_diff'] < 1e-3
              and not cu['switching_to_cpu'] and not cu['whole_graph_on_cpu']
              and dnn_ops_on_cuda(cu['op_backends']))
        return ok, {'cuda': cu, 'cpu_vs_numpy': cpu.get('vs_numpy_max_diff')}
    chk('dnn_cuda_conv_relu_on_cuda_vs_numpy', dnn)
    res['pass'] = all(v['pass'] for v in C.values())
    print('JSDK_CV2CUDA=' + json.dumps(res, sort_keys=True, default=str))
    return 0 if res['pass'] else 1


if __name__ == '__main__':
    if len(sys.argv) > 2 and sys.argv[1] == '--dnn-child':
        dnn_child(sys.argv[2])
        sys.exit(0)
    sys.exit(main(sys.argv))
