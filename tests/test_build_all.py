# SPDX-License-Identifier: MIT
"""scripts/build-all.py: order, limits, resuming, stopping and the licence question, with small stand-in steps.

Nothing is downloaded and no real build step runs. The last class checks manifests/build-steps.json against the repository."""
import ast
import contextlib
import importlib.util
import io
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('build_all', ROOT / 'scripts/build-all.py')
B = importlib.util.module_from_spec(spec)
spec.loader.exec_module(B)

# The stand-in for every step: STEP=NAME in the environment names it. It writes a line to events.tsv, reads its input file,
# and does what its arguments say.
TOOL = '''import os, sys, time, pathlib, subprocess
import helper
name, *do = sys.argv[1:]
def note(what):
    with open('artifacts/events.tsv', 'a') as f:
        f.write('%s\\t%s\\t%f\\n' % (name, what, time.time()))
note('start')
print('hello from', name)
for d in do:
    k, _, v = d.partition('=')
    if k == 'sleep': time.sleep(float(v))
    elif k == 'write': p = pathlib.Path(v); p.parent.mkdir(parents=True, exist_ok=True); p.write_text(name + helper.TEXT)
    elif k == 'new': os.makedirs(v)
    elif k == 'exit': sys.exit(int(v))
    elif k == 'fail-if': sys.exit(7) if os.path.exists(v) else None
    elif k == 'fail-times':
        p = pathlib.Path('artifacts/' + name + '.count'); n = int(p.read_text()) if p.exists() else 0; p.write_text(str(n + 1))
        if n < int(v): sys.exit(9)
    elif k == 'low-memory-above': sys.exit(3) if int(os.environ['NR_JOBS']) > int(v) else None
    elif k == 'daemon': subprocess.Popen(['sleep', v], start_new_session=True); pathlib.Path('artifacts/daemon').write_text('x'); time.sleep(60)
    elif k == 'env': pathlib.Path(v).write_text(repr(sorted(os.environ)))
note('end')
'''


def row(name, *do, **more):
    return dict({'name': name, 'run': [['python3', 'scripts/tool.py', name, *do]], 'outputs': []}, **more)


class Case(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix='build-all-'))
        self.addCleanup(shutil.rmtree, self.root)
        for d in ('scripts', 'manifests/public-edition', 'artifacts'):
            (self.root / d).mkdir(parents=True)
        shutil.copy(ROOT / 'scripts/build-all.py', self.root / 'scripts/build-all.py')
        (self.root / 'scripts/tool.py').write_text(TOOL)
        (self.root / 'scripts/helper.py').write_text("TEXT = ' 1'\n")
        (self.root / 'manifests/host-system.json').write_text(json.dumps(
            {'packages': [{'package': 'dpkg'}], 'check_packages': []}))
        (self.root / 'manifests/public-edition/sdk-licences.json').write_text(json.dumps(
            {'licences': [{'title': 'CUDA terms', 'pre': {'url': 'https://example.invalid/eula'}}]}))
        self.mem = {'MemTotal': 32 * B.GB, 'MemAvailable': 30 * B.GB}

    def steps(self, *rows):
        (self.root / 'manifests/build-steps.json').write_text(json.dumps(
            {'schema': 'nano-reborn-build-steps-v1', 'shared_folders': [], 'steps': list(rows)}))

    def go(self, *args, edition='both', jobs=8, **defaults):
        """Run main() here; (exit code or text of the problem, output)."""
        real = B.parser

        def parser():
            p = real()
            p.set_defaults(**dict({'sample': 0.05, 'poll': 0.01, 'retry_wait': 0, 'memory_wait': 0.2, 'nice': 0}, **defaults))
            return p
        out = io.StringIO()
        with mock.patch.object(B, 'parser', parser), mock.patch.object(B, 'meminfo', lambda: self.mem), \
                contextlib.redirect_stdout(out):
            try:
                code = B.main([edition, '--jobs', str(jobs), *args], root=self.root)
            except B.Problem as e:
                code = str(e)
        return code, out.getvalue()

    def events(self):
        p = self.root / 'artifacts/events.tsv'
        rows = [l.split('\t') for l in p.read_text().splitlines()] if p.exists() else []
        p.unlink(missing_ok=True)
        return [(n, w, float(t)) for n, w, t in rows]

    def ran(self):
        return sorted(n for n, w, _ in self.events() if w == 'start')

    def record(self, name):
        return json.loads((self.root / B.STATE / name / 'record.json').read_text())


