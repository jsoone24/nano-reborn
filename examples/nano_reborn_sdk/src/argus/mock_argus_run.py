#!/usr/bin/python3 -I
# SPDX-License-Identifier: MIT
# Mock of jnr-argus-run for argus_host_test.sh: checks the island helper command line the bridge builds, then writes
# deterministic GStreamer default-layout frames to fd 3 (byte = (frame*7 + offset) % 251) until num-buffers or SIGINT.
# Prints a stock-like "GST_ARGUS:" line on stdout, which must not reach the frames.
#
# Records: the command line and an EXIT line in MOCK_LOG; in MOCK_LOG.sig START (pid/sid/pgid, the inherited
# SIGINT/SIGTERM disposition and blocked mask), one SIG line per SIGINT, WATCH and SEGV lines.
# argus_host_test.sh runs this through an sh shim that passes its own inherited SigIgn mask in MOCK_SIGIGN (hex): python3
# ignores SIGPIPE itself at start-up, so only the shim's mask shows what the bridge's spawn gave the helper. SIGPIPE is set
# back to SIG_DFL unless that mask ignores it, so an orphan dies by SIGPIPE (0xd) as a C gst-launch would. Like gst-launch
# 1.24 (GLib one-shot watch), the SIGINT handler is replaced by SIG_DFL after the first SIGINT, so a second SIGINT kills it
# (0x2) and SigCgt clears.
#
# Switches (environment):
#   MOCK_FAIL=1            fail at once with a message (no daemon)
#   MOCK_LINGER=S          stay alive S seconds after the first SIGINT (the session teardown of the real -e helper)
#   MOCK_WRITE_DURING_LINGER=1   frames keep flowing during MOCK_LINGER, then a graceful exit 0
#   MOCK_HANDLER_DELAY=S   the real helper's start-up window: for S seconds the inherited SIGINT disposition rules, then
#                          the handler is installed (WATCH line)
#   MOCK_SILENT=K          alive but no more frames after frame K, until SIGINT
#   MOCK_EOS_STALL=1       a SIGINT does not end the stream (EOS never drains), frames keep flowing until EPIPE
#   MOCK_LINE=mid|sigint|exit    print HELPER_LINE on stdout once: after the 3rd frame, in the SIGINT handler, or just
#                          before a normal exit
#   MOCK_BAD_DATA=1        the capture data of the third frame is not a struct jnr_capture
#   MOCK_SEGV=K            crash after frame K. With --no-fault it dies by SIGSEGV at once (core size 0); without it it
#                          models gst-launch's fault handler: "Caught SIGSEGV" and the "Spinning." line on stderr, then it
#                          spins with fd 3 open and writes nothing until killed
# The frame sink is at the end, `fdsink fd=3 sync=false` or `jnrfdsink fd=3 sync=false capture-data=true` (then a struct
# jnr_capture of jnr_exif.h follows each frame: exposure (k + 1) ms, ISO 100 + k, camera "mock"), and selects the EPIPE behaviour of the
# real helper (gst-launch-1.0 -q -e):
#   fdsink    two gst-launch ERROR blocks on stderr (fdsink "Broken pipe", then the source's "Internal data stream error
#             ... (-5)"), the stock teardown lines on stdout, EXIT 1 EPIPE, exit 1 (0x100);
#   jnrfdsink nothing on stderr, the same teardown lines, EXIT 0 EOS-EPIPE, exit 0 (0x0); with MOCK_EOS_STALL the EOS
#             never reaches the sink: 1 s later the sink's fallback ERROR block, EXIT 1 EOS-FALLBACK, exit 1.
import os, re, resource, signal, struct, sys, time
a = sys.argv[1:]
nofault = len(a) > 3 and a[3] == '--no-fault'
if nofault:
    a = a[:3] + a[4:]
log = os.environ.get('MOCK_LOG')
ign = lambda s: 'IGN' if signal.getsignal(s) == signal.SIG_IGN else 'DFL'
shim = os.environ.get('MOCK_SIGIGN')   # the shim's inherited SigIgn (hex); None when run without the shim
shim_ign = int(shim, 16) if shim else None
if shim_ign is not None and not shim_ign & (1 << (signal.SIGPIPE - 1)):
    signal.signal(signal.SIGPIPE, signal.SIG_DFL)   # undo python's own SIG_IGN: behave as the inherited C disposition
