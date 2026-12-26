"""Fixed remote scripts. No arbitrary remote command or path interface."""
import base64
import hashlib
import re
import shlex

IDENTITY = r"""set -eu
printf 'ARCH='; uname -m
printf 'MODEL='; tr -d '\000' < /proc/device-tree/model; printf '\n'
printf 'COMPAT='; tr '\000' '|' < /proc/device-tree/compatible; printf '\n'
printf 'SERIAL='; tr -d '\000' < /proc/device-tree/serial-number; printf '\n'
"""
REMOTE_DIR = re.compile(r'/tmp/nano-reborn-lab\.[A-Za-z0-9]{10}')
FILES = ('stdout.log', 'stderr.log', 'exit.code', 'smoke.sha256')
OBSERVATION_FILES = ('telemetry.log', 'kernel.log', 'journal.log')


def observations_start(seconds):
    return '''lab_observer=''
cleanup_observer() {
    if [ -n "$lab_observer" ]; then
        kill "$lab_observer" 2>/dev/null || true
        wait "$lab_observer" 2>/dev/null || true
        lab_observer=''
    fi
}
trap cleanup_observer EXIT
printf 'NOT_RUN: capture pending\\n' > "$d/kernel.log"
printf 'NOT_RUN: capture pending\\n' > "$d/journal.log"
if command -v tegrastats >/dev/null; then
    timeout --signal=TERM --kill-after=2 OBSERVER_SECONDS tegrastats --interval 500 > "$d/telemetry.log" 2>&1 &
    lab_observer=$!
    # Very short probes can finish before tegrastats emits its first sample.
    # Bound the baseline wait; absent telemetry never becomes a functional pass.
    attempts=0
    while [ ! -s "$d/telemetry.log" ] && kill -0 "$lab_observer" 2>/dev/null && [ "$attempts" -lt 20 ]; do
        sleep 0.1
        attempts=$((attempts+1))
    done
else
    printf 'NOT_RUN: tegrastats unavailable\\n' > "$d/telemetry.log"
fi
'''.replace('OBSERVER_SECONDS', str(seconds+5))


OBSERVATIONS_END = '''if [ -n "$lab_observer" ]; then sleep 0.6; fi
cleanup_observer
# Bounded, hardware-filtered diagnostic logs; no full system/SSH journal.
timeout --signal=TERM --kill-after=1 4 sh -c 'dmesg | grep -Ei "tegra|nvgpu|nvhost|nvmap|host1x|gpu|iommu|nvdec|msenc|EXT4-fs|I/O error" | tail -n 150' > "$d/kernel.log" 2>&1 || true
timeout --signal=TERM --kill-after=1 4 sh -c 'journalctl -k --no-pager -n 500 | grep -Ei "tegra|nvgpu|nvhost|nvmap|host1x|gpu|iommu|nvdec|msenc|EXT4-fs|I/O error" | tail -n 150' > "$d/journal.log" 2>&1 || true
'''


def guard(serial):
    return r"""set -eu
[ "$(uname -m)" = aarch64 ]
tr '\000' '\n' < /proc/device-tree/model | grep -Eiq '^NVIDIA Jetson Nano( |$)'
tr '\000' '\n' < /proc/device-tree/compatible | grep -qx nvidia,tegra210
[ "$(tr -d '\000' < /proc/device-tree/serial-number)" = SERIAL_VALUE ]
""".replace('SERIAL_VALUE', shlex.quote(serial))


def remote_lock(serial):
    name = '/tmp/nano-reborn-lab-lock-' + hashlib.sha256(serial.encode()).hexdigest()
    return '''umask 077
lockdir=LOCK_VALUE
if mkdir -m 700 "$lockdir" 2>/dev/null; then :; fi
[ -d "$lockdir" ] && [ ! -L "$lockdir" ]
[ "$(stat -c %u "$lockdir")" = "$(id -u)" ]
[ ! -L "$lockdir/lock" ]
exec 9> "$lockdir/lock"
flock -n 9 || { echo 'Device already locked' >&2; exit 73; }
'''.replace('LOCK_VALUE', shlex.quote(name))