class Order(Case):
    def test_dependencies_parallel_and_records(self):
        self.steps(row('c', after=['a', 'b']), row('a', 'sleep=1.5'), row('b', 'sleep=1.5'))
        code, out = self.go()
        self.assertEqual(code, 0, out)
        t = {(n, w): x for n, w, x in self.events()}
        self.assertLess(max(t['a', 'start'], t['b', 'start']), min(t['a', 'end'], t['b', 'end']))
        self.assertGreaterEqual(t['c', 'start'], max(t['a', 'end'], t['b', 'end']))
        r = self.record('a')
        self.assertEqual((r['state'], r['exit_code'], r['jobs']), ('done', 0, 1))
        self.assertGreaterEqual(r['seconds'], 1.5)
        self.assertGreater(r['peak_memory'], 1 << 20)
        self.assertIn('hello from a', (self.root / B.STATE / 'a/log.txt').read_text())
        lines = (self.root / B.STATE / 'times.tsv').read_text().splitlines()
        self.assertEqual(sorted(l.split('\t')[0] for l in lines[1:]), ['a', 'b', 'c'])

    def test_locks_and_step_limit(self):
        def most(events):
            n = top = 0
            for _, w, _ in sorted(events, key=lambda e: e[2]):
                n += 1 if w == 'start' else -1
                top = max(top, n)
            return top
        self.steps(*[row(n, 'sleep=0.15', locks=['x']) for n in 'abc'])
        self.assertEqual(self.go()[0], 0)
        self.assertEqual(most(self.events()), 1)
        self.steps(*[row(n, 'sleep=2') for n in 'defgh'])
        self.assertEqual(self.go('--steps', '2')[0], 0)
        self.assertEqual(most(self.events()), 2)

    def test_longest_chain_first(self):
        self.steps(row('short', minutes=5), row('first', minutes=1), row('long', after=['first'], minutes=90))
        self.assertEqual(self.go('--steps', '1')[0], 0)
        self.assertEqual([n for n, w, _ in self.events() if w == 'start'], ['first', 'long', 'short'])

    def test_editions(self):
        self.steps(row('f', editions=['full']), row('m', editions=['modern']), row('t', needs_both_editions=True, after=['f', 'm']),
                   row('x', after=['f', 'm']))
        self.assertEqual(self.go(edition='full')[0], 0)
        self.assertEqual(self.ran(), ['f', 'x'])
        self.assertEqual(self.go()[0], 0)
        self.assertEqual(self.ran(), ['m', 't', 'x'])          # x now also reads m

    def test_bad_lists(self):
        for rows, text in (([row('a', after=['b']), row('b', after=['a'])], 'wait for each other'),
                           ([row('a', after=['zz'])], 'does not exist'), ([row('a', speed=3)], 'speed'),
                           ([row('a'), row('a')], 'doubled'), ([row('a', fresh=['scripts/tool.py'])], 'may be removed'),
                           ([row('a', fresh=['artifacts'])], 'may be removed'), ([row('a', fresh=['artifacts/../scripts/x'])], 'may be removed')):
            self.steps(*rows)
            self.assertIn(text, str(self.go()[0]))


