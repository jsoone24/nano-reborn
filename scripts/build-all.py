#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Nano Reborn contributors
"""Build the images of docs/BUILD.md with one command, from a fresh checkout to the .img files.

    python3 scripts/build-all.py both            Full and Modern
    python3 scripts/build-all.py full            one edition
    python3 scripts/build-all.py both --plan     only show what would run, and why

It checks this computer, asks once about NVIDIA's licences, and then runs the steps of manifests/build-steps.json.
Steps that do not need each other run at the same time, as far as processors and memory allow.

Stop it with Ctrl+C and run the same command again to go on. A finished step is skipped only when its command, its
files in the repository, its results and the results of the steps before it are unchanged. No step needs root rights.

For each step artifacts/build-all/STEP/ holds log.txt (the last run; log.1.txt is the one before) and record.json (start,
end, seconds, jobs, peak memory). artifacts/build-all/times.tsv has one line for every run of a step.
"""
import argparse
import ast
import contextlib
import datetime
import errno
import fcntl
import fnmatch
import glob
import hashlib
import json
import os
import platform
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STEPS = 'manifests/build-steps.json'
LONG = 120                     # minutes; see Scheduler.jobs_for
STATE = 'artifacts/build-all'
COMPONENTS = 'artifacts/nano-reborn-sdk'
FAILED = 'failed-output'
EDITIONS = ('full', 'modern')
GB = 1 << 30
# build results live only in these folders of the checkout; nothing outside of them is ever removed
RESULT_FOLDERS = ('.local', 'artifacts', 'cache', 'output', 'third_party')
# variables of the caller that would change what the steps build or where they look
SCRUB = re.compile(r'(JNR|JSDK|KBUILD|CMAKE|PKG_CONFIG)_.*|(CC|CXX|CPP|LD|AR|AS|ARCH|CFLAGS|CXXFLAGS|CPPFLAGS|LDFLAGS|MAKEFLAGS|MAKELEVEL|'
                   r'CROSS_COMPILE|PYTHONPATH|PYTHONHOME|LD_LIBRARY_PATH|LD_PRELOAD|SOURCE_DATE_EPOCH|JOBS|NR_JOBS|MAX_JOBS)')
FIELDS = {
    'name': 'short name, also the name of its folder in ' + STATE,
    'section': 'section of docs/BUILD.md',
    'text': 'what the step makes',
    'editions': 'only for these editions (default: both)',
    'needs_both_editions': 'true: only when both editions are built',
    'after': 'steps whose results this one reads; when they change, this step runs again',
    'order': 'steps that must have ended before this one starts, whatever their result',
    'run': 'commands, one after the other. {jobs}: parallel jobs. {out}: the component folder',
    'env': 'extra environment variables; {jobs} can be used',
    'code': 'scripts to start from when the files of the step are looked up (default: the scripts named in run)',
    'inputs': 'more files of the repository that the step reads (globs)',
    'outputs': 'results (globs); each one must exist after the step. A folder stands for all files in it',
    'outputs_ignore': 'file names among the outputs that later steps write',
    'component': 'the step makes a new folder %s/COMPONENT-TIME[-SUFFIX] in each run' % COMPONENTS,
    'suffix': 'see component',
    'picked': 'like outputs, for a component: globs that later steps use. They take the last match in name order, so that must be '
              'the folder of this step',
    'fresh': 'results that are removed before the step starts, because its scripts do not accept or do not repair old ones',
    'retry_removes_new': 'files (globs) to remove after a failure if they were written during that run: half downloads',
    'locks': 'steps that share one of these names never run at the same time',
    'nvidia': 'true: downloads files under NVIDIA licences',
    'network': 'true: downloads; after a failure it is tried again up to two times',
    'again_with_fewer_jobs': 'exit codes that mean "memory or disk ran low": run again with half the jobs',
    'jobs': '[least, most] parallel jobs (default [1, 1])',
    'memory': 'GB of memory: [fixed, per job] (default [0.5, 0.5])',
    'disk': 'GB of disk space that the results take',
    'minutes': 'rough duration; only for the order',
    'image': 'the step makes the image of this edition',
}


class Problem(Exception):
    """Something the user has to change; printed without a traceback."""


def now():
    return datetime.datetime.now(datetime.timezone.utc)


def say(text=''):
    print(text and '[%s] %s' % (time.strftime('%H:%M:%S'), text), flush=True)


def write_atomic(path, text):
    """The file is either the old one or the complete new one, also after a power failure."""
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_name(path.name + '.part')
    with open(part, 'w') as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.replace(part, path)


def duration(seconds):
    m, s = divmod(int(seconds), 60)
    return '%d h %02d min' % divmod(m, 60) if m >= 60 else '%d min %02d s' % (m, s) if m else '%d s' % s


# ---- the list of steps ----

class Step:
    def __init__(self, row, editions):
        g = row.get
        self.row, self.name = row, row['name']
        self.editions = g('editions', list(EDITIONS))
        self.wanted = set(self.editions) & set(editions) and (not g('needs_both_editions') or set(EDITIONS) <= set(editions))
        self.after, self.order = list(g('after', [])), list(g('order', []))
        self.run, self.env = row['run'], g('env', {})
        self.locks = set(g('locks', []))
        self.least, self.most = g('jobs', [1, 1])
        self.memory = g('memory', [0.5, 0.5])
        self.minutes, self.disk = g('minutes', 1), g('disk', 0)
        self.outputs = list(g('outputs', [])) + list(g('picked', []))
        self.fresh = list(g('fresh', []))

    def need(self, jobs):
        """Bytes of memory with this number of jobs."""
        return int((self.memory[0] + self.memory[1] * jobs) * GB)


def load_steps(path, editions):
    """All steps of the list, checked, each one after the steps it waits for; the wanted ones have .wanted set."""
    doc = json.loads(Path(path).read_text())
    if doc.get('schema') != 'nano-reborn-build-steps-v1':
        raise Problem('%s: unknown schema %r' % (path, doc.get('schema')))
    steps = {}
    for row in doc['steps']:
        name = row.get('name', '?')
        bad = sorted(set(row) - set(FIELDS)) + [k for k in ('name', 'run') if k not in row]
        if bad or name in steps or not re.fullmatch(r'[A-Za-z0-9._-]+', name):
            raise Problem('%s: step %s: unknown, missing or doubled: %s' % (path, name, bad or name))
        # every step that is waited for must be in the list; visit() below refuses circles
        for other in row.get('after', []) + row.get('order', []):
            if other not in steps and other not in [r.get('name') for r in doc['steps']]:
                raise Problem('%s: step %s waits for %s, which does not exist' % (path, name, other))
        for p in row.get('fresh', []):
            checked_result(p)
        if ('{out}' in json.dumps(row['run'])) != ('component' in row):
            raise Problem('%s: step %s: component and {out} belong together' % (path, name))
        steps[name] = Step(row, editions)
    order, seen, path_now = {}, set(), []

    def visit(n):
        if n in path_now:
            raise Problem('%s: steps wait for each other: %s' % (path, ' -> '.join(path_now[path_now.index(n):] + [n])))
        if n in seen:
            return
        path_now.append(n)
        for m in steps[n].after + steps[n].order:
            visit(m)
        path_now.pop()
        seen.add(n)
        order[n] = steps[n]
    for n in steps:
        visit(n)
    for s in order.values():
        s.after = [n for n in s.after if steps[n].wanted]
        s.order = [n for n in s.order if steps[n].wanted]
    return order, {k: doc.get(k, []) for k in ('shared_folders', 'not_followed')}