def deploy_body(payload, seconds=15, observe=False):
    if type(seconds) is not int or not 1 <= seconds <= 120:raise ValueError("Invalid remote timeout")
    digest = hashlib.sha256(payload.encode()).hexdigest()
    encoded = base64.b64encode(payload.encode()).decode()
    # Base64 keeps payload delimiters from becoming shell syntax. Timeout exists on
    # both execution and transport; keep complete remote logs for reconnection.
    return '''set -eu
umask 077
for tool in mktemp base64 sha256sum timeout awk stat flock; do command -v "$tool" >/dev/null; done
d=$(mktemp -d /tmp/nano-reborn-lab.XXXXXXXXXX)
printf 'REMOTE_DIR=%s\\n' "$d"
printf '%s' PAYLOAD_VALUE | base64 -d > "$d/smoke.sh"
printf '%s\\n' DIGEST_VALUE > "$d/smoke.sha256"
printf '%s  %s\\n' DIGEST_VALUE "$d/smoke.sh" | sha256sum -c -
OBSERVATIONS_START
set +e
(ulimit -c 0; exec timeout --signal=TERM --kill-after=2 TIMEOUT_VALUE sh "$d/smoke.sh") > "$d/stdout.log" 2> "$d/stderr.log"
rc=$?
set -e
printf '%s\\n' "$rc" > "$d/exit.code"
OBSERVATIONS_END
cat "$d/stdout.log"
cat "$d/stderr.log" >&2
printf 'REMOTE_EXIT=%s\\n' "$rc"
exit "$rc"
'''.replace('PAYLOAD_VALUE', shlex.quote(encoded)).replace('DIGEST_VALUE', shlex.quote(digest)).replace('TIMEOUT_VALUE', str(seconds)).replace('OBSERVATIONS_START', observations_start(seconds) if observe else '').replace('OBSERVATIONS_END', OBSERVATIONS_END if observe else '')


def deploy(serial, payload, seconds=15, observe=False):
    return guard(serial) + remote_lock(serial) + deploy_body(payload, seconds, observe)


def directory_from_output(output):
    paths = [line.removeprefix('REMOTE_DIR=') for line in output.splitlines() if line.startswith('REMOTE_DIR=')]
    if len(paths) != 1 or not REMOTE_DIR.fullmatch(paths[0]):
        raise ValueError('No unique validated remote directory in deployment output')
    return paths[0]


def retrieve_body(directory, digest, observe=False):
    if not REMOTE_DIR.fullmatch(directory) or not re.fullmatch(r'[a-f0-9]{64}', digest):
        raise ValueError('Invalid remote directory or artifact digest')
    return '''set -eu
d=DIRECTORY_VALUE
[ -d "$d" ] && [ ! -L "$d" ]
[ "$(stat -c %u "$d")" = "$(id -u)" ]
for name in smoke.sh FILE_NAMES; do
    [ -f "$d/$name" ] || exit 74
    [ ! -L "$d/$name" ] || exit 74
done
[ "$(cat "$d/smoke.sha256")" = DIGEST_VALUE ]
printf '%s  %s\\n' DIGEST_VALUE "$d/smoke.sh" | sha256sum -c - >/dev/null
for name in FILE_NAMES; do
    printf 'LABFILE:%s:' "$name"
    base64 < "$d/$name" | tr -d '\\n'
    printf '\\n'
done
'''.replace('DIRECTORY_VALUE', shlex.quote(directory)).replace('DIGEST_VALUE', shlex.quote(digest)).replace('FILE_NAMES', ' '.join(FILES + (OBSERVATION_FILES if observe else ())))


def retrieve(serial, directory, digest, observe=False):
    return guard(serial) + remote_lock(serial) + retrieve_body(directory, digest, observe)


def decode_logs(output, digest, observe=False):
    files = {}
    expected = FILES + (OBSERVATION_FILES if observe else ())
    for line in output.splitlines():
        if not line.startswith('LABFILE:'):
            raise ValueError('Unexpected retrieval output')
        _, name, data = line.split(':', 2)
        if name not in expected or name in files:
            raise ValueError('Unexpected or repeated log file')
        files[name] = base64.b64decode(data, validate=True)
    if set(files) != set(expected) or files['smoke.sha256'] != (digest+'\n').encode():
        raise ValueError('Incomplete or mismatched retrieved logs')
    if not re.fullmatch(rb'[0-9]{1,3}\n', files['exit.code']) or not 0 <= int(files['exit.code']) <= 255:
        raise ValueError('Invalid remote exit code')
    return files
