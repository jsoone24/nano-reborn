#!/usr/bin/env python3
"""R32 graphics/multimedia bundle verifier (stdlib only). Runs before anything is written to the prefix.

  verify_bundle.py BUNDLE_DIR
  verify_bundle.py --fw-aliases BUNDLE_DIR    print "ALIAS TARGET SHA256" lines from MANIFEST firmware_aliases

Checks against the bundle's own records (BUNDLE.json -> MANIFEST.json):
  - MANIFEST id equals BUNDLE id, and MANIFEST.json has the sha256 BUNDLE.json records;
  - every listed file exists, is a regular file and has its sha256 and mode;
  - every listed link is a symlink with exactly its target;
  - lib/, gst/, v4lnv/, share/ and bin/ hold nothing the manifest does not list.
Exit 0 only if everything matches.
"""
import hashlib
import json
import os
import sys
from pathlib import Path


def sha(p):
    h = hashlib.sha256()
    with open(p, 'rb') as f:
        for b in iter(lambda: f.read(1 << 20), b''):
            h.update(b)
    return h.hexdigest()


def main(root):
    root = Path(root)
    b = json.loads((root / 'BUNDLE.json').read_text())
    if sha(root / 'MANIFEST.json') != b['manifest_sha256']:
        raise SystemExit('MANIFEST.json sha256 differs from BUNDLE.json')
    man = json.loads((root / 'MANIFEST.json').read_text())
    if man['id'] != b['id']:
        raise SystemExit('MANIFEST id mismatch')
    listed = set()
    for e in man['files']:
        p = root / e['path']
        if p.is_symlink() or not p.is_file():
            raise SystemExit(f'{e["path"]}: not a regular file')
        if sha(p) != e['sha256']:
            raise SystemExit(f'{e["path"]}: sha256 mismatch')
        if f'{p.stat().st_mode & 0o7777:04o}' != e['mode']:
            raise SystemExit(f'{e["path"]}: mode mismatch')
        listed.add(e['path'])
    for l in man['links']:
        p = root / l['path']
        if not p.is_symlink() or os.readlink(p) != l['target']:
            raise SystemExit(f'link {l["path"]} wrong')
        listed.add(l['path'])
    extra = []
    for top in ('lib', 'gst', 'v4lnv', 'share', 'bin'):
        for dp, dn, fn in os.walk(root / top):
            for n in fn + [d for d in dn if (Path(dp) / d).is_symlink()]:
                rel = (Path(dp) / n).relative_to(root).as_posix()
                if rel not in listed:
                    extra.append(rel)
    if extra:
        raise SystemExit(f'unlisted entries {sorted(extra)}')
    print(f'verify_bundle: OK {b["id"]} ({len(man["files"])} files, {len(man["links"])} links)')


def fw_aliases(root):
    root = Path(root)
    b = json.loads((root / 'BUNDLE.json').read_text())
    if sha(root / 'MANIFEST.json') != b['manifest_sha256']:
        raise SystemExit('MANIFEST.json sha256 differs from BUNDLE.json')
    for a in json.loads((root / 'MANIFEST.json').read_text()).get('firmware_aliases', []):
        for k in ('alias', 'target'):
            if a[k].startswith('/') or '..' in a[k].split('/') or any(c.isspace() for c in a[k]):
                raise SystemExit(f'bad firmware alias entry {a}')
        print(a['alias'], a['target'], a['sha256'])


if __name__ == '__main__':
    if len(sys.argv) == 3 and sys.argv[1] == '--fw-aliases':
        fw_aliases(sys.argv[2])
    elif len(sys.argv) == 2:
        main(sys.argv[1])
    else:
        print(__doc__, file=sys.stderr)
        sys.exit(64)
