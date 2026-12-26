#!/usr/bin/python3 -I
# SPDX-License-Identifier: MIT
# Test steps for the start and stop of the bridge's helper (gstjnrargus.c helper_start/helper_stop, jnrfdsink.c), run by
# argus_host_test.sh with the mock island helper (mock_argus_run.py behind an sh shim that records its inherited SigIgn):
# no camera and no NVIDIA code.
#   wd_teardown_host.py MODE GST_RUN MOCK_LOG
# Modes:
#   pg        client in its own session gets a process-group SIGINT (terminal Ctrl-C model); the helper must be in another
#             session and process group, receive exactly one SIGINT (helper_stop's) and leave through its graceful path
#   ign       client inherits SIGINT/SIGTERM = SIG_IGN; the helper must start with SIGINT at SIG_DFL and stop gracefully
#   block     client blocks SIGINT in its threads; the helper must start with an empty blocked mask and stop gracefully
#   disp      the shim's inherited SigIgn: HUP, PIPE, TERM ignored, INT not; empty blocked mask; graceful stop
#   prestream stop inside the helper's start-up window (MOCK_HANDLER_DELAY=3, before the first byte): no signal at all,
#             the bridge closes the read end, the helper's first write fails: EXIT 0 EOS-EPIPE, status 0x0, < T_PRE
#   cclient   plain C client without a SIGINT handler dies by a group SIGINT (no src_stop): the orphaned helper must end
#             through the EPIPE path, not by SIGPIPE (0xd)
#   forkkill  the client's group gets SIGKILL: the orphaned helper ends the same way
#   crash     the client dies by SIGSEGV while streaming (no src_stop; --nodump, no core file): the same
#   extint    external SIGINT to the helper while streaming (consumes its one-shot watch), then the client stops: the
#             bridge must see SigCgt clear and send no second SIGINT (sigints=1, status 0x0, no 0x2)
#   termh     cgroup-style SIGTERM to client and helper, client with a TERM handler: helper survives, one SIGINT, 0x0
#   termd     the same, client with default SIGTERM (dies): helper survives the TERM and ends as an orphan
#   deadline  helper keeps writing for 2.5 s after the SIGINT, then exits 0: time-based T_EOS, status 0x0, no SIGKILL
#   eosstall  helper never finishes EOS and keeps writing: after T_EOS the read end is closed, the EOS never reaches the
#             sink either, so its 1 s fallback ERROR ("no EOS within"): EXIT 1 EOS-FALLBACK, 0x100
#   silent    helper never finishes EOS and never writes: T_EOS + T_EPIPE, then SIGKILL (status -1) at about 7 s
#   presilent stop inside a start-up window that outlasts T_PRE (MOCK_HANDLER_DELAY=30, never writes): no signal, read
#             end closed, no EPIPE can come, so SIGKILL at T_PRE (status -1) about 10 s after the stop
#   sigcgtna  the bridge cannot read /proc/<helper>/status (wd_preload.so JNR_WD_HIDE_STATUS): "SigCgt SIGINT -1",
#             exactly one SIGINT, 0x0
#   probe     the bridge never read a byte but frames wait in the pipe at the stop (wd_preload.so JNR_WD_HOLD_FIRST_READ):
#             the 0-timeout probe must class it as streaming: one SIGINT, 0x0
#   orphansilent  a known limit, and the negative control of the orphan timing check: the client's group is SIGKILLed
#             during a start-up window that never writes (MOCK_HANDLER_DELAY=30): the orphan is still alive 10 s after the
#             kill (no deadline); the harness then SIGKILLs it by its exact pid
#   s9        a systemd user unit model: sh -c '"$@" > LOG 2>&1; echo JSDK_EXIT=$? >> LOG' runs the client; a cgroup-wide
#             SIGTERM (systemctl --user stop) hits sh, the client (default TERM) and the helper at once: sh and client
#             die, the helper survives (TERM ignored) and its next write meets EPIPE: 0x0, no JSDK_EXIT line
#   s9ctl     the same with a bridge built -DFRAME_SINK=\"fdsink\" (argus_host_test.sh plugins-fdsink): both ERROR blocks
#             (Broken pipe; Internal data stream error) in LOG and 0x100 (negative control)
# prestream and the orphan modes also want no gst-launch "ERROR: from element" line in the client's output (for the
# orphans the client's shared stdout+stderr file, which the orphan inherits) and the stock teardown tail
# ("GST_ARGUS: Done Success").
# Orphan wait statuses are real: this harness is a child subreaper (PR_SET_CHILD_SUBREAPER), so an orphaned helper is
# reparented here and waited for. Client dispositions are forced to SIG_DFL (PIPE, TERM, HUP, INT) before its options
# apply, whatever the caller of the test had. Exit 0 = pass.
import ctypes, os, re, signal, subprocess, sys, time

