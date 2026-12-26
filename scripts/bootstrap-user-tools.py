#!/usr/bin/env python3
"""Unpack the build tools pinned in manifests/host-tools.lock.json into .local/toolchain of this checkout.
Nothing is installed on the system: no package scripts run, QEMU is not registered, and neither root rights nor a changed
PATH are needed.
"""
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
from labpaths import ProjectPath as Path
import ubuntu_debs
ROOT = Path(ROOT)
ARCHIVE='http://archive.ubuntu.com/ubuntu/'
PACKAGES=['gcc-aarch64-linux-gnu','g++-aarch64-linux-gnu','qemu-user-static','proot','debootstrap','device-tree-compiler','bc','bison','flex','libssl-dev','libelf-dev','cpio','rsync']
def run(argv, **kw):
    return subprocess.run(argv,check=True,text=True,**kw)
def main():
    dest=ROOT/'.local/toolchain'; cache=ROOT/'cache/host-debs'
    dest.mkdir(parents=True,exist_ok=True); cache.mkdir(parents=True,exist_ok=True)
    lock=ROOT/'manifests/host-tools.lock.json'
    if not lock.is_file():
        raise RuntimeError('Committed package lock required; never silently resolve newer versions')
    manifest=json.loads(lock.read_text())['packages']
    for item in manifest:
        name,version,expected=item['package'],item['version'],item['sha256']
        archive=ROOT/item['archive']
        if archive.parent.resolve()!=cache.resolve(): raise ValueError('Unsafe cache path')
        if not archive.exists():
            # Ubuntu's archive, its snapshot service, then Launchpad; the SHA-256 is checked before the file gets its name
            print('DOWNLOADED',ubuntu_debs.fetch(ARCHIVE+item['filename'],archive,expected),flush=True)
        if not archive.is_file() or hashlib.sha256(archive.read_bytes()).hexdigest()!=expected:
            raise RuntimeError('Locked package checksum mismatch or unavailable: '+name)
        run(['dpkg-deb','-x',str(archive),str(dest)])
        print('EXTRACTED_LOCKED',name,version,flush=True)
    print('User tools ready:',dest)
if __name__=='__main__': main()
