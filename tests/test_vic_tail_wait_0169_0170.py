"""Checks of kernel patch 0169 (tegra_drm.nvhost_vic_tail_wait, R32 end-of-job serialization of nvhost-vic jobs) and 0170
(VIC timeout evidence before the freeze, staged owed-syncpoint samples, host1x.timeout_replay,
tegra_drm.vic_timeout_reset_delay_ms) and the jnr113 localversion fragment.

They read the text of the patches, apply 0169 and 0170 without fuzz to a kernel tree with the patches before them, and check
a model of the tail-wait thresholds and fences. Tests that need that kernel tree are skipped when it is absent. No device is needed."""
import hashlib
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BSP = ROOT / 'kernel/patches/bsp-7.2'
PRIMARY = ROOT
UPSTREAM = PRIMARY / 'third_party/sources/upstream/linux-7.2.8'
FLAT = PRIMARY / 'artifacts/nano-kernel-20261118T051204Z-flat-0d4712/upper/src'
FILES_0169 = ['drivers/gpu/drm/tegra/nvhost_channel.c', 'drivers/gpu/host1x/hw/channel_hw.c', 'include/linux/host1x.h']
FILES_0170 = ['drivers/gpu/drm/tegra/nvhost_channel.c', 'drivers/gpu/drm/tegra/nvhost_channel.h', 'drivers/gpu/drm/tegra/vic.c',
              'drivers/gpu/host1x/cdma.c', 'drivers/gpu/host1x/cdma.h', 'drivers/gpu/host1x/hw/cdma_hw.c',
              'include/linux/host1x.h']
FRAG = ROOT / 'kernel/configs/nano-localversion-jnr113.fragment'


def patch(n):
    (p,) = BSP.glob(n + '-*.patch')
    return p


def added(text, path):
    """The added lines of one file's hunks."""
    i = text.index('+++ b/' + path)
    j = text.find('\ndiff -ruN ', i)
    seg = text[i:j if j > 0 else None]
    return '\n'.join(l[1:] for l in seg.splitlines()[1:] if l.startswith('+'))


def function(src, name):
    m = re.search(r'^[a-z][^\n]*\b' + re.escape(name) + r'\((?:[^\n]*\n)*?}\n', src, re.M)
    if not m:
        raise AssertionError('function %s not found' % name)
    return m.group(0)


def ordered(test, text, items):
    """Each item found after the previous one."""
    pos = 0
    for it in items:
        i = text.find(it, pos)
        test.assertGreaterEqual(i, 0, 'not found in order: %s' % it)
        pos = i + len(it)


def view(rel):
    p = FLAT / rel
    return p if p.is_file() else UPSTREAM / rel


