#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Download the pinned Python wheels that the component builds use, from PyPI (manifests/python-wheels.lock.json).

The PyTorch wheels are not on the list: they are built from source.
"""
import concurrent.futures
import hashlib
import json
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / 'artifacts/nano-reborn-sdk/src/edition-wheels'


def get(row):
    paths = [OUT / s / row['url'].rsplit('/', 1)[1] for s in row['sets']]
    have = [p for p in paths if p.is_file() and hashlib.sha256(p.read_bytes()).hexdigest() == row['sha256']]
    if len(have) < len(paths):
        with urllib.request.urlopen(row['url'], timeout=120) as r:
            data = r.read()
        if hashlib.sha256(data).hexdigest() != row['sha256']:
            sys.exit(row['url'] + ': SHA-256 differs from the lock')
        for p in paths:
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(data)
    return paths[0].name


if __name__ == '__main__':
    rows = json.loads((ROOT / 'manifests/python-wheels.lock.json').read_text())['wheels']
    with concurrent.futures.ThreadPoolExecutor(6) as pool:
        print(len(list(pool.map(get, rows))), 'wheels in', OUT)