class Limits(Case):
    def sched(self, running=(), **options):
        a = B.parser().parse_args(['both'])
        a.jobs, a.keep_free, a.memory, a.memory_wait = 12, 2 * B.GB, 14 * B.GB, 0.05
        for k, v in options.items():
            setattr(a, k, v)
        s = B.Scheduler(self.root, {}, None, a)
        for n, (jobs, reserved, rss) in enumerate(running):
            s.running[str(n)] = mock.Mock(jobs=jobs, reserved=int(reserved * B.GB), rss=int(rss * B.GB))
        return s

    def step(self, jobs=(2, 16), memory=(1, 2), **fields):
        return B.Step(dict({'name': 's', 'run': [], 'jobs': list(jobs), 'memory': list(memory)}, **fields), B.EDITIONS)

    def test_jobs_follow_memory_and_processors(self):
        for avail, running, want in ((16, [], 6),                    # (14 - 1) / 2
                                     (9, [], 3),                     # really free: 9 - 2 - 1 = 6 GB
                                     (16, [(4, 6, 6)], 3),           # 6 of the 14 GB are promised
                                     (16, [(4, 6, 1)], 3),
                                     (9, [(4, 6, 1)], 0),            # 5 GB promised but not yet taken: 2 GB are left
                                     (16, [(12, 1, 1)], 2)):         # no free processor: two more than there are, not more
            with mock.patch.object(B, 'meminfo', lambda: {'MemAvailable': avail * B.GB, 'MemTotal': 16 * B.GB}):
                self.assertEqual(self.sched(running).jobs_for(self.step(), 1), want, (avail, running))

    def test_share(self):
        self.mem['MemAvailable'] = 99 * B.GB
        with mock.patch.object(B, 'meminfo', lambda: self.mem):
            s = self.sched(memory=99 * B.GB)
            self.assertEqual(s.jobs_for(self.step(memory=(1, 0.1)), 3), 4)
            self.assertEqual(s.jobs_for(self.step(memory=(1, 0.1)), 1), 12)

    def test_long_step_waits_for_half_of_the_processors(self):
        long, short = self.step(memory=(1, 0.1), minutes=B.LONG), self.step(memory=(1, 0.1), minutes=B.LONG - 1)
        with mock.patch.object(B, 'meminfo', lambda: {'MemAvailable': 99 * B.GB, 'MemTotal': 99 * B.GB}):
            for busy, want in (((), 6), ((8,), 6), ((9,), 0), ((4, 4), 6)):         # 12 processors and two more; 9 others are ready
                self.assertEqual(self.sched([(n, 1, 1) for n in busy], memory=99 * B.GB).jobs_for(long, 9), want, busy)
            self.assertEqual(self.sched([(9, 1, 1)], memory=99 * B.GB).jobs_for(short, 9), 2)
            # with 14 GB only 4 jobs of 3 GB are possible; it waits until that much is free
            big = self.step(memory=(1, 3), minutes=B.LONG)
            self.assertEqual(self.sched().jobs_for(big, 9), 4)
            self.assertEqual(self.sched([(2, 4, 4)]).jobs_for(big, 9), 0)

    def test_shorter_steps_do_not_overtake_a_waiting_long_step(self):
        self.steps(row('first', jobs=[1, 1]), row('wide', 'sleep=1', jobs=[6, 6]),
                   row('long', after=['first'], jobs=[1, 6], minutes=B.LONG), row('short', after=['first'], jobs=[1, 1]))
        self.assertEqual(self.go('--jobs', '6')[0], 0)          # beside wide, 2 more jobs may run: enough for short, not for long
        starts = [n for n, w, _ in sorted(self.events(), key=lambda e: e[2]) if w == 'start']
        self.assertEqual(starts[2:], ['long', 'short'])
        self.assertGreaterEqual(self.record('long')['jobs'], 3)

    def test_waits_for_memory_then_starts_small(self):
        self.mem['MemAvailable'] = 3 * B.GB
        self.steps(row('a', jobs=[2, 8], memory=[1, 2], env={'NR_JOBS': '{jobs}'}))
        code, out = self.go()
        self.assertEqual(code, 0)
        self.assertIn('waits for memory', out)
        self.assertEqual(self.record('a')['jobs'], 2)

    def test_too_small_computer(self):
        self.steps(row('a', memory=[40, 0]))
        self.assertIn('needs 40.0 GB', self.go()[0])
        self.steps(row('a', disk=10 ** 6))
        self.assertIn('Not enough disk space', self.go()[0])
        self.assertEqual(self.ran(), [])