def checked_result(rel):
    """REL as a path that may be removed: at least two levels down in one of RESULT_FOLDERS."""
    parts = Path(rel).parts
    if len(parts) < 2 or parts[0] not in RESULT_FOLDERS or '..' in parts or '.' in parts or glob.has_magic(rel):
        raise Problem('%s: not a build result that may be removed' % rel)
    return rel


def remove_result(root, rel):
    """Remove a build result. The first folder may be a link to another disk; the folders below it may not."""
    p = root / checked_result(rel)
    for n in range(2, len(Path(rel).parts)):
        if (root / Path(*Path(rel).parts[:n])).is_symlink():
            raise Problem('%s: a folder of this path is a symbolic link; it is not removed' % rel)
    if p.is_symlink() or p.is_file():
        p.unlink()
    elif p.exists():
        try:
            shutil.rmtree(p)
        except OSError:                # folders of an arm64 root may have no write permission for their owner
            subprocess.run(['unshare', '--user', '--map-root-user', 'rm', '-rf', '--', str(p)], check=True)


# ---- which files of the repository a step reads ----

class Files:
    """Finds the repository files behind a script: its imports, and the files and folders that its text names.

    It works on relative names and one listing of the repository. It rather takes a file too many than one too few: a file
    too many only repeats a step."""

    PLACES = ('', 'scripts', 'scripts/public_edition', 'examples/multimedia_gaps2')

    def __init__(self, root, shared=(), not_followed=()):
        self.root, self.shared, self.not_followed = root, set(shared), set(not_followed)
        self.parsed = {}
        self.forget()

    def forget(self):
        """Look at the files again."""
        self.found, self.hashes, self.files, self.folders = {}, {}, set(), set()
        top = RESULT_FOLDERS + ('.git', 'downloads', 'docs', 'tests')
        for d, dirs, names in os.walk(self.root):
            here = os.path.relpath(d, self.root)
            here = '' if here == '.' else here + '/'
            dirs[:] = [x for x in dirs if x != '__pycache__' and (here or x not in top)]
            self.folders |= {here + x for x in dirs}
            self.files |= {here + x for x in names if not x.endswith(('.pyc', '.part'))}
        self.files -= {'scripts/build-all.py', STEPS}          # they decide when steps run, not what the steps make

    @staticmethod
    def join(folder, name):
        """FOLDER/NAME without '..', or '' when it leaves the repository."""
        r = os.path.normpath(os.path.join(folder, name.lstrip('/')))
        return '' if r == '.' or r.startswith('..') else r

    def names(self, rel):
        """(modules, words) in the text of one file. A module is (name, folder to look in first, only there)."""
        path = self.root / rel
        key = (rel, path.stat().st_mtime_ns)
        if key not in self.parsed:
            self.parsed[key] = self.parse(path, os.path.dirname(rel))
        return self.parsed[key]

    def parse(self, path, here):
        if path.suffix not in ('.py', '.sh', '.json', ''):
            return set(), set()
        try:
            text = path.read_text()
        except UnicodeDecodeError:
            return set(), set()
        if path.suffix != '.py':
            lines = '\n'.join(x for x in text.splitlines() if not x.lstrip().startswith('#'))
            words = {re.sub(r'^\$\{?\w+\}?/', '', w) for w in re.findall(r'[$\w{}./+-]+', lines)}
            # manifests are full of addresses and of paths in other places
            return set(), {w for w in words if ('/' in w if path.suffix == '.json' else '/' in w or '.' in w)}
        tree, modules, words, docs = ast.parse(text), set(), set(), set()
        for n in ast.walk(tree):
            if isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant):
                docs.add(id(n.value))
            elif isinstance(n, ast.Import):
                modules |= {(a.name, here, False) for a in n.names}
            elif isinstance(n, ast.ImportFrom):
                folder = here
                for _ in range(n.level - 1):
                    folder = os.path.dirname(folder)
                base = n.module or ''
                modules |= {((base + '.' + a.name).lstrip('.'), folder, n.level > 0) for a in n.names}
                if base:
                    modules.add((base, folder, n.level > 0))
        for n in ast.walk(tree):
            if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in docs \
                    and 2 < len(n.value) < 200 and not re.search(r'\s', n.value):
                words.add(n.value)
        return modules, words

    def module(self, name, here, only):
        for d in (here,) if only else (here, *self.PLACES):
            for end in ('.py', '/__init__.py'):
                f = self.join(d, name.replace('.', '/') + end)
                if f in self.files:
                    return f
        return None

    def behind(self, start):
        """START (a file) and everything it leads to."""
        if start in self.found:
            return self.found[start]
        out, todo = set(), [start]
        while todo:
            rel = todo.pop()
            if rel in out:
                continue
            out.add(rel)
            if rel in self.not_followed and rel != start:
                continue
            modules, words = self.names(rel)
            here, manifest = os.path.dirname(rel), rel.endswith('.json')
            found = {self.module(*m) for m in modules} - {None}
            bases = {'', here, *self.PLACES}
            # a module of constants names the folder, its users name the file: examples/nano_reborn_sdk + src/x.c
            for f in [rel, *found]:
                bases |= {w.strip('/') for w in (words if f == rel else self.names(f)[1]) if '/' in w and w.strip('/') in self.folders}
            for w in words:
                for b in ('',) if manifest else bases:
                    r = self.join(b, w)
                    if '/' not in r or r.endswith('.md'):          # the texts in the top folder: see inputs
                        continue
                    if r in self.files:
                        found.add(r)
                    elif r in self.folders and r not in self.shared and ('/' in w or b == here):
                        out |= {f for f in self.files if f.startswith(r + '/')}
            todo += found
        self.found[start] = out
        return out

    def match(self, patterns):
        for pattern in patterns:
            # ** stands for any depth, * for one name
            rx = re.compile('.*'.join('[^/]*'.join(map(re.escape, p.split('*'))) for p in pattern.split('**')))
            yield from (f for f in self.files if rx.fullmatch(f))

    def of(self, step):
        named = {a for cmd in step.run for a in cmd if a in self.files}
        code = step.row.get('code')
        out = named | set(self.match(step.row.get('inputs', [])))
        for start in code or sorted(named):
            if start not in self.files:
                raise Problem('step %s: %s does not exist' % (step.name, start))
            out |= self.behind(start)
        return sorted(out)

    def sha(self, rel):
        if rel not in self.hashes:
            p = self.root / rel
            with open(p, 'rb') as f:
                self.hashes[rel] = hashlib.file_digest(f, 'sha256').hexdigest() + ('x' if os.access(p, os.X_OK) else '')
        return self.hashes[rel]


