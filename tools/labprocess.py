"""Bounded subprocess execution; no shell, inherited process group or unbounded logs."""
import os
import selectors
import signal
import subprocess
import tempfile
import time


def run(argv, timeout=30, data=None, max_output=1024 * 1024):
    start = time.monotonic()
    result = dict(command=argv, exit_code=127, stdout='', stderr='')
    if timeout <= 0 or max_output < 1:
        raise ValueError('Positive timeout and output limit required')
    proc = None
    streams = {'stdout': bytearray(), 'stderr': bytearray()}
    try:
        with tempfile.TemporaryFile() as source, selectors.DefaultSelector() as selector:
            if data is not None:
                source.write(data.encode())
                source.seek(0)
            proc = subprocess.Popen(argv, stdin=source, stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE, start_new_session=True)
            for name in streams:
                pipe = getattr(proc, name)
                os.set_blocking(pipe.fileno(), False)
                selector.register(pipe, selectors.EVENT_READ, name)
            deadline = start + timeout
            while selector.get_map():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    result.update(exit_code=124, error='TIMEOUT')
                    break
                for key, _ in selector.select(min(remaining, .1)):
                    chunk = os.read(key.fileobj.fileno(), 65536)
                    if not chunk:
                        selector.unregister(key.fileobj)
                        continue
                    buf = streams[key.data]
                    room = max_output - len(buf)
                    buf.extend(chunk[:room])
                    if len(chunk) > room:
                        result.update(exit_code=125, error='OUTPUT_LIMIT')
                        break
                if 'error' in result:
                    break
            if 'error' not in result:
                try:
                    result['exit_code'] = proc.wait(timeout=max(.001, deadline - time.monotonic()))
                except subprocess.TimeoutExpired:
                    result.update(exit_code=124, error='TIMEOUT')
    except OSError as exc:
        result.update(exit_code=127, error='EXEC_ERROR', stderr=str(exc))
    finally:
        if proc is not None:
            # Descendants may keep pipes open after their parent exits. Kill the whole group
            # on timeout/limit/interruption, not merely the immediate child.
            if 'error' in result or proc.poll() is None:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            proc.wait()
            for stream in (proc.stdout, proc.stderr):
                stream.close()
        for name, buf in streams.items():
            if buf:
                result[name] = bytes(buf).decode('utf-8', errors='replace')
        result['duration_seconds'] = round(time.monotonic() - start, 4)
    return result
