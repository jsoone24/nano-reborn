#!/usr/bin/env python3
"""A dummy camera service for tests: listens on a socket path and answers one byte for one byte.

mock_service.py SOCKET [--crash-after N] [--crash-on-overlap] [--no-answer] [--first-frame-ms MS]
S = a session starts, F = its first frame. --crash-on-overlap: abort when a session starts while another one has no first
frame yet. --no-answer: never answer S (a service that hangs)."""
import os, select, signal, socket, sys, time
path, o = sys.argv[1], sys.argv[2:]
opt = lambda n, d=None: (o[o.index(n) + 1] if n in o else d)
crash_after, ms = float(opt('--crash-after', 0)), int(opt('--first-frame-ms', 300))
if os.path.exists(path):
    os.unlink(path)
s = socket.socket(socket.AF_UNIX); s.bind(path); os.chmod(path, 0o666); s.listen(8)
conns, starting, first, starts = [], set(), None, 0
print('SERVICE ready', flush=True)
while True:
    r, _, _ = select.select([s] + conns, [], [], 0.02)
    if first and crash_after and time.monotonic() - first > crash_after:
        print('SERVICE crash', flush=True)
        os.kill(os.getpid(), signal.SIGKILL)
    for c in r:
        if c is s:
            conns.append(s.accept()[0]); continue
        d = c.recv(1)
        if not d:
            conns.remove(c); starting.discard(c); continue
        if d == b'S':
            starts += 1
            if starting and '--crash-on-overlap' in o:
                print('SERVICE overlap: abort', flush=True)
                os.abort()
            starting.add(c)
            print('SERVICE start %d at %.2f' % (starts, time.monotonic()), flush=True)
            if '--no-answer' in o:
                first = first or time.monotonic(); continue
        if d == b'F':
            time.sleep(ms / 1000)
            starting.discard(c)
            first = first or time.monotonic()
            print('SERVICE first frame at %.2f' % time.monotonic(), flush=True)
        c.sendall(b'k')
