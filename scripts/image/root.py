# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Nano Reborn contributors
"""The folder that becomes the image's file system, with owners and the origin of every file.

Paths are absolute paths of the image ("/etc/hosts"). Links inside the image are followed only for the parent folder
and never leave the root. Every write names a source; the origin list next to the image is made from these names.
"""
import collections
import os
import shutil
import stat
from pathlib import Path, PurePosixPath

from .common import BuildError, sha256

ATTR = 'user.jnr.owner'          # the same attribute as in owner_shim.c
Entry = collections.namedtuple('Entry', 'kind mode uid gid size')


class Root:
    def __init__(self, path):
        self.path = Path(path).resolve()
        self.path.mkdir(parents=True, exist_ok=True)
        self.source = 'unknown'
        self.origin = {}

    # -- names ------------------------------------------------------------------------------------------------------
    def host(self, path, follow=False):
        """The host path of an image path. Links in parent folders are followed inside the image; the last part only
        with FOLLOW."""
        parts = [p for p in str(path).split('/') if p]          # '//x' too must stay inside
        cur, hops = [], 0
        while parts:
            p = parts.pop(0)
            if p == '.':
                continue
            if p == '..':
                cur = cur[:-1]
                continue
            h = self.path.joinpath(*cur, p)
            if h.is_symlink() and (parts or follow):
                hops += 1
                if hops > 40:
                    raise BuildError('too many links: ' + path)
                t = PurePosixPath(os.readlink(h))
                if t.is_absolute():
                    cur = []
                parts = [x for x in str(t).split('/') if x] + parts
                continue
            cur.append(p)
        return self.path.joinpath(*cur)

    def real(self, path):
        """The image path without links in its parent folders."""
        rel = str(self.host(path).relative_to(self.path))
        return '/' if rel == '.' else '/' + rel

    def exists(self, path):
        return os.path.lexists(self.host(path))

    def is_file(self, path):
        h = self.host(path, follow=True)
        return h.is_file()

    def read(self, path):
        return self.host(path, follow=True).read_bytes()

    # -- owners -----------------------------------------------------------------------------------------------------
    def set_owner(self, path, uid, gid):
        h = self.host(path)
        if h.is_symlink():
            return
        if uid or gid:
            mode = stat.S_IMODE(h.stat().st_mode)
            h.chmod(mode | 0o200)
            os.setxattr(h, ATTR, b'%d:%d' % (uid, gid))
            h.chmod(mode)
        elif ATTR in os.listxattr(h):
            os.removexattr(h, ATTR)

    def mode(self, path):
        return stat.S_IMODE(self.host(path).lstat().st_mode)

    def owner(self, path):
        h = self.host(path)
        if h.is_symlink():
            return 0, 0
        try:
            u, g = os.getxattr(h, ATTR).split(b':')
        except OSError:
            return 0, 0
        return int(u), int(g)

    # -- writes -----------------------------------------------------------------------------------------------------
    def _note(self, path):
        self.origin[self.real(path)] = self.source

    def mkdir(self, path, mode=0o755, uid=0, gid=0):
        """Make a folder and its parents. A folder that exists keeps its mode and owner."""
        h = self.host(path, follow=True)
        if h.is_dir():
            return
        if os.path.lexists(h):
            raise BuildError('%s exists and is not a folder' % path)
        if h.parent != h and not h.parent.is_dir():
            self.mkdir(str(PurePosixPath(path).parent))
        h.mkdir()
        h.chmod(mode)
        self.set_owner(path, uid, gid)
        self._note(path)

    def _clear(self, path):
        h = self.host(path)
        if h.is_symlink() or h.is_file():
            h.unlink()
        elif h.exists():
            raise BuildError('%s is a folder; a file was to be written there' % path)
        return h

    def put(self, path, data, mode=0o644, uid=0, gid=0):
        """Write text or bytes to a file. It replaces a file or link of that name."""
        self.mkdir(str(PurePosixPath(path).parent))
        h = self._clear(path)
        h.write_bytes(data.encode() if isinstance(data, str) else data)
        h.chmod(mode)
        self.set_owner(path, uid, gid)
        self._note(path)

    def copy(self, path, src, mode=None, uid=0, gid=0):
        """Copy one host file."""
        src = Path(src)
        if not src.is_file():
            raise BuildError('missing input file: %s (for %s)' % (src, path))
        self.mkdir(str(PurePosixPath(path).parent))
        h = self._clear(path)
        shutil.copyfile(src, h)
        h.chmod(stat.S_IMODE(src.stat().st_mode) & 0o755 | 0o644 if mode is None else mode)
        self.set_owner(path, uid, gid)
        self._note(path)

    def link(self, path, target):
        self.mkdir(str(PurePosixPath(path).parent))
        h = self._clear(path)
        h.symlink_to(target)
        self._note(path)

    def copy_tree(self, path, src, skip=lambda rel: False, mode=None):
        """Copy a host folder with its links; files keep their executable bits, or all get MODE. SKIP takes the path
        below SRC."""
        src = Path(src)
        if not src.is_dir():
            raise BuildError('missing input folder: %s (for %s)' % (src, path))
        self.mkdir(path)
        path = path.rstrip('/')
        for d, dirs, files in os.walk(src):
            dirs.sort()
            rel = Path(d).relative_to(src)
            for n in list(dirs):
                r = str(rel / n)
                if skip(r):
                    dirs.remove(n)
                elif (Path(d) / n).is_symlink():
                    self.link('%s/%s' % (path, r), os.readlink(Path(d) / n))
                    dirs.remove(n)
                else:
                    self.mkdir('%s/%s' % (path, r))
            for n in sorted(files):
                r = str(rel / n)
                if skip(r):
                    continue
                f = Path(d) / n
                if f.is_symlink():
                    self.link('%s/%s' % (path, r), os.readlink(f))
                else:
                    self.copy('%s/%s' % (path, r), f, mode)

    def divert(self, path, to):
        """dpkg-divert --local --rename: the package's file moves to TO, now and in later upgrades."""
        db = '/var/lib/dpkg/diversions'
        text = self.read(db).decode() if self.exists(db) else ''
        if path in text.splitlines()[0::3]:
            raise BuildError('%s is already diverted' % path)
        self.mkdir(str(PurePosixPath(to).parent))
        owner = self.owner(path)
        self.host(path).rename(self.host(to))
        self.set_owner(to, *owner)
        self.origin[self.real(to)] = self.origin.pop(self.real(path), 'package file, diverted')
        self.host(db).write_text('%s%s\n%s\n:\n' % (text, path, to))

    def remove(self, path):
        h = self.host(path)
        real = self.real(path)
        if h.is_dir() and not h.is_symlink():
            shutil.rmtree(h)
        else:
            h.unlink()
        for p in [p for p in self.origin if p == real or p.startswith(real + '/')]:
            del self.origin[p]

    # -- reading the whole tree -------------------------------------------------------------------------------------
    def walk(self):
        """{image path: Entry} of everything below the root, in name order."""
        out = {}

        def visit(d, prefix):
            with os.scandir(d) as it:
                entries = sorted(it, key=lambda e: e.name)
            for e in entries:
                p = prefix + '/' + e.name
                st = e.stat(follow_symlinks=False)
                kind = 'link' if e.is_symlink() else 'dir' if e.is_dir() else 'file' if e.is_file() else 'other'
                uid, gid = (0, 0) if kind in ('link', 'other') else self.owner_of(e.path)
                out[p] = Entry(kind, stat.S_IMODE(st.st_mode), uid, gid, st.st_size)
                if kind == 'dir':
                    visit(e.path, p)
        visit(self.path, '')
        return out

    @staticmethod
    def owner_of(host):
        try:
            u, g = os.getxattr(host, ATTR).split(b':')
        except OSError:
            return 0, 0
        return int(u), int(g)

    def snapshot(self):
        """Paths of files and links; the difference of two snapshots gives what a program in the root made."""
        return {p for p, e in self.walk().items() if e.kind != 'dir'}

    def note_new(self, before, source):
        for p in self.snapshot() - before:
            self.origin.setdefault(p, source)

    def set_times(self, epoch):
        """No time stamp newer than EPOCH; links and folders included."""
        for d, dirs, files in os.walk(self.path, topdown=False):
            for n in files + dirs:
                h = os.path.join(d, n)
                st = os.lstat(h)
                if st.st_mtime > epoch:
                    os.utime(h, (epoch, epoch), follow_symlinks=False)
        os.utime(self.path, (epoch, epoch))


class Batch:
    """The write calls that scripts/public_edition/public_cleanup.py makes, applied to a Root at once."""

    def __init__(self, root):
        self.root = root
        self.tree = root.walk()

    def exists(self, path):
        return self.root.exists(path)

    def mkdir(self, path, mode=0o755, uid=0, gid=0, force_owner=False):
        self.root.mkdir(path, mode, uid, gid)

    def write(self, path, host_file, mode, uid, gid, size):
        data = Path(host_file).read_bytes()
        self.root.put(path, data, mode, uid, gid)
        self.tree[path] = Entry('file', mode, uid, gid, len(data))

    def symlink(self, path, target):
        self.root.link(path, target)
        self.tree[path] = Entry('link', 0o777, 0, 0, len(target))

    def remove(self, path):
        self.root.remove(path)
        self.tree.pop(path, None)


def file_hash(root, path):
    return sha256(root.host(path))
