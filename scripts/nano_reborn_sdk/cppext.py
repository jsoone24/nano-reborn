"""torch.utils.cpp_extension of both editions under QEMU.

A user's own C++/CUDA extension must build against the wheels as they are.  torch/extension.h includes pybind11, so the
wheel has to carry those headers.  This runs the kit's test tool (tools/jsdk_cppext.py: cpp_extension.load() of a
.cpp + .cu extension) in the edition torch under qemu-aarch64, with the harness of pyext.py (guest Python + edition
wheels; the compilers it spawns are the host cross compilers of the edition's versions and the edition nvcc toolkit).
Each extension must build, load and pass a torch.Tensor both ways.
No GPU under QEMU: the CUDA kernel is compiled (sm_53 code is checked here) but runs only on the board.
"""
import shutil
from pathlib import Path

from . import build as B
from . import pyext as P
from .common import ART, EX, utc, write_json


def run_case(ed, work, site, top, devroot, qlibs, wbin, name):
    bdir = work / f'build-{name}'
    shutil.rmtree(bdir, ignore_errors=True)
    r = P.qemu_setup(ed, work, work, site, qlibs, top, wbin, {},
                     [str(EX / 'tools/jsdk_cppext.py'), str(EX / 'src/jsdk_cppext'), str(bdir)])
    (work / f'{name}.log').write_text(r['stdout'] + '\n--- stderr\n' + r['stderr'])
    line = next((l for l in r['stdout'].splitlines() if l.startswith('JSDK_CPPEXT=')), None)
    import json
    j = json.loads(line[len('JSDK_CPPEXT='):]) if line else {}
    rec = {'exit_code': r['exit_code'], 'result': j, 'log': str(work / f'{name}.log')}
    so = sorted(bdir.glob('jsdk_cppext*.so')) if bdir.exists() else []
    if so:
        rec['object'] = B.elf_info(so[0])
    if not j.get('build'):
        err = (r['stdout'] + r['stderr'])
        i = err.find('fatal error')
        rec['first_fatal_error'] = err[i:i + 300] if i >= 0 else err[-1500:]
    return rec


def main(argv):
    out = Path(argv[0]).resolve() if argv else ART / f'cppext-{utc()}'
    out.mkdir(parents=True, exist_ok=True)
    res = {'class': 'QEMU (qemu-aarch64 user mode) + cross compilers of the build host; no GPU', 'cases': {}}
    for ed in ('full', 'modern'):
        work = out / ed
        shutil.rmtree(work, ignore_errors=True)
        work.mkdir(parents=True)
        top, tk = B.assemble_toolkit(ed, work)
        B.install_dev(ed, top)
        site, wheels = P.edition_wheels(ed, work, pybind11=False)
        devroot, qlibs, debs = P.dev_root(work)
        wbin = P.wrappers(ed, work, devroot, top)
        shipped = (site / 'torch/include/pybind11').is_dir()
        res['cases'][ed] = dict(run_case(ed, work, site, top, devroot, qlibs, wbin, 'as-shipped'), wheel_has_pybind11=shipped)
        res.setdefault('toolkit', {})[ed] = tk['nvcc_version']
        v = res['cases'][ed]
        print(ed, v['exit_code'], v['result'].get('build'), v['result'].get('build_info'), flush=True)
        shutil.rmtree(work / 'toolkit', ignore_errors=True)
        shutil.rmtree(work / 'site', ignore_errors=True)
    res['checks'] = {}
    for ed, info in (('full', 'pybind11 2.13.6 internals 5 cxx11_abi 0'), ('modern', 'pybind11 3.1.0 internals 12 cxx11_abi 1')):
        v = res['cases'][ed]
        obj = v.get('object') or {}
        res['checks'][ed] = {'wheel_has_pybind11': v['wheel_has_pybind11'], 'builds_and_passes': bool(v['result'].get('pass')),
                             'expected_pybind11_and_abi': info in v['result'].get('build_info', ''),
                             'sm53_code_no_ptx': bool(obj.get('cubins') == ['sm_53'] and not obj.get('ptx'))}
    res['pass'] = all(all(c.values()) for c in res['checks'].values())
    write_json(out / 'cppext.json', res)
    print(out / 'cppext.json', res['checks'])
    return 0 if res['pass'] else 1