# ---- what is done ----

def stamp(root, patterns, ignore=()):
    """(digest over name, size and time of all result files, patterns without a match)."""
    h, gone = hashlib.sha256(), []

    def add(p, rel):
        st = p.lstat()
        what = os.readlink(p) if p.is_symlink() else '%d %d' % (st.st_size, st.st_mtime_ns)
        h.update(('%s\0%s\n' % (rel, what)).encode(errors='surrogateescape'))
    for pattern in patterns:
        hits = sorted(glob.glob(pattern, root_dir=root, recursive=True, include_hidden=True))
        if not hits and os.path.lexists(root / pattern):
            hits = [pattern]
        some = False
        for rel in hits:
            p = root / rel
            if p.is_dir() and not p.is_symlink():
                for d, dirs, files in os.walk(p):
                    dirs[:] = sorted(x for x in dirs if x != '__pycache__')
                    for n in sorted(files + [x for x in dirs if os.path.islink(os.path.join(d, x))]):
                        if not any(fnmatch.fnmatch(n, i) for i in ignore):
                            q = Path(d, n)
                            add(q, q.relative_to(root).as_posix())
                            some = True
            elif not any(fnmatch.fnmatch(p.name, i) for i in ignore):
                add(p, rel)
                some = True
        if not some:
            gone.append(pattern)
    return h.hexdigest(), gone


class Records:
    def __init__(self, root, files):
        self.root, self.files, self.dir = root, files, root / STATE
        self.stamps = {}

    def read(self, name):
        try:
            return json.loads((self.dir / name / 'record.json').read_text())
        except (OSError, ValueError):
            return None

    def write(self, name, rec):
        write_atomic(self.dir / name / 'record.json', json.dumps(rec, indent=1, sort_keys=True) + '\n')

    def patterns(self, step, rec):
        """Outputs, with the wildcard of a component replaced by the folder that this run made."""
        out = rec.get('out')
        if not out:
            return step.outputs
        head = '%s/%s-*' % (COMPONENTS, step.row['component'])
        return [out + p[len(head):] if p.startswith(head) else p for p in step.outputs]

    def stamp(self, step, rec):
        return stamp(self.root, self.patterns(step, rec), step.row.get('outputs_ignore', ()))

    def wanted(self, step):
        """Everything that decides whether a result is still right."""
        return {'command': [step.run, step.env],
                'files': {f: self.files.sha(f) for f in self.files.of(step)},
                'steps': {n: self.result(n) for n in step.after}}

    def result(self, name):
        """The value that later steps compare: the result files, or the inputs of a step that only checks something."""
        r = self.read(name) or {}
        if r.get('state') != 'done':
            return None
        return r['stamp'] if r.get('has_outputs') else hashlib.sha256(json.dumps(r['inputs'], sort_keys=True).encode()).hexdigest()

    def why(self, step):
        """Why the step has to run, or None when its result can be used."""
        rec = self.read(step.name)
        if not rec:
            return 'not built yet'
        if rec['state'] != 'done':
            return {'again': 'asked for with --again', 'running': 'it was interrupted', 'stopped': 'it was stopped', 'failed': 'it failed'}.get(rec['state'], rec['state'])
        want, had = self.wanted(step), rec['inputs']
        if json.loads(json.dumps(want['command'])) != had['command']:
            return 'its command changed'
        for f in sorted(set(want['files']) | set(had['files'])):
            if want['files'].get(f) != had['files'].get(f):
                return '%s changed' % f
        for n in sorted(set(want['steps']) | set(had['steps'])):
            if want['steps'].get(n) != had['steps'].get(n) or want['steps'].get(n) is None:
                return 'step %s has a new result' % n
        got, gone = self.stamp(step, rec)
        if gone:
            return '%s is missing' % gone[0]
        if got != rec['stamp']:
            return 'its results were changed after the build'
        return None

    def keep(self, step):
        """Let the last good result of STEP stand for its present inputs, and write down which inputs had changed."""
        rec = self.read(step.name) or {}
        if rec.get('state') in ('done', 'again'):
            good = rec
        elif rec.get('last_good') and (self.root / rec['last_good']).is_dir():      # stopped or failed since then
            good = dict(rec.get('last_good_record') or {}, out=rec['last_good'], has_outputs=True)
        else:
            raise Problem('--keep %s: there is no result of a good run.' % step.name)
        digest, gone = self.stamp(step, good)
        if gone or good.get('stamp', digest) != digest:
            raise Problem('--keep %s: %s' % (step.name, gone[0] + ' is missing' if gone else 'its results were changed after the build'))
        want, had = self.wanted(step), good.get('inputs')
        if not had:
            raise Problem('--keep %s: the inputs of the last good run are not known.' % step.name)
        if json.loads(json.dumps(want['command'])) != had['command']:
            raise Problem('--keep %s: its command changed.' % step.name)
        changed = ['%s %s' % (kind, n) for kind in ('files', 'steps') for n in sorted(set(want[kind]) | set(had[kind]))
                   if want[kind].get(n) != had[kind].get(n)]
        half = rec.get('out')
        if rec.get('state') == 'running' and half and half != good['out'] and (self.root / half).exists():
            remove_result(self.root, half)          # cut off without an end; later steps look for the newest folder of this name
        rest = {k: v for k, v in rec.items() if k not in ('last_good', 'last_good_record', 'problem')}
        self.write(step.name, dict(rest, state='done', exit_code=0, out=good['out'],
                                   has_outputs=bool(step.outputs), inputs=want, stamp=digest,
                                   kept=good.get('kept', []) + [{'time': now().isoformat(timespec='seconds'), 'changed': changed}]))
        return changed


# ---- this computer ----

def meminfo():
    out = {}
    with open('/proc/meminfo') as f:
        for line in f:
            k, v = line.split(':')
            out[k] = int(v.split()[0]) << 10
    return out


def processes():
    """pid -> (parent, resident bytes, start time)."""
    out, page = {}, os.sysconf('SC_PAGE_SIZE')
    for d in os.listdir('/proc'):
        if d.isdigit():
            try:
                f = Path('/proc', d, 'stat').read_text().rsplit(')', 1)[1].split()
                out[int(d)] = (int(f[1]), int(f[21]) * page, int(f[19]))
            except (OSError, IndexError):
                pass
    return out


