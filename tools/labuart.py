"""Record what a serial port receives, with a limit on time and size. Nothing is sent.

The config file must confirm the wiring first."""
import datetime
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import select
import stat
import termios
import time

BAUDS = {rate: getattr(termios, 'B' + str(rate)) for rate in (9600, 19200, 38400, 57600, 115200)}


class CaptureBlocked(Exception):
    pass


def load_settings(path):
    try:
        c = json.loads(path.read_text())
    except (OSError, ValueError) as exc:
        raise CaptureBlocked('Confirmed local UART config is required') from exc
    required = {'port', 'baud', 'board', 'settings_reference', 'wiring_confirmed', 'control_lines_disconnected'}
    if not isinstance(c, dict) or set(c) != required:
        raise CaptureBlocked('UART config fields do not match the example schema')
    for key in ('port', 'board', 'settings_reference'):
        if not isinstance(c[key], str) or not c[key].strip() or 'REPLACE' in c[key]:
            raise CaptureBlocked('Unconfirmed UART ' + key)
    if c['wiring_confirmed'] is not True or c['control_lines_disconnected'] is not True:
        raise CaptureBlocked('Confirm board pinout/voltage/8N1 settings and disconnected VCC/DTR/RTS first')
    if type(c['baud']) is not int or c['baud'] not in BAUDS:
        raise CaptureBlocked('Unsupported baud; no guessed default')
    return c


def capture(port, baud, seconds, out, max_bytes=16 * 1024 * 1024, mock=False, ready=None):
    if type(baud) is not int or baud not in BAUDS:
        raise CaptureBlocked('Unsupported baud')
    if not math.isfinite(seconds) or not 0 < seconds <= 3600 or not 1 <= max_bytes <= 64 * 1024 * 1024:
        raise CaptureBlocked('Duration must be 0..3600 seconds and byte limit 1..64MiB')
    requested = Path(port)
    real = requested.resolve()
    # The tests use a pseudo-terminal, and the result is marked MOCK. tools/lab never sets mock.
    allowed = str(real).startswith('/dev/pts/') if mock else (real.parent == Path('/dev') and real.name.startswith(('ttyUSB', 'ttyACM')))
    if not allowed:
        raise CaptureBlocked('Port must resolve to an explicit USB UART (PTY only in mock tests)')
    result = dict(status='NOT_RUN', evidence_class='MOCK' if mock else 'UART_UNATTRIBUTED',
                  port=str(requested), resolved_port=str(real), baud=baud, framing='8N1',
                  started_at=datetime.datetime.now(datetime.timezone.utc).isoformat(), bytes=0,
                  note='Received UART bytes are not proof of boot, target identity or GPU success')
    raw_path, chunks_path = out / 'uart.raw', out / 'uart.chunks.jsonl'
    fd = None
    old = None
    exclusive = False
    digest = hashlib.sha256()
    try:
        fd = os.open(real, os.O_RDONLY | os.O_NOCTTY | os.O_NONBLOCK)
        if not stat.S_ISCHR(os.fstat(fd).st_mode) or not os.isatty(fd):
            raise CaptureBlocked('Selected port is not a character TTY')
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        fcntl.ioctl(fd, termios.TIOCEXCL)
        exclusive = True
        old = termios.tcgetattr(fd)
        attrs = termios.tcgetattr(fd)
        attrs[0] = attrs[1] = attrs[3] = 0
        attrs[2] = termios.CS8 | termios.CREAD | termios.CLOCAL
        attrs[4] = attrs[5] = BAUDS[baud]
        attrs[6][termios.VMIN] = 0
        attrs[6][termios.VTIME] = 0
        termios.tcsetattr(fd, termios.TCSANOW, attrs)
        start = time.monotonic()
        deadline = start + seconds
        if ready:
            ready()
        with raw_path.open('xb') as raw, chunks_path.open('x', encoding='utf-8') as chunks:
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    result.update(status='PASS' if result['bytes'] else 'NOT_RUN', stop_reason='DURATION')
                    break
                if not select.select([fd], [], [], min(remaining, .2))[0]:
                    continue
                try:
                    data = os.read(fd, min(4096, max_bytes - result['bytes']))
                except BlockingIOError:
                    continue
                if not data:
                    result.update(status='FAIL', stop_reason='DISCONNECTED')
                    break
                raw.write(data)
                digest.update(data)
                chunk = dict(offset=result['bytes'], length=len(data), monotonic_seconds=round(time.monotonic() - start, 6), text=data.decode('utf-8', errors='replace'))
                chunks.write(json.dumps(chunk, ensure_ascii=True) + '\n')
                chunks.flush()
                raw.flush()
                result['bytes'] += len(data)
                if result['bytes'] >= max_bytes:
                    result.update(status='FAIL', stop_reason='BYTE_LIMIT')
                    break
    except KeyboardInterrupt:
        result.update(status='FAIL', stop_reason='INTERRUPTED')
    except (OSError, termios.error) as exc:
        result.update(status='FAIL' if old else 'BLOCKED', stop_reason=type(exc).__name__, error=str(exc))
    finally:
        if fd is not None:
            if old is not None:
                try:
                    termios.tcsetattr(fd, termios.TCSANOW, old)
                except (OSError, termios.error) as exc:
                    result.update(status='FAIL', restore_error=str(exc))
            if exclusive:
                try:
                    fcntl.ioctl(fd, termios.TIOCNXCL)
                except OSError:
                    pass
            os.close(fd)
        result.update(raw_sha256=digest.hexdigest(), raw_path=str(raw_path), chunks_path=str(chunks_path),
                      finished_at=datetime.datetime.now(datetime.timezone.utc).isoformat())
    return result
