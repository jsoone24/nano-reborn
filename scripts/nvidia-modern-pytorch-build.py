#!/usr/bin/env python3
"""Build the PyTorch tree that nvidia-modern-pytorch-configure.py configured.

  nvidia-modern-pytorch-build.py BUILD LOG_PREFIX JOBS [TARGET ...]

Runs `ninja -C BUILD -j JOBS -k 1 [TARGET ...]` with the environment of the configure step and checks every 5 s the
free memory, the memory of the ninja process tree, the free disk space and (less often) the size of BUILD with its
ccache. It stops the build when free space < 10 GiB, BUILD + ccache > 40 GiB or MemAvailable < 1.5 GiB. Run the same
command again to go on. Writes LOG_PREFIX.log (ninja output) and LOG_PREFIX.json (result, peaks, progress).
"""
import json
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STAGE = ROOT / 'artifacts/nvidia-modern-j122/stage-pytorch'
MIN_FREE = 10 << 30
MAX_BUILD = 40 << 30
MIN_AVAIL = 3 << 29   # 1.5 GiB


def env_for(build, stage, jobs):
    """The environment of the configure and the build steps."""
    return dict(os.environ, CUDA_TOOLKIT_ROOT=str(stage / 'cuda-12.9'), TORCH_CUDA_ARCH_LIST='5.3', MAX_JOBS=str(jobs),
                USE_FLASH_ATTENTION='0', USE_NCCL='0', USE_DISTRIBUTED='0', BUILD_TEST='0',
                PYTORCH_BUILD_VERSION='2.14.1', PYTORCH_BUILD_NUMBER='0',      # torch.__version__ without a git suffix
                LD=str(ROOT / '.local/toolchain/usr/bin/aarch64-linux-gnu-ld'), OpenBLAS_HOME=str(stage / 'blas/view'),
                CCACHE_DIR=str(build.parent / 'ccache'), CCACHE_MAXSIZE='10G')


def mem_available():
    for line in open('/proc/meminfo'):
        if line.startswith('MemAvailable:'):
            return int(line.split()[1]) << 10
    return 0


def tree_rss(pid):
    out = subprocess.run(['ps', '-eo', 'pid,ppid,rss'], capture_output=True, text=True).stdout.split('\n')[1:]
    kids, rss = {}, {}
    for line in out:
        p = line.split()
        if len(p) == 3:
            kids.setdefault(int(p[1]), []).append(int(p[0]))
            rss[int(p[0])] = int(p[2]) << 10
    total, stack = 0, [pid]
    while stack:
        q = stack.pop()
        total += rss.get(q, 0)
        stack.extend(kids.get(q, []))
    return total


def du(*paths):
    total = 0
    for path in paths:
        if Path(path).exists():
            p = subprocess.run(['du', '-sb', str(path)], capture_output=True, text=True)
            total += int(p.stdout.split()[0]) if p.returncode == 0 and p.stdout else 0
    return total


def sanitize_macros(build):
    """Apply build/prefix-map.json to the generated caffe2/core/macros.h, whose CAFFE2_BUILD_STRINGS
    (CXX_COMPILER, CXX_FLAGS, CUDA_FLAGS) are compiled into torch.__config__.show() and installed.
    Idempotent. CMake rewrites the file whenever it reconfigures, so callers re-check afterwards."""
    pm, macros = build / 'prefix-map.json', build / 'caffe2/core/macros.h'
    if not pm.exists() or not macros.exists():
        return None
    roots = json.loads(pm.read_text())
    text = macros.read_text()
    new = text
    for k, v in sorted(roots.items(), key=lambda kv: -len(kv[0])):
        new = new.replace(k, v)
    if new != text:
        macros.write_text(new)
    return {'changed': new != text, 'host_paths_left': sum(new.count(k) for k in roots)}


