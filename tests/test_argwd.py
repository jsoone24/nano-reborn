"""Checks of the Argus camera watchdog (examples/argwd), run on the build computer: the decisions of jnr-argus-watchdog, the
jnr-argus-sigint preload (built natively here; the package carries the arm64 build of the same source), jnr-argus-run and the
two packages (contents, maintainer scripts, reproducible build)."""
import importlib.machinery
import importlib.util
import io
import json
import os
import re
import shutil
import signal
import subprocess
import tempfile
import time
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _private_inputs import requires  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
A = os.path.join(ROOT, 'examples', 'argwd')
S = os.path.join(A, 'src')
RUNNER = os.path.join(ROOT, 'examples', 'nano_reborn_sdk', 'tools', 'jnr-argus-run')

loader = importlib.machinery.SourceFileLoader('jnr_argus_watchdog', os.path.join(S, 'jnr-argus-watchdog'))
spec = importlib.util.spec_from_loader('jnr_argus_watchdog', loader)
wdm = importlib.util.module_from_spec(spec)
loader.exec_module(wdm)

STATUS = '''---- syncpts ----
id 3 (3-54340000.vic) min 0 max 0 (0 waiters)
id 7 (7-54080000.vi) min 5 max 5 (0 waiters)
id 15 (15-nvhost-vic) min 417 max 417 (0 waiters)
id 20 (20-nvhost-isp.1) min 355 max 355 (0 waiters)
id 22 (22-nvhost-isp.1) min 1109 max 1109 (0 waiters)
id 31 (31-nvhost-vi) min 355 max 355 (0 waiters)
id 36 (36-nvhost-vic) min 846 max 846 (0 waiters)
id 11 (11-gm20b_511) min 10 max 10 (0 waiters)
'''


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def mk(progress_seq=None, inv='cur', **kw):
    d = tempfile.mkdtemp()
    cfg = wdm.Config()
    cfg.state = os.path.join(d, 'state.json')
    for k, v in kw.items():
        setattr(cfg, k, v)
    clk = Clock()
    vals = {'v': {31: 100, 34: 100}}
    restarts = []
    w = wdm.Watchdog(cfg, clock=clk, progress=lambda: None if vals['v'] is None else dict(vals['v']),
                     restart=lambda: restarts.append(clk.t) or 0, invocation=lambda: inv, out=io.StringIO())
    return w, clk, vals, restarts


CRIT = {'MESSAGE': 'SCF: Error Timeout: Sending critical error event (in src/api/Session.cpp, function sendErrorEvent(), line 998)',
        '_SYSTEMD_INVOCATION_ID': 'cur'}
WFI = {'MESSAGE': 'SCF: Error Timeout: waitForIdle() timed out (in src/api/Session.cpp, function waitForIdleLocked(), line 928)',
       '_SYSTEMD_INVOCATION_ID': 'cur'}
WFIP = {'MESSAGE': '(Argus) Error Timeout:  (propagating from src/api/CaptureSessionImpl.cpp, function waitForIdle(), line 631)',
        '_SYSTEMD_INVOCATION_ID': 'cur'}
SOCKL = {'MESSAGE': '(Argus) Error InvalidState: Invalid socket (in src/rpc/socket/common/SocketUtils.cpp, function writeSocket(), line 45)',
         '_SYSTEMD_INVOCATION_ID': 'cur'}
PIPE = {'MESSAGE': '(Argus) Error FileOperationFailed: Socket write failed: Broken pipe (in src/rpc/socket/common/SocketUtils.cpp)',
        '_SYSTEMD_INVOCATION_ID': 'cur'}
TOL = {'MESSAGE': 'SCF: Error Timeout: NvRmSyncWait failed (in src/api/Buffer.cpp, function cpuWaitFences(), line 621)',
       '_SYSTEMD_INVOCATION_ID': 'cur'}
CONN = {'MESSAGE': '=== ld-linux-aarch64.so.1[220970]: Connection established (FFFF10000000)', '_SYSTEMD_INVOCATION_ID': 'cur'}
CSF = {'MESSAGE': '(Argus) Error InvalidState: CaptureProvider destroyed (in src/api/CameraProviderImpl.cpp, function createCaptureSessionInternal(), line 247)',
       '_SYSTEMD_INVOCATION_ID': 'cur'}
CLIENTF = {'MESSAGE': 'sensor=0 Cannot create camera provider', 'SYSLOG_IDENTIFIER': 'jnr-argus-client'}
PHS = {'MESSAGE': '=== ld-linux-aarch64.so.1[3416]: CameraProvider initialized (0xffff10001000)SCF: Error BadValue: NvPHSSendThroughputHints (in src/common/CameraPowerHint.cpp',
       '_SYSTEMD_INVOCATION_ID': 'cur'}


def run_for(w, clk, vals, secs, grow=False):
    for _ in range(int(secs)):
        clk.t += 1
        ids = list(vals['v']) if grow is True else (grow or [])
        for i in ids:
            if i in vals['v']:
                vals['v'][i] += 30
        w.tick()


class JournalInput(unittest.TestCase):
    """Any user can write the client identifier, a long message (journalctl prints null) and a field twice (a list)."""
    def test_odd_messages_do_not_end_the_watchdog(self):
        w = mk()[0]
        for msg in (None, ['a', 'b'], [None], [300], [104, 105]):
            for ident in ('jnr-argus-client', 'nvargus-daemon'):
                w.on_line({'MESSAGE': msg, 'SYSLOG_IDENTIFIER': ident})
        self.assertEqual(wdm.message({'MESSAGE': [104, 105]}), 'hi')

    def test_a_client_line_with_two_identifiers_is_no_daemon_line(self):
        w = mk()[0]
        w.on_line({'MESSAGE': CRIT['MESSAGE'], 'SYSLOG_IDENTIFIER': ['jnr-argus-client', 'x']})
        self.assertIsNone(w.armed)


class PurgeScript(unittest.TestCase):
    def test_purge_removes_every_record(self):
        text = open(os.path.join(A, 'build-debs.sh')).read()
        script = text.split('cat > "$R/DEBIAN/postrm" <<\'C\'\n', 1)[1].split('\nC\n', 1)[0]
        with tempfile.TemporaryDirectory() as d:
            for n in ('pending', 'reports', 'crash'):
                os.makedirs(os.path.join(d, n))
            script = script.replace('/var/lib/jnr-argus-watchdog', d).replace('/run/systemd/system', '/nonexistent')
            subprocess.run(['sh', '-c', script, 'postrm', 'remove'], check=True)
            self.assertEqual(len(os.listdir(d)), 3)
            subprocess.run(['sh', '-c', script, 'postrm', 'purge'], check=True)
            self.assertEqual(os.listdir(d), [])


class Detector(unittest.TestCase):
    def test_status_parse_vi_only(self):
        p = os.path.join(tempfile.mkdtemp(), 'status')
        open(p, 'w').write(STATUS)
        self.assertEqual(wdm.vi_progress(p), {7: 5, 31: 355})
        self.assertIsNone(wdm.vi_progress(p + '.absent'))
        self.assertEqual(wdm.VERSION, '1.0.18')

    def test_wedge_restarts_once(self):
        w, clk, vals, rs = mk()
        w.on_line(CRIT)
        run_for(w, clk, vals, 7)
        self.assertEqual(rs, [])
        run_for(w, clk, vals, 1)
        self.assertEqual(len(rs), 1)
        self.assertIn('STEP name=ARGWD.restart result=RECORD reason=kind_critical_error_no_camera_progress_8s_restart_rc_0_n_1_in_600s', w.decisions[-1])
        run_for(w, clk, vals, 60)
        self.assertEqual(len(rs), 1)
        st = json.load(open(w.cfg.state))
        self.assertEqual(len(st['restarts_monotonic']), 1)
        self.assertEqual(st['version'], '1.0.18')

    def test_both_sensors_progress_disarms_after_confirm(self):
        w, clk, vals, rs = mk()
        w.on_line(CRIT)
        run_for(w, clk, vals, 31, grow=True)
        self.assertFalse(any('disarm' in d for d in w.decisions))
        run_for(w, clk, vals, 2, grow=True)
        self.assertEqual(rs, [])
        self.assertTrue(any('ARGWD.disarm result=RECORD reason=kind_critical_error_per_sensor_progress_2_streams_' in d for d in w.decisions))

    def test_drain_then_stall_restarts(self):
        # syncpoints advanced for about 4 to 6 s after the critical error, then stopped (seen on a Nano)
        w, clk, vals, rs = mk()
        w.on_line(CRIT)
        run_for(w, clk, vals, 5, grow=True)
        run_for(w, clk, vals, 7)
        self.assertEqual(rs, [])
        run_for(w, clk, vals, 1)
        self.assertEqual(len(rs), 1)
        self.assertFalse(any('disarm' in d for d in w.decisions))

    def test_v1143_soak2_sessions_end_after_settle(self):
        # one session ends 10 s after the critical error, the other 4 s later: no disarm, and the daemon is restarted
        w, clk, vals, rs = mk()
        w.on_line(CRIT)
        run_for(w, clk, vals, 10, grow=True)
        del vals['v'][31]                       # sensor 0 session closed (syncpoint freed)
        run_for(w, clk, vals, 4, grow=True)
        del vals['v'][34]                       # sensor 1 EOS
        run_for(w, clk, vals, 7)
        self.assertEqual(rs, [])
        run_for(w, clk, vals, 1)
        self.assertEqual(len(rs), 1)
        self.assertFalse(any('disarm' in d for d in w.decisions))

    def test_v1144_soak1_stuck_stream_kept_allocated(self):
        # both streams ran; at the critical error sensor 1 kept its session (syncpoint 34 allocated) but got no frames,
        # sensor 0's client ended (31 freed) and reopened (new 50). The advance of 50 alone must not disarm.
        w, clk, vals, rs = mk()
        run_for(w, clk, vals, 20, grow=True)          # background: 31 and 34 live before the trigger
        w.on_line(CRIT)
        self.assertIn('live_before_2', w.decisions[-1])
        del vals['v'][31]
        vals['v'][50] = 1
        run_for(w, clk, vals, 89, grow=[50])
        self.assertFalse(any('disarm' in d for d in w.decisions))
        self.assertEqual(rs, [])
        run_for(w, clk, vals, 1, grow=[50])
        self.assertEqual(len(rs), 1)
        self.assertIn('partial_stall_1_of_2_streams', w.decisions[-1])

    def test_both_live_before_and_after_disarms(self):
        w, clk, vals, rs = mk()
        run_for(w, clk, vals, 20, grow=True)
        w.on_line(CRIT)
        run_for(w, clk, vals, 33, grow=True)
        self.assertEqual(rs, [])
        self.assertTrue(any('per_sensor_progress_2_streams' in d for d in w.decisions))

    def test_partial_stall_restarts_at_arm_max(self):
        w, clk, vals, rs = mk()
        w.on_line(CRIT)
        run_for(w, clk, vals, 3, grow=True)
        run_for(w, clk, vals, 86, grow=[34])    # sensor 0 stopped but still allocated, sensor 1 runs
        self.assertEqual(rs, [])
        run_for(w, clk, vals, 1, grow=[34])
        self.assertEqual(len(rs), 1)
        self.assertIn('partial_stall_1_of_2_streams', w.decisions[-1])
        self.assertFalse(any('disarm' in d for d in w.decisions))

    def test_new_session_after_trigger_disarms(self):
        # abnormal client death -> critical error; a new session 4 s later got frames
        w, clk, vals, rs = mk()
        w.on_line(CRIT)
        vals['v'] = {}
        run_for(w, clk, vals, 4)
        vals['v'] = {40: 7}
        run_for(w, clk, vals, 40, grow=True)
        run_for(w, clk, vals, 60, grow=True)
        self.assertEqual(rs, [])
        self.assertTrue(any('ARGWD.disarm result=RECORD reason=kind_critical_error_per_sensor_progress_1_streams_' in d for d in w.decisions))

    def test_waitforidle_propagating_arms(self):
        w, clk, vals, rs = mk()
        w.on_line(WFIP)
        self.assertIn('ARGWD.trigger result=ARMED reason=kind_waitforidle_propagating_vi_syncpts_2_live_before_0', w.decisions[-1])
        run_for(w, clk, vals, 8)
        self.assertEqual(len(rs), 1)

    def test_socket_burst_after_timeout_arms(self):
        w, clk, vals, rs = mk()
        for _ in range(6):
            w.on_line(SOCKL)                    # no Error Timeout before: client exits, not a trigger
        self.assertFalse(any('ARMED' in d for d in w.decisions))
        clk.t += 10
        w.on_line(TOL)
        clk.t += 30
        for m in (SOCKL, PIPE, SOCKL):
            w.on_line(m)
        self.assertFalse(any('ARMED' in d for d in w.decisions))
        w.on_line(PIPE)
        self.assertIn('ARGWD.trigger result=ARMED reason=kind_socket_burst', w.decisions[-1])

    def test_socket_lines_spread_out_do_not_arm(self):
        w, clk, vals, rs = mk()
        w.on_line(TOL)
        for _ in range(6):
            w.on_line(SOCKL)
            clk.t += 3
        self.assertFalse(any('ARMED' in d for d in w.decisions))

    def test_liveness_restarts_wedged_daemon(self):
        # providers initialised, capture sessions not created, 0 frames: the daemon must be restarted
        w, clk, vals, rs = mk()
        w.on_line(CONN)
        clk.t += 1
        w.on_line(CSF)
        run_for(w, clk, vals, 10)
        w.on_line(CLIENTF)
        run_for(w, clk, vals, 18)
        self.assertEqual(rs, [])
        run_for(w, clk, vals, 1)
        self.assertEqual(len(rs), 1)
        self.assertIn('ARGWD.restart result=RECORD reason=kind_liveness_no_session_for_30s_failures_2', w.decisions[-1])

    def test_liveness_client_report_alone(self):
        w, clk, vals, rs = mk()
        w.on_line(CLIENTF)
        self.assertIn('ARGWD.liveness result=RECORD reason=provider_failure_client', w.decisions[-1])
        run_for(w, clk, vals, 30)
        self.assertEqual(len(rs), 1)

    def test_liveness_cleared_by_frames(self):
        w, clk, vals, rs = mk()
        w.on_line(CONN)
        w.on_line(CLIENTF)                      # one client failed, a retry then streams
        run_for(w, clk, vals, 3)
        vals['v'][50] = 1
        run_for(w, clk, vals, 60, grow=[50])
        self.assertEqual(rs, [])
        self.assertIsNone(w.pending)

    def test_request_without_failure_expires(self):
        w, clk, vals, rs = mk()
        w.on_line(CONN)
        run_for(w, clk, vals, 40)
        self.assertIsNone(w.pending)
        w.on_line(CLIENTF)
        run_for(w, clk, vals, 29)
        self.assertEqual(rs, [])
        run_for(w, clk, vals, 1)
        self.assertEqual(len(rs), 1)

    def test_liveness_ignored_in_grace(self):
        w, clk, vals, rs = mk()
        w.on_line(CRIT)
        run_for(w, clk, vals, 8)
        self.assertEqual(len(rs), 1)
        w.on_line(CLIENTF)                      # the client of the killed daemon reports during grace
        run_for(w, clk, vals, 40)
        self.assertEqual(len(rs), 1)

    def test_phs_noise_never_arms(self):
        w, clk, vals, rs = mk()
        for _ in range(50):
            w.on_line(PHS)
            run_for(w, clk, vals, 1)
        self.assertEqual(rs, [])
        self.assertEqual(w.decisions, [])

    def test_old_invocation_and_grace_ignored(self):
        w, clk, vals, rs = mk()
        w.on_line(dict(WFI, _SYSTEMD_INVOCATION_ID='old'))
        w.on_line(dict(CSF, _SYSTEMD_INVOCATION_ID='old'))
        run_for(w, clk, vals, 40)
        self.assertEqual(rs, [])
        w.on_line(WFI)
        run_for(w, clk, vals, 8)
        self.assertEqual(len(rs), 1)
        w.on_line(WFI)                 # the restarted daemon's late lines: grace
        run_for(w, clk, vals, 20)
        self.assertEqual(len(rs), 1)
        self.assertTrue(any('IGNORED reason=kind_waitforidle_timeout_grace' in d for d in w.decisions))

    def test_rate_limit(self):
        # the 4th restart in 600 s is refused and kept as one deferred request, due when the oldest restart
        # (1008 s) leaves the window; the cap of 3 per 600 s is never exceeded
        w, clk, vals, rs = mk()
        for i in range(4):
            w.on_line(CRIT)
            run_for(w, clk, vals, 30)
        self.assertEqual(rs, [1008.0, 1038.0, 1068.0])
        self.assertIn('ARGWD.restart result=DEFERRED reason=rate_limited_3_in_600s_kind_critical_error_no_camera_progress_8s_due_in_510s', w.decisions[-1])
        w.on_line(CLIENTF)                              # a further refused request updates the pending one
        run_for(w, clk, vals, 40)
        self.assertEqual(sum('result=DEFERRED' in d for d in w.decisions), 2)
        self.assertIn('pending_since', [d for d in w.decisions if 'DEFERRED' in d][-1])
        run_for(w, clk, vals, 440)                      # t = 1600; due at 1608, the stall is still there
        self.assertEqual(len(rs), 3)
        run_for(w, clk, vals, 20)
        self.assertEqual(rs[3], 1616.0)                  # armed at the due time, STALL_S later
        self.assertTrue(any('ARGWD.deferred result=ARMED reason=kind_deferred_' in d for d in w.decisions))
        self.assertIn('restart result=RECORD reason=kind_deferred_', [d for d in w.decisions if 'restart result=RECORD' in d][-1])
        self.assertTrue(all(sum(1 for y in rs if x - 600 < y <= x) <= 3 for x in rs))
        self.assertIsNone(w.deferred)

    def test_deferred_cleared_when_progress_resumed(self):
        w, clk, vals, rs = mk()
        for i in range(4):
            w.on_line(CRIT)
            run_for(w, clk, vals, 30)
        self.assertIsNotNone(w.deferred)
        run_for(w, clk, vals, 560, grow=True)           # the cameras recovered by themselves before the due time
        self.assertEqual(len(rs), 3)
        self.assertTrue(any('ARGWD.deferred result=CLEARED reason=stall_not_confirmed_2_streams' in d for d in w.decisions))
        self.assertIsNone(w.deferred)

    def test_deferred_dropped_under_hold(self):
        w, clk, vals, rs = mk()
        for i in range(4):
            w.on_line(CRIT)
            run_for(w, clk, vals, 30)
        w.hold = 'sensor_fault_x'
        run_for(w, clk, vals, 2)
        self.assertIn('ARGWD.deferred result=DROPPED reason=hold_sensor_fault_x_kind_critical_error', w.decisions[-1])
        run_for(w, clk, vals, 700)
        self.assertEqual(len(rs), 3)

    def test_partial_stall_sensor_side_skipped(self):
        # CAM1 refused at stream-on (-114), its streams stopped, CAM0 advances -> no restart
        w, clk, vals, rs = mk()
        w.on_line(KT('tegra-vi 54080000.vi: argus: sensor stream on: -114'))
        w.on_line(CRIT)
        run_for(w, clk, vals, 3, grow=True)
        run_for(w, clk, vals, 90, grow=[34])
        self.assertEqual(rs, [])
        self.assertTrue(any('ARGWD.restart result=SKIPPED reason=partial_stall_1_of_2_streams_' in d and
                            '_healthy_1_sensor_side_streamon_m114_' in d for d in w.decisions))
        self.assertIsNone(w.deferred)
        self.assertEqual(w.restarts, [])

    def test_full_stall_with_sensor_side_restarts(self):
        w, clk, vals, rs = mk()
        w.on_line(KT('tegra-vi 54080000.vi: argus: sensor stream on: -114'))
        w.on_line(CRIT)
        run_for(w, clk, vals, 8)
        self.assertEqual(len(rs), 1)
        self.assertIn('no_camera_progress_8s', [d for d in w.decisions if 'restart result=RECORD' in d][0])

    def test_sensor_side_before_the_trigger_skips(self):
        # -114 burst 35 s before the waitForIdle trigger, partial-stall decision 90 s after the trigger
        w, clk, vals, rs = mk()
        w.on_line(KT('tegra-vi 54080000.vi: argus: sensor stream on: -114'))
        run_for(w, clk, vals, 35, grow=True)
        w.on_line(WFI)
        run_for(w, clk, vals, 3, grow=True)
        run_for(w, clk, vals, 90, grow=[34])
        self.assertEqual(rs, [])
        sk = [d for d in w.decisions if 'restart result=SKIPPED' in d]
        self.assertEqual(len(sk), 1)
        self.assertIn('_sensor_side_streamon_m114_vi_12', sk[0])     # 128 s old at the decision, inside SCOPE_S before the trigger
        self.assertIn('_kind_waitforidle_timeout', sk[0])

    def test_old_sensor_side_does_not_skip(self):
        w, clk, vals, rs = mk()
        w.on_line(KT('tegra-vi 54080000.vi: argus: sensor stream on: -114'))
        run_for(w, clk, vals, 121, grow=True)
        w.on_line(CRIT)
        run_for(w, clk, vals, 3, grow=True)
        run_for(w, clk, vals, 87, grow=[34])
        self.assertEqual(len(rs), 1)
        self.assertIn('partial_stall_1_of_2_streams', [d for d in w.decisions if 'restart result=RECORD' in d][0])

    def test_unreadable_status_time_only(self):
        w, clk, vals, rs = mk()
        vals['v'] = None
        w.on_line(CRIT)
        run_for(w, clk, vals, 8)
        self.assertEqual(len(rs), 1)
        self.assertTrue(any('status_unreadable' in d for d in w.decisions))

    def test_dry(self):
        w, clk, vals, rs = mk(dry=True)
        w.on_line(CRIT)
        run_for(w, clk, vals, 8)
        self.assertEqual(rs, [])
        self.assertIn('restart_rc_dry', w.decisions[-1])

    def test_never_reads_status_all_or_argv(self):
        s = open(os.path.join(S, 'jnr-argus-watchdog')).read()
        self.assertNotIn('status_all', s)
        self.assertNotIn('/cmdline', s)
        self.assertIn("'/sys/kernel/debug/tegra-host1x/status'", s)
        self.assertIn("['-t', cfg.client_ident]", s)


