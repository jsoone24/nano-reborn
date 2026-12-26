#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Nano Reborn contributors
"""Build the SD card image of one edition from the finished parts, without root rights.

    python3 scripts/build-image.py EDITION OUT_DIR

manifests/image-parts.json lists the parts, what each puts into the image and the command that builds it. A missing part
stops the build with that command. OUT_DIR receives:
  root/              the file system as a folder
  origin.tsv         path, SHA-256 and source of every file
  build.json         inputs, skipped parts and results
  host-paths.tsv     files that name the checkout or the home folder of the build computer, with their source
  nano-reborn-EDITION.img   the disk image, for an SD card of 32 GB or more
The same inputs give the same image. An image that you pass on is built with --release.
"""
import argparse
import contextlib
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from image import disk, finish, kernel, parts, steps, vendor          # noqa: E402
from image.common import BuildError, TREE, sha256, sha256_bytes       # noqa: E402
from image.guest import Guest, GuestError, check_host                 # noqa: E402
from image.root import Batch, Root                                    # noqa: E402

VERSION = '24.04'
# folders and files of the repository that decide what is in an image, beside the inputs of the parts
OWN = ('scripts', 'examples', 'manifests', 'kernel', 'rootfs', 'config', 'deploy', 'LICENSES', 'LICENSE', 'NOTICE', 'THIRD_PARTY.md')


class Build:
    """What the steps share."""

    def __init__(self, edition, settings, out, kernels):
        self.edition, self.title = edition, settings['title']
        self.out, self.work = out, out / 'work'
        self.epoch = json.loads(parts.LIST.read_text())['epoch']
        self.version = VERSION
        self.values = dict(settings, kernels=str(kernels))
        self.root = None
        self.releases = []
        self.payload = []           # paths of the files in the SDK payload
        self.build_id = ''
        self._guest = None

    @contextlib.contextmanager
    def guest(self):
        """Programs of the root run between enter and leave; the helper library is there only for that time."""
        if self._guest:
            yield self._guest
            return
        with Guest(self.root.path, self.epoch, self.out / 'guest.log') as g:
            self._guest = g
            try:
                yield g
            finally:
                self._guest = None

    def cleanup(self, op):
        """Run one of the functions of scripts/public_edition/public_cleanup.py on the root."""
        batch = Batch(self.root)
        return op(batch, self.root.path, dict(batch.tree), {'out': self.work, 'tree': TREE}, {}, {})


def say(text):
    print('[%s] %s' % (time.strftime('%H:%M:%S'), text), flush=True)


def build_id(todo, skipped, values, tree=TREE):
    """Twelve digits that name the inputs by content: the files of this repository, all files that the parts take from the
    build folders, and what was left out."""
    known = {}

    def digest(path):
        if path not in known:
            known[path] = 'link ' + os.readlink(path) if path.is_symlink() else \
                sha256(path) + (' x' if os.access(path, os.X_OK) else '')
        return known[path]
    items = [values['edition'], sorted(skipped)]
    for name in OWN:
        top = tree / name
        items += [(name + '/' + rel, digest(f)) for rel, f in parts.files_below(top)] if top.is_dir() else [(name, digest(top))]
    for part in todo:
        items += [(part['name'], name, digest(f)) for name, f in parts.contents(part, values)]
    return sha256_bytes(json.dumps(items).encode())[:12]


def old_parts(edition, tree=TREE):
    """Steps of scripts/build-all.py that this image needs and whose scripts, repository files or command are not the ones
    that made the result, as [(step, reason)]. None: there are no records, all parts were built by hand.

    build-all.py runs such steps again before it starts this script. This finds them when build-image.py is started by hand."""
    spec = importlib.util.spec_from_file_location('build_all', TREE / 'scripts/build-all.py')
    ba = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ba)
    if not (tree / ba.STATE).is_dir():
        return None
    all_steps, lists = ba.load_steps(tree / ba.STEPS, (edition,))
    records = ba.Records(tree, ba.Files(tree, lists['shared_folders'], lists['not_followed']))
    out, seen, todo = [], set(), list(all_steps['image-check-' + edition].after)
    while todo:
        name = todo.pop()
        if name in seen:
            continue
        seen.add(name)
        step, rec = all_steps[name], records.read(name)
        todo += step.after
        if not rec or rec.get('state') != 'done':
            out.append((name, 'build-all.py has not finished it'))
            continue
        want, had = records.wanted(step), rec['inputs']
        if json.loads(json.dumps(want['command'])) != had['command']:
            out.append((name, 'its command changed'))
        changed = sorted(f for f in set(want['files']) | set(had['files']) if want['files'].get(f) != had['files'].get(f))
        if changed:
            out.append((name, 'changed since: ' + ', '.join(changed[:3]) + (' and %d more' % (len(changed) - 3) if changed[3:] else '')))
    return sorted(out)


def note_old_parts(edition):
    old = old_parts(edition)
    if old is None:
        say('NOTE: scripts/build-all.py did not build the parts, so nothing tells whether they are older than their scripts')
    steps_of = {}
    for name, why in old or []:
        steps_of.setdefault(why, []).append(name)
    if old:
        say('NOTE: these steps may have old results; scripts/build-all.py runs them again:\n'
            + '\n'.join('  %s: %s' % (why, ', '.join(names)) for why, names in sorted(steps_of.items())))


def prepare(out):
    out.mkdir(parents=True, exist_ok=True)
    if (out / 'root').exists() or (out / 'work').exists():
        raise BuildError('%s already holds a build; use an empty folder' % out)
    (out / 'work').mkdir()