if log:
    with open(log + '.sig', 'a') as f:
        f.write('START pid=%d sid=%d pgid=%d sigint=%s sigterm=%s blocked=%s sigign=%s sigblk=%s\n' % (
            os.getpid(), os.getsid(0), os.getpgid(0), ign(signal.SIGINT), ign(signal.SIGTERM),
            ','.join(str(int(x)) for x in sorted(signal.pthread_sigmask(signal.SIG_BLOCK, []))) or '-',
            shim or '-', os.environ.get('MOCK_SIGBLK') or '-'))
if log:
    with open(log, 'a') as f:
        f.write(' '.join(sys.argv[1:]) + '\n')
if a[:5] != ['gst-launch-1.0', '-q', '-e', 'nvarguscamerasrc', a[4]] or not a[4].startswith('sensor-id='):
    sys.exit('mock: unexpected command ' + ' '.join(a[:5]))
data = a[-1] == 'capture-data=true'
if data:
    a.pop()
if a[-3:] != [('jnr' if data else '') + 'fdsink', 'fd=3', 'sync=false'] or 'nvvidconv' not in a:
    sys.exit('mock: unexpected tail')
sink = a[-3]
line_at = os.environ.get('MOCK_LINE') or ''
HELPER_LINE = 'HELPER_LINE printed once by the mock helper'
TAIL = 'GST_ARGUS: Cleaning up\nCONSUMER: Done Success\nGST_ARGUS: Done Success\n'
FDSINK_ERR = ('ERROR: from element /GstPipeline:pipeline0/GstFdSink:fdsink0: Could not write to resource.\n'
              'Additional debug info:\n'
              '../plugins/elements/gstelements_private.c(341): gst_writev_iovecs (): /GstPipeline:pipeline0/GstFdSink:fdsink0:\n'
              'Error while writing to file descriptor 3: Broken pipe\n'
              'ERROR: from element /GstPipeline:pipeline0/GstNvArgusCameraSrc:nvarguscamerasrc0: Internal data stream error.\n'
              'Additional debug info:\n'
              '../libs/gst/base/gstbasesrc.c(3177): gst_base_src_loop (): /GstPipeline:pipeline0/GstNvArgusCameraSrc:nvarguscamerasrc0:\n'
              'streaming stopped, reason error (-5)\n')
FALLBACK_ERR = ('ERROR: from element /GstPipeline:pipeline0/JnrFdSink:jnrfdsink0: Could not write to resource.\n'
                'Additional debug info:\n'
                'jnrfdsink.c(80): fallback_main (): /GstPipeline:pipeline0/JnrFdSink:jnrfdsink0:\n'
                'jnrfdsink: reader gone and no EOS within 1000 ms\n')


def say(fd, text):
    try:
        os.write(fd, text.encode())
    except OSError:
        pass
if os.environ.get('MOCK_FAIL'):
    print('GST_ARGUS: mock failure (no daemon)', flush=True)
    sys.exit(3)
caps = a[a.index('nvvidconv') + 2]
m = re.fullmatch(r'video/x-raw,format=(\w+),width=(\d+),height=(\d+)', caps)
fmt, w, h = m.group(1), int(m.group(2)), int(m.group(3))
r4 = lambda x: (x + 3) & ~3
cw, ch = (w + 1) // 2, (h + 1) // 2
size = {'NV12': r4(w) * h + r4(w) * ch, 'I420': r4(w) * h + 2 * r4(cw) * ch, 'BGRx': 4 * w * h, 'RGBA': 4 * w * h,
        'GRAY8': r4(w) * h}[fmt]
nb = [int(x.split('=')[1]) for x in a if x.startswith('num-buffers=')]
n = nb[0] if nb else -1
stop = []
nint = []


stall = bool(os.environ.get('MOCK_EOS_STALL'))
segv = int(os.environ.get('MOCK_SEGV') or 0)
wdl = bool(os.environ.get('MOCK_WRITE_DURING_LINGER'))
linger = float(os.environ.get('MOCK_LINGER') or 0)
silent = int(os.environ.get('MOCK_SILENT') or 0)