def main(build, prefix, jobs, targets):
    build = Path(build).resolve()
    env = env_for(build, STAGE, jobs)
    cmd = [str(ROOT / 'tools/with-env'), 'ninja', '-C', str(build), '-j', str(jobs), '-k', '1', *targets]
    res = {'command': cmd, 'env': {k: env[k] for k in ('CUDA_TOOLKIT_ROOT', 'OpenBLAS_HOME', 'LD', 'CCACHE_DIR', 'CCACHE_MAXSIZE', 'TORCH_CUDA_ARCH_LIST') if k in env}, 'targets': targets, 'jobs': jobs, 'limits': {'min_free': MIN_FREE, 'max_build': MAX_BUILD,
           'min_mem_available': MIN_AVAIL}, 'samples': 0, 'peak_tree_rss': 0, 'min_mem_available': None,
           'min_free': None, 'max_build_bytes': du(build, build.parent / 'ccache'), 'build_bytes_before': None, 'abort': None}
    res['build_bytes_before'] = res['max_build_bytes']
    if (build / 'prefix-map.json').exists() and not targets:
        # let the first CMake regeneration (after ATen codegen) happen before mapping macros.h
        pre = subprocess.run(cmd + ['c10'], capture_output=True, text=True, env=env)
        Path(f'{prefix}.pre.log').write_text(pre.stdout + pre.stderr)
        res['pre_c10_exit_code'] = pre.returncode
        res['macros_sanitize_before'] = sanitize_macros(build)
    log = open(f'{prefix}.log', 'w')
    t0 = time.time()
    p = subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT, env=env, start_new_session=True)
    n = 0
    while p.poll() is None:
        time.sleep(5)
        n += 1
        avail = mem_available()
        free = os.statvfs(build).f_bavail * os.statvfs(build).f_frsize
        rss = tree_rss(p.pid)
        res['samples'] = n
        res['peak_tree_rss'] = max(res['peak_tree_rss'], rss)
        res['min_mem_available'] = avail if res['min_mem_available'] is None else min(res['min_mem_available'], avail)
        res['min_free'] = free if res['min_free'] is None else min(res['min_free'], free)
        if n % 24 == 0:
            res['max_build_bytes'] = max(res['max_build_bytes'], du(build, build.parent / 'ccache'))
        reason = None
        if free < MIN_FREE:
            reason = f'free space {free} < {MIN_FREE}'
        elif res['max_build_bytes'] > MAX_BUILD:
            reason = f'build tree {res["max_build_bytes"]} > {MAX_BUILD}'
        elif avail < MIN_AVAIL:
            reason = f'MemAvailable {avail} < {MIN_AVAIL}'
        if reason:
            res['abort'] = reason
            os.killpg(p.pid, signal.SIGTERM)
            try:
                p.wait(60)
            except subprocess.TimeoutExpired:
                os.killpg(p.pid, signal.SIGKILL)
            break
        with open(f'{prefix}.log', 'rb') as fh:
            fh.seek(max(0, fh.seek(0, 2) - 20000))
            tail = fh.read().decode(errors='replace')
        prog = re.findall(r'^\[(\d+)/(\d+)\]', tail, re.M)
        if prog:
            res['progress'] = [int(prog[-1][0]), int(prog[-1][1])]
        res['wall_seconds'] = round(time.time() - t0, 1)
        res['last_sample'] = {'mem_available': avail, 'free': free, 'tree_rss': rss}
        Path(f'{prefix}.json').write_text(json.dumps(res, indent=1) + '\n')
    p.wait()
    log.close()
    res['exit_code'] = p.returncode
    res['wall_seconds'] = round(time.time() - t0, 1)
    res['max_build_bytes'] = max(res['max_build_bytes'], du(build, build.parent / 'ccache'))
    text = open(f'{prefix}.log', errors='replace').read()
    prog = re.findall(r'^\[(\d+)/(\d+)\]', text, re.M)
    res['progress'] = [int(prog[-1][0]), int(prog[-1][1])] if prog else None
    res['failed'] = re.findall(r'^FAILED: .*$', text, re.M)[:5]
    first_err = re.search(r'^FAILED: .*?(?=^\[\d+/\d+\]|^ninja: build stopped|\Z)', text, re.S | re.M)
    res['first_failure_excerpt'] = first_err.group(0)[-6000:] if first_err else None
    res['ninja_tail'] = text[-1500:]
    if (build / 'prefix-map.json').exists():
        roots = json.loads((build / 'prefix-map.json').read_text())
        mt = (build / 'caffe2/core/macros.h').read_text()
        res['macros_host_paths_after'] = sum(mt.count(k) for k in roots)
    Path(f'{prefix}.json').write_text(json.dumps(res, indent=1) + '\n')
    print(f'{prefix}.json', res['exit_code'], res['abort'])
    return res


if __name__ == '__main__':
    if len(sys.argv) < 4:
        print(__doc__, file=sys.stderr)
        sys.exit(64)
    r = main(sys.argv[1], sys.argv[2], int(sys.argv[3]), sys.argv[4:])
    sys.exit(3 if r['abort'] else (1 if r['exit_code'] else 0))