class Resume(Case):
    CHAIN = (row('a', 'write=artifacts/a.txt', outputs=['artifacts/a.txt']),
             row('b', 'write=artifacts/b/b.txt', after=['a'], outputs=['artifacts/b'], inputs=['manifests/in*.json']),
             row('c', 'write=artifacts/c.txt', after=['b'], outputs=['artifacts/c.txt']),
             row('d', 'write=artifacts/d.txt', outputs=['artifacts/d.txt']))

    def setUp(self):
        super().setUp()
        (self.root / 'manifests/in1.json').write_text('{}')
        self.steps(*self.CHAIN)
        self.assertEqual(self.go()[0], 0)
        self.assertEqual(self.ran(), ['a', 'b', 'c', 'd'])

    def again(self, *want, args=()):
        code, out = self.go(*args)
        self.assertEqual(code, 0, out)
        self.assertEqual(self.ran(), sorted(want))
        return out

    def test_nothing_changed(self):
        self.assertIn('4 were up to date', self.again())

    def test_input_changed_or_added(self):
        (self.root / 'manifests/in1.json').write_text('{"x": 1}')
        self.assertIn('manifests/in1.json changed', self.go('--plan')[1])
        self.again('b', 'c')
        (self.root / 'manifests/in2.json').write_text('{}')
        self.again('b', 'c')

    def test_imported_module_changed(self):
        (self.root / 'scripts/helper.py').write_text("TEXT = ' 2'\n")
        self.again('a', 'b', 'c', 'd')

    def test_command_changed(self):
        rows = json.loads(json.dumps(self.CHAIN))
        rows[3]['run'][0].append('sleep=0')
        self.steps(*rows)
        self.assertIn('its command changed', self.again('d'))

    def test_time_estimate_changed(self):
        rows = json.loads(json.dumps(self.CHAIN))
        rows[3]['minutes'] = 99
        self.steps(*rows)
        self.again()

    def test_result_removed_or_changed(self):
        shutil.rmtree(self.root / 'artifacts/b')
        self.assertIn('artifacts/b is missing', self.again('b', 'c'))
        (self.root / 'artifacts/d.txt').write_text('edited')
        self.assertIn('results were changed', self.again('d'))

    def test_again(self):
        self.assertIn('asked for', self.again('d', args=['--again', 'd']))

    def test_again_keeps_the_record_of_a_step_that_did_not_end(self):
        for state in ('running', 'failed'):
            p = self.root / B.STATE / 'd/record.json'
            r = dict(json.loads(p.read_text()), state=state, last_good='artifacts/good')
            p.write_text(json.dumps(r))
            seen = []
            with mock.patch.object(B, 'plan', lambda steps, records, again: seen.append(records.read('d')) or []):
                self.go('--again', 'd')
            self.assertEqual((seen[0]['state'], seen[0]['last_good']), (state, 'artifacts/good'))

    def test_keep_uses_the_old_result_and_writes_down_what_changed(self):
        f = next(x for x in self.record('d')['inputs']['files'])
        p = self.root / B.STATE / 'd/record.json'
        r = json.loads(p.read_text())
        r['inputs']['files'][f] = 'other'
        p.write_text(json.dumps(r))
        self.assertRegex(self.go('--plan')[1], r'(?m)^d +run ')
        self.again(args=['--keep', 'd'])
        self.assertEqual(self.record('d')['kept'][0]['changed'], ['files ' + f])
        self.assertEqual(self.record('d')['stamp'], r['stamp'])

    def test_keep_refuses_a_changed_result_and_a_step_whose_input_runs(self):
        p = self.root / B.STATE / 'd/record.json'
        r = json.loads(p.read_text())
        p.write_text(json.dumps(dict(r, stamp='other')))
        self.assertIn('changed after the build', self.go('--keep', 'd')[0])
        p.write_text(json.dumps(r))
        self.assertIn('step a, which it needs, has to run first', self.go('--keep', 'b', '--again', 'a')[0])

    def test_keep_compares_with_the_good_run_and_not_with_the_failed_one(self):
        p = self.root / B.STATE / 'd/record.json'
        r = json.loads(p.read_text())
        good = {'inputs': dict(r['inputs'], command=[['an old command'], {}]), 'stamp': r['stamp']}
        for rec, text in ((good, 'its command changed'), (None, 'are not known')):
            p.write_text(json.dumps(dict(r, state='failed', last_good='artifacts', last_good_record=rec)))
            with mock.patch.object(B.Records, 'patterns', lambda records, step, rec: step.outputs):
                self.assertIn(text, str(self.go('--keep', 'd')))

    def test_keep_removes_the_half_result_of_a_run_that_was_cut_off(self):
        good, half = (self.root / B.COMPONENTS / ('x-2026%s' % n) for n in ('1', '2'))
        for d in (good, half):
            d.mkdir(parents=True)
            (d / 'f').write_text('x')
        rel = [str(d.relative_to(self.root)) for d in (good, half)]
        step = mock.Mock(outputs=[rel[0] + '/f'], row={}, run=['x'], env={}, after=[])
        step.name = 'x'
        records = B.Records(self.root, mock.Mock(of=lambda s: []))
        with mock.patch.object(B.Records, 'patterns', lambda r, s, rec: [rel[0] + '/f']):
            stamp = records.stamp(step, {})[0]
            records.write('x', {'state': 'running', 'out': rel[1], 'last_good': rel[0],
                                'last_good_record': {'inputs': records.wanted(step), 'stamp': stamp}})
            self.assertEqual(records.keep(step), [])
        self.assertEqual((good.exists(), half.exists(), records.read('x')['out']), (True, False, rel[0]))

    def test_plan_shows_a_step_that_is_asked_for(self):
        self.assertRegex(self.go('--plan', '--again', 'd')[1], r'(?m)^d +run +asked for')
        self.assertEqual(self.record('d')['state'], 'done')

    def test_only(self):
        for f in ('a.txt', 'c.txt', 'd.txt'):
            (self.root / 'artifacts' / f).unlink()
        self.again('a', 'b', args=['--only', 'b'])

    def test_plan_changes_nothing(self):
        (self.root / 'artifacts/a.txt').unlink()
        before = sorted((str(p), p.stat().st_mtime_ns) for p in self.root.rglob('*'))
        code, out = self.go('--plan')
        self.assertEqual(code, 0)
        self.assertRegex(out, r'(?m)^b +run +step a runs')
        self.assertRegex(out, r'(?m)^d +up to date')
        self.assertEqual(before, sorted((str(p), p.stat().st_mtime_ns) for p in self.root.rglob('*')))


