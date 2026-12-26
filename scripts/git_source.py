# SPDX-License-Identifier: MIT
"""Source trees fetched with git, checked by commit id, tree id and a SHA-256 over all files.

A git commit id is a SHA-1. The SHA-256 covers the same files without relying on SHA-1: for every entry of the index in
byte order its mode, its name and the SHA-256 of the file content (of the link target for a symbolic link). For a
submodule, which is not checked out, it is the commit id that the entry names.
"""
import hashlib
import os
import shutil
import subprocess
from pathlib import Path


def git(folder, *args):
    r = subprocess.run(['git', '-C', str(folder), *args], capture_output=True, timeout=1800)
    if r.returncode:
        raise SystemExit('%s: git %s: %s' % (folder, args[0], r.stderr.decode(errors='replace').strip()[-2000:]))
    return r.stdout


def files_sha256(folder):
    h = hashlib.sha256()
    rows = [r.split(b'\t', 1) for r in git(folder, 'ls-files', '-s', '-z').split(b'\0') if r]
    for head, name in sorted(rows, key=lambda r: r[1]):
        mode, blob, _stage = head.split(b' ')
        p = os.path.join(os.fsencode(str(folder)), name)
        if mode == b'160000':
            value = blob
        elif os.path.islink(p):
            value = hashlib.sha256(os.readlink(p)).hexdigest().encode()
        elif os.path.isfile(p):
            with open(p, 'rb') as f:
                value = hashlib.file_digest(f, 'sha256').hexdigest().encode()
        else:
            raise SystemExit('%s: %s is missing' % (folder, os.fsdecode(name)))
        h.update(mode + b' ' + name + b'\0' + value + b'\n')
    return h.hexdigest()


def checkout(folder, repo, commit, tree, sha256):
    """The files of one commit of repo in folder. A folder that already holds a checkout is checked again."""
    d = Path(folder)
    if not (d / '.git').is_dir():
        part = d.with_name(d.name + '.partial')         # an interrupted fetch must not look like a checkout
        if part.exists():
            shutil.rmtree(part)
        part.mkdir(parents=True)
        git(part, 'init', '-q')
        git(part, 'fetch', '-q', '--depth', '1', repo, commit)
        git(part, '-c', 'advice.detachedHead=false', 'checkout', '-q', 'FETCH_HEAD')
        part.rename(d)
    got = git(d, 'rev-parse', 'HEAD', 'HEAD^{tree}').decode().split()
    changed = git(d, 'status', '--porcelain').decode().strip()
    if got != [commit, tree] or changed:
        raise SystemExit('%s: not the clean files of commit %s: %s %s' % (d, commit, got, changed[:200]))
    if files_sha256(d) != sha256:
        raise SystemExit('%s: SHA-256 over the files of commit %s differs from the pinned value' % (d, commit))
    return d
