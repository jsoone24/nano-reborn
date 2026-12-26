#!/usr/bin/env python3
"""TensorRT 8.5.2 Python bindings (cp312, aarch64) of the Full edition, cross-built on the host.

  nvidia-full-trt-oss-jetson.py OUT [--sources DIR]

Writes OUT/python/tensorrt-8.5.2.2-cp312-none-linux_aarch64.whl. The build is the `python` step of
scripts/nvidia-full-trt-oss.py with these inputs:
  - the open-source part of TensorRT at tag 8.5.2 and pybind11 v2.13.6, fetched with git from github.com into
    DIR (default third_party/sources) and checked against the commits below;
  - TensorRT's headers and libraries for linking: `scripts/stage-nvidia-inputs.py stage full`;
  - the arm64 headers of Python 3.12: `scripts/nvidia-pytorch-inputs.py stage full`.
The plugin library is not rebuilt: the edition uses the one of NVIDIA's Jetson package.
"""
import argparse
import importlib.util
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import git_source

ROOT = Path(__file__).resolve().parents[1]
s = importlib.util.spec_from_file_location('tro', ROOT / 'scripts/nvidia-full-trt-oss.py')
tro = importlib.util.module_from_spec(s)
s.loader.exec_module(tro)
tro.SRC_COMMIT = 'ad932f72126f875392a4336d9ee45b2756d934a0'
tro.TAG = '8.5.2'
tro.STAGE = ROOT / 'artifacts/nvidia-full-bundle/stage-jetson'
tro.PY = ROOT / 'artifacts/nvidia-full-bundle/stage-pytorch/python/py/usr'
# folder -> (repository, commit, tree id, SHA-256 over all files as in scripts/git_source.py); tags 8.5.2 and v2.13.6
SOURCES = {'tensorrt-8.5.2': ('https://github.com/NVIDIA/TensorRT.git', tro.SRC_COMMIT,
                              '26b14f341c7241a468d89670dfbc839238535ab8',
                              'a86b2ed84cdbccd2b786f66431ede6a815a8b67ff7fbef0f5902c8cc4fa3aa9f'),
           'pybind11-2.13.6': ('https://github.com/pybind/pybind11.git', tro.PYBIND_COMMIT,
                               '6d7d5b73a5716237418e592498875df577475ad3',
                               '400ae29c0ba37bf203e71377ec6e06d9b60b1501bef85d793e17bbc1ca8abadc')}


def sources(folder):
    for name, pins in SOURCES.items():
        git_source.checkout(folder / name, *pins)
    tro.SRC, tro.PYBIND = (folder / n for n in SOURCES)


if __name__ == '__main__':
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('out')
    ap.add_argument('--sources', type=Path, default=ROOT / 'third_party/sources')
    a = ap.parse_args()
    sources(a.sources.resolve())
    r = tro.python(a.out)
    sys.exit(0 if r.get('build_exit') == 0 and 'wheel' in r else 1)
