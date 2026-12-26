"""Checks of kernel/patches/bsp-7.2/0168 (gpu/host1x: the parameter host1x.timeout_dump).

Static patch inspection, plus applying the patch with --fuzz=0 to the unmodified Linux 7.2.8 host1x files (skipped when
the folder UPSTREAM is absent). No device and no kernel build are needed."""
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BSP = ROOT / 'kernel/patches/bsp-7.2'
UPSTREAM = ROOT / 'third_party/sources/upstream/linux-7.2.8'
H = 'drivers/gpu/host1x/'
FILES = [H + f for f in ('debug.c', 'debug.h', 'dev.h', 'hw/cdma_hw.c', 'hw/debug_hw.c', 'hw/debug_hw_1x01.c',
                         'hw/debug_hw_1x06.c')]
NEW_DEBUG_C = ('timeout_dump_waited', 'show_pending_syncpts', 'show_job_headers', 'host1x_debug_dump_timeout')
# Everything the level-1/3 code may call: the display helpers plus infrastructure.
ALLOWED_CALLS = {
    # display
    'show_pending_syncpts', 'show_job_headers', 'host1x_hw_show_channel_regs', 'host1x_hw_show_channel_cdma',
    'show_syncpts', 'host1x_hw_show_mlocks', 'timeout_dump_waited',
    # infrastructure
    'host1x_debug_output', 'pm_runtime_get_if_active', 'pm_runtime_status_suspended', 'pm_runtime_put',
    'mutex_lock', 'mutex_unlock', 'mutex_trylock', 'host1x_channel_get_index', 'READ_ONCE', 'ARRAY_SIZE',
    'host1x_syncpt_nb_pts', 'kref_read', 'strscpy', 'sizeof', 'host1x_syncpt_read_max', 'host1x_syncpt_load',
    'spin_lock_irqsave', 'spin_unlock_irqrestore', 'list_for_each', 'list_for_each_entry', 'dev_name',
}
C_KEYWORDS = {'if', 'for', 'while', 'switch', 'return'}


def patch_path():
    (p,) = BSP.glob('0168-*.patch')
    return p


def function(src, name):
    """Text of the C function `name`, from its signature line to the closing brace at column 0."""
    m = re.search(r'^[a-z][^\n]*\b' + re.escape(name) + r'\((?:[^\n]*\n)*?}\n', src, re.M)
    if not m:
        raise AssertionError('function %s not found' % name)
    return m.group(0)


def body(fn):
    return fn[fn.index('{'):]


def calls(fn):
    code = re.sub(r'"(?:[^"\\]|\\.)*"', '""', body(fn))   # drop string literals ("%u (%s)")
    code = re.sub(r'/\*.*?\*/', '', code, flags=re.S)
    return set(re.findall(r'\b([A-Za-z_][A-Za-z0-9_]*)\s*\(', code)) - C_KEYWORDS


def without_function(src, name):
    return src.replace(function(src, name), '')


