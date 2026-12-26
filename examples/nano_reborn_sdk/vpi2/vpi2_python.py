#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Nano Reborn contributors
"""Python modules vpi and vpi2 (VPI 2.4.8) on one named backend, against references made with numpy.

  vpi2_python.py cpu|cuda [test]

Every call names its backend, so nothing can fall back to another one without an error.
"""
import os
import sys

import numpy as np

W, H = 320, 240


def picture(dx=0, dy=0):
    """Smooth random texture that is defined everywhere, so that moved copies are exact."""
    y, x = np.mgrid[0:H, 0:W]
    x, y = x - dx + 4096, y - dy + 4096
    out = np.zeros((H, W))
    for cell, part, seed in ((13, .55, 1), (5, .30, 2), (3, .15, 3)):
        grid = np.random.default_rng(seed).integers(0, 256, (1600, 1600)).astype(float)
        cx, cy, a, b = x // cell, y // cell, (x % cell) / cell, (y % cell) / cell
        a, b = a * a * (3 - 2 * a), b * b * (3 - 2 * b)
        out += part * ((grid[cy, cx] * (1 - a) + grid[cy, cx + 1] * a) * (1 - b)
                       + (grid[cy + 1, cx] * (1 - a) + grid[cy + 1, cx + 1] * a) * b)
    return out.astype(np.uint8)


def pad(img, n, clamp):
    return np.pad(img.astype(float), n, mode='edge' if clamp else 'constant')


def filtered(img, kernel, clamp):
    kernel = np.asarray(kernel, float)
    n = kernel.shape[0] // 2
    p, out = pad(img, n, clamp), np.zeros(img.shape)
    for j in range(kernel.shape[0]):
        for i in range(kernel.shape[1]):
            out += kernel[j, i] * p[j:j + img.shape[0], i:i + img.shape[1]]
    return np.clip(out, 0, 255)


def close(got, want, tol, border=0):
    got, want = np.asarray(got, float), np.asarray(want, float)
    assert got.shape == want.shape, f'shape {got.shape}, expected {want.shape}'
    if border:
        got, want = got[border:-border, border:-border], want[border:-border, border:-border]
    assert got.min() != got.max(), 'the output is flat'
    worst = np.abs(got - want).max()
    assert worst <= tol, f'largest difference {worst:.3g}, allowed {tol}'
    return f'largest difference from the reference {worst:.3g} (allowed {tol})'