class FakeSys:
    """The system side: status text, syncpoint values (min/max), stop/start, cgroup procs, sensor states."""
    fake = True
    slow = None

    def __init__(self, clk):
        self.clk = clk
        self.text = STATUS.replace('id 31 (31-nvhost-vi) min 355 max 355', 'id 31 (31-nvhost-vi) min 100 max 100') + \
            'id 34 (34-nvhost-vi) min 100 max 100 (0 waiters)\n'
        self.val = {31: 100, 34: 100, 7: 5, 20: 355, 22: 1109}
        self.mx = {}
        self.calls = []
        self.procs_after_stop = 0
        self.stopped_at = None
        self.sens = {'7-0010': 'suspended', '8-0010': 'suspended'}
        self.wedge = {}
        self.status_reads = 0

    def status(self):
        self.status_reads += 1
        return wdm.parse_status(self.text)

    def read(self, i, mx=False):
        return self.mx.get(i, self.val.get(i)) if mx else self.val.get(i)

    def stop(self):
        self.calls.append(('stop', self.clk.t))
        self.stopped_at = self.clk.t
        return 0

    def start(self):
        self.calls.append(('start', self.clk.t))
        return 0

    def cgroup_procs(self):
        if self.stopped_at is None:
            return 3
        return 2 if self.clk.t - self.stopped_at < self.procs_after_stop else 0

    def sensors(self):
        return dict(self.sens)

    def wedge_counters(self):
        return dict(self.wedge)

    def invocation(self):
        return 'cur'


def mk4(**kw):
    d = tempfile.mkdtemp()
    cfg = wdm.Config()
    cfg.state = os.path.join(d, 'state.json')
    for k, v in kw.items():
        setattr(cfg, k, v)
    clk = Clock()
    fs = FakeSys(clk)
    w = wdm.Watchdog(cfg, clock=clk, out=io.StringIO(), system=fs)
    return w, clk, fs


def run4(w, clk, fs, secs, grow=()):
    for _ in range(int(secs)):
        clk.t += 1
        for i in grow:
            fs.val[i] += 30
        w.tick()


KT = lambda m: {'_TRANSPORT': 'kernel', 'MESSAGE': m}
K_ISP = KT('tegra-host1x 50000000.host1x: timeout: channel 7 (54600000.isp), syncpt 16 value 1 threshold 2, armed 10237 ms before the timeout work ran')
K_VI = KT('tegra-host1x 50000000.host1x: timeout: channel 10 (54080000.vi), syncpt 53 value 1 threshold 2, armed 10238 ms before')
K_114 = KT('tegra-vi 54080000.vi: argus: sensor stream on: -114')
K_121 = KT('imx219 8-0010: Error writing reg 0x0100: -121')
K_WEDGE = KT('tegra-vi 54080000.vi: argus: sensor imx219 8-0010 wedged after stream-off (enabled_pads=0x1)')


class V104(unittest.TestCase):
    def test_ioctl_progress_and_status_reads_only_at_gates(self):
        w, clk, fs = mk4()
        run4(w, clk, fs, 30, grow=(31, 34))
        self.assertEqual(fs.status_reads, 1)                      # start only: background uses the ioctl reads
        self.assertEqual(set(w.ids), {7, 20, 22, 31, 34})       # VI and ISP ids learned
        w.on_line(CONN)
        run4(w, clk, fs, 10, grow=(31, 34))
        self.assertEqual(fs.status_reads, 2)                      # SCAN_DELAY_S after a provider request
        w.on_line(CRIT)
        self.assertEqual(fs.status_reads, 3)                      # arming
        self.assertIn('live_before_2', w.decisions[-1])
        run4(w, clk, fs, 40, grow=(31, 34))
        self.assertTrue(any('ARGWD.disarm' in d for d in w.decisions))
        self.assertEqual(fs.status_reads, 3)

    def test_stop_start_with_gates_and_probation_pass(self):
        w, clk, fs = mk4()
        run4(w, clk, fs, 5, grow=(31, 34))
        w.on_line(CRIT)
        run4(w, clk, fs, 8)
        self.assertEqual([c[0] for c in fs.calls], ['stop', 'start'])
        r = [d for d in w.decisions if 'ARGWD.restart result=RECORD' in d][0]
        self.assertIn('kind_critical_error_no_camera_progress_8s_restart_rc_0_n_1_in_600s_gates_drain_quiet_0s.stop_rc_0_cgroup_empty_0s.sensor_pass_2_suspended_wedge_na', r)
        run4(w, clk, fs, 61)
        self.assertTrue(any('ARGWD.probation result=PASS' in d for d in w.decisions))
        self.assertIsNone(w.hold)

    def test_drain_waits_for_quiet_and_max_eq_min(self):
        w, clk, fs = mk4()
        run4(w, clk, fs, 5, grow=(31, 34))
        w.on_line(CRIT)
        run4(w, clk, fs, 3)
        w.on_line(K_ISP)                                           # a VI/ISP timeout 3 s after the trigger
        fs.mx[20] = 360                                            # ISP syncpoint with owed jobs
        run4(w, clk, fs, 5)                                        # stall reached at 8 s: drain starts
        self.assertEqual(fs.calls, [])
        run4(w, clk, fs, 15)
        self.assertEqual(fs.calls, [])                             # quiet, but max != min
        fs.mx = {}
        run4(w, clk, fs, 1)
        self.assertEqual(fs.calls[0][0], 'stop')
        self.assertIn('drain_quiet_', [d for d in w.decisions if 'restart result=RECORD' in d][0])

    def test_drain_deadline_queue_not_drained(self):
        w, clk, fs = mk4()
        run4(w, clk, fs, 5, grow=(31, 34))
        fs.mx[31] = 999
        w.on_line(CRIT)
        run4(w, clk, fs, 8 + 60)
        self.assertIn('drain_queue_not_drained_60s', [d for d in w.decisions if 'restart result=RECORD' in d][0])

    def test_cgroup_not_empty_blocks_and_holds(self):
        w, clk, fs = mk4()
        fs.procs_after_stop = 10 ** 6
        run4(w, clk, fs, 5, grow=(31, 34))
        w.on_line(CRIT)
        run4(w, clk, fs, 8 + 121)
        self.assertEqual([c[0] for c in fs.calls], ['stop'])
        self.assertTrue(any('restart result=BLOCKED reason=old_daemon_in_teardown_procs_2_after_120s' in d for d in w.decisions))
        self.assertEqual(w.hold, 'old_daemon_in_teardown')
        w.on_line(CRIT)
        self.assertIn('IGNORED reason=kind_critical_error_hold_old_daemon_in_teardown', w.decisions[-1])

    def test_sensor_gate_not_suspended_holds(self):
        w, clk, fs = mk4()
        fs.sens['8-0010'] = 'active'
        run4(w, clk, fs, 5, grow=(31, 34))
        w.on_line(CRIT)
        run4(w, clk, fs, 8 + 4)
        self.assertEqual([c[0] for c in fs.calls], ['stop'])
        self.assertTrue(any('restart result=BLOCKED reason=sensor_gate_not_suspended_8-0010_wedge_moved_0' in d for d in w.decisions))
        self.assertEqual(w.hold, 'sensor_gate')

    def test_sensor_gate_wedge_counter_moved(self):
        w, clk, fs = mk4()
        fs.wedge = {'argus_sensor_wedged0': '0'}
        fs.procs_after_stop = 2                                    # teardown takes 2 s; the counter moves meanwhile
        run4(w, clk, fs, 5, grow=(31, 34))
        w.on_line(CRIT)
        run4(w, clk, fs, 8)
        self.assertEqual([c[0] for c in fs.calls], ['stop'])
        fs.wedge = {'argus_sensor_wedged0': '1'}
        run4(w, clk, fs, 6)
        self.assertEqual(w.hold, 'sensor_gate')
        self.assertTrue(any('sensor_gate_not_suspended_none_wedge_moved_1' in d for d in w.decisions))

    def test_probation_streamon_fail_hold(self):
        w, clk, fs = mk4()
        run4(w, clk, fs, 5, grow=(31, 34))
        w.on_line(CRIT)
        run4(w, clk, fs, 8)
        run4(w, clk, fs, 15)
        w.on_line(K_114)
        self.assertEqual([c[0] for c in fs.calls], ['stop', 'start', 'stop'])
        self.assertTrue(any('restart result=FAIL reason=probation_streamon_m114_vi_15s_after_start' in d for d in w.decisions))
        self.assertTrue(any('ARGWD.sensor_fault result=BLOCKED reason=fixture_vi_streamon_m114' in d for d in w.decisions))
        self.assertEqual(w.hold, 'sensor_fault_vi')
        w.on_line(CRIT)
        run4(w, clk, fs, 30)
        self.assertEqual(len([c for c in fs.calls if c[0] == 'start']), 1)

    def test_f0_shape_sensor_fault(self):
        # hardware fault: -121 on 8-0010 before the restart, then stream on: -114 after it
        w, clk, fs = mk4()
        run4(w, clk, fs, 5, grow=(31, 34))
        w.on_line(CRIT)
        run4(w, clk, fs, 3)
        w.on_line(K_121)
        run4(w, clk, fs, 30)                                       # quiet 12 s after the -121? drain ignores it
        self.assertEqual(len([c for c in fs.calls if c[0] == 'start']), 1)
        w.on_line(K_114)
        self.assertTrue(any('ARGWD.sensor_fault result=BLOCKED reason=fixture_imx219_8-0010_streamon_m114_recurring' in d for d in w.decisions))
        self.assertTrue(w.hold.startswith('sensor_fault_'))

    def test_probation_two_timeouts(self):
        w, clk, fs = mk4()
        run4(w, clk, fs, 5, grow=(31, 34))
        w.on_line(CRIT)
        run4(w, clk, fs, 10)
        w.on_line(K_VI)
        self.assertIsNone(w.hold)
        w.on_line(K_ISP)
        self.assertIsNone(w.hold)
        self.assertIsNotNone(w.temp)
        self.assertEqual([c[0] for c in fs.calls], ['stop', 'start'])            # temporary HOLD: the daemon is left running
        self.assertTrue(any('probation_timeout_54080000.vi' in d and 'vi_isp_timeouts_2' in d for d in w.decisions))
        self.assertTrue(any('ARGWD.hold result=RECORD reason=temporary_recovery_chain_n_1_in_1800s' in d for d in w.decisions))
        run4(w, clk, fs, 25)                                       # past the restart grace
        w.on_line(CRIT)
        self.assertIn('IGNORED reason=kind_critical_error_hold_temporary', w.decisions[-1])
        run4(w, clk, fs, 35)
        w.on_line(K_VI)                                            # the chain goes on: the clean period restarts
        run4(w, clk, fs, 125)
        self.assertIsNotNone(w.temp)
        run4(w, clk, fs, 10)
        self.assertIsNone(w.temp)
        self.assertTrue(any('ARGWD.hold_end result=RECORD reason=temporary_' in d for d in w.decisions))
        w.on_line(CRIT)
        self.assertIn('trigger result=ARMED', w.decisions[-1])

    def test_three_temporary_holds_become_permanent(self):
        w, clk, fs = mk4(max=10)
        run4(w, clk, fs, 5, grow=(31, 34))
        for n in range(3):
            w.on_line(CRIT)
            run4(w, clk, fs, 10)
            w.on_line(K_VI)
            w.on_line(K_ISP)
            if n < 2:
                self.assertIsNotNone(w.temp)
                run4(w, clk, fs, 140)
                self.assertIsNone(w.temp)
        self.assertEqual(w.hold, 'repeated_recovery_chain')
        self.assertTrue(any('restart result=BLOCKED reason=repeated_recovery_chain_3_temporary_holds_in_1800s' in d for d in w.decisions))

    def test_inject_runs_one_gated_restart(self):
        w, clk, fs = mk4()
        run4(w, clk, fs, 5)
        w.inject()
        run4(w, clk, fs, 2)
        self.assertEqual([c[0] for c in fs.calls], ['stop', 'start'])
        self.assertTrue(any('restart result=RECORD reason=kind_injected_operator_request_restart_rc_0_n_1' in d for d in w.decisions))
        w.set_hold('x')
        w.inject()
        self.assertIn('restart result=BLOCKED reason=hold_x_kind_injected', w.decisions[-1])

    def test_dry_has_no_system_action(self):
        w, clk, fs = mk4(dry=True)
        run4(w, clk, fs, 5, grow=(31, 34))
        w.on_line(CRIT)
        run4(w, clk, fs, 8)
        self.assertEqual(fs.calls, [])
        self.assertIn('restart_rc_dry', [d for d in w.decisions if 'restart result=RECORD' in d][0])

    def test_replay(self):
        d = tempfile.mkdtemp()
        j = os.path.join(d, 'j.txt')
        p = os.path.join(d, 'p.txt')
        with open(j, 'w') as f:
            f.write('[  100.000000] jetson script[1]: === Connection established (FFFF)\n'
                    '[  110.000000] jetson script[1]: SCF: Error Timeout: Sending critical error event (in src/api/Session.cpp)\n'
                    '[  111.000000] jetson bluetoothd[2]: Sending critical error event\n'
                    '[  113.000000] jetson kernel: imx219 8-0010: Error writing reg 0x0100: -121\n'
                    '[  150.000000] jetson kernel: tegra-vi 54080000.vi: argus: sensor stream on: -114\n')
        with open(p, 'w') as f:
            for t in range(100, 112):
                f.write('%d 0 %d\n%d 1 %d\n' % (t, t * 30, t, t * 30))
        r = subprocess.run(['python3', '-I', os.path.join(S, 'jnr-argus-watchdog')], capture_output=True, text=True, timeout=60,
                           env=dict(os.environ, JNR_ARGWD_REPLAY=j, JNR_ARGWD_REPLAY_PROGRESS=p))
        out = r.stdout
        self.assertIn('ARGWD.trigger result=ARMED reason=kind_critical_error_vi_syncpts_2_live_before_2', out)
        self.assertEqual(out.count('trigger result=ARMED'), 1)          # the bluetoothd line is not a daemon line
        self.assertIn('restart result=RECORD reason=kind_critical_error_no_camera_progress_8s_restart_rc_replay_n_1', out)
        self.assertIn('ARGWD.sensor_fault result=BLOCKED reason=fixture_imx219_8-0010_streamon_m114_recurring', out)
        self.assertIn('replay_end result=RECORD reason=records_4_restarts_1_hold_sensor_fault_imx219_8-0010', out)

    def test_anchored_replay(self):
        # the replay's own decisions are logged only; a gated restart job runs at the original restart time (130 s), and
        # probation sees the recorded -114 at 135 s
        d = tempfile.mkdtemp()
        j, p, o = (os.path.join(d, n) for n in ('j.txt', 'p.txt', 'o.txt'))
        with open(j, 'w') as f:
            f.write('[  100.000000] jetson script[1]: === Connection established (FFFF)\n'
                    '[  110.000000] jetson script[1]: SCF: Error Timeout: Sending critical error event (in src/api/Session.cpp)\n'
                    '[  135.000000] jetson kernel: tegra-vi 54080000.vi: argus: sensor stream on: -114\n')
        with open(p, 'w') as f:
            for t in range(100, 112):
                f.write('%d 0 %d\n%d 1 %d\n' % (t, t * 30, t, t * 30))
        with open(o, 'w') as f:
            f.write('[  130.000000] jetson jnr-argus-watchdog[1]: STEP name=ARGWD.restart result=RECORD reason=kind_critical_error_x\n')
        r = subprocess.run(['python3', '-I', os.path.join(S, 'jnr-argus-watchdog')], capture_output=True, text=True, timeout=60,
                           env=dict(os.environ, JNR_ARGWD_REPLAY=j, JNR_ARGWD_REPLAY_PROGRESS=p, JNR_ARGWD_REPLAY_ANCHOR=o))
        out = r.stdout
        self.assertIn('ARGWD.decision result=RECORD reason=kind_critical_error_no_camera_progress_8s_anchored_decision_only', out)
        self.assertIn('ARGWD.anchor result=RECORD reason=original_restart_130.0', out)
        self.assertIn('ARGWD.restart result=RECORD reason=kind_anchored_original_restart_130_restart_rc_replay_n_1', out)
        self.assertIn('ARGWD.sensor_fault result=BLOCKED reason=fixture_vi_streamon_m114', out)
        self.assertEqual(out.count('restart result=RECORD'), 1)

K_PRE8 = KT('tegra-vi 54080000.vi: argus: sensor imx219 8-0010 still streaming at stream-on (precheck): -EALREADY (enabled_pads=0x1 s_stream_enabled=0)')
K_PRE7 = KT('tegra-vi 54080000.vi: argus: sensor imx219 7-0010 still streaming at stream-on (precheck): -EALREADY (enabled_pads=0x1 s_stream_enabled=0)')
K_MAP0 = KT('tegra-vi 54080000.vi: argus: imx219 7-0010: 4 sensor modes, bypass control on video0')
K_MAP1 = KT('tegra-vi 54080000.vi: argus: imx219 8-0010: 4 sensor modes, bypass control on video1')
C1F = {'MESSAGE': 'sensor=1 Cannot create camera provider (cfresh run 6)', 'SYSLOG_IDENTIFIER': 'jnr-argus-client'}
C0F = {'MESSAGE': 'sensor=0 Cannot create camera provider (cfresh run 3)', 'SYSLOG_IDENTIFIER': 'jnr-argus-client'}


def refuse(w, pre):
    w.on_line(pre)
    w.on_line(K_114)


def restart4(w, clk, fs):
    """a full stall after a trigger: one gated restart (stop, start)"""
    n = len([c for c in fs.calls if c[0] == 'start'])
    w.on_line(CRIT)
    run4(w, clk, fs, 10)
    assert len([c for c in fs.calls if c[0] == 'start']) == n + 1, w.decisions[-3:]