def family(table, pid):
    """PID and all processes below it."""
    kids = {}
    for p, (parent, _, _) in table.items():
        kids.setdefault(parent, []).append(p)
    out, todo = [], [pid]
    while todo:
        p = todo.pop()
        if p in table:
            out.append(p)
        todo += kids.get(p, [])
    return out


def installed_packages():
    r = subprocess.run(['dpkg-query', '-W', '-f', '${Package}\t${db:Status-Abbrev}\n'], capture_output=True, text=True)
    return {l.split('\t')[0] for l in r.stdout.splitlines() if l.split('\t')[1].startswith('ii')}


def check_host(root, todo, options):
    """(errors, warnings) about this computer for the steps TODO."""
    bad, warn = [], []
    release = {}
    try:
        release = dict(l.split('=', 1) for l in Path('/etc/os-release').read_text().splitlines() if '=' in l)
    except OSError:
        pass
    distro = '%s %s' % (release.get('ID', '?').strip('"'), release.get('VERSION_ID', '?').strip('"'))
    if platform.machine() != 'x86_64':
        bad.append('This computer is %s. The cross compilers of the build run on x86-64 only.' % platform.machine())
    if distro != 'ubuntu 24.04':
        warn.append('This system is "%s". Only Ubuntu 24.04 was tested.' % distro)
    if os.geteuid() == 0:
        bad.append('Do not run this as root. No step needs root rights.')
    if re.search(r'[^\w./+-]', str(root)):
        bad.append('The path %r has a space or a special character. make and some build scripts cannot work there.' % str(root))
    if Path.home() != Path('/') and root.is_relative_to(Path.home()):
        warn.append('The checkout is in your home folder. Some programs of the image will contain this path. That matters only if you '
                    'pass the image on; then use a folder such as /srv/nano-reborn/tree.')
    # packages
    want = json.loads((root / 'manifests/host-system.json').read_text())
    have = installed_packages() if shutil.which('dpkg-query') else None
    if have is None:
        bad.append('dpkg-query is missing. The build needs Ubuntu or another system with dpkg and apt.')
    else:
        gone = [p['package'] for p in want['packages'] if p['package'] not in have]
        soft = [p['package'] for p in want['check_packages'] if p['package'] not in have]
        if gone:
            bad.append('Ubuntu packages are missing. Install them with:\n    sudo apt update\n    sudo apt install ' + ' '.join(gone + soft))
        elif soft:
            warn.append('Some checks of the desktop kit will be reported as "not run". For them: sudo apt install ' + ' '.join(soft))
    # file system
    (root / 'artifacts').mkdir(exist_ok=True)
    try:
        with tempfile.TemporaryDirectory(prefix='.check-', dir=root / 'artifacts') as d:
            (Path(d) / 'a').write_text('')
            if (Path(d) / 'A').exists():
                bad.append('This file system does not tell capital from small letters. Put the checkout on a Linux file system (in WSL: '
                           'not under /mnt/c).')
            try:
                os.setxattr(Path(d) / 'a', 'user.check', b'1')
            except OSError as e:
                bad.append('This file system has no user extended attributes (%s). Use ext4, btrfs or xfs.' % e.strerror)
    except OSError as e:
        bad.append('Cannot write in %s: %s' % (root / 'artifacts', e.strerror))
    # user namespaces: the image and PipeWire steps
    if any(s.name == 'pipewire' or s.row.get('image') for s in todo):
        r = subprocess.run(['unshare', '--user', '--map-root-user', '--mount', '--pid', '--fork', 'sh', '-c',
                            'mount -t binfmt_misc none /proc/sys/fs/binfmt_misc && test -w /proc/sys/fs/binfmt_misc/register'],
                           capture_output=True, text=True)
        if r.returncode:
            bad.append('Cannot register QEMU in a user namespace (%s). This needs Linux 6.7 or newer. On Ubuntu 24.04 also run:\n    '
                       'sudo sysctl kernel.apparmor_restrict_unprivileged_userns=0' % r.stderr.strip())
    # memory and disk
    total, budget = meminfo()['MemTotal'], options.memory
    for s in todo:
        if s.need(s.least) > budget:
            bad.append('Step %s needs %.1f GB of memory; %.1f GB may be used here (this computer has %.1f GB).'
                       % (s.name, s.need(s.least) / GB, budget / GB, total / GB))
    if total < 15 * GB:
        warn.append('This computer has %.1f GB of memory. 16 GB is recommended; the build will use fewer jobs.' % (total / GB))
    need, free = sum(s.disk for s in todo) + 10, shutil.disk_usage(root).free / GB
    if need > free + 0.5:
        bad.append('Not enough disk space: the remaining steps need about %d GB, 10 GB of it as a reserve, and %d GB are free. '
                   '--ignore-disk-space turns this check off.' % (need, free)) if not options.ignore_disk_space else \
            warn.append('The remaining steps need about %d GB; %d GB are free.' % (need, free))
    return bad, warn


# ---- NVIDIA's licences ----

def licence_rows(root):
    doc = json.loads((root / 'manifests/public-edition/sdk-licences.json').read_text())
    rows = doc if isinstance(doc, list) else doc['licences']
    return [(r['title'], (r.get('pre') or {}).get('url') or r.get('note', '')) for r in rows]


def ask_licences(root, records, given, ask=input, tty=None):
    """True when the user has accepted NVIDIA's licences, now or in an earlier run with the same list of licences."""
    rows, note = licence_rows(root), records.dir / 'nvidia-licences.json'
    digest = hashlib.sha256(json.dumps(rows).encode()).hexdigest()
    try:
        if json.loads(note.read_text())['list'] == digest:
            return True
    except (OSError, ValueError, KeyError):
        pass
    print('\nNVIDIA files\n\n'
          'The build downloads files from NVIDIA to this computer: the Jetson Linux R32.7.6 and R36.4.4 packages and sources, CUDA,\n'
          'cuDNN, TensorRT and VPI. They are under NVIDIA\'s licences, not under the licence of this project. Read the licences first:\n')
    for title, where in rows:
        print('  %s\n      %s' % (title, where))
    print('\nBy downloading the files you accept these licences. The downloads and the folders made from them are for your own use. The\n'
          'image step refuses NVIDIA files that may not be passed on.\n')
    if given:
        print('Accepted with --i-accept-nvidia-licences.\n')
    else:
        if not (sys.stdin.isatty() if tty is None else tty):
            raise Problem('Nobody can answer the question about NVIDIA\'s licences here. Read them, then run the command again with '
                          '--i-accept-nvidia-licences.')
        while True:
            try:
                a = ask('Do you accept these licences and want to go on? [Y/n] ').strip().lower()
            except EOFError:
                a = 'n'
            if a in ('', 'y', 'yes'):
                break
            if a in ('n', 'no'):
                return False
            print('Please answer y or n.')
    write_atomic(note, json.dumps({'list': digest, 'accepted': now().isoformat(timespec='seconds'),
                                   'how': 'option' if given else 'question', 'licences': rows}, indent=1) + '\n')
    return True


