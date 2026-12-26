"""Skip helpers for tests that need files which are not in the repository.

Such files are downloaded or built: they are in artifacts/, .local/, build/, third_party/, cache/, downloads/ and output/ of
this tree, or in the fixed folders PRIMARY, WORKTREES and STAGING below. A fresh clone has none of them, so a test that reads
one is decorated with `requires(path, ...)` naming the exact path(s) it reads. The check is a plain existence test evaluated
when the module is imported: when every path exists the decorator does nothing and the test runs unchanged; when one is
absent the test is skipped with the reason `private input absent [<category>]: <path>`.

Never convert a runtime error into a skip: a test whose named inputs exist and that still fails is a real failure.
"""
import os
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PRIMARY = Path('/srv/nano-reborn/tree')
WORKTREES = Path('/srv/nano-reborn/tree-worktrees')
STAGING = Path('/srv/nano-reborn/staging')
PRIVATE_TOP = ('artifacts', '.local', 'build', 'third_party', 'cache', 'downloads', 'output')


def category(path):
    """artifacts / .local / build / third_party / cache / downloads / output, worktree:<name>, staging or other"""
    p = Path(os.path.abspath(str(path)))
    for base in (ROOT, PRIMARY):
        try:
            rel = p.relative_to(base)
        except ValueError:
            continue
        if rel.parts and rel.parts[0] in PRIVATE_TOP:
            return rel.parts[0]
    try:
        rel = p.relative_to(WORKTREES)
        return 'worktree:%s' % rel.parts[0] if rel.parts else 'worktree'
    except ValueError:
        pass
    try:
        p.relative_to(STAGING)
        return 'staging'
    except ValueError:
        pass
    try:
        rel = p.relative_to(PRIMARY)
        return 'primary:%s' % (rel.parts[0] if rel.parts else '')
    except ValueError:
        return 'other'


def missing(*paths):
    """the paths (str or Path) that do not exist, in the given order"""
    return [str(p) for p in paths if not os.path.exists(str(p))]


def reason(absent):
    cats = sorted({category(p) for p in absent})
    more = '' if len(absent) == 1 else ' (+%d more)' % (len(absent) - 1)
    return 'private input absent [%s]: %s%s' % (','.join(cats), absent[0], more)


def requires(*paths):
    """unittest skip decorator (test method or TestCase class): skip unless every path exists"""
    absent = missing(*paths)
    if absent:
        return unittest.skip(reason(absent))
    return lambda obj: obj


def require_module(*paths):
    """call at module top before importing code that is not in the repository: raises unittest.SkipTest (module skipped) unless every path exists"""
    absent = missing(*paths)
    if absent:
        raise unittest.SkipTest(reason(absent))


def locked_cache_inputs(lock, primary, bases):
    """the files a source loader's load_inputs(lock) reads: a 'local' pin at primary/<path>, any other pin at
    <base>/<cache_root>/<cache_path> for the first base and cache root that holds it (the first candidate if none does)"""
    roots = [Path(b) / r for r in lock['cache_roots'] for b in bases]
    out = []
    for pin in lock['inputs']:
        if pin['family'] == 'local':
            out.append(Path(primary) / pin['path'])
        else:
            cands = [r / pin['cache_path'] for r in roots]
            out.append(next((c for c in cands if c.is_file()), cands[0]))
    return out
