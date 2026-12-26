#!/usr/bin/env python3
"""PyTorch 2.7.1 for the Full edition, with GPU profiling (Kineto with CUPTI).

  nvidia-full-pytorch-kineto.py native    SRC [OUT]             host SLEEF generators and protoc
  nvidia-full-pytorch-kineto.py configure SRC BUILD [--reuse]
  nvidia-full-pytorch-kineto.py build     BUILD PREFIX JOBS [targets..]
  nvidia-full-pytorch-kineto.py wheel     SRC BUILD OUT

nvidia-full-pytorch.py does the work; its head lists the inputs. This file only tells PyTorch where CUPTI is:
v2.7.1 cmake/Dependencies.cmake looks for libcupti.so in the CUDA directory's own lib folders, not in
targets/aarch64-linux/lib, and falls back to a profiler without GPU events. The two CMake cache entries below are what
its search would have set. libtorch_cpu links CUPTI by its library name; the wheel contains no NVIDIA library.
"""
import importlib.util
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def load(name, file):
    s = importlib.util.spec_from_file_location(name, ROOT / 'scripts' / file)
    m = importlib.util.module_from_spec(s)
    s.loader.exec_module(m)
    return m


fw = load('fw', 'nvidia-full-pytorch-wheel.py')
fp = fw.fp
STAGE = fp.STAGE


def kineto_options():
    tgt = STAGE / 'cuda-11.8/targets/aarch64-linux'
    return {'USE_KINETO': 'ON', 'USE_CUPTI_SO': 'ON',
            'CUPTI_LIBRARY_PATH': str(tgt / 'lib/libcupti.so'), 'CUPTI_INCLUDE_DIR': str(tgt / 'include')}


if __name__ == '__main__':
    a = sys.argv[1:]
    if a[:1] == ['native'] and len(a) in (2, 3):
        sys.exit(load('nt', 'nvidia-modern-pytorch-native-tools.py').main(a[1], (a + [fp.NATIVES['2.7.1']])[2]))
    elif a[:1] == ['configure'] and len(a) >= 3:
        fp.OPTIONS.update(kineto_options())
        fp.configure(a[1], a[2], reuse='--reuse' in a[3:], stage=str(STAGE))
        b = Path(a[2])
        text = (b / 'configure.log').read_text(errors='replace')
        cache = (b / 'CMakeCache.txt').read_text(errors='replace')
        ninja = (b / 'build.ninja').read_text(errors='replace') if (b / 'build.ninja').exists() else ''
        k = {'kineto_options': kineto_options(),
             'found_cupti': 'Found CUPTI' in text, 'cpu_only_kineto_message': 'CPU-only Kineto' in text,
             'cache': [l for l in cache.splitlines() if l.split(':')[0] in
                       ('LIBKINETO_NOCUPTI', 'CUPTI_LIBRARY_PATH', 'CUPTI_INCLUDE_DIR', 'CUDA_cupti_LIBRARY', 'USE_CUPTI_SO', 'USE_KINETO')],
             'build_ninja_LIBKINETO_NOCUPTI': ninja.count('-DLIBKINETO_NOCUPTI'),
             'build_ninja_libcupti': ninja.count('libcupti')}
        (b / 'kineto-configure.json').write_text(json.dumps(k, indent=1) + '\n')
        print(json.dumps(k, indent=1))
        sys.exit(0 if k['found_cupti'] and not k['build_ninja_LIBKINETO_NOCUPTI'] else 1)
    elif a[:1] == ['build'] and len(a) >= 4:
        r = fp.build(a[1], a[2], int(a[3]), a[4:])
        sys.exit(3 if r['abort'] else (1 if r['exit_code'] else 0))
    elif a[:1] == ['wheel'] and len(a) == 4:
        sys.exit(fw.main(*a[1:]))
    print(__doc__, file=sys.stderr)
    sys.exit(64)