# ---- running the steps ----

class Running:
    """One started step."""

    def __init__(self, sched, step, jobs, attempt):
        self.sched, self.step, self.jobs, self.attempt = sched, step, jobs, attempt
        self.reserved, self.rss, self.peak = step.need(jobs), 0, 0
        self.dir = sched.records.dir / step.name
        self.dir.mkdir(parents=True, exist_ok=True)
        self.out = None
        if 'component' in step.row:
            self.out = '%s/%s-%s%s' % (COMPONENTS, step.row['component'], now().strftime('%Y%m%dT%H%M%SZ'),
                                       '-' + step.row['suffix'] if 'suffix' in step.row else '')
        old = sched.records.read(step.name) or {}
        # the component folder of the last good run stays until there is a new good one
        self.good = old.get('out') if old.get('state') in ('done', 'again') else old.get('last_good')
        self.inputs = sched.records.wanted(step)
        self.begin, self.t0 = now(), time.monotonic()
        self.clock = time.time()
        self.todo = [[a.format(jobs=jobs, out=self.out) for a in cmd] for cmd in step.run]
        self.proc = None
        self.rec = {'step': step.name, 'state': 'running', 'inputs': self.inputs, 'jobs': jobs, 'attempt': attempt, 'out': self.out, 'clock': self.clock,
                    'start': self.begin.isoformat(timespec='seconds'), 'commands': self.todo}
        if self.good:
            self.rec['last_good'] = self.good
            self.rec['last_good_record'] = ({k: old[k] for k in ('inputs', 'stamp', 'kept') if k in old} if old.get('state') in ('done', 'again')
                                            else old.get('last_good_record'))
        sched.records.write(step.name, self.rec)          # before anything is removed: the results are not valid from here on
        if old.get('state') == 'running' and old.get('out'):
            remove_result(sched.root, old['out'])          # half a component of a run that was cut off
        if old.get('state') == 'running':
            self.remove_new(old.get('clock', self.clock))
        for rel in step.fresh:
            remove_result(sched.root, rel)
        log = self.dir / 'log.txt'
        if log.exists():
            log.replace(self.dir / 'log.1.txt')
        self.log = open(log, 'wb')
        self.next()

    def remove_new(self, since):
        """Remove half downloads: files of retry_removes_new that were written after SINCE."""
        for pattern in self.step.row.get('retry_removes_new', []):
            for rel in glob.glob(pattern, root_dir=self.sched.root, recursive=True):
                p = self.sched.root / rel
                if p.is_file() and p.stat().st_mtime >= since - 1:
                    p.unlink()

    def next(self):
        """Start the next command of the step. False when there is none."""
        if not self.todo:
            return False
        cmd = self.todo.pop(0)
        env = {k: v for k, v in os.environ.items() if not SCRUB.fullmatch(k)}
        env.update(PYTHONUNBUFFERED='1', LC_ALL='C.UTF-8')
        env.update({k: v.format(jobs=self.jobs) for k, v in self.step.env.items()})
        self.log.write(('%s $ %s\n' % (now().isoformat(timespec='seconds'), shlex.join(cmd))).encode())
        self.log.flush()
        if os.sep in cmd[0]:
            cmd = [str(self.sched.root / cmd[0]), *cmd[1:]]
        try:
            self.proc = subprocess.Popen(cmd, cwd=self.sched.root, env=env, stdin=subprocess.DEVNULL, stdout=self.log,
                                         stderr=subprocess.STDOUT, start_new_session=True,
                                         preexec_fn=lambda: (os.umask(0o022), os.nice(self.sched.options.nice)))
        except OSError as e:
            self.log.write(('cannot start: %s\n' % e).encode())
            self.proc = subprocess.Popen(['false'])
        try:
            self.rec.update(pid=self.proc.pid, pid_start=processes().get(self.proc.pid, (0, 0, 0))[2])
            self.sched.records.write(self.step.name, self.rec)
        except BaseException:           # the disk is full, for example: nothing would stop or wait for this program
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(self.proc.pid, signal.SIGKILL)
            self.proc.wait()
            raise
        return True

    def end(self, code, state):
        """Write the record and the time line; returns the text of the problem or None."""
        root, step, records = self.sched.root, self.step, self.sched.records
        problem = None
        if state == 'done':
            digest, gone = records.stamp(step, self.rec)
            if gone:
                state, problem = 'failed', 'the command ended well, but there is no %s' % gone[0]
            for pattern in step.row.get('picked', []):
                hits = sorted(glob.glob(pattern, root_dir=root))
                if not problem and hits and not hits[-1].startswith(self.out + '/'):
                    state, problem = 'failed', ('%s is a folder of another build and comes later in name order, so the next steps would '
                                                'take it. Move it away.' % '/'.join(hits[-1].split('/')[:3]))
        elif state == 'failed':
            problem = 'exit code %s' % code
        seconds = round(time.monotonic() - self.t0, 1)
        self.log.write(('%s %s after %s\n' % (now().isoformat(timespec='seconds'), state, duration(seconds))).encode())
        self.log.close()
        rec = {k: v for k, v in self.rec.items() if k not in ('pid', 'pid_start', 'clock')}
        rec.update(state=state, exit_code=code, end=now().isoformat(timespec='seconds'), seconds=seconds, peak_memory=self.peak)
        if problem:
            rec['problem'] = problem
        if state == 'done':
            rec.update(stamp=digest, has_outputs=bool(step.outputs))
            rec.pop('last_good', None)
            rec.pop('last_good_record', None)
        else:
            self.remove_new(self.clock)
            if self.out and (root / self.out).exists():     # later steps look for the newest folder of this name
                keep = '%s/%s/%s' % (STATE, step.name, FAILED)
                remove_result(root, keep)
                (root / self.out).rename(root / keep)
                rec['out'] = keep
        records.write(step.name, rec)
        if state == 'done' and self.out and self.good and self.good != self.out:
            remove_result(root, self.good)
        times = records.dir / 'times.tsv'
        if not times.exists():
            times.write_text('step\tstate\tstart\tend\tseconds\tjobs\tpeak_memory_mb\n')
        with open(times, 'a') as f:
            f.write('\t'.join(map(str, (step.name, state, rec['start'], rec['end'], seconds, self.jobs, self.peak >> 20))) + '\n')
        return problem


