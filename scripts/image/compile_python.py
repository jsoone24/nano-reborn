# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Nano Reborn contributors
"""Compile the Python files of the image with the Python of the build machine.

Compiled Python files do not depend on the processor, and the build machine has the same Python 3.12 as the image
(manifests/host-system.json), so the result is the same as from the emulated Python of the image, in far less time.

Each package script calls py3compile. packages.py puts a stand-in there that only records the calls. This program then
runs in two places:

    python3 compile_python.py list PY3COMPILE CALLS    inside the image root: let the real py3compile choose the files
                                                       of every recorded call and print their names
    python3 compile_python.py compile LIST             on the build machine: compile the files that compile_all wrote to
                                                       LIST (name in the image, source, compiled file)
"""
import importlib.machinery
import importlib.util
import multiprocessing
import os
import py_compile
import subprocess
import sys
from pathlib import Path

VERSION = (3, 12)


def chosen(tool, calls):
    """The files that the recorded CALLS (lines of tab-separated arguments) would compile."""
    sys.dont_write_bytecode = True      # loading the tool must not leave a compiled copy of it in /usr/bin
    loader = importlib.machinery.SourceFileLoader('py3compile', tool)
    mod = importlib.util.module_from_spec(importlib.util.spec_from_loader('py3compile', loader))
    loader.exec_module(mod)
    files = []

    def collect(version, optimize, workers):
        while True:
            files.append((yield))
    mod.py_compile = collect
    for line in calls:
        sys.argv = ['py3compile'] + [a for a in line.rstrip('\n').split('\t') if a]
        try:
            mod.main()
        except SystemExit as e:
            if e.code:
                raise SystemExit('py3compile %s: %s' % (line.strip(), e.code))
    return sorted(set(files))


def one(job):
    name, source, target = job
    try:
        py_compile.compile(source, cfile=target, dfile=name, doraise=True,
                           invalidation_mode=py_compile.PycInvalidationMode.TIMESTAMP)
    except (py_compile.PyCompileError, OSError) as e:      # some packages carry files for other Python versions
        return '%s: %s' % (name, str(e).strip().splitlines()[-1])


def compile_all(root, names, work):
    """Compile the files NAMES (paths in the image) of ROOT; return the messages about files that do not compile."""
    if sys.version_info[:2] != VERSION or not root.is_file('/usr/bin/python%d.%d' % VERSION):
        raise RuntimeError('the build machine and the image both need Python %d.%d' % VERSION)
    rows = []
    for name in sorted(set(names)):
        link = root.host(name)
        rows.append('\t'.join((name, str(root.host(name, follow=True)), importlib.util.cache_from_source(str(link)))))
    todo = Path(work) / 'compile-python'
    todo.write_text(''.join(r + '\n' for r in rows))
    # a process of its own: the order of sets in compiled files depends on the hash seed
    r = subprocess.run([sys.executable, '-W', 'ignore', __file__, 'compile', str(todo)], capture_output=True, text=True,
                       env={'PATH': os.defpath, 'LC_ALL': 'C.UTF-8', 'PYTHONHASHSEED': '0'})
    if r.returncode:
        raise RuntimeError('compiling the Python files failed: ' + r.stderr[-2000:])
    print(r.stdout, end='', flush=True)
    return r.stdout.splitlines()[1:]


if __name__ == '__main__':
    if sys.argv[1] == 'list':
        with open(sys.argv[3]) as f:
            print('\n'.join(chosen(sys.argv[2], sorted(set(f)))))
    else:
        with open(sys.argv[2]) as f:
            todo = [tuple(l.rstrip('\n').split('\t')) for l in f]
        with multiprocessing.Pool(min(8, os.cpu_count() or 1)) as pool:
            bad = [b for b in pool.imap_unordered(one, todo, 50) if b]
        print('compiled %d Python files, %d not compiled' % (len(todo) - len(bad), len(bad)))
        print(''.join(b + '\n' for b in sorted(bad)), end='')