class Bsp0168Static(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = patch_path().read_text()

    def test_touches_only_host1x_files(self):
        self.assertEqual(re.findall(r'^\+\+\+ b/(\S+)', self.text, re.M), FILES)

    def test_parameter_default_1_range_0_3_runtime_writable(self):
        self.assertIn('+unsigned int host1x_debug_timeout_dump = 1;', self.text)
        self.assertIn('+	return param_set_uint_minmax(val, kp, 0, 3);', self.text)
        self.assertIn('+module_param_cb(timeout_dump, &host1x_timeout_dump_ops,\n+		&host1x_debug_timeout_dump, 0644);',
                      self.text)

    def test_upstream_warn_line_kept(self):
        # the upstream line is context, not removed: log checks count "cdma_timeout_handler: timeout:"
        self.assertNotRegex(self.text, r'(?m)^-.*HW thresh')
        self.assertIn(' 		 syncpt_val, cdma->timeout.syncpt_val);\n \n+	dev_warn(host1x->dev,', self.text)


@unittest.skipUnless(UPSTREAM.is_dir() and shutil.which('patch'), 'Linux 7.2.8 source tree not present')
class Bsp0168Applied(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        t = Path(cls.tmp.name)
        for f in FILES:
            (t / f).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(UPSTREAM / f, t / f)
        r = subprocess.run(['patch', '--batch', '--fuzz=0', '-d', str(t), '-p1', '-i', str(patch_path())],
                           capture_output=True, text=True)
        cls.rc, cls.out = r.returncode, r.stdout + r.stderr
        cls.src = {f: (t / f).read_text() for f in FILES}
        cls.up = {f: (UPSTREAM / f).read_text() for f in FILES}
        cls.handler = function(cls.src[H + 'hw/cdma_hw.c'], 'cdma_timeout_handler')
        cls.dump = function(cls.src[H + 'debug.c'], 'host1x_debug_dump_timeout')

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_applies_with_fuzz_0(self):
        self.assertEqual(self.rc, 0, self.out)
        self.assertNotIn('offset', self.out)

    # ---- handler order and the level-2 control
    def test_handler_order(self):
        h = self.handler
        entry = h.index('ktime_t entry = ktime_get();')
        marker = h.index('upstream dump follows (BSP 0168)')
        full = h.index('host1x_debug_dump(cdma_to_host1x(cdma));')
        self.assertEqual(h.count('host1x_debug_dump('), 1)
        lock = h.index('mutex_lock(&cdma->lock);')
        stop = h.index('cdma_hw_cmdproc_stop(host1x, ch, true);')
        done = h.index('buffer had completed')
        warn = h.index('HW thresh %d, done %d')
        line = h.index('host1x.timeout_dump=%u (BSP 0168)')
        post = h.index('n_refs = host1x_debug_dump_timeout(host1x, ch, dump, refs,')
        freeze = h.index('host1x_hw_cdma_freeze(host1x, cdma);')
        unlock = h.rindex('mutex_unlock(&cdma->lock);')
        put = h.index('host1x_channel_put(refs[i]);')
        self.assertTrue(entry < marker < full < lock < stop < done < warn < line < post < freeze < unlock < put)
        self.assertIn('if (dump == 1 || dump == 3)\n\t\tn_refs = host1x_debug_dump_timeout', h)
        self.assertIn('if (dump == 2) {', h)
        self.assertEqual(h.count('READ_ONCE(host1x_debug_timeout_dump)'), 1)

    def test_handler_before_mutex_lock_is_upstream_plus_the_level_gate(self):
        new = self.handler[:self.handler.index('\tmutex_lock(&cdma->lock);')]
        old = function(self.up[H + 'hw/cdma_hw.c'], 'cdma_timeout_handler')
        old = old[:old.index('\tmutex_lock(&cdma->lock);')]
        added = ['\tstruct host1x_channel *refs[HOST1X_DEBUG_TIMEOUT_REFS];\n',
                 '\tunsigned int dump, n_refs = 0, i;\n', '\tktime_t entry = ktime_get();\n']
        for a in added:
            self.assertEqual(new.count(a), 1, a)
            new = new.replace(a, '', 1)
        new = re.sub(r'\t/\*\n\t \* BSP 0168:.*?\*/\n', '', new, flags=re.S)
        gate = re.search(r'\tdump = READ_ONCE\(host1x_debug_timeout_dump\);\n\tif \(dump == 2\) \{\n'
                         r'\t\tdev_warn\(.*?\);\n(\t\thost1x_debug_dump\(cdma_to_host1x\(cdma\)\);\n)\t\}\n', new, re.S)
        self.assertIsNotNone(gate)
        new = new[:gate.start()] + '\thost1x_debug_dump(cdma_to_host1x(cdma));\n' + new[gate.end():]
        self.assertEqual(new, old)

    def test_arm_lines(self):
        self.assertIn('"timeout: channel %u (%s), syncpt %u value %u threshold %u, armed %lld ms before the timeout work '
                      'ran, host1x.timeout_dump=%u (BSP 0168)\\n"', self.handler)
        self.assertIn('ktime_ms_delta(entry, cdma->timeout.start_ktime), dump);', self.handler)
        self.assertIn('"timeout work: channel %u (%s), host1x.timeout_dump=2, upstream dump follows (BSP 0168)\\n"',
                      self.handler)

    # ---- references and locks
    def test_no_put_under_debug_lock_or_handler_cdma_lock(self):
        d = self.dump
        self.assertNotIn('host1x_channel_put', d)
        for fn in NEW_DEBUG_C:
            region = function(self.src[H + 'debug.c'], fn)
            if 'mutex_lock(&debug_lock)' in region:
                inner = region[region.index('mutex_lock(&debug_lock)'):region.index('mutex_unlock(&debug_lock)')]
                self.assertNotIn('host1x_channel_put', inner)
        h = self.handler
        locked = h[h.index('mutex_lock(&cdma->lock);'):h.rindex('mutex_unlock(&cdma->lock);')]
        self.assertNotIn('host1x_channel_put', locked)
        self.assertEqual(h.count('host1x_channel_put('), 1)

    def test_locked_channel_never_referenced(self):
        d = self.dump
        self.assertIn('if (i == locked->id) {\n\t\t\tch = locked;', d)
        self.assertEqual(d.count('host1x_channel_get_index('), 1)
        get = d.index('ch = host1x_channel_get_index(host1x, i);')
        self.assertLess(d.index('if (i == locked->id) {'), get)
        self.assertIn('refs[n_refs++] = ch;', d)
        self.assertIn('return n_refs;', d)

    # ---- mapped check first
    def test_mapped_checked_before_registers_name_or_trylock(self):
        d = self.dump
        stash = d.index('refs[n_refs++] = ch;')
        mapped = d.index('if (!READ_ONCE(ch->cdma.push_buffer.mapped))\n\t\t\t\tcontinue;')
        self.assertTrue(stash < mapped < d.index('host1x_hw_show_channel_regs(') < d.index('mutex_trylock(')
                        < d.index('dev_name('))
        for f in ('hw/debug_hw_1x01.c', 'hw/debug_hw_1x06.c'):
            r = function(self.src[H + f], 'host1x_debug_show_channel_regs')
            m = r.index('if (!READ_ONCE(ch->cdma.push_buffer.mapped))')
            self.assertLess(m, r.index('host1x_ch_readl('))
            self.assertLess(m, r.index('dev_name('))

    # ---- syncpoint name under syncpt_mutex
    def test_syncpt_name_copied_under_syncpt_mutex(self):
        s = function(self.src[H + 'debug.c'], 'show_pending_syncpts')
        lock = s.index('mutex_lock(&m->syncpt_mutex);')
        copy = s.index('strscpy(name, sp->name ? sp->name : "", sizeof(name));')
        unlock = s.index('mutex_unlock(&m->syncpt_mutex);\n\n')
        self.assertTrue(lock < s.index('kref_read(&sp->ref)') < copy < unlock)
        self.assertNotIn('sp->name, ', s[unlock:])

    def test_syncpt_mutex_sections_take_no_other_lock(self):
        sy = (UPSTREAM / H / 'syncpt.c').read_text()
        for fn in ('host1x_syncpt_alloc', 'syncpt_release'):
            f = function(sy, fn)
            self.assertNotRegex(f, r'cdma|debug_lock|mutex_lock\(&(?!host->syncpt_mutex)')

    # ---- waited syncpoints, command processor status, power state
    def test_cbread_waited_syncpoint_included(self):
        r = function(self.src[H + 'hw/debug_hw_1x01.c'], 'host1x_debug_show_channel_regs')
        self.assertIn('offset == HOST1X_UCLASS_WAIT_SYNCPT ||\n\t     offset == HOST1X_UCLASS_WAIT_SYNCPT_BASE))\n\t\twait = cbread >> 24;', r)
        self.assertIn('offset == JNR_HOST1X_UCLASS_WAIT_SYNCPT_32)\n\t\twait = cbread & 0x3ff;', r)
        self.assertIn('#define JNR_HOST1X_UCLASS_WAIT_SYNCPT_32	0x50', self.src[H + 'hw/debug_hw_1x01.c'])
        d = self.dump
        self.assertIn('waited[n_waited++] = wait;', d)
        self.assertIn('show_pending_syncpts(host1x, &o, locked->cdma.timeout.syncpt,\n\t\t\t\t     waited, n_waited);', d)
        s = function(self.src[H + 'debug.c'], 'show_pending_syncpts')
        self.assertIn('if (min == max && !waiters && !chan_wait && sp != timed_out)', s)

    def test_cmdproc_stat_and_extra_syncpts(self):
        r = function(self.src[H + 'hw/debug_hw_1x01.c'], 'host1x_debug_show_channel_regs')
        self.assertIn('cmdstat = host1x_sync_readl(host, JNR_HOST1X_SYNC_CMDPROC_STAT);', r)
        self.assertIn('(cmdstat & BIT(ch->id)) ? " bad opcode" : ""', r)
        self.assertIn('#define JNR_HOST1X_SYNC_CMDPROC_STAT	0xa8', self.src[H + 'hw/debug_hw_1x01.c'])
        j = function(self.src[H + 'debug.c'], 'show_job_headers')
        self.assertIn('job->extra_syncpts[k].syncpt->id', j)
        self.assertIn('job->extra_syncpts[k].end', j)

    def test_pm_skip_covers_disabled_and_suspended(self):
        self.assertIn('if (pm == 0 || (pm < 0 && pm_runtime_status_suspended(host1x->dev))) {', self.dump)
        self.assertIn('if (pm > 0)\n\t\tpm_runtime_put(host1x->dev);', self.dump)

    # ---- no peek, call allowlist, byte equality with upstream
    def test_level_1_and_3_never_peek_a_fifo(self):
        bodies = [function(self.src[H + 'debug.c'], n) for n in NEW_DEBUG_C]
        bodies += [function(self.src[H + f], 'host1x_debug_show_channel_regs')
                   for f in ('hw/debug_hw_1x01.c', 'hw/debug_hw_1x06.c')]
        for b in bodies:
            self.assertNotRegex(b, r'CFPEEK|PEEK_|show_channel_fifo|show_fifo|\bshow_channel\(|\bshow_all\(|'
                                   r'host1x_debug_dump\(|host1x_hw_show_channel_fifo')

    def test_level_1_and_3_call_allowlist(self):
        for n in NEW_DEBUG_C:
            extra = calls(function(self.src[H + 'debug.c'], n)) - ALLOWED_CALLS
            self.assertEqual(extra, set(), n)

    def test_level_2_call_tree_byte_equal_to_upstream(self):
        d, u = self.src[H + 'debug.c'], self.up[H + 'debug.c']
        for n in ('show_channel', 'show_syncpts', 'show_all', 'host1x_debug_dump', 'host1x_debug_output',
                  'host1x_debug_cont'):
            self.assertEqual(function(d, n), function(u, n), n)
        # debug_hw.c: only the ops table line is added
        self.assertEqual(self.src[H + 'hw/debug_hw.c'].replace('\t.show_channel_regs = host1x_debug_show_channel_regs,\n', ''),
                         self.up[H + 'hw/debug_hw.c'])
        # debug_hw_1x01.c: only the new function and its two defines (with their comment) are added
        f = without_function(self.src[H + 'hw/debug_hw_1x01.c'], 'host1x_debug_show_channel_regs')
        f = re.sub(r'/\*\n \* BSP 0168: register offsets.*?#define JNR_HOST1X_UCLASS_WAIT_SYNCPT_32\t0x50\n\n', '', f,
                   flags=re.S)
        f = re.sub(r'/\*\n \* BSP 0168: the channel registers.*?\*/\n', '', f, flags=re.S)
        self.assertEqual(f.replace('\n\n\n', '\n\n'), self.up[H + 'hw/debug_hw_1x01.c'])
        g = without_function(self.src[H + 'hw/debug_hw_1x06.c'], 'host1x_debug_show_channel_regs')
        g = re.sub(r'/\*\n \* BSP 0168: register-only.*?\*/\n', '', g, flags=re.S)
        self.assertEqual(g.replace('\n\n\n', '\n\n'), self.up[H + 'hw/debug_hw_1x06.c'])
        h = self.src[H + 'hw/debug_hw.c']
        for n in ('show_channel_command', 'show_gather', 'show_channel_gathers'):
            self.assertEqual(function(h, n), function(self.up[H + 'hw/debug_hw.c'], n), n)

    def test_other_channel_locks_only_tried(self):
        d = self.dump
        self.assertIn('mutex_trylock(&ch->cdma.lock)', d)
        self.assertNotIn('mutex_lock(&ch->cdma.lock)', d)
        self.assertIn('if (ch == locked) {\n\t\t\thost1x_hw_show_channel_cdma(host1x, ch, &o);', d)

    def test_op_registered_and_null_safe(self):
        self.assertIn('.show_channel_regs = host1x_debug_show_channel_regs,', self.src[H + 'hw/debug_hw.c'])
        self.assertIn('if (!host->debug_op->show_channel_regs)\n\t\treturn -1;', self.src[H + 'dev.h'])


if __name__ == '__main__':
    unittest.main()