class Failures(Case):
    def test_others_go_on_and_resume(self):
        (self.root / 'artifacts/bad').write_text('')
        self.steps(row('a', 'fail-if=artifacts/bad'), row('b', after=['a']), row('c', 'sleep=0.2'), row('d', after=['c']))
        code, out = self.go()
        self.assertEqual(code, 1)
        self.assertEqual(self.ran(), ['a', 'c', 'd'])
        self.assertIn('exit code 7', out)
        self.assertIn('need a failed step: b', out)
        (self.root / 'artifacts/bad').unlink()
        self.assertEqual(self.go()[0], 0)
        self.assertEqual(self.ran(), ['a', 'b'])

    def test_stop_at_first_failure(self):
        self.steps(row('a', 'exit=5'), row('c', 'sleep=3'), row('d', after=['c']))
        self.assertEqual(self.go('--stop-at-first-failure')[0], 1)
        self.assertEqual(self.ran(), ['a', 'c'])
        self.assertEqual(self.record('c')['state'], 'done')          # a running step may end

    def test_missing_output(self):
        self.steps(row('a', outputs=['artifacts/never']))
        code, out = self.go()
        self.assertEqual(code, 1)
        self.assertIn('there is no artifacts/never', out)

    def test_download_is_tried_again(self):
        self.steps(row('a', 'write=cache/x/half', 'fail-times=2', network=True, retry_removes_new=['cache/x/*']), row('b', 'exit=1'))
        (self.root / 'cache/x').mkdir(parents=True)
        (self.root / 'cache/x/old').write_text('')
        os.utime(self.root / 'cache/x/old', (1, 1))
        self.assertEqual(self.go()[0], 1)
        self.assertEqual(self.ran(), ['a', 'a', 'a', 'b'])
        self.assertTrue((self.root / 'cache/x/old').exists())
        self.assertTrue((self.root / 'cache/x/half').exists())          # from the third try, which worked

    def test_fewer_jobs_when_memory_ran_low(self):
        self.steps(row('a', 'low-memory-above=2', jobs=[1, 8], memory=[1, 1], env={'NR_JOBS': '{jobs}'}, again_with_fewer_jobs=[3]))
        code, out = self.go()
        self.assertEqual(code, 0, out)
        self.assertEqual(self.record('a')['jobs'], 2)
        self.assertEqual(self.ran(), ['a'] * 3)          # 8, 4, 2

    def test_program_is_stopped_when_its_record_cannot_be_written(self):
        self.steps(row('a', 'sleep=30'))
        real, pids = B.Records.write, []

        def write(records, name, rec):
            if 'pid' in rec:
                pids.append(rec['pid'])
                raise OSError(28, 'No space left on device')
            real(records, name, rec)
        with mock.patch.object(B.Records, 'write', write):
            try:
                self.go()
            except OSError:
                pass
        self.assertTrue(pids)
        self.assertFalse(os.path.exists('/proc/%d' % pids[0]))

    def test_program_missing(self):
        self.steps(dict(row('a'), run=[['/no/such/program']]))
        self.assertEqual(self.go()[0], 1)

    def test_environment(self):
        self.steps(row('a', 'env=artifacts/env.txt'))
        with mock.patch.dict(os.environ, {'CFLAGS': '-O0', 'JSDK_ORT_STOP': 'configure', 'CROSS_COMPILE': 'x'}):
            self.assertEqual(self.go()[0], 0)
        got = (self.root / 'artifacts/env.txt').read_text()
        self.assertNotRegex(got, 'CFLAGS|JSDK|CROSS')
        self.assertIn('PATH', got)