mode, run, log = sys.argv[1:4]
PIPE = 'nvarguscamerasrc ! video/x-raw,width=64,height=48 ! fakesink'
T_PRE, T_EOS, T_EPIPE = 10.0, 5.0, 2.0   # gstjnrargus.c T_*_MS
T_FALLBACK = 1.0   # jnrfdsink.c JNR_EOS_FALLBACK_MS
for p in (log, log + '.sig'):
    if os.path.exists(p):
        os.unlink(p)
env = dict(os.environ, MOCK_LOG=log, MOCK_LINGER='1.0', GST_DEBUG='jnrargus:4', GST_DEBUG_NO_COLOR='1')
PRELOAD = os.environ.get('WD_PRELOAD', '')   # argus_host_test.sh: the built wd_preload.so
env.update({'prestream': {'MOCK_HANDLER_DELAY': '3'}, 'presilent': {'MOCK_HANDLER_DELAY': '30'},
            'orphansilent': {'MOCK_HANDLER_DELAY': '30'},
            'sigcgtna': {'LD_PRELOAD': PRELOAD, 'JNR_WD_HIDE_STATUS': '1'},
            'probe': {'LD_PRELOAD': PRELOAD, 'JNR_WD_HOLD_FIRST_READ': '1'},
            'deadline': {'MOCK_LINGER': '2.5', 'MOCK_WRITE_DURING_LINGER': '1'},
            'eosstall': {'MOCK_EOS_STALL': '1'},
            'silent': {'MOCK_LINGER': '30'}}.get(mode, {}))
if ctypes.CDLL(None, use_errno=True).prctl(36, 1, 0, 0, 0) != 0:   # PR_SET_CHILD_SUBREAPER
    print('FAIL prctl(PR_SET_CHILD_SUBREAPER)')
    sys.exit(1)


def sig_lines():
    try:
        return open(log + '.sig').read().splitlines()
    except FileNotFoundError:
        return []


def exits():
    try:
        return [l for l in open(log).read().splitlines() if l.startswith('EXIT')]
    except FileNotFoundError:
        return []


