#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Nano Reborn contributors
"""Text scan for proprietary NVIDIA notices.

Reads every shipped file that no dpkg package owns, every member of the gpu-payload tar, and every member of
wheels, sdists and tars found inside them, and looks for NVIDIA proprietary licence markers. A hit passes only
when the same file also carries an SPDX open licence identifier near the marker, or when
manifests/public-edition/license-waivers.json lists the path (exact or prefix) with the licence that allows it.

    public_textscan.py tree <dir> [--owned dpkg-owned.txt]   scan a directory tree
    public_textscan.py tar <file.tar>                          scan a tar
Exit status 1 when an unwaived hit remains.
"""
import fnmatch
import io
import json
import re
import sys
import tarfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
WAIVERS = ROOT / 'manifests/public-edition/license-waivers.json'
# Text is normalized first (comment leaders and line breaks folded into one space), then matched without case.
# Strong markers always count. The weak one (a bare NVIDIA copyright) counts only when no open licence text or
# open SPDX identifier sits within 4 KiB of it.
STRONG = [rb'NVIDIA Software License', rb'LicenseRef-Nvidia-?Proprietary', rb'Licensed Deliverables',
          rb'NVIDIA CORPORATION and its licensors retain all intellectual property',
          rb'proprietary and confidential', rb'refer to the NVIDIA end user license agreement \(EULA\) associated']
WEAK = [rb'NVIDIA CORPORATION\.?(?: (?:& AFFILIATES|and affiliates)\.?)? All rights reserved']
STRONG_RE = re.compile(b'|'.join(b'(?:' + m + b')' for m in STRONG), re.I)
WEAK_RE = re.compile(b'|'.join(b'(?:' + m + b')' for m in WEAK), re.I)
OPEN_RE = re.compile(rb'SPDX-License-Identifier: *(?:\(? *)?(?:The )?(?:MIT|BSD|Apache|GPL|LGPL|MPL|Zlib|ISC|Unlicense|'
                     rb'BSL-1\.0|CC0|Python|PSF)|Permission is hereby granted, free of charge|'
                     rb'Licensed under the Apache License|Apache License,? Version 2\.0|'
                     rb'Redistribution and use in source and binary forms|GNU (?:Lesser )?General Public License|'
                     rb'Boost Software License', re.I)
FOLD = re.compile(rb'[ \t]*\r?\n[ \t]*(?:\*+/?|//+|#+|;+|--|!)?[ \t]*')
TEXT_EXT = re.compile(r'\.(h|hh|hpp|hxx|cuh|inl|c|cc|cpp|cxx|cu|py|pyi|pxd|pyx|txt|md|rst|cmake|in|json|cfg|ini|sh|'
                      r'html?|xml|yaml|yml|toml|ipynb|java|js|ts|go|rs|mk|am|ac|m4|pc|desktop|conf|LICENSE|license|'
                      r'NOTICE)$|/(LICEN[CS]E[^/]*|COPYING[^/]*|NOTICE[^/]*|README[^/]*|Makefile[^/]*|'
                      r'CMakeLists\.txt|EULA[^/]*)$|^[^.]*$')
ARCHIVE_EXT = ('.whl', '.zip', '.tar', '.tar.gz', '.tgz', '.tar.xz', '.tar.bz2', '.sdist')
MAX_TEXT = 64 << 20


def load_waivers(path=WAIVERS):
    d = json.loads(Path(path).read_text()) if Path(path).exists() else {'waivers': []}
    for w in d['waivers']:
        if not w.get('licence') or not w.get('reason'):
            raise SystemExit('license-waivers.json: %s needs licence and reason' % w.get('path'))
    return d['waivers']


def waived(path, waivers):
    for w in waivers:
        p = w['path']
        if path == p or (p.endswith('/') and path.startswith(p)) or ('*' in p and fnmatch.fnmatchcase(path, p)):
            return w
    return None