class Results(Case):
    PICK = 'artifacts/nano-reborn-sdk/thing-*/out.txt'

    def thing(self, *more):
        return dict(row('t'), component='thing', picked=[self.PICK],
                    run=[['python3', 'scripts/tool.py', 't', 'write={out}/out.txt', *more]])

    def folders(self):
        return sorted(p.name for p in (self.root / B.COMPONENTS).glob('*'))

    def test_component_folders(self):
        self.steps(self.thing())
        self.assertEqual(self.go()[0], 0)
        first = self.folders()
        self.assertEqual(len(first), 1)
        time.sleep(1.1)
        self.steps(self.thing('exit=4'))
        self.assertEqual(self.go()[0], 1)
        self.assertEqual(self.folders(), first)          # the half folder is out of the way, the good one stays
        self.assertTrue((self.root / B.STATE / 't' / B.FAILED / 'out.txt').is_file())
        time.sleep(1.1)
        self.steps(self.thing('sleep=0'))
        self.assertEqual(self.go()[0], 0)
        self.assertEqual(len(self.folders()), 1)
        self.assertNotEqual(self.folders(), first)
        self.assertEqual(self.go()[0], 0)
        self.assertEqual(len(self.ran()), 3)

    def test_component_folder_of_somebody_else(self):
        self.steps(self.thing())
        other = self.root / B.COMPONENTS / 'thing-zz/out.txt'
        other.parent.mkdir(parents=True)
        other.write_text('mine')
        self.assertIn('thing-zz', str(self.go()[0]))
        self.assertEqual(self.ran(), [])
        self.assertEqual(self.go('--replace')[0], 1)          # it is not removed, and the step says so
        self.assertEqual(other.read_text(), 'mine')

    def test_fresh(self):
        self.steps(row('a', 'new=artifacts/tree', 'write=artifacts/tree/x', fresh=['artifacts/tree'], outputs=['artifacts/tree']))
        (self.root / 'artifacts/tree').mkdir()
        (self.root / 'artifacts/tree/precious').write_text('')
        code, _ = self.go()
        self.assertIn('--replace', code)
        self.assertTrue((self.root / 'artifacts/tree/precious').exists())
        self.assertEqual(self.go('--replace')[0], 0)
        self.assertFalse((self.root / 'artifacts/tree/precious').exists())
        (self.root / 'scripts/helper.py').write_text("TEXT = ''\n")
        self.assertEqual(self.go()[0], 0)          # its own result needs no option

    @unittest.skipIf(subprocess.run(['unshare', '--user', '--map-root-user', 'true'], capture_output=True).returncode, 'no user namespaces')
    def test_write_protected_folder(self):
        d = self.root / 'output/rootfs/x'
        d.mkdir(parents=True)
        (d / 'f').write_text('')
        d.chmod(0o555)
        B.remove_result(self.root, 'output/rootfs/x')
        self.assertFalse(d.exists())

    def test_no_removal_through_links(self):
        away = self.root / 'away'
        (away / 'tree').mkdir(parents=True)
        (self.root / 'artifacts/link').symlink_to(away)
        with self.assertRaises(B.Problem):
            B.remove_result(self.root, 'artifacts/link/tree')
        self.assertTrue((away / 'tree').is_dir())
        B.remove_result(self.root, 'artifacts/link')
        self.assertTrue((away / 'tree').is_dir())
        self.assertFalse((self.root / 'artifacts/link').is_symlink())


class Licences(Case):
    def setUp(self):
        super().setUp()
        self.steps(row('n', nvidia=True), row('o'))

    def ask(self, answers, tty=True, args=()):
        it = iter(answers)

        def answer(prompt):
            try:
                return next(it)
            except StopIteration:
                raise EOFError
        real = B.ask_licences
        with mock.patch.object(B, 'ask_licences', lambda root, rec, given: real(root, rec, given, ask=answer, tty=tty)):
            return self.go(*args)

    def test_no(self):
        for answers in (['n'], ['maybe', 'No'], []):          # the last: end of input
            code, out = self.ask(answers)
            self.assertEqual((code, self.ran()), (1, []))
            self.assertIn('https://example.invalid/eula', out)

    def test_enter_is_yes_and_is_remembered(self):
        self.assertEqual(self.ask([''])[0], 0)
        self.assertEqual(self.ran(), ['n', 'o'])
        self.assertEqual(self.ask([], args=['--again', 'n'])[0], 0)
        self.assertEqual(self.ran(), ['n'])

    def test_other_licences_are_asked_again(self):
        self.assertEqual(self.ask(['y'])[0], 0)
        self.ran()
        p = self.root / 'manifests/public-edition/sdk-licences.json'
        p.write_text(p.read_text().replace('CUDA terms', 'New CUDA terms'))
        self.assertEqual(self.ask(['n'], args=['--again', 'n'])[0], 1)

    def test_nobody_there(self):
        code, _ = self.ask([], tty=False)
        self.assertIn('--i-accept-nvidia-licences', code)
        self.assertEqual(self.ran(), [])
        self.assertEqual(self.ask([], tty=False, args=['--i-accept-nvidia-licences'])[0], 0)

    def test_no_question_without_nvidia_files(self):
        self.assertEqual(self.ask([], tty=False, args=['--only', 'o'])[0], 0)


