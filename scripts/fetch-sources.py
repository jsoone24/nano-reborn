#!/usr/bin/env python3
"""Download the archives of manifests/sources.lock.json. A file gets its name only after its size and SHA-256 are checked."""
import argparse
import hashlib
import json
from pathlib import Path
import urllib.request

ROOT=Path(__file__).resolve().parents[1]
import sys
sys.path.insert(0, str(ROOT / "tools"))
from labpaths import ProjectPath as Path
ROOT = Path(ROOT)
def digest(path):
    with path.open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()
def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--only');a=p.parse_args()
    items=json.loads((ROOT/'manifests/sources.lock.json').read_text())
    if a.only:
        items=[item for item in items if item['filename']==a.only]
        if not items:p.error('Unknown locked filename')
    dest=ROOT/'downloads';dest.mkdir(exist_ok=True)
    for item in items:
        name=item['filename']
        if Path(name).name!=name or not item['url'].startswith('https://'):raise ValueError('Unsafe source entry')
        path=dest/name
        if path.exists():
            if digest(path)!=item['sha256']:raise RuntimeError('Existing archive mismatch; preserved: '+name)
            print('VERIFIED',name);continue
        partial=path.with_name(name+'.partial')
        with urllib.request.urlopen(item['url'],timeout=60) as response,partial.open('wb') as out:
            size=0
            while data:=response.read(1024*1024):
                size+=len(data)
                if size>item['size']:raise RuntimeError('Download larger than locked size')
                out.write(data)
        if digest(partial)!=item['sha256'] or size!=item['size']:raise RuntimeError('Download checksum/size mismatch '+name)
        partial.rename(path);print('DOWNLOADED_VERIFIED',name)
if __name__=='__main__':main()