def check_sources(todo, values):
    """Refuse NVIDIA files outside the allowlist before the long part of the build. finish.check looks at the whole root."""
    index = vendor.index()[0]
    entries = [(to, sha256(src), src.stat().st_size) for part in todo for to, src in parts.placed(part, values)]
    bad = vendor.violations(entries, index, vendor.allowlist())
    if bad:
        raise BuildError('NVIDIA files that manifests/public-edition/vendor-allowlist.json does not name:\n'
                         + '\n'.join('  %s is %s:%s' % v for v in bad))


def finish_root(b, todo, skipped, release):
    root = b.root
    say('finish: caches, traces, records')
    with b.guest() as g:
        finish.caches(root, g, b.releases, b.epoch, b.out / 'work')
        say('finish: start the main programs')
        finish.start_programs(g, todo)
    finish.drop_shim(root)
    finish.remove_traces(root, b.cleanup, b.epoch)
    names = {k['name']: r for k, r in zip(kernel.KERNELS, b.releases)}
    finish.kernel_lists(root, names)
    info = {'schema': 'nano-reborn-edition-v1', 'edition': b.edition, 'version': b.version, 'build_id': b.build_id,
            'source_date_epoch': b.epoch, 'kernels': names, 'default_kernel': kernel.KERNELS[0]['name'],
            'parts': [p['name'] for p in todo], 'left_out': sorted(skipped),
            'filesystem': {k: b.values[k] for k in ('fs_uuid', 'partuuid', 'disk_guid', 'fs_blocks')}}
    finish.records(root, b.edition, info, finish.distributions(root, b.payload))
    root.set_times(b.epoch)
    say('finish: check every file against the NVIDIA packages')
    index, sources = vendor.index()
    rows, bad = finish.check(root, todo, index, vendor.allowlist())
    finish.write_origin(b.out / 'origin.tsv', rows)
    strangers = finish.attributes(root)
    bad += ['  %s: this owner is no user or group of the image' % s for s in strangers]
    if bad:
        raise BuildError('the root is not acceptable:\n' + '\n'.join(bad[:60]))
    named = finish.host_paths(root, rows, index, [TREE, Path.home()])
    (b.out / 'host-paths.tsv').write_text('path\tsource\tfolder\n' + ''.join('%s\t%s\t%s\n' % r for r in named))
    if named:
        text = '%d files name a folder of this computer, see %s' % (len(named), b.out / 'host-paths.tsv')
        if release:
            raise BuildError(text + '\n' + '\n'.join('  %s (%s)' % r[:2] for r in named[:60]))
        say('NOTE: ' + text)
    return {'files': len(rows), 'nvidia_packages': sources, 'info': info, 'files_with_host_paths': len(named),
            'release': release}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('edition', choices=['full', 'modern'])
    ap.add_argument('out', type=Path, metavar='OUT_DIR')
    ap.add_argument('--kernels', type=Path, default=Path('artifacts/release-kernel'), metavar='DIR',
                    help='folder with the kernel builds v116.9 and v97 (default: %(default)s)')
    ap.add_argument('--allow-missing', action='append', default=[], metavar='PART',
                    help='leave this part out if it is not built yet; may be repeated. Such an image is for tests only')
    ap.add_argument('--release', action='store_true',
                    help='for an image that others get: stop if a part is missing or a file names a folder of this computer')
    ap.add_argument('--root-only', action='store_true', help='stop before the disk image')
    ap.add_argument('--check', action='store_true', help='only check that the parts are there and may be used')
    a = ap.parse_args(argv)
    os.umask(0o022)          # the programs that run in the root take over the umask of this process
    if a.release and a.allow_missing:
        raise BuildError('--release and --allow-missing do not go together')
    settings, plan = parts.load(a.edition)
    out = a.out.resolve()
    b = Build(a.edition, settings, out, a.kernels)
    todo, skipped = parts.select(plan, b.values, a.allow_missing)
    for name, gone in skipped.items():
        say('LEFT OUT: %s (missing: %s)' % (name, ', '.join(gone[:3])))
    note_old_parts(a.edition)
    say('check the files of the parts against the NVIDIA packages')
    check_sources(todo, b.values)
    if a.check:
        say('%d parts are ready' % len(todo))
        return
    check_host()
    prepare(out)
    say('hash the inputs')
    b.build_id = build_id(todo, skipped, b.values)
    b.root = Root(out / 'root')
    started = time.time()
    for part in todo:
        say('part ' + part['name'])
        before = {'desktop-kit': steps.KIT_OFF}.get(part['name'], [])
        for p in before:                 # the kit has programs of these names
            b.root.source = 'package file, moved aside'
            b.root.divert(p, '/usr/lib/jetson-desktop-off/' + p.rsplit('/', 1)[1])
        parts.place(b.root, part, b.values)
        if 'run' in part:
            b.root.source = 'part ' + part['name']
            getattr(steps, part['run'])(b)
    report = finish_root(b, todo, skipped, a.release)
    if not a.root_only:
        say('ext4')
        fs = b.work / 'rootfs.ext4'
        report['fsck'] = disk.make_ext4(fs, b.root.path, b.values, b.epoch, b.work)
        say('disk image')
        image = out / ('nano-reborn-%s.img' % a.edition)
        disk.make_disk(image, fs, b.values)
        report['image'] = {'name': image.name, 'bytes': image.stat().st_size, 'sha256': sha256(image)}
    report['skipped'] = skipped
    (out / 'build.json').write_text(json.dumps(report, indent=1, sort_keys=True) + '\n')
    shutil.rmtree(b.work)
    say('done in %d minutes: %s' % ((time.time() - started) / 60, out))


if __name__ == '__main__':
    try:
        main()
    except (BuildError, GuestError, subprocess.CalledProcessError) as e:
        raise SystemExit('build-image: %s' % e)