class Stopping(Case):
    def start(self, *args):
        return subprocess.Popen([sys.executable, 'scripts/build-all.py', 'both', *args], cwd=self.root, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, start_new_session=True)

    def until(self, test):
        end = time.time() + 60
        while not test():
            self.assertLess(time.time(), end)
            time.sleep(0.05)

    def alive(self, seconds):
        r = subprocess.run(['pgrep', '-f', '^sleep %s$' % seconds], capture_output=True, text=True)
        return r.stdout.split()

    def stop_with(self, number):
        mark = '%d.%d' % (3000 + number, os.getpid())
        self.steps(row('a', 'daemon=' + mark, component='x', run=[['python3', 'scripts/tool.py', 'a', 'new={out}', 'daemon=' + mark]]),
                   row('b', after=['a']))
        p = self.start('--memory', '1')
        self.until(lambda: (self.root / 'artifacts/daemon').exists())
        self.assertTrue(self.alive(mark))
        second = subprocess.run([sys.executable, 'scripts/build-all.py', 'both'], cwd=self.root, capture_output=True, text=True)
        self.assertIn('Another build-all.py is working', second.stderr)
        p.send_signal(number)
        out = p.communicate(timeout=60)[0]
        self.assertEqual(p.returncode, 130, out)
        self.assertEqual(self.alive(mark), [])          # also the one in a session of its own
        self.assertEqual(self.record('a')['state'], 'stopped')
        self.assertEqual(list((self.root / B.COMPONENTS).glob('*')), [])
        self.steps(row('a'), row('b', after=['a']))
        self.events()
        self.assertEqual(self.go()[0], 0)
        self.assertEqual(self.ran(), ['a', 'b'])

    def test_ctrl_c(self):
        self.stop_with(signal.SIGINT)

    def test_closed_terminal(self):
        self.stop_with(signal.SIGHUP)

    def test_killed(self):
        mark = '3999.%d' % os.getpid()
        self.steps(row('a', component='x', picked=['artifacts/nano-reborn-sdk/x-*/f'], retry_removes_new=['cache/x/*'],
                       run=[['python3', 'scripts/tool.py', 'a', 'write={out}/f', 'write=cache/x/half', 'daemon=' + mark]]))
        p = self.start('--memory', '1')
        self.until(lambda: (self.root / 'artifacts/daemon').exists() and 'pid' in self.record('a'))
        child = self.record('a')['pid']
        p.kill()
        p.communicate()
        self.assertIn('still works as process %d' % child, str(self.go()[0]))
        os.kill(child, signal.SIGKILL)
        for pid in self.alive(mark):
            os.kill(int(pid), signal.SIGKILL)
        self.until(lambda: child not in B.processes())
        time.sleep(1.1)
        self.steps(row('a', component='x', picked=['artifacts/nano-reborn-sdk/x-*/f'], retry_removes_new=['cache/x/*'],
                       run=[['python3', 'scripts/tool.py', 'a', 'write={out}/f']]))
        self.assertTrue((self.root / 'cache/x/half').exists())
        code, out = self.go()
        self.assertFalse((self.root / 'cache/x/half').exists())
        self.assertEqual(code, 0, out)
        self.assertIn('it was interrupted', out)
        self.assertEqual(len(list((self.root / B.COMPONENTS).glob('*'))), 1)          # the half folder is gone


class End(Case):
    def test_flashing_text(self):
        img = self.root / 'output/images/full/nano-reborn-full.img'
        img.parent.mkdir(parents=True)
        img.write_bytes(b'image')
        (img.parent / 'build.json').write_text(json.dumps({'image': {'sha256': 'ab' * 32}}))
        self.steps(row('i', image='full', outputs=['output/images/full/build.json']))
        with mock.patch.object(B, 'check_host', lambda *a: ([], [])):
            code, out = self.go()
        self.assertEqual(code, 0)
        for text in (str(img), 'ab' * 32, 'of=/dev/sdX', 'cmp -n 5 ', 'nano-reborn-sdk install', '--release'):
            self.assertIn(text, out)

    def test_release_is_passed_to_the_image_steps(self):
        self.steps(row('i', image='full'), row('p'))
        seen = []
        with mock.patch.object(B, 'plan', lambda steps, records, again: seen.append({n: s.run for n, s in steps.items()}) or []):
            self.go('--plan')
            self.go('--plan', '--release')
        self.assertNotIn('--release', seen[0]['i'][0])
        self.assertEqual(seen[1]['i'][0], seen[0]['i'][0] + ['--release'])
        self.assertEqual(seen[1]['p'], seen[0]['p'])

    def test_host_problems(self):
        self.steps(row('a'))
        (self.root / 'manifests/host-system.json').write_text(json.dumps(
            {'packages': [{'package': 'no-such-package-1'}], 'check_packages': [{'package': 'no-such-package-2'}]}))
        self.assertIn('sudo apt install no-such-package-1 no-such-package-2', self.go()[0])
        self.assertEqual(self.ran(), [])


