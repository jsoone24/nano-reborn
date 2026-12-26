#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Fetch the signed Ubuntu 24.04 arm64 package indexes of 2026-10-12 that the builds resolve packages from.

Ubuntu's snapshot service keeps the archive as it was at a given time, so the builds see the same package versions
later on. Each InRelease must have the pinned SHA-256 and a valid signature of the Ubuntu archive key; each
Packages.gz must match its InRelease.
"""
import concurrent.futures
import hashlib
import re
import subprocess
import sys
import urllib.request
from pathlib import Path

SNAPSHOT = 'https://snapshot.ubuntu.com/ubuntu/20261012T120000Z/'
KEYRING = '/usr/share/keyrings/ubuntu-archive-keyring.gpg'
OUT = Path(__file__).resolve().parents[1] / 'artifacts/graphics-desktop/noble-index-20261012'
INRELEASE = {
    'noble': 'cdb2f31d809f589719a53c6ad15f255b27569c4059542ada282aaa21b8e164b0',
    'noble-updates': '15a677fd274e2dc95a89d82d40c4e5608454e3f195f56a03e2cf16a8ee2b784d',
    'noble-security': '4173fc03117b9e7ff51c386c76afa7f61532544df1cb92f19192d2c00e18b7e9',
}


def get(url, dest):
    if not dest.is_file():
        dest.parent.mkdir(parents=True, exist_ok=True)
        with urllib.request.urlopen(url, timeout=120) as r:
            data = r.read()
        dest.write_bytes(data)
    return dest


def suite(name):
    top = OUT / name
    rel = get(SNAPSHOT + f'dists/{name}/InRelease', top / 'InRelease')
    if hashlib.sha256(rel.read_bytes()).hexdigest() != INRELEASE[name]:
        rel.unlink()
        sys.exit(f'{name}/InRelease: SHA-256 differs from the pin')
    subprocess.run(['gpgv', '--keyring', KEYRING, str(rel)], check=True, capture_output=True)
    for comp in ('main', 'universe'):
        path = f'{comp}/binary-arm64/Packages.gz'
        want = re.search(rf'^ ([0-9a-f]{{64}}) +\d+ {path}$', rel.read_text(), re.M)[1]
        pkgs = get(SNAPSHOT + f'dists/{name}/{path}', top / comp / 'Packages.gz')
        if hashlib.sha256(pkgs.read_bytes()).hexdigest() != want:
            pkgs.unlink()
            sys.exit(f'{name}/{path}: SHA-256 differs from InRelease')
    return name


if __name__ == '__main__':
    with concurrent.futures.ThreadPoolExecutor(3) as pool:
        for done in pool.map(suite, INRELEASE):
            print(done, 'ok', flush=True)
