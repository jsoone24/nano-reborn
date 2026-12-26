#!/usr/bin/env python3
"""Extract verified sources only into absent directories; never overwrite a source tree."""
import hashlib
import json
from pathlib import Path
import tarfile
ROOT=Path(__file__).resolve().parents[1]
import sys
sys.path.insert(0, str(ROOT / "tools"))
from labpaths import ProjectPath as Path
ROOT = Path(ROOT)
SOURCES=ROOT/'third_party/sources'
LAYOUT={'linux-7.2.8.tar.xz':'upstream','nvidia-r32.7.6-public_sources.tbz2':'nvidia-r32.7.6','proot-5.4.1.tar.gz':'proot-5.4.1','jetson-210_linux_r32.7.6_aarch64.tbz2':'nvidia-bsp-r32.7.6'}
def extract(archive,dest,expected):
    with archive.open('rb') as f: actual=hashlib.file_digest(f,'sha256').hexdigest()
    if actual!=expected: raise RuntimeError('Archive checksum mismatch: '+archive.name)
    if dest.exists():
        mark=dest/'.archive-sha256'
        if not mark.is_file() or mark.read_text().strip()!=expected:
            raise RuntimeError(f'{dest} is not the whole content of {archive.name}: move it away and run this again')
        print('EXISTS_UNMODIFIED_BY_THIS_RUN',dest); return
    dest.mkdir(parents=True)
    with tarfile.open(archive) as tf: tf.extractall(dest,filter='data')
    (dest/'.archive-sha256').write_text(actual+'\n')
    print('EXTRACTED_VERIFIED_ARCHIVE',dest)
def main():
    lock=json.loads((ROOT/'manifests/sources.lock.json').read_text())
    for item in lock:
        if item['filename'] in LAYOUT:
            extract(ROOT/'downloads'/item['filename'],SOURCES/LAYOUT[item['filename']],item['sha256'])
    extract(SOURCES/'nvidia-r32.7.6/Linux_for_Tegra/source/public/kernel_src.tbz2',SOURCES/'nvidia-kernel-r32.7.6','fffe7daf197794e7bd98651ae83aa5e476ad243f637c89ed5945394d4e15f289')
if __name__=='__main__':main()