class StepList(unittest.TestCase):
    """manifests/build-steps.json itself."""

    def test_sdk_kit_steps_wait_for_the_graphics_bundles_they_read(self):
        """gfx_bundle() stops at import time, so a step has to wait for every bundle that its modules name."""
        folder = ROOT / 'scripts/nano_reborn_sdk'
        text = {p.stem: p.read_text() for p in folder.glob('*.py')}
        code = {name: ast.parse(t) for name, t in text.items()}

        def imports(nodes):
            for n in nodes:
                if isinstance(n, ast.ImportFrom) and n.level == 1:
                    yield from [n.module] if n.module else [a.name for a in n.names]

        kit = (ROOT / 'scripts/nano-reborn-sdk-kit.py').read_text()
        module = dict(re.findall(r"if cmd == '([\w-]+)':\n\s+from nano_reborn_sdk import (\w+)", kit))
        steps = {s['name']: s for s in json.loads((ROOT / 'manifests/build-steps.json').read_text())['steps']}
        checked = 0
        for name, step in steps.items():
            for run in step['run']:
                if 'scripts/nano-reborn-sdk-kit.py' not in run:
                    continue
                first = module[run[run.index('scripts/nano-reborn-sdk-kit.py') + 1]]
                seen, todo = {first}, list(imports(ast.walk(code[first])))
                while todo:
                    m = todo.pop()
                    if m in code and m not in seen:
                        seen.add(m)
                        todo += imports(code[m].body)
                before, todo = set(), list(step.get('after', []))
                while todo:
                    n = todo.pop()
                    if n not in before:
                        before.add(n)
                        todo += steps[n].get('after', [])
                for bundle, maker in (('bundle-h9', 'driver-bundle-r36'), ('bundle-g5', 'driver-bundle-r32')):
                    if any("gfx_bundle('%s')" % bundle in text[m] for m in seen):
                        self.assertIn(maker, before, name)
                        checked += 1
        self.assertGreater(checked, 10)

    @classmethod
    def setUpClass(cls):
        cls.steps, lists = B.load_steps(ROOT / B.STEPS, B.EDITIONS)
        cls.files = B.Files(ROOT, lists['shared_folders'], lists['not_followed'])
        cls.lists = lists

    def test_every_command_exists(self):
        for s in self.steps.values():
            for cmd in s.run:
                named = [a for a in cmd if re.match(r'(scripts|examples|tools)/', a)]
                self.assertTrue(named, s.name)
                for a in named:
                    self.assertTrue((ROOT / a).is_file(), '%s: %s' % (s.name, a))
            for pattern in s.row.get('inputs', []):
                self.assertTrue(list(self.files.match([pattern])), '%s: nothing matches %s' % (s.name, pattern))
            self.assertTrue(self.files.of(s), s.name)
        for f in self.lists['shared_folders'] + self.lists['not_followed']:
            self.assertTrue((ROOT / f).exists(), f)

    def test_every_command_of_build_md_is_a_step(self):
        doc = (ROOT / 'docs/BUILD.md').read_text()
        doc = doc[:doc.index('\n## 7.')]
        have = {a for s in self.steps.values() for cmd in s.run for a in cmd}
        blocks = ''.join(re.findall(r'(?ms)^```sh\n(.*?)^```', doc))
        want = set(re.findall(r'(?:scripts|examples)/[\w./-]+', blocks)) - {'scripts/build-all.py'}
        self.assertGreater(len(want), 30)
        self.assertEqual(sorted(want - have), [])
        kit = set(re.findall(r'(?m)^python3 (?:\$KIT|scripts/nano-reborn-sdk-kit\.py) ([\w-]+)', blocks))
        self.assertEqual(sorted(kit - have), [])

    def test_steps_that_read_the_runtime_layers_wait_for_them(self):
        readers = set()
        for s in self.steps.values():
            if any('.local/runtime-layers' in (ROOT / a).read_text() for cmd in s.run for a in cmd if re.match(r'(scripts|examples)/', a)):
                readers.add(s.name)
        self.assertIn('argus-watchdog', readers)
        for n in readers - {'runtime-layers'}:
            self.assertIn('runtime-layers', self.steps[n].after, n)

    def test_jobs_fit_a_16_gb_computer(self):
        for s in self.steps.values():
            self.assertLessEqual(s.need(s.least), 8 * B.GB, s.name)

    def test_image_waits_for_all_parts(self):
        """The image steps follow, directly or not, every step but the tests."""
        for ed in B.EDITIONS:
            seen, todo = set(), ['image-' + ed]
            while todo:
                n = todo.pop()
                if n not in seen:
                    seen.add(n)
                    todo += self.steps[n].after
            other = B.EDITIONS[ed == 'full']
            left = {n for n, s in self.steps.items() if ed in s.editions and n not in seen} - {'image-' + other}
            self.assertEqual(left, {'torch-extension-test'}, ed)


if __name__ == '__main__':
    unittest.main()