def scan_bytes(data):
    """Proprietary markers found in data (see STRONG / WEAK)."""
    if not (STRONG_RE.search(data) or WEAK_RE.search(data)) and b'\n' not in data:
        return []
    t = re.sub(rb' {2,}', b' ', FOLD.sub(b' ', data))
    out = {m.group(0).decode('latin-1')[:80] for m in STRONG_RE.finditer(t)}
    for m in WEAK_RE.finditer(t):
        if not OPEN_RE.search(t, max(0, m.start() - 4096), m.end() + 4096):
            out.add(m.group(0).decode('latin-1')[:80])
    return sorted(out)


def is_text_name(name):
    return bool(TEXT_EXT.search(name))


def scan_archive_bytes(name, data, hits, depth=0):
    """Members of a wheel, zip or tar (recursively, two levels)."""
    if depth > 2:
        return
    try:
        if name.endswith(('.whl', '.zip')):
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                for i in z.infolist():
                    if i.is_dir() or i.file_size > MAX_TEXT:
                        continue
                    _member(name + '!' + i.filename, z.read(i), hits, depth)
        else:
            with tarfile.open(fileobj=io.BytesIO(data)) as t:
                for i in t:
                    if i.isfile() and i.size <= MAX_TEXT:
                        _member(name + '!' + i.name, t.extractfile(i).read(), hits, depth)
    except (zipfile.BadZipFile, tarfile.TarError, EOFError, OSError) as e:
        hits.append((name, ['unreadable archive: %s' % e]))


def _member(name, data, hits, depth):
    if name.endswith(ARCHIVE_EXT):
        scan_archive_bytes(name, data, hits, depth + 1)
    elif is_text_name(name) or b'\0' not in data[:8192]:
        h = scan_bytes(data)
        if h:
            hits.append((name, h))


def scan_tar(path, hits=None, prefix='', include=None):
    hits = [] if hits is None else hits
    with tarfile.open(path) as t:
        for i in t:
            if not i.isfile():
                continue
            name = prefix + '/' + i.name.lstrip('./')
            if include and not include(name):
                continue
            if i.size > (4 << 30):
                continue
            if name.endswith(ARCHIVE_EXT) or i.size <= MAX_TEXT:
                _member(name, t.extractfile(i).read(), hits, 0)
    return hits


def scan_tree(tree, paths, hits=None):
    """paths: image paths (leading /) of regular files to read under tree."""
    hits = [] if hits is None else hits
    tree = Path(tree)
    for p in sorted(paths):
        f = tree / p.lstrip('/')
        try:
            st = f.lstat()
        except FileNotFoundError:
            continue
        if not f.is_file() or f.is_symlink():
            continue
        if p.endswith(ARCHIVE_EXT):
            _member(p, f.read_bytes(), hits, 0)
        elif st.st_size <= MAX_TEXT:
            _member(p, f.read_bytes(), hits, 0)
    return hits


def judge(hits, waivers):
    """(unwaived, waived) lists; a member inside an archive is judged by its own path and by the archive's."""
    bad, ok = [], []
    for name, h in hits:
        member = name.split('!')[-1]
        w = (waived(name, waivers) or waived(name.split('!')[0], waivers) or
             ('!' in name and waived('/' + member.lstrip('/'), waivers)))
        (ok if w else bad).append((name, h, w and w['licence']))
    return bad, ok


def main(argv):
    if len(argv) < 3:
        raise SystemExit(__doc__)
    waivers = load_waivers()
    if argv[1] == 'tar':
        hits = scan_tar(argv[2])
    else:
        tree = Path(argv[2])
        owned = set()
        if '--owned' in argv:
            owned = set(Path(argv[argv.index('--owned') + 1]).read_text().split('\n'))
        paths = ['/' + str(p.relative_to(tree)) for p in tree.rglob('*') if p.is_file() and not p.is_symlink()]
        hits = scan_tree(tree, [p for p in paths if p not in owned])
    bad, ok = judge(hits, waivers)
    print(json.dumps({'unwaived': bad, 'waived': ok}, indent=1))
    return 1 if bad else 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