class V107(unittest.TestCase):
    """Sensor-scoped sensor_fault (quarantine)."""

    def setup(self, maps=True):
        w, clk, fs = mk4()
        if maps:
            w.on_line(K_MAP0)
            w.on_line(K_MAP1)
        run4(w, clk, fs, 5, grow=(31, 34))
        return w, clk, fs

    def test_5059e677_sequence(self):
        # CAM1 (8-0010) refuses every stream-on (precheck -EALREADY, -114); a partial stall is
        # skipped; a full stall restarts; probation meets 8-0010's -114 again -> quarantine, the daemon is kept
        w, clk, fs = self.setup()
        refuse(w, K_PRE8)
        w.on_line(CRIT)
        run4(w, clk, fs, 95, grow=(31,))                       # 34 (CAM1) stopped, 31 (CAM0) advances
        self.assertTrue(any('restart result=SKIPPED reason=partial_stall_1_of_2' in d for d in w.decisions))
        self.assertEqual(fs.calls, [])
        run4(w, clk, fs, 25, grow=(31,))
        restart4(w, clk, fs)                                   # CAM0 stops too: full stall, restart n 1
        self.assertIn('no_camera_progress', [d for d in w.decisions if 'restart result=RECORD' in d][0])
        clk.t += 1
        refuse(w, K_PRE8)
        self.assertTrue(any('ARGWD.sensor_fault result=QUARANTINED reason=8-0010_streamon_m114_recurring_' in d and
                            'healthy_7-0010_daemon_kept' in d for d in w.decisions))
        self.assertEqual([c[0] for c in fs.calls], ['stop', 'start'])
        self.assertIsNone(w.hold)
        self.assertFalse(any('restart result=FAIL' in d or 'sensor_fault result=BLOCKED' in d for d in w.decisions))
        for _ in range(3):
            refuse(w, K_PRE8)                                  # ignored, no second quarantine
        self.assertEqual(sum('QUARANTINED' in d for d in w.decisions), 1)
        run4(w, clk, fs, 60, grow=(31,))
        self.assertTrue(any('probation result=PASS' in d for d in w.decisions))
        self.assertTrue(any('probation result=RECORD reason=quarantined_8-0010_events_ignored_3' in d for d in w.decisions))
        w.on_line(C1F)                                         # CAM1's provider failure is not liveness evidence
        self.assertIn('liveness result=IGNORED reason=provider_failure_client_sensor_1_8-0010_quarantined', w.decisions[-1])
        self.assertIsNone(w.pending)
        run4(w, clk, fs, 40)
        restart4(w, clk, fs)                                   # a later full stall: restart n 2 under the cap
        clk.t += 1
        refuse(w, K_PRE8)
        run4(w, clk, fs, 61, grow=(31,))
        self.assertEqual([c[0] for c in fs.calls], ['stop', 'start', 'stop', 'start'])
        self.assertEqual(sum('probation result=PASS' in d for d in w.decisions), 2)
        self.assertIsNone(w.hold)
        self.assertEqual(sorted(w.quar), ['8-0010'])

    def test_healthy_sensor_client_failure_counts(self):
        w, clk, fs = self.setup()
        w.quar['8-0010'] = {'t': clk.t, 'ign': 0, 'liveness': 0}
        w.on_line(C0F)
        self.assertIsNotNone(w.pending)
        self.assertEqual(w.failures, 1)

    def test_unattributed_streamon_blocked(self):
        w, clk, fs = self.setup()
        refuse(w, K_PRE8)
        restart4(w, clk, fs)
        clk.t += 3
        w.on_line(K_114)                                       # no precheck line: not attributed (a kernel without that line)
        self.assertTrue(any('quarantine result=REFUSED reason=not_an_attributed_stream_on_refusal_vi_streamon_m114' in d for d in w.decisions))
        self.assertTrue(any('ARGWD.sensor_fault result=BLOCKED reason=fixture_vi_streamon_m114_recurring' in d for d in w.decisions))
        self.assertEqual([c[0] for c in fs.calls], ['stop', 'start', 'stop'])
        self.assertTrue(w.hold.startswith('sensor_fault_'))

    def test_hardware_fault_blocked(self):
        w, clk, fs = self.setup()
        w.on_line(K_121)                                       # hardware fault: I2C write error on 8-0010
        refuse(w, K_PRE8)
        run4(w, clk, fs, 15)
        restart4(w, clk, fs)
        clk.t += 1
        refuse(w, K_PRE8)
        self.assertTrue(any('quarantine result=REFUSED reason=hardware_fault_8-0010_i2c_m121' in d for d in w.decisions))
        self.assertTrue(any('ARGWD.sensor_fault result=BLOCKED' in d for d in w.decisions))
        self.assertTrue(w.hold.startswith('sensor_fault_'))

    def test_not_recurring_blocked(self):
        w, clk, fs = self.setup()
        restart4(w, clk, fs)
        clk.t += 1
        refuse(w, K_PRE8)
        self.assertTrue(any('quarantine result=REFUSED reason=not_recurring_8-0010_streamon_m114' in d for d in w.decisions))
        self.assertTrue(any('ARGWD.sensor_fault result=BLOCKED reason=fixture_vi_streamon_m114' in d for d in w.decisions))
        self.assertTrue(w.hold.startswith('sensor_fault_'))

    def test_single_configured_sensor_blocked(self):
        w, clk, fs = mk4()
        fs.sens = {'8-0010': 'suspended'}
        run4(w, clk, fs, 5, grow=(31, 34))
        refuse(w, K_PRE8)
        restart4(w, clk, fs)
        clk.t += 1
        refuse(w, K_PRE8)
        self.assertTrue(any('quarantine result=REFUSED reason=no_healthy_configured_sensor_left_8-0010_configured_1_quarantined_0' in d for d in w.decisions))
        self.assertTrue(w.hold.startswith('sensor_fault_'))
        self.assertEqual([c[0] for c in fs.calls], ['stop', 'start', 'stop'])

    def test_last_healthy_sensor_faults_blocked(self):
        w, clk, fs = self.setup()
        refuse(w, K_PRE8)
        refuse(w, K_PRE7)
        restart4(w, clk, fs)
        clk.t += 1
        refuse(w, K_PRE8)
        self.assertIn('8-0010', w.quar)
        clk.t += 1
        refuse(w, K_PRE7)
        self.assertTrue(any('quarantine result=REFUSED reason=no_healthy_configured_sensor_left_7-0010_configured_2_quarantined_1' in d for d in w.decisions))
        self.assertTrue(any('ARGWD.sensor_fault result=BLOCKED' in d for d in w.decisions))
        self.assertTrue(w.hold.startswith('sensor_fault_'))
        self.assertEqual([c[0] for c in fs.calls], ['stop', 'start', 'stop'])

    def test_release_on_own_frames_only(self):
        w, clk, fs = self.setup()
        refuse(w, K_PRE8)
        restart4(w, clk, fs)
        clk.t += 1
        refuse(w, K_PRE8)
        self.assertIn('8-0010', w.quar)
        w.on_line({'MESSAGE': 'sensor=0 frames=300 run ok', 'SYSLOG_IDENTIFIER': 'jnr-argus-client'})   # CAM0's frames
        w.on_line({'MESSAGE': 'sensor=1 frames=0 run ended', 'SYSLOG_IDENTIFIER': 'jnr-argus-client'})  # no frame
        run4(w, clk, fs, 300)                                                                         # time alone
        self.assertIn('8-0010', w.quar)
        w.on_line({'MESSAGE': 'sensor=1 frames=30 run ok', 'SYSLOG_IDENTIFIER': 'jnr-argus-client'})
        self.assertNotIn('8-0010', w.quar)
        self.assertTrue(any('sensor_fault result=RELEASED reason=8-0010_frames_30_' in d for d in w.decisions))
        w.on_line(C1F)                                          # counts again
        self.assertEqual(w.failures, 1)

    def test_env_sensor_map_and_state(self):
        os.environ['JNR_ARGWD_SENSORS'] = '0:7-0010,1:8-0010,x:bad'
        try:
            cfg = wdm.Config()
        finally:
            del os.environ['JNR_ARGWD_SENSORS']
        self.assertEqual(cfg.sensors, {0: '7-0010', 1: '8-0010'})
        w, clk, fs = self.setup(maps=False)
        self.assertEqual(w.configured(), {'7-0010', '8-0010'})   # live: SENSOR_GLOB names
        w.quar['8-0010'] = {'t': 0, 'ign': 0, 'liveness': 0}
        w.save()
        self.assertEqual(json.load(open(w.cfg.state))['quarantined'], ['8-0010'])


SHIM_TEST = r'''
#include <signal.h>
#include <stdio.h>
#include <unistd.h>
static volatile sig_atomic_t got;
static void onint(int s) { (void)s; got++; }
int main(int argc, char **argv) {
    signal(SIGINT, onint);
    int sig = argv[1][0] == 'H' ? SIGHUP : SIGTERM;
    kill(getpid(), sig);
    for (int i = 0; i < 100 && !got; i++) usleep(10000);
    printf("int_handler_runs=%d\n", (int)got); fflush(stdout);
    if (argc > 2) { kill(getpid(), sig); sleep(1); printf("survived_second\n"); }
    return 0;
}
'''


FORCED = {'MESSAGE': '=== ld-linux-aarch64.so.1[4094]: Connection closed (FFFF10002000)=== ld-linux-aarch64.so.1[4094]: There were '
          'pending client requests in the server at the time of CameraProvider destruction, and they failed to complete within a '
          'reasonable time (1500 ms). This may be due to a hardware or libargus error. Forced destruction will now proceed, which '
          'may leave the libargus server in a bad state.=== ld-linux-aarch64.so.1[4094]: CameraProvider destroyed (0xffff10003000)'
          'waitForIdleLocked remaining request 104', '_SYSTEMD_INVOCATION_ID': 'cur'}


class UnixSys(FakeSys):
    """A socket table (queued St 02, accepted St 03) for SOCKET."""
    def __init__(self, clk):
        super().__init__(clk)
        self.q, self.a = 0, 1
        self.inv = 'cur'

    def unix_sockets(self):
        return self.q, self.a

    def invocation(self):
        return self.inv


def mk8(**kw):
    w, clk, fs = mk4(**kw)
    us = UnixSys(clk)
    w.sys = us
    w.invocation = us.invocation
    w.on_line(K_MAP0)
    w.on_line(K_MAP1)
    run4(w, clk, us, 5, grow=(31, 34))
    return w, clk, us


def starts(fs):
    return len([c for c in fs.calls if c[0] == 'start'])


class V108(unittest.TestCase):
    """Poisoned-daemon recovery."""

    def test_p106_sequence(self):
        # CAM1 (8-0010) refuses its stream-on, its VI/ISP chain runs, its provider is force-destroyed while CAM0
        # streams; the partial-stall rule alone would skip it; the poison rule restarts at once after the drain gate
        w, clk, fs = mk8()
        refuse(w, K_PRE8)
        run4(w, clk, fs, 10, grow=(31,))
        w.on_line(K_VI)
        run4(w, clk, fs, 5, grow=(31,))
        w.on_line(FORCED)
        self.assertTrue(any('ARGWD.poisoned result=RECORD reason=forced_destruction_daemon_accepts_no_new_client' in d for d in w.decisions))
        w.on_line(WFI)                                         # the same teardown's waitForIdle line: job in progress
        self.assertFalse(any('poisoned result=SUSPECT' in d for d in w.decisions))
        self.assertEqual(starts(fs), 0)
        run4(w, clk, fs, 6, grow=(31,))                        # drain gate: 12 s after the last VI timeout
        self.assertEqual(starts(fs), 0)
        run4(w, clk, fs, 3, grow=(31,))
        self.assertEqual(starts(fs), 1)
        r = [d for d in w.decisions if 'restart result=RECORD' in d]
        self.assertEqual(len(r), 1)
        self.assertIn('reason=kind_poisoned_forced_destruction_', r[0])
        self.assertIn('gates_drain_quiet_', r[0])
        self.assertTrue(any('ARGWD.poisoned result=CLEARED reason=restart_kind_forced_destruction_' in d for d in w.decisions))
        self.assertIsNone(w.poison)
        self.assertFalse(any('restart result=SKIPPED' in d for d in w.decisions))
        clk.t += 1
        refuse(w, K_PRE8)                                      # the wedged CAM1 again in probation -> quarantine
        self.assertTrue(any('sensor_fault result=QUARANTINED reason=8-0010_streamon_m114_recurring_' in d for d in w.decisions))
        self.assertEqual([c[0] for c in fs.calls], ['stop', 'start'])
        self.assertIsNone(w.hold)
        run4(w, clk, fs, 61, grow=(31,))
        self.assertTrue(any('probation result=PASS' in d for d in w.decisions))
        self.assertEqual(json.load(open(w.cfg.state))['poisoned'], None)

    def test_wfi_alone_suspect_only(self):
        w, clk, fs = mk8()
        w.on_line(WFI)
        self.assertTrue(any('poisoned result=SUSPECT reason=waitforidle_timeout_unconfirmed' in d for d in w.decisions))
        self.assertIsNone(w.poison)
        run4(w, clk, fs, 20, grow=(31, 34))                    # both streams advance: the arming disarms
        self.assertEqual(starts(fs), 0)
        w.on_line(CONN)                                        # the daemon serves a new client: suspect cleared
        self.assertTrue(any('suspect_cleared_connection_established' in d for d in w.decisions))
        self.assertIsNone(w.suspect)

    def test_wfi_confirmed_by_unaccepted_client(self):
        w, clk, fs = mk8()
        w.on_line(WFI)
        run4(w, clk, fs, 25, grow=(31, 34))                    # the arming disarms, suspect stays
        fs.q = 1                                               # a client connect() queued, never accepted
        run4(w, clk, fs, 9, grow=(31, 34))
        self.assertIsNone(w.poison)
        run4(w, clk, fs, 4, grow=(31, 34))
        self.assertTrue(any('poisoned result=RECORD reason=socket__tmp_argus_socket_queued_1_not_accepted_for_1' in d for d in w.decisions))
        self.assertTrue(any('poisoned result=RECORD reason=waitforidle_timeout_confirmed_unaccepted_client_daemon_accepts' in d for d in w.decisions))
        run4(w, clk, fs, 2)
        self.assertEqual(starts(fs), 1)
        self.assertIn('kind_poisoned_waitforidle_timeout_confirmed_unaccepted_client', [d for d in w.decisions if 'restart result=RECORD' in d][0])

    def test_unaccepted_client_alone_and_short_queue(self):
        w, clk, fs = mk8()
        for _ in range(4):                                     # queued 2 s at a time: accepted in between, nothing
            fs.q = 1
            run4(w, clk, fs, 4, grow=(31, 34))
            fs.q = 0
            run4(w, clk, fs, 2, grow=(31, 34))
        self.assertIsNone(w.poison)
        fs.q = 2
        run4(w, clk, fs, 14, grow=(31, 34))
        self.assertTrue(any('poisoned result=RECORD reason=unaccepted_client_daemon_accepts_no_new_client' in d for d in w.decisions))
        self.assertEqual(starts(fs), 1)

    def test_accepted_without_connection_line_record_only(self):
        w, clk, fs = mk8()
        fs.a = 2
        run4(w, clk, fs, 32, grow=(31, 34))
        self.assertTrue(any('poisoned result=RECORD reason=accepted_client_without_connection_line_' in d and '_not_acted' in d for d in w.decisions))
        self.assertIsNone(w.poison)
        self.assertEqual(starts(fs), 0)
        fs.a = 3
        run4(w, clk, fs, 3, grow=(31, 34))
        w.on_line(CONN)                                        # the line came: no record
        run4(w, clk, fs, 32, grow=(31, 34))
        self.assertEqual(sum('accepted_client_without_connection_line' in d for d in w.decisions), 1)

    def test_poison_at_cap_deferred_then_due(self):
        w, clk, fs = mk8()
        for _ in range(3):
            restart4(w, clk, fs)
            run4(w, clk, fs, 70, grow=(31, 34))
        w.on_line(FORCED)
        self.assertTrue(any('restart result=DEFERRED reason=rate_limited_3_in_600s_kind_poisoned_forced_destruction' in d for d in w.decisions))
        n = starts(fs)
        due = w.deferred['due']
        while clk.t < due - 1:
            run4(w, clk, fs, 1, grow=(31, 34))                 # CAM0 healthy: no CLEARED for a poisoned deferral
        self.assertEqual(starts(fs), n)
        self.assertFalse(any('deferred result=CLEARED' in d for d in w.decisions))
        run4(w, clk, fs, 3, grow=(31, 34))
        self.assertEqual(starts(fs), n + 1)
        self.assertIn('deferred_', [d for d in w.decisions if 'restart result=RECORD' in d][-1])

    def test_poison_cleared_before_due(self):
        w, clk, fs = mk8()
        for _ in range(3):
            restart4(w, clk, fs)
            run4(w, clk, fs, 70, grow=(31, 34))
        w.on_line(FORCED)
        fs.inv = 'new'                                         # an operator restarted the daemon
        run4(w, clk, fs, 12, grow=(31, 34))
        self.assertTrue(any('poisoned result=CLEARED reason=external_restart_new_invocation' in d for d in w.decisions))
        n = starts(fs)
        while w.deferred is not None:
            run4(w, clk, fs, 1, grow=(31, 34))
        self.assertTrue(any('deferred result=CLEARED reason=poison_cleared_kind_poisoned_forced_destruction' in d for d in w.decisions))
        self.assertEqual(starts(fs), n)

    def test_poison_waits_for_temporary_hold(self):
        w, clk, fs = mk8()
        restart4(w, clk, fs)
        clk.t += 2
        w.on_line(K_VI)
        w.on_line(K_ISP)                                       # 2 timeouts in probation: temporary HOLD
        self.assertIsNotNone(w.temp)
        w.on_line(FORCED)
        self.assertTrue(any('poisoned result=RECORD reason=waiting_temporary_hold_kind_forced_destruction' in d for d in w.decisions))
        n = starts(fs)
        run4(w, clk, fs, 100, grow=(31,))
        self.assertEqual(starts(fs), n)
        run4(w, clk, fs, 50, grow=(31,))
        self.assertTrue(any('hold_end result=RECORD' in d for d in w.decisions))
        self.assertEqual(starts(fs), n + 1)
        self.assertEqual(sum('waiting_temporary_hold' in d for d in w.decisions), 1)

    def test_poison_permanent_hold_blocked_once(self):
        w, clk, fs = mk8()
        w.set_hold('sensor_fault_x')
        w.on_line(FORCED)
        run4(w, clk, fs, 30)
        self.assertEqual(sum('restart result=BLOCKED reason=hold_sensor_fault_x_kind_poisoned_forced_destruction' in d for d in w.decisions), 1)
        self.assertEqual(starts(fs), 0)

    def test_old_invocation_ignored_and_grace_waits(self):
        w, clk, fs = mk8()
        old = dict(FORCED, _SYSTEMD_INVOCATION_ID='old')
        w.on_line(old)
        self.assertIsNone(w.poison)
        restart4(w, clk, fs)
        n = starts(fs)
        clk.t += 2
        w.on_line(FORCED)                                      # in grace (20 s): waits, then restarts
        self.assertTrue(any('poisoned result=RECORD reason=waiting_grace_kind_forced_destruction' in d for d in w.decisions))
        self.assertEqual(starts(fs), n)
        run4(w, clk, fs, 30, grow=(31,))
        self.assertEqual(starts(fs), n + 1)

    def test_poison_wfi_literal_mode(self):
        w, clk, fs = mk8(poison_wfi=True)
        w.on_line(WFI)
        self.assertTrue(any('poisoned result=RECORD reason=waitforidle_timeout_daemon_accepts_no_new_client' in d for d in w.decisions))
        run4(w, clk, fs, 2, grow=(31, 34))
        self.assertEqual(starts(fs), 1)

    def test_poison_precedes_r2_skip_and_anchored_records_once(self):
        w, clk, fs = mk8()
        refuse(w, K_PRE8)
        w.on_line(CRIT)
        run4(w, clk, fs, 30, grow=(31,))                       # armed, partial stall developing (CAM1 flat)
        w.on_line(FORCED)
        run4(w, clk, fs, 15, grow=(31,))
        self.assertEqual(starts(fs), 1)
        self.assertFalse(any('restart result=SKIPPED' in d for d in w.decisions))
        a, clk2, fs2 = mk8()
        a.anchored = True
        a.on_line(FORCED)
        run4(a, clk2, fs2, 30)
        self.assertEqual(sum('decision result=RECORD reason=kind_poisoned_forced_destruction' in d for d in a.decisions), 1)
        self.assertEqual(starts(fs2), 0)

    def test_proc_unix_parse(self):
        d = tempfile.mkdtemp()
        p = os.path.join(d, 'unix')
        open(p, 'w').write('Num       RefCount Protocol Flags    Type St Inode Path\n'
                           '0000000000000000: 00000002 00000000 00010000 0001 01 9866386 /tmp/argus_socket\n'
                           '0000000000000000: 00000003 00000000 00000000 0001 03 9866390 /tmp/argus_socket\n'
                           '0000000000000000: 00000003 00000000 00000000 0001 02     0 /tmp/argus_socket\n'
                           '0000000000000000: 00000003 00000000 00000000 0001 03 9866391 /run/other\n'
                           '0000000000000000: 00000003 00000000 00000000 0001 03 9866392\n')
        cfg = wdm.Config()
        cfg.proc_unix = p
        self.assertEqual(wdm.System(cfg).unix_sockets(), (1, 1))
        cfg.proc_unix = p + '.absent'
        self.assertIsNone(wdm.System(cfg).unix_sockets())
        src = open(os.path.join(S, 'jnr-argus-watchdog')).read()
        self.assertNotIn('/cmdline', src)                      # no process argv is read

