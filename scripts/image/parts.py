# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Nano Reborn contributors
"""The list of parts (manifests/image-parts.json): which part supplies which paths of the image.

A part may have:
  step       the build step that makes it, named when the part is missing
  editions   only for these editions
  needs      input paths or globs that must exist, beside those of copy and files
  copy       [{from, to, skip, mode}]: a host file or folder to an image path
  files      [{to, from | text, mode, editions}]: one small file, from the repository or from a named constant
  links      {image path: target}
  dirs       {image path: mode}
  vendor     globs of image paths that must be unmodified members of NVIDIA packages; each must match a file
  not_vendor paths or globs among those of vendor that are not NVIDIA's files; each must match a file too
  start      commands that must run in the finished root: programs of this part that need no board and no SDK
  run        a function of steps.py, called after the copies
Input paths are relative to the repository. {edition}, {kernels} and the settings of the edition can be used in them.
A glob that matches several paths means the last one in name order: component folders end in their build time.
"""
import fnmatch
import glob
import importlib
import json
import os
import re
from pathlib import Path

from .common import BuildError, TREE

LIST = TREE / 'manifests/image-parts.json'
KEYS = {'step', 'editions', 'needs', 'copy', 'files', 'links', 'dirs', 'vendor', 'not_vendor', 'start', 'run', 'note', 'name'}


def load(edition, path=LIST):
    """(settings, parts in build order) of one edition."""
    doc = json.loads(Path(path).read_text())
    if edition not in doc['editions']:
        raise BuildError('unknown edition %r (known: %s)' % (edition, ', '.join(sorted(doc['editions']))))
    out, seen = [], set()
    for part in doc['parts']:
        extra = set(part) - KEYS
        if extra or 'step' not in part or part['name'] in seen:
            raise BuildError('image-parts.json: part %s: %s' % (part.get('name'), sorted(extra) or 'no step, or listed twice'))
        seen.add(part['name'])
        if edition in part.get('editions', [edition]):
            out.append(part)
    return dict(doc['editions'][edition], edition=edition), out


def find(pattern, values, base=TREE):
    """The newest path that matches PATTERN, or None."""
    p = str(Path(base) / pattern.format(**values))
    if not glob.has_magic(p):
        return Path(p) if os.path.lexists(p) else None
    hits = sorted(glob.glob(p))
    return Path(hits[-1]) if hits else None


def inputs(part, edition):
    """Every input pattern of a part, in order."""
    out = list(part.get('needs', []))
    out += [c['from'] for c in part.get('copy', [])]
    out += [f['from'] for f in part.get('files', []) if 'from' in f and edition in f.get('editions', [edition])]
    return out


def files_below(top):
    """(path below TOP, path) of every file and link in a folder, in name order."""
    for d, dirs, names in os.walk(top):
        dirs[:] = sorted(n for n in dirs if n != '__pycache__')
        for n in sorted(names + [n for n in dirs if os.path.islink(os.path.join(d, n))]):
            yield (Path(d) / n).relative_to(top).as_posix(), Path(d) / n


def contents(part, values):
    """(name, path) of every file and link that a part takes from the build folders. The names hold the pattern of the
    list, not the build time in the name of a component folder."""
    for pattern in part.get('needs', []):
        top = find(pattern, values)
        last = pattern.rsplit('/', 1)[-1]
        if top.is_dir():
            for rel, f in files_below(top):
                yield '%s: %s/%s' % (pattern, top.name if glob.has_magic(last) else '', rel), f
        elif glob.has_magic(last):          # such as *.deb: the part may take all of them
            for f in sorted(top.parent.glob(last.format(**values))):
                yield '%s: %s' % (pattern, f.name), f
        else:
            yield pattern, top
    for to, f in placed(part, values, links=True):
        yield to, f


def missing(part, values):
    return [p.format(**values) for p in inputs(part, values['edition']) if find(p, values) is None]


def select(parts, values, allow=()):
    """(parts to build, {skipped part: missing inputs}). All missing parts are reported at once."""
    names = {p['name'] for p in parts}
    unknown = sorted(set(allow) - names)
    if unknown:
        raise BuildError('--allow-missing: this edition has no part %s' % ', '.join(unknown))
    todo, skipped, bad = [], {}, []
    for part in parts:
        gone = missing(part, values)
        if not gone:
            todo.append(part)
        elif part['name'] in allow:
            skipped[part['name']] = gone
        else:
            bad.append('  %s\n%s\n    build step: %s' % (part['name'], '\n'.join('    missing: ' + g for g in gone),
                                                                 part['step'].format(**values)))
    if bad:
        raise BuildError('%d parts are not built yet:\n%s\nBuild them first, or leave a part out on purpose with '
                         '--allow-missing NAME.' % (len(bad), '\n'.join(bad)))
    return todo, skipped


def constant(spec):
    """The value of 'module:NAME' or 'module:NAME[key]' below scripts/."""
    m = re.fullmatch(r'([a-z0-9_.]+):([A-Za-z_0-9]+)(?:\[(.+)\])?', spec)
    if not m:
        raise BuildError('bad constant name %r' % spec)
    value = getattr(importlib.import_module(m[1]), m[2])
    return value[m[3]] if m[3] else value


def skipper(globs):
    """A path filter for Root.copy_tree: a glob without '/' is compared with the last name, others with the whole path."""
    globs = list(globs) + ['__pycache__']

    def skip(rel):
        return any(fnmatch.fnmatchcase(rel if '/' in g else rel.rsplit('/', 1)[-1], g) for g in globs)
    return skip


def placed(part, values, links=False):
    """(path in the image, source file) of every regular file that place() copies for this part; with LINKS of the
    symbolic links too."""
    for c in part.get('copy', []):
        src, to = find(c['from'], values), c['to'].format(**values).rstrip('/')
        if not src.is_dir():
            yield to, src
            continue
        skip = skipper(c.get('skip', []))
        for d, dirs, names in os.walk(src):
            rel = Path(d).relative_to(src)
            dirs[:] = sorted(n for n in dirs if not skip((rel / n).as_posix()))
            for n in sorted(names + [n for n in dirs if (Path(d) / n).is_symlink()]):
                r = (rel / n).as_posix()
                if not skip(r) and (links or not (Path(d) / n).is_symlink()):
                    yield '%s/%s' % (to, r), Path(d) / n
    for f in part.get('files', []):
        if 'from' in f and values['edition'] in f.get('editions', [values['edition']]):
            yield f['to'], find(f['from'], values)


def place(root, part, values):
    """Carry out the copy, files, links and dirs of a part."""
    edition = values['edition']
    for path, mode in part.get('dirs', {}).items():
        root.source = 'part ' + part['name']
        root.mkdir(path, int(mode, 8))
    for c in part.get('copy', []):
        src = find(c['from'], values)
        to = c['to'].format(**values)
        root.source = str(src.relative_to(TREE)) if src.is_relative_to(TREE) else c['from'].format(**values)
        mode = int(c['mode'], 8) if 'mode' in c else None
        if src.is_dir():
            root.copy_tree(to, src, skipper(c.get('skip', [])), mode)
        else:
            root.copy(to, src, mode)
    for f in part.get('files', []):
        if edition not in f.get('editions', [edition]):
            continue
        mode = int(f.get('mode', '0644'), 8)
        if 'text' in f:
            root.source = 'scripts/%s' % f['text']
            root.put(f['to'], constant(f['text']), mode)
        else:
            root.source = f['from'].format(**values)
            root.copy(f['to'], find(f['from'], values), mode)
    root.source = 'part ' + part['name']
    for path, target in part.get('links', {}).items():
        root.link(path, target.format(**values))