def start_rec(timeout=10.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        for l in sig_lines():
            if l.startswith('START '):
                return dict(kv.split('=', 1) for kv in l.split()[1:])
        time.sleep(0.05)
    return None


def fail(msg):
    print('FAIL', msg)
    sys.exit(1)


def client_dfl():
    for s in (signal.SIGPIPE, signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
        signal.signal(s, signal.SIG_DFL)


def wait_orphan(hp, limit, t0):
    """reap the orphaned helper (reparented to this subreaper); (status, seconds since T0, the kill) or (None, None)
    when it is still alive LIMIT s after T0"""
    while time.monotonic() - t0 < limit:
        try:
            pid, status = os.waitpid(hp, os.WNOHANG)
        except ChildProcessError:   # not reparented yet / already reaped by the client
            pid, status = 0, 0
            if not os.path.exists('/proc/%d' % hp):
                return 'reaped-elsewhere', time.monotonic() - t0
        if pid == hp:
            return status, time.monotonic() - t0
        time.sleep(0.005)
    return None, None


def hx(st):
    return st if isinstance(st, str) else '0x%x' % st


def ign_bits(st):
    v = int(st.get('sigign', '0') if st.get('sigign', '-') != '-' else '0', 16)
    return {s.name: bool(v & (1 << (int(s) - 1))) for s in (signal.SIGHUP, signal.SIGINT, signal.SIGPIPE, signal.SIGTERM)}


args = {'pg': ['--sigint'], 'ign': ['--ignore-sigint', '--timeout', '2'], 'block': ['--block-sigint', '--timeout', '2'],
        'disp': ['--timeout', '2'], 'prestream': ['--timeout', '1'], 'cclient': [], 'forkkill': ['--sigint'],
        'extint': ['--sigint'], 'termh': ['--sigterm'], 'termd': [], 'deadline': ['--timeout', '2'],
        'eosstall': ['--timeout', '2'], 'silent': ['--timeout', '2'], 'presilent': ['--timeout', '1'],
        'crash': ['--nodump'], 'sigcgtna': ['--timeout', '2'], 'probe': ['--timeout', '2'], 'orphansilent': [],
        's9': [], 's9ctl': []}[mode]
ORPHAN = ('cclient', 'forkkill', 'termd', 'crash', 'orphansilent', 's9', 's9ctl')
S9 = ('s9', 's9ctl')
ERR = 'ERROR: from element'
TAIL = 'GST_ARGUS: Done Success'
t_start = time.monotonic()
# orphan modes: the client's (and orphaned helper's) output goes to a file, so reading it never waits for the helper
clog = log + '.client'
cfile = open(clog, 'w+b') if mode in ORPHAN and mode not in S9 else None
if mode in S9:   # the unit's shell opens LOG (O_TRUNC, no O_APPEND) for the client's 1 and 2
    c = subprocess.Popen(['sh', '-c', '"$@" > "$0" 2>&1; echo JSDK_EXIT=$? >> "$0"', clog, run, *args, PIPE], env=env,
                         start_new_session=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, preexec_fn=client_dfl)
else:
    c = subprocess.Popen([run, *args, PIPE], env=env, start_new_session=True,
                         stdout=cfile if cfile else subprocess.PIPE, stderr=subprocess.STDOUT, preexec_fn=client_dfl)
st = start_rec()
if not st:
    c.kill()
    fail('no START line from the mock helper')
gst_client = None   # s9: the gst client (the shell's child), reaped here after the shell dies (subreaper)
if mode in S9:
    try:
        kids = open('/proc/%d/task/%d/children' % (c.pid, c.pid)).read().split()
    except OSError:
        kids = []
    if len(kids) != 1:
        os.killpg(c.pid, signal.SIGKILL)
        fail('s9: want exactly one child of the unit shell, got %r' % kids)
    gst_client = int(kids[0])
csid, cpgid = os.getsid(c.pid), os.getpgid(c.pid)
print('client pid=%d sid=%d pgid=%d' % (c.pid, csid, cpgid))
if mode not in ('prestream', 'presilent', 'orphansilent'):
    time.sleep(1.0)   # frames flowing
print('helper', ' '.join('%s=%s' % kv for kv in st.items()), 'sigign_bits', ign_bits(st))
hp = int(st['pid'])
bad = []   # every failed condition is reported (the last line is the step's FAIL reason)

if mode in ORPHAN:
    t0 = time.monotonic()
    if mode == 'cclient':
        os.killpg(c.pid, signal.SIGINT)
    elif mode in ('forkkill', 'orphansilent'):
        os.killpg(c.pid, signal.SIGKILL)
    elif mode == 'crash':
        os.kill(c.pid, signal.SIGSEGV)
    elif mode in S9:   # KillMode=control-group: SIGTERM to every process of the unit (exact pids), at once
        for p in (c.pid, gst_client, hp):
            os.kill(p, signal.SIGTERM)
    else:
        os.kill(c.pid, signal.SIGTERM)
        os.kill(hp, signal.SIGTERM)
    try:
        c.wait(timeout=10)
    except subprocess.TimeoutExpired:
        os.killpg(c.pid, signal.SIGKILL)
        c.wait()
        bad.append('client did not die within 10 s')
    status, secs = wait_orphan(hp, 10, t0)   # measured from the kill; the output file is not read first
    if status is None:
        os.kill(hp, signal.SIGKILL)   # exact pid of the orphan (reparented to this subreaper)
        os.waitpid(hp, 0)
    gst_status = None
    if gst_client:
        gst_status, _ = wait_orphan(gst_client, 10, time.monotonic())
        if gst_status is None:
            os.kill(gst_client, signal.SIGKILL)
            os.waitpid(gst_client, 0)
            bad.append('s9: the gst client survived the SIGTERM')
    ex = exits()
    try:
        out = open(clog, errors='replace').read()   # the client's shared stdout+stderr, which the orphan inherited
    except FileNotFoundError:
        out = ''
    nerr = out.count(ERR)
    print('RECORD %s client_rc=%d helper_in_client_pgrp=%s helper_status=%s helper_end_s=%s helper_exit=%r sigints=%d '
          'err_lines=%d tail=%s%s' % (
              mode, c.returncode, st['pgid'] == str(cpgid), 'gt10(killed)' if status is None else hx(status),
              '-' if secs is None else '%.3f' % secs, ex, sum(l.startswith('SIG ') for l in sig_lines()), nerr, TAIL in out,
              '' if gst_client is None else ' gst_client_status=%s jsdk_exit=%s' % (
                  hx(gst_status) if gst_status is not None else '-', 'JSDK_EXIT=' in out)))
    want_crc = {'cclient': -signal.SIGINT, 'forkkill': -signal.SIGKILL, 'termd': -signal.SIGTERM,
                'crash': -signal.SIGSEGV, 'orphansilent': -signal.SIGKILL, 's9': -signal.SIGTERM, 's9ctl': -signal.SIGTERM}[mode]
    if c.returncode != want_crc:
        bad.append('client rc %d != %d' % (c.returncode, want_crc))
    if mode in S9:
        if gst_status is not None and not isinstance(gst_status, str) and gst_status != signal.SIGTERM:   # str: sh reaped it
            bad.append('s9: gst client status %s (want 0xf, SIGTERM death)' % hx(gst_status))
        if 'JSDK_EXIT=' in out:
            bad.append('s9: JSDK_EXIT line written (the unit shell survived)')
    if mode == 'orphansilent':   # no deadline for an orphan that never writes
        if status is not None:
            bad.append('orphan ended (%s after %.2f s): want still alive 10 s after the kill' % (
                hx(status), secs if not isinstance(secs, str) else -1))
        if ex:
            bad.append('helper exit %r (want none: killed by the harness)' % ex)
        if bad:
            fail('; '.join(bad))
        print('PASS')
        sys.exit(0)
    if mode == 's9ctl':   # negative control (fdsink): both ERROR blocks, 0x100
        if status != 0x100:
            bad.append('helper status %s (want 0x100: the fdsink control)' % (hx(status) if status is not None else 'alive after 10 s'))
        if len(ex) != 1 or not re.fullmatch(r'EXIT 1 EPIPE frames=\d+ sigints=0', ex[0]):
            bad.append('helper exit %r (want EXIT 1 EPIPE with sigints=0)' % ex)
        if nerr != 2 or 'Broken pipe' not in out or 'Internal data stream error' not in out:
            bad.append('%d %r lines in the log (want the 2 fdsink control blocks)' % (nerr, ERR))
    else:   # EPIPE -> jnrfdsink EOS -> NULL -> exit 0, nothing on the shared stderr, teardown tail present
        if status != 0:
            bad.append('helper status %s (want 0x0: EPIPE -> jnrfdsink EOS -> exit 0; 0x100 = fdsink/fallback ERROR, '
                       '0xd = SIGPIPE death, 0xf = SIGTERM death)' % (hx(status) if status is not None else 'alive after 10 s'))
        if len(ex) != 1 or not re.fullmatch(r'EXIT 0 EOS-EPIPE frames=\d+ sigints=0', ex[0]):
            bad.append('helper exit %r (want EXIT 0 EOS-EPIPE with sigints=0)' % ex)
        if nerr:
            bad.append('%d %r line(s) in the client output (want 0)' % (nerr, ERR))
        if TAIL not in out:
            bad.append('no %r teardown tail in the client output' % TAIL)
    if secs is not None and not isinstance(secs, str) and secs > 3.0:
        bad.append('orphan ended %.2fs after the client (want < 3 s while streaming)' % secs)
    if bad:
        fail('; '.join(bad))
    print('PASS')
    sys.exit(0)

if mode == 'pg':
    os.killpg(c.pid, signal.SIGINT)
elif mode == 'extint':
    os.kill(hp, signal.SIGINT)   # consumes the helper's one-shot watch (its SigCgt INT bit clears)
    time.sleep(0.2)
    os.kill(c.pid, signal.SIGINT)
elif mode == 'termh':
    os.kill(c.pid, signal.SIGTERM)
    os.kill(hp, signal.SIGTERM)
t_stop = time.monotonic()
try:
    out = c.communicate(timeout=30)[0].decode(errors='replace')
except subprocess.TimeoutExpired:
    c.kill()
    fail('client did not end')
elapsed = time.monotonic() - t_start
print('client rc=%d elapsed=%.2fs out=%r' % (c.returncode, elapsed, out[-600:]))
ex = exits()
sl = [l for l in sig_lines() if l.startswith(('SIG ', 'WATCH'))]
stat = re.findall(r'island helper stopped, status 0x([0-9a-f]+)', out)
rung = re.findall(r'helper_stop: ([^\n]*)', out)
print('helper exit', ex, 'sig', sl, 'bridge status', stat, 'rungs', rung)
nsig = sum(l.startswith('SIG ') for l in sl)


def want(status_hex, exit_re, crc):
    if c.returncode != crc:
        bad.append('client rc %d != %d' % (c.returncode, crc))
    if stat != [status_hex]:
        bad.append('bridge helper status %r (want 0x%s; ffffffff = SIGKILL, 2 = SIGINT death, f = SIGTERM death)' % (stat, status_hex))
    if exit_re is None:
        if ex:
            bad.append('helper exit %r (want none: SIGKILLed)' % ex)
    elif len(ex) != 1 or not re.fullmatch(exit_re, ex[0]):
        bad.append('helper exit %r (want %s)' % (ex, exit_re))


if mode == 'prestream':
    want('0', r'EXIT 0 EOS-EPIPE frames=0 sigints=0', 3)
    if ERR in out or TAIL not in out:
        bad.append('client output: %r present=%s, teardown tail present=%s (want no ERROR, tail)' % (ERR, ERR in out, TAIL in out))
    if nsig:
        bad.append('%d SIGINT(s) sent before the first byte' % nsig)
    if not any(l.startswith('WATCH') for l in sl):
        bad.append('no WATCH line: the helper did not reach its first write')
    if not 2.5 <= elapsed < T_PRE + 1.0:   # stop at 1 s; the mock's first write comes at 3 s
        bad.append('client stop took %.2fs (want 2.5 .. %.1f s)' % (elapsed, T_PRE + 1))
elif mode == 'presilent':
    want('ffffffff', None, 3)
    if nsig:
        bad.append('%d SIGINT(s) sent before the first byte' % nsig)
    if any(l.startswith('WATCH') for l in sl):
        bad.append('WATCH line: the helper reached its first write')
    if not any(r.startswith('pre-stream') for r in rung):
        bad.append('bridge did not take the pre-stream rung (%r)' % rung)
    if not 1.0 + T_PRE - 0.5 <= elapsed <= 1.0 + T_PRE + 2.5:   # stop at 1 s, SIGKILL at t0 + T_PRE
        bad.append('client stop took %.2fs (want about 1 + T_PRE = %.0f s)' % (elapsed, 1.0 + T_PRE))
elif mode in ('pg', 'ign', 'block', 'disp', 'extint', 'termh', 'sigcgtna', 'probe'):
    want('0', r'EXIT 0 SIGINT frames=\d+ sigints=1', {'pg': 4, 'extint': 4, 'termh': 4}.get(mode, 3))
    if st['sid'] == str(csid) or st['pgid'] == str(cpgid):
        bad.append('helper shares the client session/process group')
    if not (st['pid'] == st['sid'] == st['pgid']):
        bad.append('helper is not a session leader of its own group')
    if st['sigint'] != 'DFL':
        bad.append('helper started with SIGINT=%s' % st['sigint'])
    if str(int(signal.SIGINT)) in st['blocked'].split(',') or st.get('sigblk', '-') not in ('-', '0' * 16):
        bad.append('helper started with SIGINT blocked (%s, shim SigBlk %s)' % (st['blocked'], st.get('sigblk')))
    b = ign_bits(st)
    if mode not in ('pg', 'ign', 'block') and (not (b['SIGHUP'] and b['SIGPIPE'] and b['SIGTERM']) or b['SIGINT']):
        bad.append('helper inherited SigIgn %s %r (want HUP, PIPE, TERM ignored, INT not)' % (st.get('sigign'), b))
    if mode == 'extint' and not any('no SIGINT' in r for r in rung):
        bad.append('bridge did not take the SigCgt-clear branch (%r)' % rung)
    if mode == 'sigcgtna' and not any(r.startswith('streaming, SigCgt SIGINT -1') for r in rung):
        bad.append('bridge did not take the SigCgt-unreadable branch (%r)' % rung)
    if mode == 'probe':
        if not any(r.startswith('streaming') for r in rung) or any(r.startswith('pre-stream') for r in rung):
            bad.append('bridge did not class buffered unread bytes as streaming (%r)' % rung)
        if not re.search(r'stopped, status 0x[0-9a-f]+, 0 frames', out):
            bad.append('the bridge read a frame before the stop (the hold-first-read preload did not act)')
elif mode == 'deadline':
    want('0', r'EXIT 0 SIGINT frames=\d+ sigints=1', 3)
    if any('SIGKILL' in r for r in rung):
        bad.append('SIGKILL rung reached')
elif mode == 'eosstall':   # the EPIPE rung's EOS never reaches the sink: jnrfdsink's 1 s fallback ERROR, 0x100
    want('100', r'EXIT 1 EOS-FALLBACK frames=\d+ sigints=1', 3)
    if 'no EOS within' not in out:
        bad.append('no jnrfdsink fallback text "no EOS within" in the client output')
    if not T_EOS + T_FALLBACK - 0.5 <= elapsed - 2.0 <= T_EOS + T_FALLBACK + 0.5:
        bad.append('stop took %.2fs after the 2 s timeout (want T_EOS + fallback = %.1f +- 0.5 s)' % (elapsed - 2.0, T_EOS + T_FALLBACK))
elif mode == 'silent':
    want('ffffffff', None, 3)
    if not T_EOS + T_EPIPE - 0.5 <= elapsed - 2.0 <= T_EOS + T_EPIPE + 1.5:
        bad.append('stop took %.2fs after the 2 s timeout (want about T_EOS + T_EPIPE = %.0f s)' % (elapsed - 2.0, T_EOS + T_EPIPE))
if bad:
    fail('; '.join(bad))
print('PASS')