class Shim(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.d = tempfile.mkdtemp()
        subprocess.run(['gcc', '-std=gnu11', '-O2', '-Wall', '-Wextra', '-Werror', '-fPIC', '-shared', '-o',
                        os.path.join(cls.d, 'shim.so'), os.path.join(S, 'jnr-argus-sigint.c')], check=True)
        open(os.path.join(cls.d, 't.c'), 'w').write(SHIM_TEST)
        subprocess.run(['gcc', '-O2', '-o', os.path.join(cls.d, 't'), os.path.join(cls.d, 't.c')], check=True)

    def run_t(self, *a, pre=True, **env):
        e = dict(os.environ, **env)
        if pre:
            e['LD_PRELOAD'] = os.path.join(self.d, 'shim.so')
        # nohup leaves SIGHUP ignored in everything it starts
        return subprocess.run([os.path.join(self.d, 't')] + list(a), env=e, capture_output=True, text=True, timeout=20,
                              preexec_fn=lambda: signal.signal(signal.SIGHUP, signal.SIG_DFL))

    def test_linebuf_preload(self):
        d = tempfile.mkdtemp()
        subprocess.run(['gcc', '-std=gnu11', '-O2', '-Wall', '-Wextra', '-Werror', '-fPIC', '-shared', '-o',
                        os.path.join(d, 'lb.so'), os.path.join(S, 'jnr-argus-linebuf.c')], check=True)
        open(os.path.join(d, 'p.c'), 'w').write('#include <stdio.h>\n#include <unistd.h>\nint main(void){printf("first\\n");sleep(3);printf("second\\n");return 0;}\n')
        subprocess.run(['gcc', '-O2', '-o', os.path.join(d, 'p'), os.path.join(d, 'p.c')], check=True)
        for pre, want in ((True, b'first\n'), (False, b'')):
            e = dict(os.environ)
            if pre:
                e['LD_PRELOAD'] = os.path.join(d, 'lb.so')
            p = subprocess.Popen([os.path.join(d, 'p')], stdout=subprocess.PIPE, env=e)
            import select as sl
            r, _, _ = sl.select([p.stdout], [], [], 1.5)
            got = os.read(p.stdout.fileno(), 100) if r else b''
            p.wait()
            self.assertEqual(got, want)

    def test_hup_and_term_become_sigint(self):
        for s in ('HUP', 'TERM'):
            r = self.run_t(s, JNR_ARGUS_SIGINT_DEBUG='1')
            self.assertEqual(r.returncode, 0, s)
            self.assertIn('int_handler_runs=1', r.stdout)
            self.assertIn('jnr-argus-sigint: SIG%s -> SIGINT' % s, r.stderr)

    def test_second_signal_terminates(self):
        r = self.run_t('TERM', 'again')
        self.assertIn('int_handler_runs=1', r.stdout)
        self.assertNotIn('survived_second', r.stdout)
        self.assertEqual(r.returncode, -15)

    def test_without_shim_default_kills(self):
        r = self.run_t('HUP', pre=False)
        self.assertEqual(r.returncode, -1)

    def test_inherited_ignore_kept(self):
        r = subprocess.run(['sh', '-c', 'trap "" HUP; exec env LD_PRELOAD=%s %s HUP' % (os.path.join(self.d, 'shim.so'), os.path.join(self.d, 't'))],
                           capture_output=True, text=True, timeout=20)
        self.assertEqual(r.returncode, 0)
        self.assertIn('int_handler_runs=0', r.stdout)


class Runner(unittest.TestCase):
    def fake(self):
        """A fake island tree: the runner with its paths moved there and LOADER = a script printing argv and env."""
        d = tempfile.mkdtemp()
        src = open(RUNNER).read()
        src = src.replace('I=/opt/nano-reborn/sdk-kit/argus-r32', 'I=%s/i' % d).replace('G3=/opt/nvidia-gfx-r32/current', 'G3=%s/g3' % d)
        src = src.replace('LOADER=/lib/ld-linux-aarch64.so.1', 'LOADER=%s/loader' % d)
        src = src.replace('STARTLOCK=/run/lock/', 'STARTLOCK=%s/' % d)
        open(os.path.join(d, 'run'), 'w').write(src)
        for x in ('i/lib', 'i/sbin', 'i/bin', 'g3/lib'):
            os.makedirs(os.path.join(d, x))
        for so in ('jnr-argus-guard', 'jnr-argus-linebuf', 'jnr-argus-crash', 'jnr-argus-sigint', 'jnr-argus-eglser'):
            open(os.path.join(d, 'i', 'lib', so + '.so'), 'w').close()
        open(os.path.join(d, 'loader'), 'w').write('#!/bin/sh\nfor a; do echo "ARG $a"; done\nenv | sed "s/^/ENV /"\n')
        os.chmod(os.path.join(d, 'loader'), 0o755)
        return d

    def run_fake(self, d, *a, **env):
        e = {k: v for k, v in os.environ.items() if not k.startswith('JNR_ARGUS_')}
        e.update(env, XDG_RUNTIME_DIR=d)
        out = subprocess.run(['sh', os.path.join(d, 'run')] + list(a), env=e, capture_output=True, text=True).stdout
        args = [l[4:] for l in out.splitlines() if l.startswith('ARG ')]
        envs = dict(l[4:].split('=', 1) for l in out.splitlines() if l.startswith('ENV ') and '=' in l)
        return args, envs

    def test_capture_preload_list(self):
        """nvgstcapture-1.0 gets the sigint shim, unless JNR_ARGUS_SIGINT=0; no other program gets it."""
        d = self.fake()
        tail = ['--argv0', 'nvgstcapture-1.0', d + '/i/bin/nvgstcapture-1.0', '--camsrc=1']
        args, _ = self.run_fake(d, 'nvgstcapture-1.0', '--camsrc=1')
        self.assertEqual(args, ['--inhibit-cache', '--preload', d + '/i/lib/jnr-argus-sigint.so'] + tail)
        args, _ = self.run_fake(d, 'nvgstcapture-1.0', '--camsrc=1', JNR_ARGUS_SIGINT='0')
        self.assertEqual(args, ['--inhibit-cache'] + tail)
        for prog in ('argus_camera', 'nvargus-daemon', 'gst-launch-1.0'):
            args, _ = self.run_fake(d, prog)
            self.assertFalse(any('sigint' in a for a in args), (prog, args))

    def test_daemon_preload_list_and_env(self):
        d = self.fake()
        L = d + '/i/lib/'
        lb, cr, eg = (L + 'jnr-argus-%s.so' % n for n in ('linebuf', 'crash', 'eglser'))

        def pre(**env):
            args, envs = self.run_fake(d, 'nvargus-daemon', **env)
            return (args[args.index('--preload') + 1].split(':') if '--preload' in args else []), envs
        got, envs = pre(JNR_ARGUS_CRASH='core')
        self.assertEqual(got, [lb, cr, eg])
        self.assertEqual(envs['JNR_ARGUS_CRASH'], 'core')
        got, envs = pre()                                                     # unset: all, defaults in the shims
        self.assertEqual(got, [lb, cr, eg])
        self.assertNotIn('JNR_ARGUS_CRASH', envs)
        self.assertEqual(pre(JNR_ARGUS_CRASH='0')[0], [lb, eg])
        self.assertEqual(pre(JNR_ARGUS_EGLSER='0')[0], [lb, cr])
        self.assertEqual(pre(JNR_ARGUS_CRASH='0', JNR_ARGUS_LINEBUF='0', JNR_ARGUS_EGLSER='0')[0], [])
        os.unlink(cr)                                                         # not readable -> not preloaded
        self.assertEqual(pre()[0], [lb, eg])

    def test_argus_camera_takes_the_start_lock(self):
        """argus_camera waits for the lock file and leaves it taken for 5 s; other programs do not touch it."""
        d = self.fake()
        lock = os.path.join(d, 'jnr-argus-start.lock')
        self.run_fake(d, 'gst-launch-1.0')
        self.assertFalse(os.path.exists(lock))
        t = time.monotonic()
        args, _ = self.run_fake(d, 'argus_camera', JNR_ARGUS_START_LOCK='0')
        self.assertFalse(os.path.exists(lock))
        args, _ = self.run_fake(d, 'argus_camera', '--x')
        self.assertLess(time.monotonic() - t, 3)                              # the holder does not delay the program
        self.assertEqual(args[-1], '--x')
        self.assertEqual(subprocess.run(['flock', '-n', lock, 'true']).returncode, 1)
        self.assertEqual(subprocess.run(['flock', '-w', '8', lock, 'true']).returncode, 0)

    def test_clients_never_get_the_daemon_preloads(self):
        d = self.fake()
        for prog in ('nvgstcapture-1.0', 'gst-launch-1.0', 'argus_camera', 'nvargus_nvraw'):
            args, envs = self.run_fake(d, prog, JNR_ARGUS_CRASH='core')
            pre = args[args.index('--preload') + 1] if '--preload' in args else ''
            self.assertNotIn('crash', pre, prog)
            self.assertNotIn('eglser', pre, prog)
            self.assertFalse([k for k in envs if k.startswith('JNR_ARGUS_CRASH')], (prog, envs))


class CrashShim(unittest.TestCase):
    """jnr-argus-crash, built for the host."""

    @classmethod
    def setUpClass(cls):
        cls.d = d = tempfile.mkdtemp()
        subprocess.run(['gcc', '-std=gnu11', '-O2', '-Wall', '-Wextra', '-Werror', '-fPIC', '-shared', '-fvisibility=hidden',
                        '-o', d + '/crash.so', S + '/jnr-argus-crash.c'], check=True)

    def test_crash_line_has_no_position(self):
        rec = tempfile.mkdtemp()
        for pol in ('fast', 'core'):
            e = dict(os.environ, LD_PRELOAD=self.d + '/crash.so', JNR_ARGUS_CRASH=pol, JNR_ARGUS_CRASH_DIR=rec)
            r = subprocess.run([sys.executable, '-c', 'import os,resource,signal;resource.setrlimit(resource.RLIMIT_CORE,(0,0));'
                                'os.kill(os.getpid(), signal.SIGSEGV)'], env=e, capture_output=True, text=True, timeout=60)
            self.assertEqual(r.returncode, -9 if pol == 'fast' else -11, r.stderr)
            lines = [l for l in r.stderr.splitlines() if l.startswith('JNR_ARGUS_CRASH')]
            self.assertEqual(len(lines), 1, r.stderr)
            self.assertRegex(lines[0], r'^JNR_ARGUS_CRASH v=2 sig=SEGV signo=11 code=-?\d+ pid=\d+ policy=%s$' % pol)
            self.assertTrue(wdm.CRASH.search(lines[0]))
        for f in os.listdir(rec):
            self.assertRegex(open(os.path.join(rec, f)).read(), r'^JNR_ARGUS_CRASH v=2 [^\n]*\n$')


PRIMARY = os.environ.get('JNR_PRIMARY', ROOT)


class CameraReport(unittest.TestCase):
    """jnr-argus-exit leaves a record after a crash only; jnr-camera-report turns it into a report without private data."""
    INV = '0123456789abcdef0123456789abcdef'

    def setUp(self):
        self.d = d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        for x in ('base/pending', 'bin', 'proc/device-tree/tegra-camera-platform/modules/module0', 'proc/sys/kernel', 'sys'):
            os.makedirs(os.path.join(d, x))
        for p, v in (('model', 'NVIDIA Jetson Nano Developer Kit\0'), ('serial-number', '1420000012345\0'),
                     ('tegra-camera-platform/modules/module0/badge', 'imx219_rear\0')):
            self.put('proc/device-tree/' + p, v)
        self.put('proc/sys/kernel/osrelease', '6.6.87.2-test\n')
        self.put('proc/uptime', '100.5 20.0\n')
        self.put('bin/journalctl', """#!/bin/sh
echo "$*" >> %s/calls
case "$*" in
*' -k '*) printf '[ 99.0] kernel: tegra-vi 54080000.vi: capture failed 1420000012345\\n[ 99.1] kernel: wlan0: joined 12:34:56:78:9a:bc\\n[ 99.1] kernel: argus[7]: segfault at 18 ip 00007e65ac67b674 sp 00007fff85905b68 error 4 in libx.so[1000]\\n[ 99.1] kernel: x19: 00007e65ac67b674 camera\\n' ;;
*) printf '[ 99.2] nvargus-daemon[7]: JNR_ARGUS_CRASH v=2 sig=SEGV signo=11 code=1 pid=7 policy=fast\\n[ 99.3] nvargus-daemon[7]: board 1420000012345 peer 10.0.0.17 fe80::1:2 12:34:56:78:9a:bc /home/anna/x.jpg\\n' ;;
esac
""" % d, 0o755)
        for n in ('systemctl', 'dpkg-query'):
            self.put('bin/' + n, '#!/bin/sh\necho %s-output 32.7.6-20241104234540\n' % n, 0o755)

    def put(self, rel, text, mode=0o644):
        p = os.path.join(self.d, rel)
        with open(p, 'w') as f:
            f.write(text)
        os.chmod(p, mode)

    def tool(self, *a):
        e = dict(os.environ, PATH=self.d + '/bin:' + os.environ['PATH'], JNR_CAMERA_REPORT_DIR=self.d + '/base',
                 JNR_CAMERA_REPORT_PROC=self.d + '/proc', JNR_CAMERA_REPORT_SYS=self.d + '/sys', JNR_CAMERA_REPORT_WAIT='0')
        return subprocess.run([sys.executable, '-I', S + '/jnr-camera-report'] + list(a), env=e, capture_output=True, text=True, timeout=60)

    def end(self, result, code, status):
        r = subprocess.run(['sh', S + '/jnr-argus-exit'], capture_output=True, text=True, env={
            'SERVICE_RESULT': result, 'EXIT_CODE': code, 'EXIT_STATUS': status, 'INVOCATION_ID': self.INV,
            'JNR_ARGUS_PENDING': self.d + '/base/pending'})
        self.assertEqual((r.returncode, r.stderr), (0, ''))
        self.assertRegex(r.stdout, r'^JNR_ARGUS_EXIT v=1 result=%s code=%s status=%s inv=%s\n$' % (result, code, status, self.INV))
        return os.listdir(self.d + '/base/pending')

    def test_only_a_crash_leaves_a_record(self):
        self.assertEqual(self.end('success', 'killed', 'TERM'), [])
        self.assertEqual(self.end('success', 'exited', '0'), [])
        self.assertEqual(self.end('exit-code', 'exited', '1'), [])
        self.assertEqual(self.end('signal', 'killed', 'KILL'), [self.INV])
        self.tool('--pending')
        os.rmdir(self.d + '/base/pending')
        r = subprocess.run(['sh', S + '/jnr-argus-exit'], capture_output=True, text=True, env={
            'SERVICE_RESULT': 'signal', 'JNR_ARGUS_PENDING': self.d + '/base/pending'})
        self.assertEqual((r.returncode, r.stderr), (0, ''))                   # no directory: the line only

    def test_report(self):
        self.assertEqual(self.end('signal', 'killed', 'KILL'), [self.INV])
        r = self.tool('--pending')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(os.listdir(self.d + '/base/pending'), [])
        name, = os.listdir(self.d + '/base/reports')
        self.assertEqual(os.stat(self.d + '/base/reports/' + name).st_mode & 0o777, 0o600)
        t = self.tool('--show').stdout
        for part in ('result=signal code=killed status=KILL', 'sig=SEGV', 'NVIDIA Jetson Nano Developer Kit', 'imx219_rear', 'capture failed ADDRESS',
                     'kernel: 6.6.87.2-test', 'segfault (addresses left out)', '32.7.6-20241104234540', 'board SERIAL peer IP IP MAC /home/USER/x.jpg', 'do not publish it'):
            self.assertIn(part, t)
        for private in ('1420000012345', '10.0.0.17', 'fe80', '12:34:56', 'anna', 'wlan0', '7e65ac67', 'libx.so'):
            self.assertNotIn(private, t)
        with open(self.d + '/calls') as f:
            self.assertIn('_SYSTEMD_INVOCATION_ID=' + self.INV, f.read())

    def test_bad_records_go_away_and_old_reports_too(self):
        self.put('base/pending/x', 'something else\n')
        os.symlink('/etc/hostname', self.d + '/base/pending/link')
        self.assertEqual(self.tool('--pending').returncode, 0)
        self.assertEqual(os.listdir(self.d + '/base/pending'), [])
        self.assertFalse(os.path.isdir(self.d + '/base/reports'))
        for _ in range(23):
            self.assertEqual(self.tool().returncode, 0)
        self.assertEqual(len(self.tool('--list').stdout.split()), 20)
        self.assertEqual(self.tool('--show', 'nothing').returncode, 1)
        self.assertEqual(self.tool('--bad').returncode, 64)


class EglLock(unittest.TestCase):
    """jnr-argus-eglser against a dummy EGL whose set-up calls end the program when two threads are in them."""

    @classmethod
    def setUpClass(cls):
        cls.d = d = tempfile.mkdtemp()
        cls.addClassCleanup(shutil.rmtree, d, True)
        with open(d + '/egl.c', 'w') as f:
            f.write("""#include <stdlib.h>
#include <string.h>
#include <unistd.h>
static int in;
void *eglGetDisplay(void *d) { (void)d; if (__atomic_fetch_add(&in, 1, 5)) abort(); usleep(300); __atomic_fetch_sub(&in, 1, 5); return (void *)1; }
void *eglGetProcAddress(const char *n) { return strcmp(n, "eglGetDisplay") ? NULL : (void *)eglGetDisplay; }
""")
        with open(d + '/t.c', 'w') as f:
            f.write("""#include <pthread.h>
void *eglGetDisplay(void *);
void *eglGetProcAddress(const char *);
static void *w(void *p) { void *(*g)(void *) = (void *(*)(void *))eglGetProcAddress("eglGetDisplay");
  for (int i = 0; i < 40; i++) if (eglGetDisplay(0) != (void *)1 || g(0) != (void *)1) return (void *)1; return p; }
int main(void) { pthread_t t[6]; void *r; int bad = eglGetProcAddress("eglInitialize") != 0;
  for (int i = 0; i < 6; i++) pthread_create(&t[i], 0, w, 0);
  for (int i = 0; i < 6; i++) { pthread_join(t[i], &r); bad |= r != 0; } return bad; }
""")
        inc = [a for a in ('-I' + os.path.join(PRIMARY, '.local/runtime-layers/gst-dev', p, 'usr/include') for p in ('libegl-dev', 'libgl-dev'))
               if os.path.isdir(a[2:])]
        for c in (['-shared', '-fPIC', '-Wl,-soname,libEGL.so.1', '-o', d + '/libEGL.so.1', d + '/egl.c'],
                  ['-o', d + '/t', d + '/t.c', d + '/libEGL.so.1', '-Wl,-rpath,' + d, '-pthread'],
                  ['-std=gnu11', '-Wall', '-Wextra', '-Werror', '-shared', '-fPIC', '-fvisibility=hidden'] + inc
                  + ['-o', d + '/ser.so', S + '/jnr-argus-eglser.c']):
            r = subprocess.run(['gcc', '-O2'] + c, capture_output=True, text=True)
            if r.returncode:
                raise unittest.SkipTest(r.stderr[-300:]) if 'EGL/egl.h' in r.stderr else AssertionError(r.stderr)

    def go(self, **env):
        return subprocess.run(['sh', '-c', 'ulimit -c 0; exec "$0"', self.d + '/t'], env=dict(os.environ, **env), capture_output=True, timeout=60).returncode

    def test_calls_run_one_at_a_time(self):
        self.assertEqual(self.go(), -6)                                       # the dummy sees the overlap without the lock
        self.assertEqual(self.go(LD_PRELOAD=self.d + '/ser.so'), 0)
        self.assertEqual(self.go(LD_PRELOAD=self.d + '/ser.so', JNR_ARGUS_EGLSER='0'), -6)


DEB_V = '1.0.18'   # deb version (build-debs.sh V)


TOOLCHAIN = requires(os.path.join(PRIMARY, '.local/toolchain/usr/bin/aarch64-linux-gnu-gcc'),
                     os.path.join(PRIMARY, '.local/runtime-layers/gst-dev/libegl-dev/usr/include/EGL/egl.h'))


def elf_machine(path):
    with open(path, 'rb') as f:
        head = f.read(20)
    return int.from_bytes(head[18:20], 'little') if head[:6] == b'\x7fELF\x02\x01' else None      # 183: aarch64


@TOOLCHAIN   # build-debs.sh cross-builds the arm64 shims with the .local/toolchain of the tree
class Debs(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.o1, cls.o2 = tempfile.mkdtemp(), tempfile.mkdtemp()
        for o in (cls.o1, cls.o2):
            subprocess.run(['bash', os.path.join(A, 'build-debs.sh'), o], check=True, capture_output=True)

    def test_reproducible(self):
        a = open(os.path.join(self.o1, 'SHA256SUMS')).read()
        self.assertEqual(a, open(os.path.join(self.o2, 'SHA256SUMS')).read())

    def test_contents(self):
        c = subprocess.run(['dpkg-deb', '-c', os.path.join(self.o1, 'jnr-argus-watchdog_%s_all.deb' % DEB_V)], capture_output=True, text=True).stdout
        for p in ('./usr/libexec/jnr-argus-watchdog/jnr-argus-watchdog', './usr/lib/systemd/system/jnr-argus-watchdog.service',
                  './usr/lib/systemd/system/nvargus-daemon.service.d/50-jnr-argus-linebuf.conf'):
            self.assertIn(p, c)
        self.assertIn('-rwxr-xr-x root/root', [l for l in c.splitlines() if 'libexec/jnr-argus-watchdog/jnr' in l][0])
        c2 = subprocess.run(['dpkg-deb', '-c', os.path.join(self.o1, 'jnr-nvgstcapture-clean-close_%s_arm64.deb' % DEB_V)], capture_output=True, text=True).stdout
        for p in ('./opt/nano-reborn/sdk-kit/argus-r32/lib/jnr-argus-sigint.so', './opt/nano-reborn/sdk-kit/argus-r32/lib/jnr-argus-linebuf.so',
                  './opt/nano-reborn/sdk-kit/argus-r32/libexec/jnr-argus-run'):
            self.assertIn(p, c2)
        dc = subprocess.run(['dpkg-deb', '-f', os.path.join(self.o1, 'jnr-argus-watchdog_%s_all.deb' % DEB_V), 'Depends'], capture_output=True, text=True).stdout
        self.assertIn('jnr-nvgstcapture-clean-close (>= %s)' % DEB_V, dc)
        lb = subprocess.run(['dpkg-deb', '--fsys-tarfile', os.path.join(self.o1, 'jnr-argus-watchdog_%s_all.deb' % DEB_V)], capture_output=True).stdout
        import tarfile
        tf = tarfile.open(fileobj=io.BytesIO(lb))
        conf = tf.extractfile('./usr/lib/systemd/system/nvargus-daemon.service.d/50-jnr-argus-linebuf.conf').read().decode()
        self.assertIn('KillMode=mixed', conf)
        self.assertNotIn('ExecStart', conf)
        self.assertEqual(elf_machine(os.path.join(self.o1, 'jnr-argus-sigint.so')), 183)
        x = tempfile.mkdtemp()
        subprocess.run(['dpkg-deb', '-e', os.path.join(self.o1, 'jnr-nvgstcapture-clean-close_%s_arm64.deb' % DEB_V), x], check=True)
        self.assertIn('dpkg-divert --package jnr-nvgstcapture-clean-close --add --rename', open(os.path.join(x, 'preinst')).read())
        self.assertIn('--remove --rename', open(os.path.join(x, 'postrm')).read())

    def test_shim_needs_only_libc(self):
        r = subprocess.run([PRIMARY + '/tools/with-env', 'aarch64-linux-gnu-readelf', '-d', os.path.join(self.o1, 'jnr-argus-sigint.so')],
                           capture_output=True, text=True, cwd=PRIMARY)
        needed = re.findall(r'\(NEEDED\).*\[(.*)\]', r.stdout)
        self.assertEqual(sorted(needed), ['ld-linux-aarch64.so.1', 'libc.so.6'])   # no GLib, no NVIDIA object


    def test_v1012_contents(self):
        """The two shims in the library folder of the Argus runtime, the drop-in and the 0700 record directory in the watchdog package."""
        import tarfile
        c = subprocess.run(['dpkg-deb', '-c', os.path.join(self.o1, 'jnr-argus-watchdog_%s_all.deb' % DEB_V)], capture_output=True, text=True).stdout
        self.assertIn('./usr/lib/systemd/system/nvargus-daemon.service.d/55-jnr-argus-crash.conf', c)
        crash_dir = [l for l in c.splitlines() if l.rstrip().endswith('./var/lib/jnr-argus-watchdog/crash/')]
        self.assertEqual(len(crash_dir), 1, c)
        self.assertTrue(crash_dir[0].startswith('drwx------ root/root'), crash_dir)
        tf = tarfile.open(fileobj=io.BytesIO(subprocess.run(['dpkg-deb', '--fsys-tarfile', os.path.join(self.o1, 'jnr-argus-watchdog_%s_all.deb' % DEB_V)],
                                                            capture_output=True).stdout))
        conf = tf.extractfile('./usr/lib/systemd/system/nvargus-daemon.service.d/55-jnr-argus-crash.conf').read().decode()
        body = [l for l in conf.splitlines() if l and not l.startswith('#')]
        self.assertEqual(body, ['[Service]', 'RestartSec=1s', 'Environment=JNR_ARGUS_CRASH=fast'])
        self.assertNotIn('StartLimit', '\n'.join(body))
        c2 = subprocess.run(['dpkg-deb', '-c', os.path.join(self.o1, 'jnr-nvgstcapture-clean-close_%s_arm64.deb' % DEB_V)], capture_output=True, text=True).stdout
        self.assertIn('./opt/nano-reborn/sdk-kit/argus-r32/lib/jnr-argus-eglser.so', c2)
        self.assertIn('./usr/bin/jnr-camera-report', c)
        self.assertIn('./usr/lib/tmpfiles.d/jnr-argus-start.conf', c)
        self.assertIn('./usr/share/doc/jnr-argus-watchdog/README', c)
        for d in ('pending', 'reports'):
            row = [l for l in c.splitlines() if l.rstrip().endswith('./var/lib/jnr-argus-watchdog/%s/' % d)]
            self.assertTrue(row and row[0].startswith('drwx------ root/root'), row)
        so = 'jnr-argus-crash.so'
        self.assertIn('./opt/nano-reborn/sdk-kit/argus-r32/lib/' + so, c2)
        self.assertIn(so, open(os.path.join(self.o1, 'SHA256SUMS')).read())
        self.assertEqual(elf_machine(os.path.join(self.o1, so)), 183)

    def test_v1012_shim_readelf(self):
        """readelf of our own crash shim: libc only in NEEDED, no exported symbol."""
        rd = lambda *a: subprocess.run([PRIMARY + '/tools/with-env', 'aarch64-linux-gnu-readelf'] + list(a),
                                       capture_output=True, text=True, cwd=PRIMARY).stdout
        f = os.path.join(self.o1, 'jnr-argus-crash.so')
        needed = set(re.findall(r'\(NEEDED\).*\[(.*)\]', rd('-d', f)))
        self.assertIn('libc.so.6', needed)
        self.assertLessEqual(needed, {'ld-linux-aarch64.so.1', 'libc.so.6'})
        rows = [l.split() for l in rd('-W', '--dyn-syms', f).splitlines()]
        self.assertEqual([r[7] for r in rows if len(r) >= 8 and r[0].rstrip(':').isdigit() and r[6] != 'UND' and r[4] != 'LOCAL'], [])


C2_START = [(100.0, 'nvargus-daemon[4321]', '=== NVIDIA Libargus Camera Service (0.98.3)=== Listening for connections...'),
            (101.000, 'nvargus-daemon[4321]', '=== nvargus-daemon[4321]: Connection established (FFFF10004000)OFParserListModules: module list: /proc/device-tree/tegra-camera-platform/modules/module0'),
            (101.020, 'nvargus-daemon[4321]', '=== nvargus-daemon[4321]: Connection established (FFFF10005000)OFParserListModules: module list: /proc/device-tree/tegra-camera-platform/modules/module1')]
C2_SHIM = 'JNR_ARGUS_CRASH v=2 sig=SEGV signo=11 code=1 pid=4321 policy=fast'


def c2_journal(shim):
    """A daemon crash after two clients connected, as text journal lines; shim=False: core dump and a restart 22 s later,
    shim=True: the fast policy of jnr-argus-crash."""
    L = [(t, i, m) for t, i, m in C2_START]
    if shim:
        L += [(101.500, 'nvargus-daemon[4321]', C2_SHIM),
              (101.510, 'systemd[1]', 'nvargus-daemon.service: Main process exited, code=killed, status=9/KILL'),
              (101.511, 'systemd[1]', "nvargus-daemon.service: Failed with result 'signal'."),
              (102.520, 'systemd[1]', 'nvargus-daemon.service: Scheduled restart job, restart counter is at 1.'),
              (102.530, 'systemd[1]', 'Started nvargus-daemon.service - Argus daemon (R32.7.6 camera island).')]
    else:
        L += [(123.600, 'systemd[1]', 'nvargus-daemon.service: Main process exited, code=dumped, status=11/SEGV'),
              (123.601, 'systemd[1]', "nvargus-daemon.service: Failed with result 'core-dump'."),
              (123.610, 'systemd[1]', 'nvargus-daemon.service: Scheduled restart job, restart counter is at 1.'),
              (123.620, 'systemd[1]', 'Started nvargus-daemon.service - Argus daemon (R32.7.6 camera island).')]
    return ''.join('[%11.6f] jetson %s: %s\n' % x for x in L)


class V112(unittest.TestCase):
    """Crash records (logging only)."""

    def replay(self, text, pid1=True, **env):
        d = tempfile.mkdtemp()
        j = os.path.join(d, 'journal.txt')
        open(j, 'w').write(text)
        e = {k: v for k, v in os.environ.items() if not k.startswith('JNR_ARGWD_')}
        e.update(JNR_ARGWD_REPLAY=j, **env)
        if pid1:
            e['JNR_ARGWD_REPLAY_PID1'] = '1'
        r = subprocess.run([sys.executable, '-I', os.path.join(S, 'jnr-argus-watchdog')], env=e, capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stderr)
        return [l for l in r.stdout.splitlines() if 'STEP' in l]

    def test_c2_with_shim_line(self):
        st = self.replay(c2_journal(True))
        rec = [l for l in st if 'ARGWD.crash result=RECORD' in l]
        self.assertEqual(len(rec), 1, st)
        self.assertIn('reason=sig_SEGV_code_1_policy_fast_source_shim', rec[0])
        self.assertTrue(rec[0].startswith('[  101.500000]'), rec[0])
        rv = [l for l in st if 'ARGWD.crash result=RECOVERED' in l]
        self.assertEqual(len(rv), 1, st)
        self.assertIn('reason=outage_s_1.0_source_shim_scheduled_1.0_n_restarts_1', rv[0])
        self.assertFalse([l for l in st if 'restart result=' in l or 'hold result=' in l or 'quarantine' in l], st)

    def test_c2_without_shim_line(self):
        st = self.replay(c2_journal(False))
        rec = [l for l in st if 'ARGWD.crash result=RECORD' in l]
        self.assertEqual(len(rec), 1, st)
        self.assertIn('reason=pid1_exit_dumped_status_11_source_pid1', rec[0])
        rv = [l for l in st if 'ARGWD.crash result=RECOVERED' in l]
        self.assertIn('reason=outage_s_0.0_source_pid1_scheduled_0.0_n_restarts_1', rv[0])
        self.assertFalse([l for l in st if 'restart result=' in l], st)

    def test_replay_without_pid1_flag_unchanged(self):
        st = self.replay(c2_journal(False), pid1=False)
        self.assertFalse([l for l in st if 'ARGWD.crash' in l], st)
        self.assertIn('records_3_restarts_0', st[-1])                 # the systemd lines are not records
        st = self.replay(c2_journal(True), pid1=False)
        self.assertEqual([l for l in st if 'ARGWD.crash' in l and 'RECORD' in l and 'source_shim' in l].__len__(), 1)
        self.assertFalse([l for l in st if 'RECOVERED' in l])

    def test_argwd_own_stop_is_not_a_crash(self):
        """A forced destruction makes the watchdog restart the daemon at once (drain gate passes in replay); its stop's SIGABRT
        exit (e.g. an abort in teardown) falls in the watchdog's own stop window and is IGNORED; the Started record after it is
        no RECOVERED."""
        L = [(100.0, 'nvargus-daemon[10]', '=== NVIDIA Libargus Camera Service (0.98.3)=== Listening for connections...'),
             (110.0, 'nvargus-daemon[10]', 'SCF: Error Timeout:  (propagating from src/api/Session.cpp) Forced destruction will now proceed'),
             (110.4, 'systemd[1]', 'nvargus-daemon.service: Main process exited, code=dumped, status=6/ABRT'),
             (110.6, 'systemd[1]', 'Started nvargus-daemon.service - Argus daemon (R32.7.6 camera island).')]
        st = self.replay(''.join('[%11.6f] jetson %s: %s\n' % x for x in L))
        self.assertTrue([l for l in st if 'restart result=RECORD reason=kind_poisoned_forced_destruction' in l], st)
        ig = [l for l in st if 'ARGWD.crash result=IGNORED' in l]
        self.assertEqual(len(ig), 1, st)
        self.assertIn('reason=pid1_exit_dumped_status_6_argwd_own_stop', ig[0])
        self.assertFalse([l for l in st if 'crash result=RECORD' in l or 'RECOVERED' in l], st)

    def test_non_fault_exits_are_not_crashes(self):
        L = [(100.0, 'systemd[1]', 'nvargus-daemon.service: Main process exited, code=killed, status=15/TERM'),
             (101.0, 'systemd[1]', 'nvargus-daemon.service: Main process exited, code=exited, status=1/FAILURE'),
             (102.0, 'systemd[1]', 'nvargus-daemon.service: Main process exited, code=killed, status=9/KILL'),
             (103.0, 'systemd[1]', 'other.service: Main process exited, code=dumped, status=11/SEGV'),
             (104.0, 'systemd[1]', 'Started nvargus-daemon.service - Argus daemon (R32.7.6 camera island).')]
        st = self.replay(''.join('[%11.6f] jetson %s: %s\n' % x for x in L))
        self.assertFalse([l for l in st if 'ARGWD.crash' in l], st)

    def test_live_records_and_state(self):
        """Live-shaped records: the daemon's line, then the PID1 'dumped' confirmation (core policy) gives one RECORD; state.json last_crash."""
        w, clk, vals, restarts = mk()
        cur = 'cur'
        w.on_line({'MESSAGE': C2_SHIM.replace('policy=fast', 'policy=core'), '_SYSTEMD_INVOCATION_ID': cur})
        clk.t += 20
        w.on_line({'MESSAGE': 'nvargus-daemon.service: Main process exited, code=dumped, status=11/SEGV', 'MESSAGE_ID': wdm.MID_EXIT,
                   'UNIT': 'nvargus-daemon.service', 'EXIT_CODE': 'dumped', 'EXIT_STATUS': '11', 'INVOCATION_ID': cur, '_PID': '1'})
        clk.t += 1
        w.on_line({'MESSAGE': 'x', 'MESSAGE_ID': wdm.MID_SCHED, 'UNIT': 'nvargus-daemon.service', 'N_RESTARTS': '1'})
        clk.t += 0.5
        w.on_line({'MESSAGE': 'Started', 'MESSAGE_ID': wdm.MID_STARTED, 'UNIT': 'nvargus-daemon.service', 'INVOCATION_ID': 'new'})
        out = w.out.getvalue()
        self.assertEqual(out.count('ARGWD.crash result=RECORD'), 1, out)
        self.assertIn('policy_core_source_shim', out)
        self.assertIn('ARGWD.crash result=RECOVERED reason=outage_s_21.5_source_shim_scheduled_21.0_n_restarts_1', out)
        st = json.load(open(w.cfg.state))
        self.assertEqual(st['version'], '1.0.18')
        lc = st['last_crash']
        self.assertEqual((lc['source'], lc['sig'], lc['inv'], lc['pid1'], lc['outage_s']),
                         ('shim', 'SEGV', cur, 'dumped_11', 21.5))
        self.assertEqual(restarts, [])

    def test_other_unit_and_foreign_ids_ignored(self):
        w, clk, vals, restarts = mk()
        w.on_line({'MESSAGE': 'x', 'MESSAGE_ID': wdm.MID_EXIT, 'UNIT': 'other.service', 'EXIT_CODE': 'dumped', 'EXIT_STATUS': '11'})
        self.assertNotIn('ARGWD.crash', w.out.getvalue())

    def test_crash_clears_old_invocation_poison_only(self):
        """A poisoned daemon that crashes: the poison of that invocation is CLEARED by the crash, no restart job."""
        w, clk, vals, restarts = mk()
        w.grace_until = clk.t + 100                               # the poison waits (grace)
        w.on_line({'MESSAGE': 'SCF: Error Timeout: Forced destruction will now proceed', '_SYSTEMD_INVOCATION_ID': 'cur'})
        self.assertIsNotNone(w.poison)
        clk.t += 1
        w.on_line({'MESSAGE': C2_SHIM, '_SYSTEMD_INVOCATION_ID': 'cur'})
        out = w.out.getvalue()
        self.assertIn('ARGWD.poisoned result=CLEARED reason=crash_of_old_invocation_kind_forced_destruction', out)
        self.assertIsNone(w.poison)
        for _ in range(200):
            clk.t += 1
            w.tick()
        self.assertEqual(restarts, [])
        self.assertNotIn('restart result=', w.out.getvalue())
        # a poison of another (newer) invocation is kept
        w2, clk2, _, r2 = mk()
        w2.grace_until = clk2.t + 100
        w2.on_line({'MESSAGE': 'SCF: Error Timeout: Forced destruction will now proceed', '_SYSTEMD_INVOCATION_ID': 'cur'})
        w2.on_line({'MESSAGE': C2_SHIM, '_SYSTEMD_INVOCATION_ID': 'older'})
        self.assertIsNotNone(w2.poison)
        self.assertNotIn('crash_of_old_invocation', w2.out.getvalue())

    def test_crash_clears_suspect(self):
        w, clk, vals, restarts = mk()
        w.on_line(WFI)
        self.assertIsNotNone(w.suspect)
        w.on_line({'MESSAGE': C2_SHIM, '_SYSTEMD_INVOCATION_ID': 'cur'})
        self.assertIsNone(w.suspect)
        self.assertIn('suspect_cleared_crash_of_old_invocation', w.out.getvalue())

    def test_blocked_restart_closes_own_stop_window(self):
        """A restart job that ends BLOCKED (old daemon still in teardown, or the sensor gate) closes the watchdog's
        own-stop window; a fault exit long after it is a crash RECORD, not IGNORED as argwd_own_stop."""
        for variant, want in (('teardown', 'old_daemon_in_teardown'), ('sensor', 'sensor_gate')):
            w, clk, fs = mk4()
            run4(w, clk, fs, 5, grow=(31, 34))
            if variant == 'teardown':
                fs.procs_after_stop = 10 ** 6
            else:
                fs.sens['8-0010'] = 'active'
            w.on_line(CRIT)
            run4(w, clk, fs, 8 + w.cfg.empty_max + 10)
            out = w.out.getvalue()
            self.assertIn('ARGWD.restart result=BLOCKED reason=%s' % want, out)
            self.assertIsNone(w.job)
            self.assertTrue(w.own_stops and w.own_stops[-1][1] is not None, w.own_stops)
            t_block = w.own_stops[-1][1]
            ex = {'MESSAGE': 'nvargus-daemon.service: Main process exited, code=dumped, status=11/SEGV', 'MESSAGE_ID': wdm.MID_EXIT,
                  'UNIT': 'nvargus-daemon.service', 'EXIT_CODE': 'dumped', 'EXIT_STATUS': '11', 'INVOCATION_ID': 'x', '_PID': '1'}
            clk.t = t_block + 2                                      # inside the 5 s tail of the window: still the watchdog's stop
            w.on_line(dict(ex))
            clk.t = t_block + 1000
            w.on_line(dict(ex))
            out = w.out.getvalue()
            self.assertEqual(out.count('ARGWD.crash result=IGNORED reason=pid1_exit_dumped_status_11_argwd_own_stop'), 1, out)
            self.assertEqual(out.count('ARGWD.crash result=RECORD reason=pid1_exit_dumped_status_11_source_pid1'), 1, out)

    def live(self):
        w, clk, vals, restarts = mk()
        w.clock = time.monotonic                                      # live: journal record times (__MONOTONIC_TIMESTAMP)
        return w, restarts

    def test_restart_records_processed_before_shim_line(self):
        """Fast policy; PID1's scheduled/started records reach the watchdog before the daemon's own crash line
        (separate journal inputs). The crash is RECOVERED at once with the record-time outage, not at the next start."""
        w, restarts = self.live()
        b = 5000 * 10 ** 6
        u = 'nvargus-daemon.service'
        w.on_line({'MESSAGE': 'x', 'MESSAGE_ID': wdm.MID_EXIT, 'UNIT': u, 'EXIT_CODE': 'killed', 'EXIT_STATUS': '9',
                   'INVOCATION_ID': 'cur', '__MONOTONIC_TIMESTAMP': str(b + 10000)})
        w.on_line({'MESSAGE': 'x', 'MESSAGE_ID': wdm.MID_SCHED, 'UNIT': u, 'N_RESTARTS': '1', '__MONOTONIC_TIMESTAMP': str(b + 1010000)})
        w.on_line({'MESSAGE': 'Started', 'MESSAGE_ID': wdm.MID_STARTED, 'UNIT': u, 'INVOCATION_ID': 'new',
                   '__MONOTONIC_TIMESTAMP': str(b + 1030000)})
        w.on_line({'MESSAGE': C2_SHIM, '_SYSTEMD_INVOCATION_ID': 'cur', '__MONOTONIC_TIMESTAMP': str(b)})
        out = w.out.getvalue()
        self.assertEqual(out.count('ARGWD.crash result=RECORD'), 1, out)
        self.assertIn('ARGWD.crash result=RECOVERED reason=outage_s_1.0_source_shim_scheduled_1.0_n_restarts_1', out)
        self.assertIsNone(w.crash)
        self.assertEqual(w.last_crash['outage_s'], 1.03)
        # the next, unrelated start must not produce a second RECOVERED
        w.on_line({'MESSAGE': 'Started', 'MESSAGE_ID': wdm.MID_STARTED, 'UNIT': u, 'INVOCATION_ID': 'later',
                   '__MONOTONIC_TIMESTAMP': str(b + 900 * 10 ** 6)})
        self.assertEqual(w.out.getvalue().count('RECOVERED'), 1)
        self.assertEqual(restarts, [])

    def test_start_before_the_crash_is_not_recovery(self):
        w, restarts = self.live()
        b = 7000 * 10 ** 6
        w.on_line({'MESSAGE': 'Started', 'MESSAGE_ID': wdm.MID_STARTED, 'UNIT': 'nvargus-daemon.service', 'INVOCATION_ID': 'cur',
                   '__MONOTONIC_TIMESTAMP': str(b - 2 * 10 ** 6)})
        w.on_line({'MESSAGE': C2_SHIM, '_SYSTEMD_INVOCATION_ID': 'cur', '__MONOTONIC_TIMESTAMP': str(b)})
        self.assertNotIn('RECOVERED', w.out.getvalue())
        self.assertIsNotNone(w.crash)

    def test_shim_line_after_pid1_record_is_attributed_not_recorded(self):
        """Core policy with the PID1 exit/restart records processed before the daemon's line: one RECORD
        (pid1), RECOVERED, then the shim line ATTRIBUTED."""
        w, restarts = self.live()
        b = 9000 * 10 ** 6
        u = 'nvargus-daemon.service'
        w.on_line({'MESSAGE': 'x', 'MESSAGE_ID': wdm.MID_EXIT, 'UNIT': u, 'EXIT_CODE': 'dumped', 'EXIT_STATUS': '11',
                   'INVOCATION_ID': 'cur', '__MONOTONIC_TIMESTAMP': str(b + 20 * 10 ** 6)})
        w.on_line({'MESSAGE': 'x', 'MESSAGE_ID': wdm.MID_SCHED, 'UNIT': u, 'N_RESTARTS': '1', '__MONOTONIC_TIMESTAMP': str(b + 21 * 10 ** 6)})
        w.on_line({'MESSAGE': 'Started', 'MESSAGE_ID': wdm.MID_STARTED, 'UNIT': u, 'INVOCATION_ID': 'new',
                   '__MONOTONIC_TIMESTAMP': str(b + 21 * 10 ** 6 + 500000)})
        w.on_line({'MESSAGE': C2_SHIM.replace('policy=fast', 'policy=core'), '_SYSTEMD_INVOCATION_ID': 'cur',
                   '__MONOTONIC_TIMESTAMP': str(b)})
        out = w.out.getvalue()
        self.assertEqual(out.count('ARGWD.crash result=RECORD'), 1, out)
        self.assertIn('ARGWD.crash result=RECORD reason=pid1_exit_dumped_status_11_source_pid1', out)
        self.assertIn('ARGWD.crash result=RECOVERED reason=outage_s_1.5_source_pid1_scheduled_1.0_n_restarts_1', out)
        self.assertIn('ARGWD.crash result=ATTRIBUTED reason=sig_SEGV_code_1_'
                      'policy_core_source_shim_after_pid1', out)
        self.assertEqual(w.last_crash['source'], 'pid1+shim')
        # a shim line written after that exit record belongs to a later crash: its own RECORD
        w.on_line({'MESSAGE': C2_SHIM, '_SYSTEMD_INVOCATION_ID': 'new', '__MONOTONIC_TIMESTAMP': str(b + 30 * 10 ** 6)})
        self.assertEqual(w.out.getvalue().count('ARGWD.crash result=RECORD'), 2)


# ---- exit line and unit state
INV0, INV1, INV2 = 'a' * 32, 'b' * 32, 'c' * 32
EXIT_KILL = 'JNR_ARGUS_EXIT v=1 result=signal code=killed status=KILL inv=%s'
EXIT_DUMP = 'JNR_ARGUS_EXIT v=1 result=core-dump code=dumped status=SEGV inv=%s'
HELPER = os.path.join(S, 'jnr-argus-exit')


def ustate(inv, act='active', sub='running', pid=100, nr=0, start=None, res='success'):
    return {'NRestarts': str(nr), 'InvocationID': inv, 'MainPID': str(pid), 'ActiveState': act, 'SubState': sub,
            'Result': res, 'ExecMainStartTimestampMonotonic': str(0 if start is None else int(round(start * 1e6)))}


class UnitSys(FakeSys):
    """A stubbed `systemctl show` sequence: seq is [(from_t, state)], the last entry with from_t <= now is returned."""
    same_clock = True

    def __init__(self, clk, seq):
        super().__init__(clk)
        self.seq = seq
        self.polls = []

    def unit_state(self):
        self.polls.append(self.clk.t)
        cur = None
        for t, st in self.seq:
            if t <= self.clk.t + 1e-9:
                cur = st
        return None if cur is None else dict(cur)


def mk14(seq, **kw):
    d = tempfile.mkdtemp()
    cfg = wdm.Config()
    cfg.state = os.path.join(d, 'state.json')
    for k, v in kw.items():
        setattr(cfg, k, v)
    clk = Clock()
    fs = UnitSys(clk, seq)
    w = wdm.Watchdog(cfg, clock=clk, out=io.StringIO(), system=fs)
    w.unit_poll = True
    return w, clk, fs


def run14(w, clk, secs, dt=0.05, at=()):
    """Advance in dt steps; at = [(t, record)] fed when the clock reaches t (the main loop feeds lines, then ticks)."""
    at = sorted(at, key=lambda x: x[0])
    end = clk.t + secs
    while clk.t < end - 1e-9:
        clk.t = round(clk.t + dt, 6)
        while at and at[0][0] <= clk.t + 1e-9:
            w.on_line(at.pop(0)[1])
        w.tick()


def shim(inv, pid=100):
    return {'MESSAGE': C2_SHIM.replace('pid=4321', 'pid=%d' % pid), '_SYSTEMD_INVOCATION_ID': inv}


def exitrec(text, inv=None):
    r = {'MESSAGE': text, 'SYSLOG_IDENTIFIER': 'jnr-argus-exit'}
    if inv:
        r['_SYSTEMD_INVOCATION_ID'] = inv
    return r


def p1(mid, **f):
    return dict({'MESSAGE': 'x', 'MESSAGE_ID': mid, 'UNIT': 'nvargus-daemon.service', '_PID': '1'}, **f)


# Recorded on a computer with systemd 255.4-1ubuntu8.18 (the version of the image) with SIGKILL crashes: every change of the
# polled unit properties over 8 s of 20 ms polls, times shifted by -671929 s + 1000 s (poll end times; the ExecMainStart
# values shifted the same way).
SD255_KILL = [
    (1001.224, ustate('3ca774b757d749a193ce974082794eea', act='active', sub='running', pid=1590580, nr=0, start=1001.216227, res='success')),   # exit -
    (1002.739, ustate('3ca774b757d749a193ce974082794eea', act='deactivating', sub='stop-post', pid=0, nr=0, start=1001.216227, res='signal')),   # exit 1002.719243
    (1002.765, ustate('3ca774b757d749a193ce974082794eea', act='activating', sub='auto-restart', pid=0, nr=0, start=1001.216227, res='signal')),   # exit 1002.719243
    (1003.783, ustate('eba67a8db0a44b7b9574dff53b9a0dd3', act='active', sub='running', pid=1590789, nr=1, start=1003.780189, res='success')),   # exit -
    (1005.299, ustate('eba67a8db0a44b7b9574dff53b9a0dd3', act='deactivating', sub='stop-post', pid=0, nr=1, start=1003.780189, res='signal')),   # exit 1005.283235
    (1005.325, ustate('eba67a8db0a44b7b9574dff53b9a0dd3', act='activating', sub='auto-restart', pid=0, nr=1, start=1003.780189, res='signal')),   # exit 1005.283235
    (1006.350, ustate('6bfcd8697ca749a5b4e5fa0c8d80fe78', act='active', sub='running', pid=1591024, nr=2, start=1006.348178, res='success')),   # exit -
    (1007.867, ustate('6bfcd8697ca749a5b4e5fa0c8d80fe78', act='deactivating', sub='stop-post', pid=0, nr=2, start=1006.348178, res='signal')),   # exit 1007.850827
    (1007.893, ustate('6bfcd8697ca749a5b4e5fa0c8d80fe78', act='activating', sub='auto-restart', pid=0, nr=2, start=1006.348178, res='signal')),   # exit 1007.850827
    (1008.890, ustate('7fd8d08dd1554038a0f33f22f4be83de', act='active', sub='running', pid=1591222, nr=3, start=1008.888188, res='success')),   # exit -
]

class V114(unittest.TestCase):
    def steps(self, w, kind=None):
        return [l for l in w.out.getvalue().splitlines() if kind is None or kind in l]

    def restartsec_seq(self, T=1001.0, rs=1.0, nr=1):
        """RestartSec=1s shape (systemd 255): the crash at T, stop/stop-post to T+0.02, auto-restart until T+0.02+rs,
        then the new invocation forked (ExecMainStartTimestampMonotonic) and active."""
        st = T + 0.02 + rs + 0.01
        return [(0, ustate(INV0, start=900.0, nr=nr - 1)),
                (T, ustate(INV0, act='deactivating', sub='stop-post', pid=0, nr=nr - 1, start=900.0, res='signal')),
                (T + 0.02, ustate(INV0, act='activating', sub='auto-restart', pid=0, nr=nr - 1, start=900.0, res='signal')),
                (T + 0.02 + rs, ustate(INV0, act='activating', sub='auto-restart-queued', pid=0, nr=nr, start=900.0, res='signal')),
                (st, ustate(INV1, pid=200, nr=nr, start=st))], st

    def test_console_target_no_pid1_lines(self):
        """Exit line and unit state, no PID1 record at all (systemd.log_target=console): one RECORD (shim), the exit line confirms
        it, RECOVERED from the unit state with outage = ExecMainStartTimestampMonotonic - crash time (not the poll)."""
        seq, st = self.restartsec_seq()
        w, clk, fs = mk14(seq)
        run14(w, clk, 4, at=[(1001.0, shim(INV0)), (1001.02, exitrec(EXIT_KILL % INV0, INV0))])
        out = w.out.getvalue()
        self.assertEqual(out.count('ARGWD.crash result=RECORD'), 1, out)
        rv = self.steps(w, 'crash result=RECOVERED')
        self.assertEqual(len(rv), 1, out)
        self.assertIn('reason=outage_s_1.0_source_shim_scheduled_none_n_restarts_1_recovered_unitstate_start_execmain_poll_lag_s_', rv[0])
        self.assertEqual(w.last_crash['outage_s'], round(st - 1001.0, 3))
        self.assertEqual((w.last_crash['exit'], w.last_crash['recovered']), ('exit_killed_status_KILL_result_signal', 'unitstate'))
        self.assertNotIn('IGNORED', out)
        self.assertFalse([l for l in out.splitlines() if 'restart result=' in l or 'unit result=' in l], out)

    def test_restartsec_1s_timing_and_fast_poll(self):
        """Fast poll (0.2 s) only while the crash is open; detection within one fast interval of the start; the
        reported outage is the start time (independent of the poll grid)."""
        seq, st = self.restartsec_seq(T=1001.0, rs=1.0)
        w, clk, fs = mk14(seq)
        self.assertEqual(w.wait_s(), 1.0)
        run14(w, clk, 0.5)
        n_slow = len(fs.polls)
        run14(w, clk, 0.51, at=[(1000.55, shim(INV0))])
        self.assertIsNotNone(w.crash)
        self.assertEqual(w.wait_s(), 0.2)
        run14(w, clk, 3)
        self.assertIsNone(w.crash)
        self.assertEqual(w.wait_s(), 1.0)
        rv = [t for t in fs.polls if t >= st]
        self.assertLessEqual(rv[0] - st, 0.25 + 1e-6, fs.polls)              # first poll after the start
        fast = [b - a for a, b in zip(fs.polls, fs.polls[1:]) if 1000.55 <= a < st]
        self.assertTrue(fast and max(fast) <= 0.25 + 1e-6, fs.polls)            # 0.2 s on the 0.05 s test grid
        self.assertLessEqual(min(t for t in fs.polls if t > 1000.55) - 1000.55, 0.25)   # pulled in at the RECORD
        self.assertLessEqual(n_slow, 2)
        self.assertEqual(w.last_crash['outage_s'], round(st - 1000.55, 3))
        # the main loop's select timeout is wait_s()
        src = open(os.path.join(S, 'jnr-argus-watchdog')).read()
        self.assertIn("select.select([p.stdout for p in ps], [], [], wd.wait_s())", src)
        self.assertIn('wd.unit_poll = cfg.unit_slow > 0', src)

    def test_journal_target_pid1_lines_dedup(self):
        """PID1 records present (journal log target): one RECORD, one RECOVERED, owned by whichever source saw the new
        start first; the other one is a no-op."""
        for first in ('pid1', 'unitstate'):
            seq, st = self.restartsec_seq()
            w, clk, fs = mk14(seq)
            recs = [(1001.0, shim(INV0)), (1001.01, p1(wdm.MID_EXIT, EXIT_CODE='killed', EXIT_STATUS='9', INVOCATION_ID=INV0)),
                    (1001.02, exitrec(EXIT_KILL % INV0, INV0)), (1002.02, p1(wdm.MID_SCHED, N_RESTARTS='1'))]
            started = p1(wdm.MID_STARTED, INVOCATION_ID=INV1)
            if first == 'pid1':
                recs.append((st, started))                                     # fed before the tick at st
            else:
                recs.append((st + 0.3, started))                               # after the unit-state poll
            run14(w, clk, 4, at=recs)
            out = w.out.getvalue()
            self.assertEqual(out.count('ARGWD.crash result=RECORD'), 1, (first, out))
            rv = self.steps(w, 'crash result=RECOVERED')
            self.assertEqual(len(rv), 1, (first, out))
            self.assertIn('_recovered_%s' % first, rv[0])
            if first == 'pid1':
                self.assertIn('reason=outage_s_1.0_source_shim_scheduled_1.0_n_restarts_1_recovered_pid1', rv[0])
            self.assertNotIn('unit result=', out)

    def test_exit_line_missing_or_garbage_env(self):
        """The helper's own output for an empty and a garbage environment, fed to the watchdog: STEP exit IGNORED,
        never a crash; a stop with a clean signal is silent."""
        outs = []
        for env in ({}, {'SERVICE_RESULT': 'a\nb', 'EXIT_CODE': '$(id)', 'EXIT_STATUS': '1' * 70, 'INVOCATION_ID': 'x y'},
                    {'SERVICE_RESULT': 'success', 'EXIT_CODE': 'killed', 'EXIT_STATUS': 'TERM', 'INVOCATION_ID': INV0},
                    {'SERVICE_RESULT': 'signal', 'EXIT_CODE': 'killed', 'EXIT_STATUS': 'KILL'}):
            for sh in ('dash', 'bash'):
                r = subprocess.run([sh, HELPER], env=env, capture_output=True, text=True)
                self.assertEqual((r.returncode, r.stderr), (0, ''))
                self.assertEqual(len(r.stdout.splitlines()), 1, r.stdout)
                outs.append(r.stdout.strip())
        self.assertEqual(outs[0], 'JNR_ARGUS_EXIT v=1 result=none code=none status=none inv=none')
        self.assertEqual(outs[2], 'JNR_ARGUS_EXIT v=1 result=invalid code=invalid status=invalid inv=invalid')
        self.assertEqual(outs[4], 'JNR_ARGUS_EXIT v=1 result=success code=killed status=TERM inv=%s' % INV0)
        self.assertEqual(len(set(outs[0::2]) ^ set(outs[1::2])), 0)              # dash == bash
        w, clk, fs = mk14([(0, ustate(INV0))])
        for o in outs[0::2] + ['JNR_ARGUS_EXIT v=1 result=', 'JNR_ARGUS_EXIT v=1 code=exited status=x inv=%s' % INV0]:
            w.on_line(exitrec(o))
            clk.t += 1
        out = w.out.getvalue()
        self.assertNotIn('ARGWD.crash', out)
        self.assertEqual(out.count('ARGWD.exit result=IGNORED reason=unparsed_'), 4, out)
        self.assertIn('unparsed_exit_none_status_none_result_none', out)
        self.assertIn('unparsed_exit_invalid_status_invalid_result_invalid', out)
        self.assertIn('unparsed_exit_exited_status_x_result_none', out)
        self.assertEqual(w.last_exit['code'], 'exited')

    def test_exit_line_alone_records_and_shim_after_is_attributed(self):
        """Core policy without the shim line first: the exit line (dumped) is the RECORD; a later shim line of the same
        crash is ATTRIBUTED; a PID1 exit record after it only confirms. killed/KILL alone (fast policy without its shim
        line, or an external kill -9) is no crash."""
        w, clk, fs = mk14([(0, ustate(INV0))])
        w.on_line(dict(exitrec(EXIT_DUMP % INV0, INV0), __MONOTONIC_TIMESTAMP=str(int(1000.02e6))))
        clk.t += 0.5
        w.on_line(dict(shim(INV0), __MONOTONIC_TIMESTAMP=str(int(1000.0e6))))       # written before the exit, processed later
        clk.t += 0.1
        w.on_line(p1(wdm.MID_EXIT, EXIT_CODE='dumped', EXIT_STATUS='11', INVOCATION_ID=INV0))
        out = w.out.getvalue()
        self.assertEqual(out.count('ARGWD.crash result=RECORD reason=exit_dumped_status_SEGV_result_core-dump_source_exit'), 1, out)
        self.assertIn('ARGWD.crash result=ATTRIBUTED reason=sig_SEGV_code_1_'
                      'policy_fast_source_shim_after_exit', out)
        self.assertEqual(out.count('ARGWD.crash result=RECORD'), 1, out)
        self.assertEqual((w.last_crash['source'], w.last_crash['pid1']), ('exit+shim', 'dumped_11'))
        w2, clk2, _ = mk14([(0, ustate(INV0))])
        for t in (EXIT_KILL % INV0, 'JNR_ARGUS_EXIT v=1 result=exit-code code=exited status=1 inv=%s' % INV0,
                  'JNR_ARGUS_EXIT v=1 result=success code=killed status=TERM inv=%s' % INV0):
            w2.on_line(exitrec(t))
        self.assertEqual(w2.out.getvalue(), '')

    def test_exit_line_in_own_stop_window_ignored(self):
        w, clk, fs = mk14([(0, ustate(INV0))])
        w.own_stops = [[clk.t - 1, None]]
        w.on_line(exitrec('JNR_ARGUS_EXIT v=1 result=core-dump code=dumped status=ABRT inv=%s' % INV0))
        self.assertIn('ARGWD.crash result=IGNORED reason=exit_dumped_status_ABRT_result_core-dump_argwd_own_stop', w.out.getvalue())
        self.assertIsNone(w.crash)

    def test_restart_storm(self):
        """Five crashes 1.5 s apart, each restarted after RestartSec=1s, then the start limit: RECOVERED x4 from the unit
        state, the last one UNRECOVERED after UNRECOVERED_S once the unit is failed; one RECORD per crash; no restart
        job, quarantine or HOLD (logging only)."""
        seq, at, invs = [(0, ustate('%032x' % 0, start=900.0))], [], ['%032x' % i for i in range(6)]
        T = 1001.0
        for i in range(5):
            tc = T + 1.5 * i
            at += [(tc, shim(invs[i], pid=100 + i)), (tc + 0.02, exitrec(EXIT_KILL % invs[i], invs[i]))]
            seq += [(tc, ustate(invs[i], act='deactivating', sub='stop-post', pid=0, nr=i, start=tc - 0.4))]
            if i < 4:
                seq += [(tc + 0.03, ustate(invs[i], act='activating', sub='auto-restart', pid=0, nr=i, start=tc - 0.4)),
                        (tc + 1.1, ustate(invs[i + 1], pid=101 + i, nr=i + 1, start=tc + 1.1))]
            else:
                seq += [(tc + 0.03, ustate(invs[i], act='failed', sub='failed', pid=0, nr=i, start=tc - 0.4, res='start-limit-hit'))]
        w, clk, fs = mk14(seq)
        run14(w, clk, 20, at=at)
        out = w.out.getvalue()
        self.assertEqual(out.count('ARGWD.crash result=RECORD'), 5, out)
        rv = self.steps(w, 'crash result=RECOVERED')
        self.assertEqual(len(rv), 4, out)
        self.assertTrue(all('_recovered_unitstate_' in l and 'outage_s_1.1_' in l for l in rv), rv)
        self.assertIn('ARGWD.crash result=UNRECOVERED reason=unit_failed_failed_result_start-limit-hit_n_restarts_4_', out)
        self.assertNotIn('SUPERSEDED', out)
        self.assertFalse([l for l in out.splitlines() if 'restart result=' in l or 'hold result=' in l or 'quarantine' in l], out)

    def test_storm_missed_start_is_closed_by_the_next_crash(self):
        """Polling off between the crashes (the start of invocation 1 is never polled while active): the crash of
        invocation 1 makes a synchronous poll; its state (still invocation 1, deactivating) gives the start for the
        open crash of invocation 0. A state of a third invocation cannot: SUPERSEDED, outage unmeasured."""
        for third, want in ((False, 'RECOVERED'), (True, 'SUPERSEDED')):
            seq = [(0, ustate(INV0, start=900.0)), (1001.0, ustate(INV0, act='activating', sub='auto-restart', pid=0, start=900.0))]
            seq += [(1002.3, ustate(INV1, act='deactivating', sub='stop-post', pid=0, nr=1, start=1002.1))]
            if third:
                seq[-1] = (1002.3, ustate(INV2, pid=300, nr=2, start=1002.25))
            w, clk, fs = mk14(seq, unit_fast=50)                   # the fast poll never comes before the next crash
            run14(w, clk, 1.1, at=[(1001.0, shim(INV0))])
            run14(w, clk, 2, at=[(1002.4, shim(INV1, pid=101))])
            out = w.out.getvalue()
            self.assertEqual(out.count('ARGWD.crash result=RECORD'), 2, out)
            if want == 'RECOVERED':
                self.assertIn('ARGWD.crash result=RECOVERED reason=outage_s_1.1_source_shim_scheduled_none_n_restarts_1_recovered_unitstate', out)
            else:
                self.assertIn('ARGWD.crash result=SUPERSEDED reason=next_crash_of_invocation_bbbbbbbb_1.4s_after_outage_unmeasured', out)
            self.assertEqual(w.crash['inv'], INV1)

    def test_start_before_the_crash_or_same_invocation_is_not_recovery(self):
        w, clk, fs = mk14([(0, ustate(INV0, start=1000.5))])
        run14(w, clk, 3, at=[(1001.0, shim(INV0))])                           # still the crashed invocation, start before
        self.assertNotIn('RECOVERED', w.out.getvalue())
        self.assertIsNotNone(w.crash)
        w, clk, fs = mk14([(0, ustate(INV1, start=1000.5))])                  # new id but started before the crash
        run14(w, clk, 3, at=[(1001.0, shim(INV0))])
        self.assertNotIn('RECOVERED', w.out.getvalue())

    def test_no_invocation_id_uses_nrestarts_or_mainpid(self):
        seq = [(0, ustate('', pid=100, nr=3, start=900.0)), (1002.0, ustate('', pid=100, nr=4, start=1002.0))]
        w, clk, fs = mk14(seq)
        run14(w, clk, 3, at=[(1001.0, {'MESSAGE': C2_SHIM.replace('pid=4321', 'pid=100')})])
        self.assertIn('outage_s_1.0_source_shim_scheduled_none_n_restarts_4_recovered_unitstate', w.out.getvalue())

    def test_clock_base_poll_fallback(self):
        seq, st = self.restartsec_seq()
        w, clk, fs = mk14(seq)
        w.same_clock = False
        run14(w, clk, 4, at=[(1001.0, shim(INV0))])
        rv = self.steps(w, 'crash result=RECOVERED')
        self.assertIn('_recovered_unitstate_start_poll_poll_lag_s_0.00', rv[0])
        self.assertGreaterEqual(w.last_crash['outage_s'], st - 1001.0)
        # live default: time.monotonic is CLOCK_MONOTONIC, the clock of ExecMainStartTimestampMonotonic
        w2 = wdm.Watchdog(wdm.Config(), out=io.StringIO(), system=FakeSys(Clock()))
        self.assertTrue(w2.same_clock)
        self.assertIn('CLOCK_MONOTONIC', time.get_clock_info('monotonic').implementation)

    def test_unit_failed_unrecovered_and_unreadable_state(self):
        w, clk, fs = mk14([(0, ustate(INV0, start=900.0)),
                           (1001.05, ustate(INV0, act='failed', sub='failed', pid=0, start=900.0, res='signal'))], unrecovered=5)
        run14(w, clk, 4, at=[(1001.0, shim(INV0))])
        self.assertNotIn('UNRECOVERED', w.out.getvalue())
        run14(w, clk, 3)
        self.assertIn('ARGWD.crash result=UNRECOVERED reason=unit_failed_failed_result_signal_n_restarts_0_', w.out.getvalue())
        self.assertIsNone(w.crash)
        w, clk, fs = mk14([])
        run14(w, clk, 3)
        self.assertEqual(w.out.getvalue().count('ARGWD.unit result=RECORD reason=state_unreadable'), 1)

    def test_auto_restart_without_crash_record(self):
        """An NRestarts rise with no crash RECORD (e.g. exit-code failure): STEP unit RECORD after 5 s with the last exit
        facts; a crash line that arrives within the 5 s (journal lag) attributes it instead."""
        seq = [(0, ustate(INV0, nr=0, start=900.0)), (1002.0, ustate(INV1, nr=1, start=1002.0))]
        w, clk, fs = mk14(seq)
        run14(w, clk, 10, at=[(1001.0, exitrec('JNR_ARGUS_EXIT v=1 result=exit-code code=exited status=1 inv=%s' % INV0))])
        self.assertIn('ARGWD.unit result=RECORD reason=auto_restart_without_crash_record_n_restarts_1_last_exit_exited_1_exit-code',
                      w.out.getvalue())
        w, clk, fs = mk14(seq)
        late = dict(shim(INV0), __MONOTONIC_TIMESTAMP=str(int(1001.0e6)))       # written at 1001, processed at 1004
        run14(w, clk, 10, at=[(1004.0, late)])
        out = w.out.getvalue()
        self.assertNotIn('unit result=', out)
        self.assertIn('recovered_unitstate', out)

    def test_host_systemd255_sequence(self):
        """The recorded systemd 255 sequence (RestartSec=1s, three SIGKILL crashes): one RECORD and one RECOVERED
        (recovered_unitstate) per crash, outage = the next ExecMainStartTimestampMonotonic - the exit time, the exit
        line of each crash confirms it; nothing else."""
        exits = [1002.719243, 1005.283235, 1007.850827]
        invs = [st['InvocationID'] for _, st in SD255_KILL]
        invs = sorted(set(invs), key=invs.index)
        at = []
        for i, t in enumerate(exits):
            at.append((t + 0.01, dict(shim(invs[i], pid=int(SD255_KILL[3 * i][1]['MainPID'])),
                                      __MONOTONIC_TIMESTAMP=str(int(round(t * 1e6))))))
            at.append((t + 0.03, dict(exitrec(EXIT_KILL % invs[i], invs[i]), __MONOTONIC_TIMESTAMP=str(int(round((t + 0.03) * 1e6))))))
        w, clk, fs = mk14([(0, SD255_KILL[0][1])] + SD255_KILL)
        run14(w, clk, 10, dt=0.02, at=at)
        out = w.out.getvalue()
        self.assertEqual(out.count('ARGWD.crash result=RECORD'), 3, out)
        rv = self.steps(w, 'crash result=RECOVERED')
        self.assertEqual([re.search(r'outage_s_([\d.]+)_.*_n_restarts_(\d)_recovered_unitstate_start_execmain_', l).groups() for l in rv],
                         [('1.1', '1'), ('1.1', '2'), ('1.0', '3')], out)
        self.assertEqual(w.last_crash['outage_s'], round(1008.888188 - 1007.850827, 3))
        self.assertEqual(w.last_crash['exit'], 'exit_killed_status_KILL_result_signal')
        self.assertEqual(len(out.splitlines()), 6, out)

    def test_stub_systemctl_show_parse(self):
        """System.unit_state() through a stub systemctl on PATH: key=value lines (unknown keys ignored), the exact
        property list, None on a non-zero exit."""
        d = tempfile.mkdtemp()
        log = os.path.join(d, 'argv')
        open(os.path.join(d, 'systemctl'), 'w').write(
            '#!/bin/sh\necho "$@" > %s\n[ -e %s/fail ] && exit 1\n'
            'printf "NRestarts=2\\nInvocationID=%s\\nMainPID=4242\\nActiveState=active\\nSubState=running\\nResult=success\\n'
            'ExecMainStartTimestampMonotonic=123456789\\nOther=x\\n"\n' % (log, d, INV1))
        os.chmod(os.path.join(d, 'systemctl'), 0o755)
        old = os.environ['PATH']
        os.environ['PATH'] = d + ':' + old
        try:
            sysm = wdm.System(wdm.Config())
            st = sysm.unit_state()
            self.assertEqual(open(log).read().split(), ['show', '-p', ','.join(wdm.UNIT_PROPS), 'nvargus-daemon.service'])
            self.assertEqual(st, {'NRestarts': '2', 'InvocationID': INV1, 'MainPID': '4242', 'ActiveState': 'active',
                                  'SubState': 'running', 'Result': 'success', 'ExecMainStartTimestampMonotonic': '123456789'})
            open(os.path.join(d, 'fail'), 'w').write('')
            self.assertIsNone(sysm.unit_state())
        finally:
            os.environ['PATH'] = old
        self.assertEqual(wdm.UNIT_PROPS, ('NRestarts', 'InvocationID', 'MainPID', 'ActiveState', 'SubState', 'Result',
                                          'ExecMainStartTimestampMonotonic'))

    def test_replay_and_offline_never_poll(self):
        """Replays and the mk()/mk4() fixtures never call systemctl show (unit_poll is set by main() only)."""
        w, clk, fs = mk4()
        fs.unit_state = lambda: self.fail('polled')
        run4(w, clk, fs, 5)
        st = V112.replay(self, c2_journal(True))
        self.assertFalse([l for l in st if 'unit result=' in l or 'recovered_unitstate' in l], st)
        self.assertEqual(len([l for l in st if 'RECOVERED' in l and l.endswith('_recovered_pid1')]), 1, st)

    def test_replay_text_with_exit_lines(self):
        """A text journal of the console-target shape (shim line, exit line, no PID1 line) replays to one RECORD with
        the exit confirmation and no RECOVERED (a replay has no unit state); the exit line alone (core policy) is the
        RECORD source exit."""
        L = [(t, i, m) for t, i, m in C2_START] + [(101.5, 'nvargus-daemon[4321]', C2_SHIM),
                                                   (101.52, 'jnr-argus-exit[2229700]', EXIT_KILL % INV0)]
        st = V112.replay(self, ''.join('[%11.6f] jetson %s: %s\n' % x for x in L), pid1=False)
        self.assertEqual(len([l for l in st if 'crash result=RECORD' in l]), 1, st)
        self.assertFalse([l for l in st if 'RECOVERED' in l or 'exit result=' in l], st)
        self.assertIn('records_5_restarts_0', st[-1])                 # 3 daemon lines, shim, exit
        L = [(t, i, m) for t, i, m in C2_START] + [(123.6, 'jnr-argus-exit[2229700]', EXIT_DUMP % INV0)]
        st = V112.replay(self, ''.join('[%11.6f] jetson %s: %s\n' % x for x in L), pid1=False)
        self.assertIn('ARGWD.crash result=RECORD reason=exit_dumped_status_SEGV_result_core-dump_source_exit', '\n'.join(st))

    def test_r2_poll_only_when_pending(self):
        """No 1 s live poll. Idle: one poll at start, then one per UNIT_IDLE_S (60 s); an exit line opens
        a UNIT_WATCH_S window of UNIT_POLL_S polls (the NRestarts check), which then ends; a crash RECORD polls fast."""
        w, clk, fs = mk14([(0, ustate(INV0, nr=0, start=900.0))])
        run14(w, clk, 130)
        self.assertEqual(len(fs.polls), 3, fs.polls)                           # 1000.05, 1060.05, 1120.05
        self.assertAlmostEqual(fs.polls[1] - fs.polls[0], 60.0, places=3)
        n = len(fs.polls)
        run14(w, clk, 40, at=[(1135.0, exitrec('JNR_ARGUS_EXIT v=1 result=success code=killed status=TERM inv=%s' % INV0, INV0))])
        win = [t for t in fs.polls[n:] if t <= 1135.0 + 15 + 1e-6]
        self.assertTrue(15 <= len(win) <= 16, fs.polls[n:])                     # 1 s polls inside the 15 s window
        self.assertFalse([t for t in fs.polls[n:] if 1151.0 < t <= 1170.0], fs.polls[n:])   # then idle again
        self.assertEqual(w.out.getvalue(), '')
        # the timeout of one call is UNIT_TIMEOUT_S (3 s), not 10 s
        src = open(os.path.join(S, 'jnr-argus-watchdog')).read()
        self.assertIn("capture_output=True, text=True, timeout=self.cfg.unit_timeout)", src)
        self.assertEqual((wdm.Config().unit_idle, wdm.Config().unit_watch, wdm.Config().unit_stale, wdm.Config().unit_timeout),
                         (60.0, 15.0, 60.0, 3.0))

    def test_r2_idle_poll_attributes_by_previous_poll(self):
        """An NRestarts rise first seen by an idle poll (no exit line, e.g. a missing helper) is attributed to a crash
        RECORD made since the previous poll, however long ago; without one it is the unit RECORD."""
        seq = [(0, ustate(INV0, nr=0, start=900.0)), (1002.0, ustate(INV1, nr=1, start=1002.0, pid=101))]
        w, clk, fs = mk14(seq, unit_fast=500)            # the open crash's fast poll does not come before the idle one
        run14(w, clk, 75, at=[(1001.0, dict(shim(INV0), __MONOTONIC_TIMESTAMP=str(int(1001.0e6))))])
        self.assertNotIn('unit result=', w.out.getvalue())
        w, clk, fs = mk14(seq)
        run14(w, clk, 75)
        self.assertIn('ARGWD.unit result=RECORD reason=auto_restart_without_crash_record_n_restarts_1_last_exit_none', w.out.getvalue())

    def test_r2_stale_bounded_close(self):
        """A shim record with the unit unchanged (same invocation, the main process still running):
        STALE after UNIT_STALE_S, then idle polling (not 5 Hz for ever); a non-main pid of the same invocation is STALE
        at the first poll; a record timed after the next start is STALE, not RECOVERED."""
        w, clk, fs = mk14([(0, ustate(INV0, pid=100, start=900.0))])
        run14(w, clk, 120, at=[(1001.0, dict(shim(INV0, pid=100), __MONOTONIC_TIMESTAMP=str(int(1001.0e6))))])
        out = w.out.getvalue()
        self.assertIn('ARGWD.crash result=STALE reason=open_60s_unit_active_running_source_shim_outage_unmeasured', out)
        self.assertIsNone(w.crash)
        self.assertEqual(w.wait_s(), 1.0)
        self.assertLess(len(fs.polls), 320, len(fs.polls))                     # 60 s of 5 Hz, then idle
        self.assertEqual(len([t for t in fs.polls if t > 1062.0]), 0, fs.polls[-5:])
        self.assertEqual(w.last_crash['recovered'], 'stale')
        w, clk, fs = mk14([(0, ustate(INV0, pid=100, start=900.0))])
        run14(w, clk, 2, at=[(1001.0, dict(shim(INV0, pid=4242), __MONOTONIC_TIMESTAMP=str(int(1001.0e6))))])
        self.assertIn('ARGWD.crash result=STALE reason=crash_pid_4242_not_mainpid_100_same_invocation_source_shim', w.out.getvalue())
        w, clk, fs = mk14([(0, ustate(INV1, pid=101, nr=1, start=1000.5))])
        run14(w, clk, 2, at=[(1001.0, dict(shim(INV0, pid=100), __MONOTONIC_TIMESTAMP=str(int(1001.0e6))))])
        self.assertIn('ARGWD.crash result=STALE reason=new_invocation_started_0.50s_before_crash_record_source_shim', w.out.getvalue())
        self.assertNotIn('RECOVERED', w.out.getvalue())

    def test_r2_no_unrecovered_in_own_stop_window(self):
        """A shim crash inside the watchdog's own stop/sensor window, the unit dead longer than UNRECOVERED_S by
        design: no UNRECOVERED; the watchdog's later start is the RECOVERED."""
        seq = [(0, ustate(INV0, start=900.0)), (1001.05, ustate(INV0, act='inactive', sub='dead', pid=0, start=900.0)),
               (1012.0, ustate(INV1, pid=101, start=1012.0))]
        w, clk, fs = mk14(seq, unrecovered=5)
        w.own_stops = [[1000.5, None]]                                       # the watchdog's restart job stopped the unit
        run14(w, clk, 9, at=[(1001.0, dict(shim(INV0), __MONOTONIC_TIMESTAMP=str(int(1001.0e6))))])
        w.own_stops[-1][1] = 1009.0                                         # its sensor gate ended; +5 s window
        run14(w, clk, 5)
        out = w.out.getvalue()
        self.assertNotIn('UNRECOVERED', out)
        self.assertIn('ARGWD.crash result=RECOVERED reason=outage_s_11.0_source_shim_', out)
        # the same down time outside any own window is UNRECOVERED
        w, clk, fs = mk14(seq[:2], unrecovered=5)
        run14(w, clk, 8, at=[(1001.0, dict(shim(INV0), __MONOTONIC_TIMESTAMP=str(int(1001.0e6))))])
        self.assertIn('ARGWD.crash result=UNRECOVERED reason=unit_inactive_dead_', w.out.getvalue())

    def test_r3_one_dedup_window(self):
        """A dumped exit line processed before the shim line of the same invocation, whose receive
        time is 10 ms later, is one crash (ATTRIBUTED, not a second RECORD); every match uses DEDUP_EARLY_S/LATE_S."""
        for first, second in ((exitrec(EXIT_DUMP % INV0, INV0), shim(INV0)), (shim(INV0), exitrec(EXIT_DUMP % INV0, INV0))):
            seq, st = self.restartsec_seq()
            w, clk, fs = mk14(seq)
            run14(w, clk, 4, at=[(1001.0, first), (1001.01, second)])
            out = w.out.getvalue()
            self.assertEqual(out.count('ARGWD.crash result=RECORD'), 1, out)
            self.assertEqual(out.count('ARGWD.crash result=RECOVERED'), 1, out)
        seq, st = self.restartsec_seq()
        w, clk, fs = mk14(seq)
        run14(w, clk, 4, at=[(1001.0, exitrec(EXIT_DUMP % INV0, INV0)), (1001.01, shim(INV0))])
        self.assertIn('ARGWD.crash result=ATTRIBUTED reason=sig_SEGV_code_1_'
                      'policy_fast_source_shim_after_exit', w.out.getvalue())
        self.assertEqual((wdm.DEDUP_EARLY_S, wdm.DEDUP_LATE_S), (5.0, 60.0))
        self.assertTrue(wdm.Watchdog.same_crash_t(100.0, 95.0) and wdm.Watchdog.same_crash_t(100.0, 160.0))
        self.assertFalse(wdm.Watchdog.same_crash_t(100.0, 94.9) or wdm.Watchdog.same_crash_t(100.0, 160.1))
        src = open(os.path.join(S, 'jnr-argus-watchdog')).read()
        self.assertNotIn("lc['t'] - 60 <= t", src)
        self.assertNotIn("-5 <= t - ", src)
        # a second shim line of the same pid (another thread) is the same crash; another pid is not deduplicated
        seq, st = self.restartsec_seq()
        w, clk, fs = mk14(seq)
        run14(w, clk, 4, at=[(1001.0, shim(INV0)), (1001.005, {'MESSAGE': C2_SHIM.replace('pid=4321', 'pid=100')})])
        out = w.out.getvalue()
        self.assertEqual(out.count('ARGWD.crash result=RECORD'), 1, out)
        self.assertIn('source_shim_second_line_pid_100', out)
        self.assertNotIn('SUPERSEDED', out)

    def test_r3_no_second_record_after_stale(self):
        """A 70 s core dump: STALE at 60 s, then the dumped exit line of the same invocation is
        ATTRIBUTED late_stop (no second RECORD, no RECOVERED with a 1 s outage) and the NRestarts rise is attributed."""
        seq4 = [(0, ustate(INV0, start=900.0, pid=100)),
                (1071.0, ustate(INV0, act='deactivating', sub='stop-post', pid=0, start=900.0, res='core-dump')),
                (1072.1, ustate(INV1, pid=200, nr=1, start=1072.1))]
        w, clk, fs = mk14(seq4)
        run14(w, clk, 80, at=[(1001.0, shim(INV0, pid=100)), (1071.05, exitrec(EXIT_DUMP % INV0, INV0))])
        out = w.out.getvalue()
        self.assertEqual(out.count('ARGWD.crash result=RECORD'), 1, out)
        self.assertNotIn('RECOVERED', out)
        self.assertNotIn('unit result=', out)
        self.assertIn('ARGWD.crash result=STALE reason=open_60s_unit_active_running_source_shim_outage_unmeasured', out)
        self.assertIn('ARGWD.crash result=ATTRIBUTED reason=exit_dumped_status_SEGV_result_core-dump_late_stop_70s_after_stale_'
                      'crash_outage_unmeasured', out)
        self.assertEqual((w.last_crash['stale'], w.last_crash['exit']), ('timeout', 'exit_dumped_status_SEGV_result_core-dump'))
        # the same with the stop record (journal time 60.5 s after the crash) processed before the tick that would
        # close the crash STALE: the stop record's own stale check closes it first
        w, clk, fs = mk14(seq4)
        late = dict(exitrec(EXIT_DUMP % INV0, INV0), __MONOTONIC_TIMESTAMP=str(int(1061.5e6)))
        run14(w, clk, 80, at=[(1001.0, shim(INV0, pid=100)), (1061.0, late)])
        out = w.out.getvalue()
        self.assertEqual(out.count('ARGWD.crash result=RECORD'), 1, out)
        self.assertNotIn('RECOVERED', out)
        # a PID1 dumped record after STALE: likewise
        w, clk, fs = mk14(seq4)
        run14(w, clk, 80, at=[(1001.0, shim(INV0, pid=100)),
                              (1071.05, p1(wdm.MID_EXIT, EXIT_CODE='dumped', EXIT_STATUS='11', INVOCATION_ID=INV0))])
        out = w.out.getvalue()
        self.assertEqual(out.count('ARGWD.crash result=RECORD'), 1, out)
        self.assertIn('pid1_exit_dumped_status_11_late_stop_70s_after_stale', out)
        # a non-main process's STALE crash: the main process's later crash is a new RECORD
        seqn = [(0, ustate(INV0, start=900.0, pid=100)),
                (1030.0, ustate(INV0, act='deactivating', sub='stop-post', pid=0, start=900.0, res='core-dump')),
                (1031.1, ustate(INV1, pid=200, nr=1, start=1031.1))]
        w, clk, fs = mk14(seqn)
        run14(w, clk, 40, at=[(1001.0, shim(INV0, pid=4242)), (1030.05, exitrec(EXIT_DUMP % INV0, INV0))])
        out = w.out.getvalue()
        self.assertIn('crash_pid_4242_not_mainpid_100_same_invocation', out)
        self.assertEqual(out.count('ARGWD.crash result=RECORD'), 2, out)
        self.assertEqual(out.count('ARGWD.crash result=RECOVERED'), 1, out)

    def test_r3_poll_clock_needs_restart(self):
        """With the poll clock, a shim line without invocation id from a non-main pid is not
        RECOVERED while nothing restarted (it goes STALE); a real restart still is."""
        seq2 = [(0, ustate(INV0, start=900.0, pid=100))]
        w, clk, fs = mk14(seq2)
        w.same_clock = False
        run14(w, clk, 3, at=[(1001.0, {'MESSAGE': C2_SHIM.replace('pid=4321', 'pid=555')})])
        self.assertNotIn('RECOVERED', w.out.getvalue())
        run14(w, clk, 60)
        self.assertIn('ARGWD.crash result=STALE', w.out.getvalue())
        self.assertNotIn('RECOVERED', w.out.getvalue())
        for seq in ([(0, ustate('', pid=100, nr=3, start=900.0)), (1002.0, ustate('', pid=101, nr=4, start=1002.0))],
                    [(0, ustate('', pid=100, nr=3, start=900.0)), (1002.0, ustate('', pid=101, nr=3, start=1002.0))]):
            w, clk, fs = mk14(seq)
            w.same_clock = False
            run14(w, clk, 3, at=[(1001.0, {'MESSAGE': C2_SHIM.replace('pid=4321', 'pid=100')})])
            self.assertIn('_recovered_unitstate_start_poll_', w.out.getvalue())
        # the unit already in a new invocation at the RECORD (delivered late): STALE, not RECOVERED
        w, clk, fs = mk14([(0, ustate(INV1, pid=101, nr=1, start=1000.5))])
        w.same_clock = False
        run14(w, clk, 2, at=[(1001.0, shim(INV0, pid=100))])
        self.assertIn('ARGWD.crash result=STALE reason=new_invocation_before_crash_record_poll_clock', w.out.getvalue())
        self.assertNotIn('RECOVERED', w.out.getvalue())

    def test_r3_unreadable_state_reset(self):
        """Unreadable -> readable again is a RECORD, and a later unreadable state a new RECORD."""
        w, clk, fs = mk14([])
        seq = [(1000.0, None), (1010.0, ustate(INV0, start=900.0)), (1020.0, None)]
        fs.unit_state = lambda: (lambda c: None if c is None else dict(c))(
            [st for t, st in seq if t <= clk.t + 1e-9][-1])
        w.cfg.unit_idle = 1
        run14(w, clk, 30)
        out = w.out.getvalue()
        self.assertEqual(out.count('ARGWD.unit result=RECORD reason=state_unreadable'), 2, out)
        self.assertEqual(out.count('ARGWD.unit result=RECORD reason=state_readable_again_after_'), 1, out)

    def build_debs(self):
        """Run build-debs.sh on a scratch copy of examples/argwd; returns the output directory."""
        import shutil
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        tree = os.path.join(root, 'argwd')
        shutil.copytree(A, tree, ignore=shutil.ignore_patterns('__pycache__'))
        os.makedirs(os.path.join(root, 'nano_reborn_sdk', 'tools'))
        shutil.copy2(RUNNER, os.path.join(root, 'nano_reborn_sdk', 'tools'))
        o = os.path.join(root, 'out')
        subprocess.run(['bash', os.path.join(tree, 'build-debs.sh'), o], check=True, capture_output=True, env=dict(os.environ, JNR_PRIMARY=PRIMARY))
        return o

    @TOOLCHAIN
    def test_v1016_debs(self):
        """build-debs.sh says the version of the package; the watchdog deb carries the 56 drop-in (ExecStopPost=- only)
        and the 0755 helper."""
        import tarfile
        with open(os.path.join(A, 'build-debs.sh')) as f:
            script_v = re.search(r'^P=.*; V=(\S+)$', f.read(), re.M).group(1)
        self.assertEqual((DEB_V, script_v), ('1.0.18', '1.0.18'))
        o = self.build_debs()
        deb = os.path.join(o, 'jnr-argus-watchdog_%s_all.deb' % DEB_V)
        c = subprocess.run(['dpkg-deb', '-c', deb], capture_output=True, text=True).stdout
        h = [l for l in c.splitlines() if l.endswith('./usr/libexec/jnr-argus-watchdog/jnr-argus-exit')]
        self.assertEqual(len(h), 1, c)
        self.assertTrue(h[0].startswith('-rwxr-xr-x root/root'), h)
        tf = tarfile.open(fileobj=io.BytesIO(subprocess.run(['dpkg-deb', '--fsys-tarfile', deb], capture_output=True).stdout))
        conf = tf.extractfile('./usr/lib/systemd/system/nvargus-daemon.service.d/56-jnr-argus-exit.conf').read().decode()
        self.assertEqual([l for l in conf.splitlines() if l and not l.startswith('#')],
                         ['[Service]', 'ExecStopPost=-/usr/libexec/jnr-argus-watchdog/jnr-argus-exit'])
        self.assertEqual(tf.extractfile('./usr/libexec/jnr-argus-watchdog/jnr-argus-exit').read(), open(HELPER, 'rb').read())


def ktmo(sp, armed_ms, isp=False, ch=None):
    """A host1x timeout line with its syncpoint and arming age (format of kernel/patches/bsp-7.2/0168)"""
    c, dev = ('7', '54600000.isp') if isp else ('10', '54080000.vi')
    ch = c if ch is None else str(ch)
    tail = '' if armed_ms is None else ', armed %d ms before the timeout work ran, host1x.timeout_dump=1 (BSP 0168)' % armed_ms
    return KT('tegra-host1x 50000000.host1x: timeout: channel %s (%s), syncpt %d value 0 threshold 1%s' % (ch, dev, sp, tail))


def kfollow(ch=9):
    """The recovery dump's follow-on line for another channel of the engine (kernel/patches/bsp-7.2/0172): no syncpt, no arming"""
    return KT('tegra-host1x 50000000.host1x: timeout: channel %d (54080000.vi) has an engine method in flight: CBSTAT '
              '00300000 (class 30 offset 0000) FIFOSTAT 80100000; no engine register access before the probe (BSP 0172)' % ch)


def run9(w, clk, fs, secs, grow=(), inflight=(), lines=None):
    """run4 with CAM0 jobs in flight (max = min + 1 on `inflight`) and optional per-second kernel lines"""
    for k in range(int(secs)):
        clk.t += 1
        for i in grow:
            fs.val[i] += 30
        for i in inflight:
            fs.mx[i] = fs.val[i] + 1
        if lines and k in lines:
            w.on_line(lines[k])
        w.tick()


class V109(unittest.TestCase):
    """The drain gate with work in flight, and kernel timeouts while a sensor is quarantined."""

    def poisoned(self, w, clk, fs, grow=(31,), inflight=(31,)):
        refuse(w, K_PRE8)
        run9(w, clk, fs, 5, grow=grow, inflight=inflight)
        w.on_line(ktmo(53, 10000))
        run9(w, clk, fs, 3, grow=grow, inflight=inflight)
        w.on_line(FORCED)
        return clk.t

    def gate(self, w):
        r = [d for d in w.decisions if 'restart result=RECORD' in d]
        return r[0] if r else None

    # ---- drain gate
    def test_c1_same_live_stream_non_poisoned_job_unchanged(self):
        # the same drain gate for any other job: CAM0's in-flight job blocks until DRAIN_MAX_S
        w, clk, fs = mk8()
        run9(w, clk, fs, 2, grow=(31, 34), inflight=(31,))
        w.on_line(CRIT)
        run9(w, clk, fs, 59, inflight=(31,))
        self.assertEqual(starts(fs), 0)
        run9(w, clk, fs, 25, inflight=(31,))
        self.assertEqual(starts(fs), 1)
        self.assertIn('gates_drain_queue_not_drained_6', self.gate(w))

    def test_c1_kernel_lines_keep_f0_wait_to_60s(self):
        # VI/ISP timeouts every 5 s -> no poisoned restart before DRAIN_MAX_S
        w, clk, fs = mk8()
        t0 = self.poisoned(w, clk, fs)
        lines = {k: ktmo(60 + k, None, isp=True) for k in range(0, 70, 5)}
        run9(w, clk, fs, 55, grow=(31,), inflight=(31,), lines=lines)
        self.assertEqual(starts(fs), 0)
        run9(w, clk, fs, 8, grow=(31,), inflight=(31,))
        self.assertEqual(starts(fs), 1)
        self.assertIn('gates_drain_queue_not_drained_6', self.gate(w))
        self.assertGreaterEqual(clk.t - t0, 60)

    # ---- quarantined sensor
    def quarantined(self, grow=(31,)):
        """Restart, CAM1 (8-0010) refuses at R + 2 -> QUARANTINED; returns the refusal time"""
        w, clk, fs = mk8()
        refuse(w, K_PRE8)
        run4(w, clk, fs, 5, grow=(31,))
        restart4(w, clk, fs)
        run4(w, clk, fs, 2, grow=grow)
        tr = clk.t
        refuse(w, K_PRE8)
        self.assertTrue(any('sensor_fault result=QUARANTINED reason=8-0010_' in d for d in w.decisions))
        return w, clk, fs, tr

    def test_c2_no_arming_age_counts(self):
        w, clk, fs, tr = self.quarantined()
        run4(w, clk, fs, 10, grow=(31,))
        w.on_line(K_VI.copy() if False else ktmo(53, None))
        w.on_line(ktmo(16, None, isp=True))
        self.assertTrue(any('restart result=FAIL reason=probation_timeout_' in d for d in w.decisions))
        self.assertIsNotNone(w.temp)
        self.assertEqual(len(w.temps), 1)

    def test_c2_arming_far_from_refusal_counts(self):
        w, clk, fs, tr = self.quarantined()
        run4(w, clk, fs, 10, grow=(31,))
        w.on_line(ktmo(53, int((clk.t - tr) * 1000) - 1500))   # armed 1.5 s after the refusal
        w.on_line(ktmo(16, int((clk.t - tr) * 1000) + 1500, isp=True))
        self.assertTrue(any('restart result=FAIL reason=probation_timeout_' in d for d in w.decisions))
        self.assertFalse(any('ARGWD.timeout result=RECORD' in d for d in w.decisions))

    def test_c2_healthy_sensor_not_streaming_counts(self):
        # the healthy CAM0's new session never delivers a frame -> nothing is attributed
        w, clk, fs, tr = self.quarantined(grow=())
        run4(w, clk, fs, 10)
        w.on_line(ktmo(53, int((clk.t - tr) * 1000) - 20))
        w.on_line(ktmo(16, int((clk.t - tr) * 1000) - 60, isp=True))
        self.assertTrue(any('restart result=FAIL reason=probation_timeout_' in d for d in w.decisions))
        self.assertFalse(any('ARGWD.timeout result=RECORD' in d for d in w.decisions))

    def test_c2_timing_out_syncpoint_is_not_a_healthy_stream(self):
        # only CAM1's own syncpoint (34) advances (by its recoveries): it does not count as the healthy stream
        w, clk, fs, tr = self.quarantined(grow=(34,))
        run4(w, clk, fs, 10, grow=(34,))
        w.on_line(ktmo(34, int((clk.t - tr) * 1000) - 20))
        w.on_line(ktmo(16, int((clk.t - tr) * 1000) - 60, isp=True))
        self.assertTrue(any('restart result=FAIL reason=probation_timeout_' in d for d in w.decisions))

    def test_c2_f0_hardware_fault_before_restart_blocks(self):
        w, clk, fs = mk8()
        w.on_line(K_121)                                       # hardware fault on 8-0010 before the restart
        refuse(w, K_PRE8)
        run4(w, clk, fs, 5, grow=(31,))
        restart4(w, clk, fs)
        clk.t += 2
        refuse(w, K_PRE8)
        self.assertTrue(any('quarantine result=REFUSED reason=hardware_fault_8-0010_i2c_m121' in d for d in w.decisions))
        self.assertTrue(w.hold.startswith('sensor_fault_'))
        self.assertFalse(any('ARGWD.timeout result=RECORD' in d for d in w.decisions))

    def test_c2_f0_hardware_fault_in_probation_not_attributed(self):
        w, clk, fs, tr = self.quarantined()
        run4(w, clk, fs, 5, grow=(31,))
        w.on_line(K_121)                                       # ignored as a quarantined sensor's event ...
        run4(w, clk, fs, 5, grow=(31,))
        w.on_line(ktmo(53, int((clk.t - tr) * 1000) - 20))     # ... but its chain is not attributed
        w.on_line(ktmo(16, int((clk.t - tr) * 1000) - 60, isp=True))
        self.assertFalse(any('ARGWD.timeout result=RECORD' in d for d in w.decisions))
        self.assertTrue(any('restart result=FAIL reason=probation_timeout_' in d for d in w.decisions))

    # ---- helper: a timeout attributed to a quarantined sensor
    def root(self, w, clk, tr, sp=30, ch=9):
        w.on_line(ktmo(sp, int((clk.t - tr) * 1000) - 20, ch=ch))   # CAM1's VI job armed 0.02 s after its refusal
        self.assertTrue(any('attributed_8-0010_syncpt_%d_54080000.vi_channel_%d_' % (sp, ch) in d for d in w.decisions))

    # ---- probation events are counted by index while k_events is pruned by age
    def test_a2_pruning_during_probation_does_not_hide_its_events(self):
        w, clk, fs = mk8()
        for k in range(6):                                     # old kernel events, still listed at the restart
            w.on_line(ktmo(60 + k, None, isp=True))
        run4(w, clk, fs, 640, grow=(31, 34))                   # > WINDOW_S: not in 'pre', < 660 s: not pruned yet
        self.assertEqual(len(w.k_events), 6)
        restart4(w, clk, fs)
        run4(w, clk, fs, 20, grow=(31, 34))
        self.assertIsNotNone(w.prob)
        w.on_line(K_VI)                                        # this line prunes the 6 old events
        self.assertEqual(getattr(w, 'k_dropped', 6), 6)
        w.on_line(K_ISP)
        self.assertTrue(any('restart result=FAIL reason=probation_timeout_' in d and 'timeouts_2' in d for d in w.decisions))
        self.assertEqual(len(w.temps), 1)


def poison_cycle(w, clk, fs, live=64, grow=(31,), lines=None):
    """One forced destruction, then up to 70 s for the gated restart, then `live` s of the fresh daemon"""
    n0 = starts(fs)
    w.on_line(FORCED)
    for _ in range(70):
        if starts(fs) > n0 or w.hold or any('restart result=DEFERRED' in d for d in w.decisions[-3:]):
            break
        run4(w, clk, fs, 1, grow=grow)
    for k in range(int(live)):
        if lines and k in lines:
            w.on_line(lines[k])
        run4(w, clk, fs, 1, grow=grow)
    return starts(fs) > n0


def stall_restart(w, clk, fs, live=61, grow=(31,)):
    """A stall restart job (kind critical_error) through the gated path"""
    n0 = starts(fs)
    w.act(clk.t, 'critical_error', 10, 'test_stall')
    for _ in range(70):
        if starts(fs) > n0 or w.deferred is not None:
            break
        run4(w, clk, fs, 1, grow=grow)
    run4(w, clk, fs, live, grow=grow)
    return starts(fs) > n0


class V110(unittest.TestCase):
    """Restarts after a failed or passed probation: each one counts for the rate limit."""

    def test_probation_fail_counted(self):
        w, clk, fs = mk8()
        self.assertTrue(poison_cycle(w, clk, fs, live=30, lines={10: ktmo(53, 10000), 11: ktmo(16, 10000, isp=True)}))
        self.assertTrue(any('restart result=FAIL reason=probation_timeout_' in d for d in w.decisions))
        self.assertIsNotNone(w.temp)
        self.assertFalse(any('cap result=RECORD' in d for d in w.decisions))
        self.assertEqual(len(w.restarts), 1)

    def test_stall_restart_never_exempt(self):
        w, clk, fs = mk8()
        self.assertTrue(stall_restart(w, clk, fs))
        self.assertTrue(any('probation result=PASS' in d for d in w.decisions))
        self.assertFalse(any('cap result=RECORD' in d for d in w.decisions))
        self.assertEqual(len(w.restarts), 1)


if __name__ == '__main__':
    unittest.main()