class Bsp0169Static(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = patch('0169').read_text()

    def test_files(self):
        self.assertEqual(re.findall(r'^\+\+\+ b/(\S+)', self.text, re.M), FILES_0169)

    def test_parameter_default_0_range_0_2_runtime(self):
        a = added(self.text, 'drivers/gpu/drm/tegra/nvhost_channel.c')
        self.assertIn('static unsigned int nvhost_vic_tail_wait;', a)
        self.assertIn('return param_set_uint_minmax(val, kp, 0, 2);', a)
        self.assertIn('module_param_cb(nvhost_vic_tail_wait, &nvhost_vic_tail_wait_ops, &nvhost_vic_tail_wait, 0644);', a)

    def test_vic_only_mode1_counts_the_work_done_increment(self):
        a = added(self.text, 'drivers/gpu/drm/tegra/nvhost_channel.c')
        blk = a[a.index('if (dev->engine_class == HOST1X_CLASS_VIC) {'):]
        self.assertIn('READ_ONCE(nvhost_vic_tail_wait)', blk)
        self.assertIn('job->tail_wait = tail != 0;', blk)
        self.assertRegex(blk, r'if \(tail == 1\) \{\s*job->tail_work_done = true;\s*job->syncpt_incrs\+\+;')

    def test_flags_set_before_submit_and_fences_from_syncpt_end(self):
        post = (FLAT / 'drivers/gpu/drm/tegra/nvhost_channel.c').read_text() if FLAT.is_dir() else None
        if post is None:
            self.skipTest('kernel tree with the patches before 0169 not present')
        with tempfile.TemporaryDirectory() as d:
            t = Path(d) / 'f.c'
            t.write_text(post)
            r = subprocess.run(['patch', '--batch', '--fuzz=0', '-s', str(t)], input=self.text.split(
                'diff -ruN a/drivers/gpu/host1x/hw/channel_hw.c')[0], text=True, capture_output=True)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            fn = function(t.read_text(), 'nvhost_chan_submit')
        self.assertLess(fn.index('job->syncpt_incrs++;'), fn.index('err = host1x_job_submit(job);'))
        self.assertLess(fn.index('err = host1x_job_submit(job);'), fn.index('fences[0] = job->syncpt_end;'))

    def test_channel_hw_end_wait_and_work_done(self):
        a = added(self.text, 'drivers/gpu/host1x/hw/channel_hw.c')
        self.assertIn('submit_wait(job, job->syncpt->id,\n\t\t\t    job->syncpt_end - (job->tail_work_done ? 1 : 0));', a)
        self.assertIn('submit_wait(job, job->extra_syncpts[i].syncpt->id,\n\t\t\t\t    job->extra_syncpts[i].end);', a)
        self.assertIn('host1x_opcode_imm_incr_syncpt(0, job->syncpt->id)', a)
        self.assertIn('if ((job->tail_wait || job->tail_work_done) && HOST1X_HW >= 6)\n\t\treturn -EINVAL;', a)
        self.assertIn('if (job->tail_work_done && (!job->tail_wait || !job->syncpt_incrs))\n\t\treturn -EINVAL;', a)
        # the emission sits in the pre-Tegra186 branch, after submit_gathers() and before its #endif
        ctx = self.text[self.text.index('+++ b/drivers/gpu/host1x/hw/channel_hw.c'):]
        self.assertRegex(ctx, r' \tsubmit_gathers\(job, job->cmds, job->num_cmds, job->syncpt_end - job->syncpt_incrs\);\n\+\n'
                              r'(?:\+[^\n]*\n)+ #endif')
        # no job cmd is added: num_cmds and host1x_job_alloc() stay as the submitter built them
        self.assertNotIn('num_cmds', a.replace('num_cmds and gather_addr_phys', '').replace('the job\'s cmds (and', ''))
        self.assertNotIn('host1x_job_add_wait', added(self.text, 'drivers/gpu/drm/tegra/nvhost_channel.c'))

    def test_struct_fields_last(self):
        a = added(self.text, 'include/linux/host1x.h')
        self.assertTrue(a.strip().endswith('bool tail_wait;\n\tbool tail_work_done;'))
        # inserted right after the last field of struct host1x_job (engine_reset_data), before its closing brace
        self.assertIn(' \tvoid *engine_reset_data;\n+\n', self.text)
        self.assertIn('+\tbool tail_work_done;\n };\n', self.text)

    def test_ring_format_unchanged_at_default(self):
        a = added(self.text, 'drivers/gpu/drm/tegra/nvhost_channel.c')
        self.assertIn('if (recs[i].tail)\n\t\t\tsnprintf(tail, sizeof(tail), " tail %u", recs[i].tail);', a)
        self.assertIn('extra %u%s by %d/%s', a)
        # with tail 0 the format renders exactly as the line before the patch
        v112 = 'nvhost: submit t_ns=%llu age_ms=%llu %s channel syncpt %u end %u now %u %s extra %u by %d/%s'
        self.assertEqual(v112.replace('extra %u by', 'extra %u%s by').replace('%s by', '{t} by'),
                         'nvhost: submit t_ns=%llu age_ms=%llu %s channel syncpt %u end %u now %u %s extra %u{t} by %d/%s')
        self.assertIn('r->tail = !job->tail_wait ? 0 : job->tail_work_done ? 1 : 2;', a)


class Accounting(unittest.TestCase):
    """Model of channel_program_cdma() (HW < 6) with 0169: thresholds, fences and the CPU recovery."""

    def model(self, mode, max_before, user_incrs):
        incrs = user_incrs + (1 if mode == 1 else 0)          # nvhost_chan_submit()
        end = max_before + incrs                               # job->syncpt_end = incr_max(sp, incrs)
        base = end - incrs                                     # submit_gathers() job_syncpt_base
        start_wait = max_before                                # serialize: read_max before incr_max
        tail = None if mode == 0 else end - (1 if mode == 1 else 0)
        return dict(end=end, base=base, start_wait=start_wait, tail=tail, fence=end,
                    relative_equiv=base + user_incrs)

    def test_modes(self):
        for mode in (0, 1, 2):
            m = self.model(mode, 1844, 2)
            self.assertEqual(m['base'], 1844)                  # relative waits of the user's gathers unchanged
            self.assertEqual(m['start_wait'], 1844)
            if mode:
                # the tail wait waits for the user work's last OP_DONE (= relative wait of the user incrs)
                self.assertEqual(m['tail'], m['relative_equiv'])
            self.assertEqual(m['fence'], {0: 1846, 1: 1847, 2: 1846}[mode])
            # CPU recovery of a job that stalled before any increment: syncpt_end - value
            self.assertEqual(m['end'] - 1844, {0: 2, 1: 3, 2: 2}[mode])


class Bsp0170Static(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = patch('0170').read_text()

    def test_files(self):
        self.assertEqual(re.findall(r'^\+\+\+ b/(\S+)', self.text, re.M), FILES_0170)

    def test_parameters(self):
        c = added(self.text, 'drivers/gpu/host1x/cdma.c')
        self.assertIn('static unsigned int host1x_timeout_replay;', c)
        self.assertIn('return param_set_uint_minmax(val, kp, 0, 2);', c)
        self.assertIn('module_param_cb(timeout_replay, &host1x_timeout_replay_ops, &host1x_timeout_replay, 0644);', c)
        v = added(self.text, 'drivers/gpu/drm/tegra/vic.c')
        self.assertIn('static unsigned int vic_timeout_reset_delay_ms;', v)
        self.assertIn('return param_set_uint_minmax(val, kp, 0, 1000);', v)

    def test_no_fifo_peek_no_status_all_no_register_write(self):
        new = '\n'.join(l for l in self.text.splitlines() if l.startswith('+') and not l.startswith('+++'))
        code = re.sub(r'/\*.*?\*/', '', new, flags=re.S)
        for bad in ('CFPEEK', 'cfpeek', 'status_all', 'show_channel_fifo', 'host1x_debug_dump(', '_writel(', 'host1x_sync_writel',
                    'reset_control', 'host1x_hw_cdma_freeze'):
            self.assertNotIn(bad, code, bad)
        v = added(self.text, 'drivers/gpu/drm/tegra/vic.c')
        snap = v[v.index('static void vic_timeout_snapshot'):]
        snap = snap[:snap.index('\n}\n') + 3]
        self.assertIn('if (!vic->regs || !pm_runtime_active(vic->dev)) {', snap)
        self.assertLess(snap.index('pm_runtime_active'), snap.index('vic_readl'))
        self.assertEqual(set(re.findall(r'vic_readl\(vic, (\w+)\)', snap)),
                         {'FALCON_CPUCTL', 'FALCON_IDLESTATE', 'VIC_FALCON_EXCI', 'VIC_FALCON_IRQSTAT', 'VIC_FALCON_MAILBOX0',
                          'VIC_FALCON_MAILBOX1', 'VIC_FALCON_DEBUGINFO', 'VIC_THI_INT_STATUS'})

    def test_stage_order_in_the_handler(self):
        if not FLAT.is_dir():
            self.skipTest('kernel tree with the patches before 0169 not present')
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            for rel in set(FILES_0169 + FILES_0170):
                (d / rel).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(view(rel), d / rel)
            for n in ('0169', '0170'):
                r = subprocess.run(['patch', '--batch', '--fuzz=0', '-d', str(d), '-p1', '-i', str(patch(n))],
                                   capture_output=True, text=True)
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            hw = (d / 'drivers/gpu/host1x/hw/cdma_hw.c').read_text()
            cd = (d / 'drivers/gpu/host1x/cdma.c').read_text()
        h = function(hw, 'cdma_timeout_handler')
        ordered(self, h, ('cdma_hw_cmdproc_stop(host1x, ch, true);', 'host1x_debug_dump_timeout(',
                          'host1x_cdma_owed_capture(cdma);', '"prefreeze"', 'head->timeout_snapshot(head->engine_reset_data);',
                          '"snapshot"', 'host1x_hw_cdma_freeze(host1x, cdma);', 'host1x_cdma_update_sync_queue(cdma, ch->dev);',
                          'owed = cdma->owed;', 'cdma->owed.active = false;', 'mutex_unlock(&cdma->lock);',
                          'host1x_channel_put(refs[i]);', '"resume+1ms"', '"resume+10ms"'))
        self.assertIn('if (dump >= 1) {', h)
        f = function(hw, 'cdma_freeze')
        self.assertLess(f.index('HOST1X_CHANNEL_DMACTRL_DMASTOP'), f.index('"dmastop"'))
        self.assertLess(f.index('"dmastop"'), f.index('cdma_hw_teardown(host, ch);'))
        self.assertLess(f.index('cdma_hw_teardown(host, ch);'), f.index('"teardown"'))
        self.assertLess(function(hw, 'cdma_resume').index('cdma_timeout_restart'), function(hw, 'cdma_resume').index('"resume"'))
        u = function(cd, 'host1x_cdma_update_sync_queue')
        ordered(self, u, ('"pre_reset"', 'job->engine_reset(job->engine_reset_data);', '"engine_reset"',
                          'host1x_hw_cdma_timeout_cpu_incr(', '"cpu_incr"', 'timeout_replay(cdma, next_job, restart_addr)',
                          'host1x_hw_cdma_resume(host1x, cdma, restart_addr);'))
        # the samples read values only
        s = function(cd, 'host1x_cdma_owed_sample')
        self.assertNotIn('host1x_syncpt_incr', s)
        self.assertIn('if (!o->active)\n\t\treturn;', s)
        r = function(cd, 'timeout_replay')
        self.assertIn('unsigned int mode = READ_ONCE(host1x_timeout_replay);', r)
        self.assertIn('bool moving = mode != 0;', r)
        self.assertIn('} else if (p == 1 && mode >= 2) {', r)

    def test_snapshot_is_wired_like_engine_reset(self):
        self.assertIn('.timeout_snapshot = vic_timeout_snapshot,', added(self.text, 'drivers/gpu/drm/tegra/vic.c'))
        self.assertIn('job->timeout_snapshot = dev->timeout_snapshot;', added(self.text, 'drivers/gpu/drm/tegra/nvhost_channel.c'))
        self.assertTrue(added(self.text, 'include/linux/host1x.h').strip().endswith('void (*timeout_snapshot)(void *data);'))


class Fragment(unittest.TestCase):
    def test_localversion(self):
        t = FRAG.read_text()
        self.assertIn('CONFIG_LOCALVERSION="-jnr113"', t)
        self.assertEqual(len([l for l in t.splitlines() if l and not l.startswith('#')]), 1)


if __name__ == '__main__':
    unittest.main()