def on_int(*_):
    signal.signal(signal.SIGINT, signal.SIG_DFL)   # GLib: one-shot watch, SIG_DFL restored after the first dispatch
    nint.append(time.monotonic())
    if line_at == 'sigint':
        say(1, HELPER_LINE + '\n')
    if log:
        with open(log + '.sig', 'a') as f:
            f.write('SIG SIGINT n=%d\n' % len(nint))
    if not stall:
        stop.append(1)


hd = float(os.environ.get('MOCK_HANDLER_DELAY') or 0)
if hd > 0:
    # start-up window of the real helper (sh, env, loader, plugin scan) before gst-launch installs its SIGINT watch:
    # the inherited disposition rules. Python's own KeyboardInterrupt handler is replaced by SIG_DFL so an inherited
    # SIG_DFL behaves as in a C process (death by SIGINT); an inherited SIG_IGN stays ignored (the SIGINT is lost).
    if signal.getsignal(signal.SIGINT) != signal.SIG_IGN:
        signal.signal(signal.SIGINT, signal.SIG_DFL)
    time.sleep(hd)
    if log:
        with open(log + '.sig', 'a') as f:
            f.write('WATCH after %.1fs\n' % hd)
signal.signal(signal.SIGINT, on_int)
print('GST_ARGUS: mock %s %dx%d size %d buffers %d' % (fmt, w, h, size, n), flush=True)
out = os.fdopen(3, 'wb', buffering=0)
base = bytes(range(251)) * (size // 251 + 2)
k = 0
epipe = False
try:
    while n < 0 or k < n:
        if stop and not (wdl and time.monotonic() < nint[0] + linger):
            break
        if silent and k == silent:
            while not stop:
                time.sleep(0.05)
            break
        o = (k * 7) % 251
        out.write(base[o:o + size])
        if data:
            magic = 1 if os.environ.get('MOCK_BAD_DATA') and k == 2 else 0x31504a4e
            out.write(struct.pack('<IIqQQIfff64s', magic, 112, time.time_ns() // 1000, 1000 + k, (k + 1) * 1000000, 100 + k,
                                  2.0, 1.0, 50.0, b'mock'))
        k += 1
        if line_at == 'mid' and k == 3:
            say(1, HELPER_LINE + '\n')
        if segv and k == segv:
            if log:
                with open(log + '.sig', 'a') as f:
                    f.write('SEGV t=%.3f nofault=%d\n' % (time.time(), nofault))
            if nofault:
                resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
                signal.signal(signal.SIGSEGV, signal.SIG_DFL)
                os.kill(os.getpid(), signal.SIGSEGV)
            say(2, '\nCaught SIGSEGV\n#0  0x0000ffff00000000 in ?? ()\nSpinning.  Please run \'gdb gst-launch-1.0 %d\' to '
                   'continue debugging, Ctrl-C to quit, or Ctrl-\\ to dump core.\n' % os.getpid())
            while True:   # the fault handler's spin: the streaming thread never returns, fd 3 stays open
                time.sleep(1)
    if nint and linger > 0:
        end = nint[0] + linger
        while time.monotonic() < end:
            time.sleep(0.01)
except BrokenPipeError:
    epipe = True
rc, how = 0, 'SIGINT' if stop else 'done'
if epipe and sink == 'fdsink':
    say(2, FDSINK_ERR)
    rc, how = 1, 'EPIPE'
elif epipe and stall:
    time.sleep(1.0)   # jnrfdsink JNR_EOS_FALLBACK_MS: the EOS never reaches the sink
    say(2, FALLBACK_ERR)
    rc, how = 1, 'EOS-FALLBACK'
elif epipe:
    rc, how = 0, 'EOS-EPIPE'
if epipe:
    say(1, TAIL)
if line_at == 'exit':
    say(1, HELPER_LINE + '\n')
if log:
    with open(log, 'a') as f:
        f.write('EXIT %d %s frames=%d sigints=%d\n' % (rc, how, k, len(nint)))
sys.exit(rc)