class Tests:
    def __init__(self, vpi, backend):
        self.vpi, self.be, self.a = vpi, backend, picture()
        self.im = vpi.asimage(self.a)

    def box_filter(self):
        out = self.im.box_filter(5, border=self.vpi.Border.ZERO, backend=self.be)
        return close(out.cpu(), filtered(self.a, np.full((5, 5), 1 / 25), False), 1.01)

    def gaussian_filter(self):
        r = np.arange(7) - 3
        k = np.exp(-(r[:, None] ** 2 + r[None, :] ** 2) / (2 * 1.7 ** 2))
        out = self.im.gaussian_filter(7, 1.7, border=self.vpi.Border.CLAMP, backend=self.be)
        return close(out.cpu(), filtered(self.a, k / k.sum(), True), 1.01)

    def convolution(self):
        k = np.array([[1, 2, 1], [2, 4, 2], [1, 2, 1]], np.float32) / 16
        out = self.im.convolution(k, border=self.vpi.Border.ZERO, backend=self.be)
        return close(out.cpu(), filtered(self.a, k, False), 1.01)

    def rescale(self):
        out = self.im.rescale((W // 2, H // 2), interp=self.vpi.Interp.LINEAR, border=self.vpi.Border.ZERO,
                              backend=self.be)
        f = self.a.astype(float)
        want = (f[0::2, 0::2] + f[0::2, 1::2] + f[1::2, 0::2] + f[1::2, 1::2]) / 4
        return close(out.cpu(), want, 1.01, 1)

    def convert(self):
        out = self.im.convert(self.vpi.Format.S16, scale=3, offset=-100, backend=self.be)
        first = close(out.cpu(), 3.0 * self.a - 100, 0.01)
        bgr = np.dstack([self.a, 255 - self.a, self.a // 2]).astype(np.uint8)
        out = self.vpi.asimage(bgr, self.vpi.Format.BGR8).convert(self.vpi.Format.RGB8, backend=self.be)
        close(out.cpu(), bgr[:, :, ::-1], 0.01)
        return first + '; BGR to RGB exact'

    def remap(self):
        warp = self.vpi.WarpMap(self.vpi.WarpGrid((W, H)))
        points = np.asarray(warp)
        points[:, :, 0] += 3
        points[:, :, 1] += 2
        out = self.im.remap(warp, interp=self.vpi.Interp.LINEAR, border=self.vpi.Border.ZERO, backend=self.be)
        want = np.zeros_like(self.a)
        want[:H - 2, :W - 3] = self.a[2:, 3:]
        return close(out.cpu(), want, 1.01, 5)

    def median_filter(self):
        out = self.im.median_filter((3, 3), border=self.vpi.Border.ZERO, backend=self.be)
        p = np.pad(self.a, 1)
        stack = [p[j:j + H, i:i + W] for j in range(3) for i in range(3)]
        return close(out.cpu(), np.median(stack, axis=0), 0.01)

    def harris(self):
        img, true = np.full((H, W), 20, np.uint8), []
        for y0 in (40, 140):
            for x0 in (40, 130, 220):
                img[y0:y0 + 50, x0:x0 + 60] = 220
                true += [(x, y) for x in (x0, x0 + 59) for y in (y0, y0 + 49)]
        corners, _ = self.vpi.asimage(img).harriscorners(backend=self.be)
        found, true = np.array(corners.cpu(), float), np.array(true, float)
        assert len(found), 'no corner found'
        near = np.abs(found[:, None] - true[None]).max(2) <= 3
        assert near.any(0).all() and near.any(1).all(), f'{near.any(0).sum()} of {len(true)} corners found'
        return f'{len(true)} of {len(true)} true corners found, none elsewhere'

    def optical_flow_pyrlk(self):
        gy, gx = np.mgrid[60:H - 59:30, 60:W - 59:30]
        points = np.stack([gx.ravel(), gy.ravel()], 1).astype(np.float32)
        track = self.vpi.OpticalFlowPyrLK(self.im, self.vpi.asarray(points), 4, backend=self.be)
        moved, lost = track(self.vpi.asimage(picture(5, -3)))
        moved, lost = np.array(moved.cpu(), float), np.array(lost.cpu()).ravel()
        worst = np.abs(moved - points - (5, -3)).max()
        assert not lost.any() and worst < 0.25, f'{(lost != 0).sum()} points lost, largest error {worst:.3g} px'
        return f'{len(points)} points follow the true move, largest error {worst:.3g} px'

    def stereo(self):
        left, right = self.vpi.asimage(self.a), self.vpi.asimage(picture(-8, 0))
        out = self.vpi.stereodisp(left, right, maxdisp=64, backend=self.be)
        got = np.array(out.cpu(), float)[10:-10, 74:-10] / 32
        good = (np.abs(got - 8) <= 0.5).mean()
        assert good >= 0.95, f'only {good:.1%} of the pixels show the true disparity'
        return f'{good:.2%} of the pixels show the true disparity 8'

    def cuda_buffer(self):
        """A picture on the GPU goes out through __cuda_array_interface__ and comes back unchanged."""
        if self.be != self.vpi.Backend.CUDA:
            return None
        with self.im.rlock_cuda() as data:
            held = self.vpi.asimage(data)
            back = held.convert(self.vpi.Format.S16, backend=self.be)
        return close(back.cpu(), self.a, 0.01)


NAMES = [n for n in vars(Tests) if not n.startswith('_')]


def main():
    if len(sys.argv) < 2 or sys.argv[1] not in ('cpu', 'cuda'):
        print(__doc__)
        return 2
    label = sys.argv[1].upper()
    try:
        import vpi
        import vpi2
    except ImportError as e:
        print(f'FAIL Python {label}: the module does not load: {e}')
        sys.stdout.flush()
        os._exit(3)
    assert vpi2 is vpi
    print(f'module vpi {vpi.__version__}, vpi2 {vpi2.__version__}, Python {sys.version.split()[0]}, '
          f'numpy {np.__version__}')
    bad = 0
    if not vpi.__version__.startswith('2.4.'):
        print('FAIL this is not VPI 2.4')
        bad = 1
    backend = {'cpu': vpi.Backend.CPU, 'cuda': vpi.Backend.CUDA}[sys.argv[1]]
    try:
        tests = Tests(vpi, backend)
    except Exception as e:                                    # noqa: BLE001 - reported, and the run fails
        print(f'FAIL Python {label}: VPI does not start: {e}')
        sys.stdout.flush()
        os._exit(3)
    for name in sys.argv[2:] or NAMES:
        try:
            text = getattr(tests, name)()
            if text is not None:
                print(f'PASS Python {label:4} {name:20} {text}')
        except Exception as e:                                # noqa: BLE001 - reported, and the run fails
            bad += 1
            print(f'FAIL Python {label:4} {name:20} {type(e).__name__}: {e}')
    print(f'RESULT {"FAIL" if bad else "PASS"}: Python {label}, {bad} failures')
    return 1 if bad else 0


if __name__ == '__main__':
    code = main()
    sys.stdout.flush()
    sys.exit(code)