class Scheduler:
    def __init__(self, root, steps, records, options):
        self.root, self.records, self.options = root, records, options
        self.steps = {n: s for n, s in steps.items() if s.wanted}
        self.cpus = options.jobs
        self.state = {n: 'waiting' for n in self.steps}          # waiting, running, done, skipped, failed, blocked
        self.running, self.tries, self.limit, self.not_before = {}, {}, {}, {}
        self.weight = {}
        for n in reversed(list(self.steps)):
            users = [m for m, s in self.steps.items() if n in s.after + s.order]
            self.weight[n] = self.steps[n].minutes + max([self.weight[u] for u in users], default=0)
        self.signal, self.drain, self.hungry = False, False, None
        self.problems = {}
        self.sampled = self.reported = 0

    # what can start
    def ready(self):
        out = []
        for n, s in self.steps.items():
            if self.state[n] != 'waiting':
                continue
            if any(self.state[m] in ('failed', 'blocked') for m in s.after):
                self.state[n] = 'blocked'
                continue
            if all(self.state[m] in ('done', 'skipped') for m in s.after) and \
                    not any(self.state[m] in ('waiting', 'running') for m in s.order):
                out.append(s)
        return sorted(out, key=lambda s: -self.weight[s.name])

    @staticmethod
    def is_long(step):
        return step.minutes >= LONG and step.most > 1

    def jobs_for(self, step, others):
        """Parallel jobs for STEP now, or 0 when it has to wait."""
        least, most = min(step.least, self.cpus), min(step.most, self.cpus, self.limit.get(step.name, step.most))
        busy = sum(r.jobs for r in self.running.values())
        # two processors more than there are: steps also wait for the disk and the network
        free = self.cpus + (2 if self.running else 0) - busy
        used = sum(r.reserved for r in self.running.values())
        left = self.options.memory - used
        # what the running steps have reserved but not taken yet is still counted as available by the kernel
        spare = meminfo()['MemAvailable'] - self.options.keep_free - sum(max(0, r.reserved - r.rss) for r in self.running.values())
        room = min(left, spare)
        fixed, each = (int(x * GB) for x in step.memory)
        share = max(least, -(-free // max(1, others))) if most > 1 else 1
        # the number of jobs stays the same until the step ends, so a long step does not start with the few processors that happen
        # to be free: it waits for half of them, or for as many as the memory of this computer allows
        if self.is_long(step):
            half = max(least, min(most, self.cpus // 2, int((self.options.memory - fixed) // each) if each else most))
            share = max(share, half)
            if self.running and (free < half or room < step.need(half)):
                return 0
        jobs = min(most, share, free, int((room - fixed) // each) if each else most)
        if jobs >= least and room >= step.need(jobs):
            self.hungry = None
            return jobs
        if not self.running and free >= least:
            # only programs outside of this build hold the memory: wait for them, but not for ever
            if not self.hungry:
                self.hungry = time.monotonic()
                say('%s waits for memory: other programs use too much of it' % step.name)
            elif time.monotonic() - self.hungry > self.options.memory_wait:
                say('%s starts with little free memory' % step.name)
                self.hungry = None
                return least
        return 0

    def start_steps(self):
        if self.drain:
            return
        held = {l for r in self.running.values() for l in r.step.locks}
        ready = [s for s in self.ready() if self.not_before.get(s.name, 0) <= time.monotonic()]
        self.records.files.forget()
        for s in list(ready):
            if len(self.running) >= self.options.steps:
                break
            if s.name not in self.tries:
                why = self.records.why(s)
                if why is None:
                    self.state[s.name] = 'skipped'
                    continue
                self.tries[s.name] = 0
                s.why = why
            if s.locks & held:
                continue
            jobs = self.jobs_for(s, sum(1 for o in ready if self.state[o.name] == 'waiting' and o.most > 1 and not o.locks & held))
            if not jobs:
                if self.is_long(s) and not any(self.is_long(r.step) for r in self.running.values()):
                    break               # shorter steps would take every processor that becomes free
                continue
            self.tries[s.name] += 1
            say('start  %-24s %s%s (%s)' % (s.name, s.row.get('text', ''), ', %d jobs' % jobs if s.most > 1 else '', s.why))
            self.state[s.name] = 'running'
            self.running[s.name] = Running(self, s, jobs, self.tries[s.name])
            held |= s.locks

    def ended(self, r, code):
        """A command of a step ended."""
        s = r.step
        if code == 0 and not self.signal and r.next():
            return
        del self.running[s.name]
        if self.signal:
            r.end(code, 'stopped')
            self.state[s.name] = 'waiting'
            return
        problem = r.end(code, 'failed' if code else 'done')
        took = duration(time.monotonic() - r.t0)
        if not problem:
            self.state[s.name] = 'done'
            n = sum(v in ('done', 'skipped') for v in self.state.values())
            say('done   %-24s %s, peak %.1f GB   [%d of %d steps]' % (s.name, took, r.peak / GB, n, len(self.steps)))
            return
        tail = (r.dir / 'log.txt').read_text(errors='replace').splitlines()[-self.options.tail - 1:-1]
        least = min(s.least, self.cpus)
        if code in s.row.get('again_with_fewer_jobs', []) and r.jobs > least:
            self.limit[s.name] = max(least, r.jobs // 2)
            s.why = 'memory or disk ran low; now with fewer jobs'
            self.state[s.name] = 'waiting'
            say('again  %-24s it stopped itself after %s' % (s.name, took))
        elif s.row.get('network') and code and self.tries[s.name] < 3 and time.monotonic() - r.t0 < 1800:
            self.not_before[s.name] = time.monotonic() + self.options.retry_wait
            s.why = 'try %d' % (self.tries[s.name] + 1)
            self.state[s.name] = 'waiting'
            say('again  %-24s failed after %s; next try in %d s. Its last line: %s'
                % (s.name, took, self.options.retry_wait, tail[-1][:200] if tail else ''))
        else:
            self.state[s.name] = 'failed'
            self.problems[s.name] = problem
            say('FAILED %-24s %s after %s' % (s.name, problem, took))
            print('\n'.join('    | ' + t[:300] for t in tail), flush=True)
            say('       the whole log: %s' % (r.dir / 'log.txt').relative_to(self.root))
            if self.options.stop_at_first_failure:
                self.drain = True

    def sample(self):
        table = processes()
        for r in self.running.values():
            r.rss = sum(table[p][1] for p in family(table, r.proc.pid))
            r.peak = max(r.peak, r.rss)

    def loop(self):
        while not self.signal:
            self.start_steps()
            if not self.running and (self.drain or 'waiting' not in self.state.values()):
                return
            for name, r in list(self.running.items()):
                code = r.proc.poll()
                if code is not None:
                    self.ended(r, code)
            t = time.monotonic()
            if t - self.sampled >= self.options.sample:
                self.sampled = t
                self.sample()
            if t - self.reported >= 600:
                if self.reported and self.running:
                    say('running: ' + ', '.join('%s (%s)' % (n, duration(t - r.t0)) for n, r in self.running.items()))
                self.reported = t
            time.sleep(self.options.poll)

    def halt(self):
        """Stop every process of the running steps, also those in a process group of their own."""
        pids = set()
        for sig, wait in ((signal.SIGTERM, 15), (signal.SIGKILL, 5)):
            table = processes()
            pids |= {p for r in self.running.values() for p in family(table, r.proc.pid)}
            # a child whose parent ended belongs to init now, so all processes seen once are kept with their start time
            alive = {p: table[p][2] for p in pids if p in table}
            for p in alive:
                try:
                    os.kill(p, sig)
                except ProcessLookupError:
                    pass
            end = time.monotonic() + wait
            while time.monotonic() < end:
                for r in self.running.values():
                    r.proc.poll()
                table = processes()
                if not any(p in table and table[p][2] == t for p, t in alive.items()):
                    break
                time.sleep(0.1)
            else:
                continue
            break
        for r in list(self.running.values()):
            self.ended(r, r.proc.wait())


# ---- texts ----

def plan(steps, records, again=()):
    """[(step, reason or None)] in order, as far as it can be known before the build."""
    out, dirty = [], set()
    for n, s in steps.items():
        if not s.wanted:
            continue
        up = [m for m in s.after if m in dirty]
        why = records.why(s) if not up else 'step %s runs' % up[0] if records.read(n) else 'not built yet'
        if not why and n in again:          # --plan does not write it into the record
            why = 'asked for with --again'
        if why:
            dirty.add(n)
        out.append((s, why))
    return out


def image_text(root, step):
    ed = step.row['image']
    img = root / ('output/images/%s/nano-reborn-%s.img' % (ed, ed))
    rec = json.loads((img.parent / 'build.json').read_text())
    return ed, img, rec['image']['sha256'], img.stat().st_size


def flashing(root, images):
    """How to write the images to a card."""
    out = ['', 'The images are ready.', '']
    for ed, img, sha, size in images:
        out += ['  %-7s %s' % (ed.capitalize(), img), '          %d bytes, SHA-256 %s' % (size, sha)]
    ed, img, sha, size = images[0]
    wsl = os.environ.get('WSL_DISTRO_NAME')
    out += ['', 'Write one image to a microSD card of 32 GB or more. Everything on the card is lost.', '',
            'With a program: Raspberry Pi Imager ("Use custom", no OS customisation) or balenaEtcher. Choose the .img file.']
    if wsl:
        out += ['On Windows the file is at',
                '    \\\\wsl.localhost\\%s%s' % (wsl, str(img).replace('/', '\\')),
                'Copy it to a Windows folder first if the program cannot open that path.']
    out += ['', 'On a Linux command line:',
            '  1. Run "lsblk -o NAME,SIZE,MODEL,TRAN,MOUNTPOINTS" before and after you insert the card. The new entry is the card,',
            '     for example sdX or mmcblkX. Take the whole device, not a partition (sdX1).',
            '  2. Unmount its partitions:   sudo umount /dev/sdX*',
            '  3. Write the image:          sudo dd if=%s of=/dev/sdX bs=4M conv=fsync status=progress' % img,
            '  4. Compare the card:         sudo cmp -n %d %s /dev/sdX && echo same' % (size, img),
            '  A wrong name in step 3 destroys the data on that disk.', '',
            'Then put the card into the Jetson Nano, connect a display and a keyboard and switch the power on. The first start asks for the',
            'language, a user and the network. After that "nano-reborn-sdk install" on the Nano adds CUDA and the other NVIDIA parts. The',
            'image does not change the boot flash (QSPI) of the board.', '',
            'These images are for you. An image that you pass on needs its source archive beside it and is built with --release:',
            'docs/BUILD.md section 7. The source archive is in %s' % (root / 'artifacts/public-edition/sources'),
            'These images were built, not tested on a board.']
    return '\n'.join(out)


def parser():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('edition', choices=['both', *EDITIONS], nargs='?', help='what to build')
    ap.add_argument('--i-accept-nvidia-licences', action='store_true',
                    help='for a run without questions: you have read and accept NVIDIA\'s licences')
    ap.add_argument('--plan', action='store_true', help='show the steps, which of them would run and why, and end')
    ap.add_argument('--check', action='store_true', help='only check this computer, and end')
    ap.add_argument('--only', action='append', default=[], metavar='STEP', help='only this step and what it needs; may be repeated')
    ap.add_argument('--again', action='append', default=[], metavar='STEP', help='run this step also when nothing changed; may be repeated')
    ap.add_argument('--keep', action='append', default=[], metavar='STEP',
                    help='use the last good result of this step although its inputs changed, because you know that the change does not '
                         'reach the result; the record of the step lists the changes; may be repeated')
    ap.add_argument('--replace', action='store_true',
                    help='remove results that were made by hand and not by this script when a step has to write there')
    ap.add_argument('--release', action='store_true',
                    help='for images that others get: stop when a file of an image names a folder of this computer')
    ap.add_argument('--jobs', type=int, default=os.cpu_count(), metavar='N', help='processors to use (default: all, %(default)s)')
    ap.add_argument('--steps', type=int, default=6, metavar='N', help='steps at the same time, at most (default: %(default)s)')
    ap.add_argument('--memory', type=float, metavar='GB', help='memory for all steps together (default: all but --keep-free)')
    ap.add_argument('--keep-free', type=float, default=2, metavar='GB', help='memory that stays free (default: %(default)s)')
    ap.add_argument('--nice', type=int, default=10, metavar='N', help='priority of the steps, 0 to 19 (default: %(default)s)')
    ap.add_argument('--stop-at-first-failure', action='store_true', help='do not go on with steps that do not need the failed one')
    ap.add_argument('--ignore-disk-space', action='store_true', help='only warn when the disk looks too small')
    ap.add_argument('--inputs', metavar='STEP', help='list the repository files that decide whether a step runs again, and end')
    ap.add_argument('--explain-fields', action='store_true', help='describe the fields of %s, and end' % STEPS)
    ap.set_defaults(sample=5.0, poll=0.2, retry_wait=30, memory_wait=900, tail=25)
    return ap


def select(steps, only):
    """Keep only the named steps and everything they need."""
    keep, todo = set(), list(only)
    while todo:
        n = todo.pop()
        if n not in steps or not steps[n].wanted:
            raise Problem('--only %s: no such step for this edition. --plan lists them.' % n)
        if n not in keep:
            keep.add(n)
            todo += steps[n].after
    for n, s in steps.items():
        s.wanted = n in keep
        s.order = [m for m in s.order if m in keep]


def still_running(records, steps):
    table = processes()
    for n in steps:
        r = records.read(n) or {}
        if r.get('state') == 'running' and r.get('pid') in table and table[r['pid']][2] == r.get('pid_start'):
            yield n, r['pid']


def lock_state(records):
    """Only one build at a time in a checkout."""
    records.dir.mkdir(parents=True, exist_ok=True)
    f = open(records.dir / 'lock', 'a')
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as e:
        if e.errno in (errno.EAGAIN, errno.EACCES):
            raise Problem('Another build-all.py is working in this checkout.')
        raise
    os.set_inheritable(f.fileno(), False)
    return f


def finish(root, sched, began):
    s = sched.state
    failed = [n for n, v in s.items() if v == 'failed']
    blocked = [n for n, v in s.items() if v == 'blocked' or (v == 'waiting' and failed)]
    say('%d steps done now, %d were up to date, %d failed, %d could not start. %s'
        % (sum(v == 'done' for v in s.values()), sum(v == 'skipped' for v in s.values()), len(failed), len(blocked),
           duration(time.monotonic() - began)))
    images = [image_text(root, sched.steps[n]) for n, v in s.items() if v in ('done', 'skipped') and sched.steps[n].row.get('image')]
    if failed:
        print('\nFailed:')
        for n in failed:
            print('  %-24s %s; log: %s/%s/log.txt' % (n, sched.problems[n], STATE, n))
        if blocked:
            print('Not started, because they need a failed step: ' + ', '.join(blocked))
        print('After you have solved the problem, run the same command again. Finished steps are not repeated.')
    if images:
        print(flashing(root, images))
    return 1 if failed else 0


def main(argv=None, root=ROOT, steps_file=None):
    a = parser().parse_args(argv)
    if a.explain_fields:
        print('\n'.join('%-22s %s' % kv for kv in FIELDS.items()))
        return 0
    if not a.edition:
        raise Problem('Say what to build: both, full or modern. --help shows all options.')
    if a.jobs < 1 or a.steps < 1 or not 0 <= a.nice <= 19:
        raise Problem('--jobs and --steps start at 1; --nice goes from 0 to 19.')
    a.keep_free = int(a.keep_free * GB)
    a.memory = min(int(a.memory * GB) if a.memory else 1 << 60, meminfo()['MemTotal'] - a.keep_free)
    root = Path(root).resolve()
    steps, lists = load_steps(steps_file or root / STEPS, EDITIONS if a.edition == 'both' else (a.edition,))
    if a.release:
        for s in steps.values():
            if s.row.get('image'):
                s.row['run'][0].append('--release')
    for n in a.again + a.keep + ([a.inputs] if a.inputs else []):
        if n not in steps or not steps[n].wanted:
            raise Problem('%s: no such step for this edition. --plan lists them.' % n)
    if a.only:
        select(steps, a.only)
    files = Files(root, lists['shared_folders'], lists['not_followed'])
    if a.inputs:
        print('\n'.join(files.of(steps[a.inputs])))
        return 0
    records = Records(root, files)
    with contextlib.nullcontext() if a.plan or a.check else lock_state(records) as guard:
        return build(a, root, steps, records, guard)


def build(a, root, steps, records, guard):
    if guard:
        for n, pid in still_running(records, steps):
            raise Problem('Step %s of an earlier run still works as process %d. Wait for it or stop it, then start again.' % (n, pid))
        for n in a.again:
            if (rec := records.read(n)) and rec['state'] == 'done':     # the others run anyway and keep what they know
                records.write(n, dict(rec, state='again'))
        if a.keep:
            runs = {s.name for s, why in plan(steps, records, a.again) if why}
            for n in [n for n in steps if n in a.keep]:         # in the order of the build
                if up := [m for m in steps[n].after if m in runs]:
                    raise Problem('--keep %s: step %s, which it needs, has to run first.' % (n, up[0]))
                say('keep   %-24s %s' % (n, '; '.join(records.keep(steps[n])) or 'nothing had changed'))
                runs.discard(n)
    rows = plan(steps, records, a.again)
    todo = [s for s, why in rows if why]
    if a.plan:
        for s, why in rows:
            print('%-24s %-10s %s' % (s.name, 'run' if why else 'up to date', why or ''))
        print('\n%d of %d steps would run. They need about %d GB of disk space.' % (len(todo), len(rows), sum(s.disk for s in todo)))
        return 0
    bad, warn = check_host(root, todo, a)
    for w in warn:
        print('Note: ' + w)
    if not bad and guard and not a.replace:
        mine = [(s, rel) for s in todo if not records.read(s.name) for rel in s.fresh if os.path.lexists(root / rel)]
        for s in todo:          # component folders whose names come after the one that this run would make
            for pattern in s.row.get('picked', []):
                last = '/'.join((sorted(glob.glob(pattern, root_dir=root)) or [''])[-1].split('/')[:3])
                if last > '%s/%s-%s' % (COMPONENTS, s.row['component'], now().strftime('%Y%m%dT%H%M%SZ')):
                    mine.append((s, last))
        if mine:
            bad.append('These results were not made by this script, and a step has to write there:\n'
                       + '\n'.join('    %-24s %s' % (s.name, rel) for s, rel in mine)
                       + '\nMove them away, or use --replace to remove them.')
    if bad:
        raise Problem('This computer or folder is not ready:\n\n- ' + '\n- '.join(bad))
    print('This computer is ready: %d processors, %.1f GB of memory for the build, %d GB of disk space free. %d of %d steps have to run.'
          % (a.jobs, a.memory / GB, shutil.disk_usage(root).free / GB, len(todo), len(rows)))
    if a.check:
        return 0
    if any(s.row.get('nvidia') for s in todo) and not ask_licences(root, records, a.i_accept_nvidia_licences):
        print('Stopped. Nothing was downloaded.')
        return 1
    began, sched = time.monotonic(), Scheduler(root, steps, records, a)

    def on_signal(number, frame):          # only a note: the loop ends at a safe point, and no started process is lost
        if not sched.signal:
            print('\nstopping, please wait', flush=True)
        sched.signal = True
    before = {n: signal.signal(n, on_signal) for n in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)}
    try:
        sched.loop()
    finally:
        failed_inside = not sched.signal and bool(sched.running)          # an error of this script
        sched.signal = sched.signal or failed_inside
        if sched.running:
            sched.halt()
        for n, old in before.items():
            signal.signal(n, old)
    if sched.signal:
        print('Stopped. Run the same command again to go on.')
        return 130
    return finish(root, sched, began)


if __name__ == '__main__':
    try:
        sys.exit(main())
    except Problem as e:
        sys.exit('build-all: %s' % e)
