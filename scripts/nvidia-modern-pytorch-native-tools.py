#!/usr/bin/env python3
"""Build the x86-64 generators that a PyTorch cross build runs.

  nvidia-modern-pytorch-native-tools.py SRC OUT

A cross build cannot run the aarch64 programs it builds. PyTorch v2.7.1 and v2.14.1 run two such generators:
  - SLEEF's mkrename/mkalias/mkdisp: with CMAKE_CROSSCOMPILING, SLEEF imports
    them from ${NATIVE_BUILD_DIR}/bin (third_party/sleef/CMakeLists.txt
    add_host_executable); configure then needs -DNATIVE_BUILD_DIR=OUT/sleef.
  - protoc: cmake/ProtoBuf.cmake uses CAFFE2_CUSTOM_PROTOC_EXECUTABLE when it
    exists, otherwise the target-built protoc; configure then needs
    -DCAFFE2_CUSTOM_PROTOC_EXECUTABLE=OUT/protobuf/protoc.
Both are built from the pinned submodule sources in SRC with the host gcc, so
generated code matches the target libraries built from the same sources.
MAX_JOBS limits the parallel jobs. Writes OUT/native-tools.json (commits, compilers, tool hashes, commands, exit codes).
"""
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

SLEEF_TOOLS = ['mkrename', 'mkalias', 'mkdisp', 'mkrename_gnuabi', 'mkmasked_gnuabi', 'addSuffix']


def run(cmd, log):
    with open(log, 'a') as f:
        f.write('$ ' + ' '.join(cmd) + '\n')
        f.flush()
        p = subprocess.run(cmd, stdout=f, stderr=subprocess.STDOUT)
    return {'command': cmd, 'exit_code': p.returncode}


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def main(src, out):
    src, out = Path(src).resolve(), Path(out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    log = out / 'native-tools.log'
    log.write_text('')
    host = ['-DCMAKE_C_COMPILER=/usr/bin/gcc', '-DCMAKE_CXX_COMPILER=/usr/bin/g++', '-DCMAKE_BUILD_TYPE=Release',
            '-G', 'Ninja']
    ninja = ['ninja', '-j', os.environ.get('MAX_JOBS', str(os.cpu_count())), '-C']
    steps = []
    sleef = out / 'sleef'
    steps.append(run(['cmake', '-S', str(src / 'third_party/sleef'), '-B', str(sleef), *host,
                      '-DSLEEF_BUILD_TESTS=OFF', '-DSLEEF_BUILD_DFT=OFF', '-DSLEEF_BUILD_QUAD=OFF',
                      '-DSLEEF_BUILD_GNUABI_LIBS=OFF', '-DSLEEF_BUILD_SCALAR_LIB=OFF'], log))
    if steps[-1]['exit_code'] == 0:
        steps.append(run([*ninja, str(sleef), *SLEEF_TOOLS], log))
    pb = out / 'protobuf'
    if steps[-1]['exit_code'] == 0:
        steps.append(run(['cmake', '-S', str(src / 'third_party/protobuf/cmake'), '-B', str(pb), *host,
                          '-Dprotobuf_BUILD_TESTS=OFF', '-Dprotobuf_BUILD_SHARED_LIBS=OFF'], log))
    if steps[-1]['exit_code'] == 0:
        steps.append(run([*ninja, str(pb), 'protoc'], log))
    ok = all(s['exit_code'] == 0 for s in steps)
    tools = {}
    if ok:
        for t in SLEEF_TOOLS:
            tools[f'sleef/bin/{t}'] = sha(sleef / 'bin' / t)
        tools['protobuf/protoc'] = sha(pb / 'protoc')
    git = lambda d: subprocess.run(['git', '-C', str(src / d), 'rev-parse', 'HEAD'], capture_output=True,
                                   text=True).stdout.strip()
    ver = lambda c: subprocess.run([c, '--version'], capture_output=True, text=True).stdout.split('\n')[0]
    protoc_v = subprocess.run([str(pb / 'protoc'), '--version'], capture_output=True, text=True).stdout.strip() if ok else None
    rec = {'ok': ok, 'steps': steps,
           'sources': {'third_party/sleef': git('third_party/sleef'), 'third_party/protobuf': git('third_party/protobuf')},
           'host_compilers': {'gcc': ver('/usr/bin/gcc'), 'g++': ver('/usr/bin/g++'), 'cmake': ver('cmake')},
           'tools_sha256': tools, 'protoc_version': protoc_v,
           'configure_args': [f'-DNATIVE_BUILD_DIR={sleef}', f'-DCAFFE2_CUSTOM_PROTOC_EXECUTABLE={pb / "protoc"}']}
    (out / 'native-tools.json').write_text(json.dumps(rec, indent=1) + '\n')
    print(out / 'native-tools.json', ok)
    return 0 if ok else 1


if __name__ == '__main__':
    if len(sys.argv) != 3:
        print(__doc__, file=sys.stderr)
        sys.exit(64)
    sys.exit(main(*sys.argv[1:]))
