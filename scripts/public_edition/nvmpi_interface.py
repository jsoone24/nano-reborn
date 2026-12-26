#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Nano Reborn contributors
"""List what libnvmpi needs from NVIDIA's NvBufSurface.cpp, without reading that file.

  nvmpi_interface.py OUT_DIR

Builds libnvmpi the way scripts/nano_reborn_sdk/ffmpeg.py does, with the MMAPI class NvBufSurface left out, and records
the symbols the link then reports as undefined (demangled). That list is the interface a clean-room replacement must
provide. It is taken from the linker, so nobody has to open NvBufSurface.cpp to get it.
"""
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts'))
from nano_reborn_sdk import ffmpeg as F  # noqa: E402
from nano_reborn_sdk import noblesysroot as NS  # noqa: E402
from nano_reborn_sdk import sources as S  # noqa: E402


def main(out):
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    F.MMAPI_CLASSES = [c for c in F.MMAPI_CLASSES if c != 'NvBufSurface']
    F.CLEANROOM = []        # link without the project's replacement, so the linker names what is missing
    sysroot, _ = NS.build(out / 'sysroot', F.SYSROOT_REQUEST)
    x36, _ = S.jetson_deb('mmapi-r36')
    mmapi = x36 / 'tree/usr/src/jetson_multimedia_api'
    jn, _ = F.git_src('jetson-nvmpi')
    work = out / 'work'
    lib, rec = F.build_nvmpi(work, sysroot, mmapi, jn)
    tail = rec.get('link_tail', '') if rec else ''
    if lib is not None:
        print('libnvmpi linked without NvBufSurface.cpp: nothing to replace')
        res = {'undefined': []}
    else:
        if rec.get('failed'):
            raise SystemExit('compile failed: %s' % rec['failed'])
        mangled = sorted(set(re.findall(r"undefined reference to `([^']+)'", tail)))
        # ld prints the names demangled
        res = {'undefined': mangled, 'link_tail': tail}
    users = {}
    objd = work / 'nvmpi-obj'
    for o in sorted(objd.glob('*.o')):
        nm = subprocess.run([str(F.TC / 'usr/bin/aarch64-linux-gnu-nm'), '-C', '-u', str(o)], capture_output=True, text=True).stdout
        for line in nm.splitlines():
            s = line.strip().split(' ', 1)[-1].strip()
            if 'NvBufSurf' in s or 'NvBufSurface' in s:
                users.setdefault(s, []).append(o.stem)
    res['nvbufsurf_symbols_used_by_object'] = users
    (out / 'interface.json').write_text(json.dumps(res, indent=1) + '\n')
    print(json.dumps({k: v for k, v in res.items() if k != 'link_tail'}, indent=1))
    return 0


if __name__ == '__main__':
    sys.exit(main(*sys.argv[1:]))
