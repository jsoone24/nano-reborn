"""Check the build host, or a Jetson Nano over SSH or a serial port, and keep a report of each run. Nothing is flashed."""
import argparse
import contextlib
import datetime
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import ipaddress
import stat
from labprocess import run
import labuart
import labremote
import labbuild
import labhost
import labprobes
import sys
import uuid
import time
import math

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
from labpaths import ProjectPath as Path
ROOT = Path(ROOT)
IDENTITY = labremote.IDENTITY
INVENTORY = """uname -a
cat /etc/os-release
cat /etc/nv_tegra_release
findmnt -no SOURCE,FSTYPE,OPTIONS /
lsblk -o NAME,SIZE,TYPE,FSTYPE,MOUNTPOINT
free -h
cat /boot/extlinux/extlinux.conf
for node in /dev/nvhost* /dev/nvmap /dev/video*; do if [ -e "$node" ]; then ls -l "$node"; else printf 'ABSENT: %s\\n' "$node"; fi; done
dpkg-query -W -f='${db:Status-Abbrev} ${binary:Package}\\t${Version}\\n' 'nvidia-l4t-*' '*cuda*' '*cudnn*' '*tensorrt*' 2>/dev/null
"""

class Blocked(Exception):
    pass


def config(path):
    try:
        c = json.loads(path.read_text())
    except (OSError, ValueError) as e:
        raise Blocked('Local target config unavailable or invalid') from e
    if not isinstance(c, dict) or set(c) != {'host', 'user', 'serial', 'port', 'known_hosts'}:
        raise Blocked('Config must contain only host, user, serial, port, known_hosts')
    if not isinstance(c['user'], str) or not re.fullmatch(r'[a-zA-Z_][a-zA-Z0-9_-]{0,31}', c['user']):
        raise Blocked('Invalid user')
    if not isinstance(c['serial'], str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,127}', c['serial']):
        raise Blocked('Invalid serial')
    host = c['host']
    if not isinstance(host, str) or len(host) > 253 or any('REPLACE' in str(c[k]) for k in ('host', 'user', 'serial')):
        raise Blocked('Unconfirmed target')
    try:
        ipaddress.ip_address(host)
    except ValueError:
        if not all(re.fullmatch(r'[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?', part) for part in host.split('.')):
            raise Blocked('Invalid address')
    if type(c['port']) is not int or not 1 <= c['port'] <= 65535:
        raise Blocked('Invalid port')
    kh = c['known_hosts']
    if not isinstance(kh, str) or not kh or any(ch.isspace() or ch in '%"\\' for ch in kh):
        raise Blocked('known_hosts path must not contain whitespace, percent, quotes or backslash')
    kh = (ROOT / kh).resolve()
    try:
        info = kh.stat()
        if not stat.S_ISREG(info.st_mode) or not info.st_size or info.st_mode & 0o022:
            raise Blocked('known_hosts must be a nonempty regular file, not group/world writable')
    except OSError as e:
        raise Blocked('Provide independently verified known_hosts entry') from e
    c['known_hosts'] = str(kh)
    return c


def control_socket(path):
    """Only reuse a live socket owned by this user in a private directory."""
    path = path.absolute()
    try:
        info, parent = path.lstat(), path.parent.lstat()
    except OSError as e:
        raise Blocked('SSH control socket unavailable') from e
    if (not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.getuid()
            or info.st_mode & 0o077 or not stat.S_ISDIR(parent.st_mode)
            or parent.st_uid != os.getuid() or parent.st_mode & 0o077
            or any(ch.isspace() or ch in '%"\\' for ch in str(path))):
        raise Blocked('SSH control socket and its directory must be private and owned by this user')
    return str(path)


def ssh(c):
    reuse = ['-S', c['control_path'], '-o', 'ControlMaster=no', '-o', 'ControlPersist=no'] if c.get('control_path') else []
    return ['ssh', *reuse, '-F', '/dev/null', '-o', 'BatchMode=yes', '-o', 'StrictHostKeyChecking=yes',
            '-o', 'UserKnownHostsFile=' + c['known_hosts'], '-o', 'GlobalKnownHostsFile=/dev/null',
            '-o', 'ConnectTimeout=8', '-o', 'ConnectionAttempts=1', '-o', 'ServerAliveInterval=5',
            '-o', 'ServerAliveCountMax=2', '-o', 'ClearAllForwardings=yes', '-o', 'ForwardAgent=no',
            '-o', 'ForwardX11=no', '-o', 'PermitLocalCommand=no', '-o', 'RequestTTY=no', '-p', str(c['port']),
            c['user'] + '@' + c['host']]


def verify(output, serial):
    pairs = [line.split('=', 1) for line in output.splitlines() if '=' in line]
    fields = dict(pairs)
    if len(pairs) != 4 or set(fields) != {'ARCH', 'MODEL', 'COMPAT', 'SERIAL'}:
        raise Blocked('Malformed or ambiguous target identity')
    if fields.get('ARCH') != 'aarch64' or 'jetson nano' not in fields.get('MODEL', '').lower() or 'nvidia,tegra210' not in fields.get('COMPAT', '').split('|'):
        raise Blocked('Target is not an identified original Jetson Nano/Tegra210')
    if fields.get('SERIAL') != serial:
        raise Blocked('Target serial mismatch')
    return fields


@contextlib.contextmanager
def lock(serial):
    directory = ROOT / '.local/locks'
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / (hashlib.sha256(serial.encode()).hexdigest() + '.lock')).open('a') as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as e:
            raise Blocked('Target already locked') from e
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('action', choices=['doctor', 'inventory', 'target-info', 'baseline', 'deploy', 'test', 'logs', 'report', 'uart', 'build', 'device-inventory', 'collect-logs', 'run-tests', 'wait-for-device', 'test-plan', 'reboot', 'rollback'])
    p.add_argument('--config', type=Path, default=ROOT / '.local/nano.json')
    p.add_argument('--control-path', type=Path, help='Reuse an authenticated private OpenSSH master socket; no password is stored')
    p.add_argument('--target', choices=['native', 'aarch64'], default='native')
    p.add_argument('--uart-config', type=Path, default=ROOT / '.local/uart.json')
    p.add_argument('--from-report', type=Path, help='Fetch the logs that the run of this report left on the board')
    p.add_argument('--probe', choices=labprobes.PROBES, help='Optional GPU probe after successful device inventory; default is CPU transport smoke')
    p.add_argument('--device-python', default='python3', help='Absolute device virtualenv Python path for a GPU probe; defaults to python3')
    p.add_argument('--profile', choices=['full', 'modern'], default='full')
    p.add_argument('--seconds', type=float, default=30)
    args = p.parse_args(argv)
    args.action = {'device-inventory': 'inventory', 'collect-logs': 'logs', 'run-tests': 'test'}.get(args.action, args.action)
    if not math.isfinite(args.seconds) or args.seconds <= 0 or args.seconds > 3600:
        p.error('--seconds must be finite and in (0, 3600]')
    if args.probe and args.action not in ('test', 'deploy'):
        p.error('--probe is only valid with test, run-tests or deploy')
    if args.device_python != 'python3' and not args.probe:
        p.error('--device-python requires --probe')
    if args.from_report is not None and args.action != 'logs':
        p.error('--from-report is only valid with logs')
    os.umask(0o077)
    out = ROOT / 'artifacts' / (datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%dT%H%M%SZ') + '-' + uuid.uuid4().hex[:8])
    out.mkdir(parents=True)
    timestamp = datetime.datetime.now(datetime.timezone.utc).isoformat()
    report = dict(action=args.action, status='NOT_RUN', evidence_class='HOST' if args.action == 'doctor' else 'REAL_NANO', commands=[], target=None)
    report['started_at'] = timestamp
    report['commit'] = run(['git', '-C', str(ROOT), 'rev-parse', 'HEAD'])['stdout'].strip()
    report['working_tree'] = run(['git', '-C', str(ROOT), 'status', '--short'])['stdout']
    report['source_sha256'] = {str(f.relative_to(ROOT)): hashlib.sha256(f.read_bytes()).hexdigest() for folder in ('tools', 'examples') for f in (ROOT / folder).glob('*') if f.is_file()}
    def record(cmd, **kw):
        r = run(cmd, **kw)
        if data := kw.get('data'):
            r['stdin_sha256'] = hashlib.sha256(data.encode()).hexdigest()
            (out / ('command-%02d.stdin' % len(report['commands']))).write_text(data)
        index = len(report['commands'])
        for stream in ('stdout', 'stderr'):
            logfile = out / ('command-%02d.%s.log' % (index, stream))
            logfile.write_text(r[stream])
            r[stream + '_path'] = str(logfile)
        report['commands'].append(r)
        return r
    try:
        if args.action in ('reboot', 'rollback'):
            raise Blocked('Not available: there is no tested automatic way to reboot a board or to go back to an older system. Nothing was sent to the board.')
        elif args.action == 'test-plan':
            report['evidence_class'] = 'PLAN'
            report['profile'] = args.profile
            report['tests'] = json.loads((ROOT/'tests/device/matrix.json').read_text())
            for item in report['tests']:
                item['status'] = 'NOT_RUN'
                item['reason'] = 'Plan only; no test was run'
                if item['id'] == 'tensorrt' and args.profile == 'modern':
                    item['reason'] = 'The Modern edition has no TensorRT'
            report['status'] = 'NOT_RUN'
        elif args.action == 'build':
            report['evidence_class'] = 'HOST'
            report['build'] = labbuild.build(ROOT, out, args.target, record)
            report['status'] = report['build']['status']
        elif args.action == 'uart':
            report['evidence_class'] = 'UART_UNATTRIBUTED'
            settings = labuart.load_settings(args.uart_config)
            report['uart_settings'] = settings
            report['capture'] = labuart.capture(settings['port'], settings['baud'], args.seconds, out)
            report['status'] = report['capture']['status']
        elif args.action == 'doctor':
            report['host'] = labhost.doctor(ROOT, record)
            report['status'] = report['host']['status']
        elif args.action in ('logs', 'report') and args.from_report is None:
            report['evidence_class'] = 'LOCAL_REPORT'
            report['reports'] = [str(x) for x in sorted((ROOT / 'artifacts').glob('*/result.json'))]
            report['status'] = 'PASS'
        else:
            if args.probe == 'tensorrt' and args.profile == 'modern':
                raise Blocked('The Modern edition has no TensorRT')
            c = config(args.config)
            if args.control_path is not None:
                c['control_path'] = control_socket(args.control_path)
                report['authentication'] = 'existing-openssh-control-master'
            report['target'] = {k: c[k] for k in ('host', 'user', 'port', 'serial')}
            with lock(c['serial']):
                deadline = time.monotonic() + min(args.seconds, 300)
                while True:
                    r = record(ssh(c) + ['sh -s'], data=IDENTITY,
                               timeout=max(.1, min(20, deadline-time.monotonic())) if args.action == 'wait-for-device' else 30)
                    if r['exit_code'] == 0 or args.action != 'wait-for-device' or time.monotonic() >= deadline:
                        break
                    time.sleep(min(2, max(0, deadline-time.monotonic())))
                if r['exit_code']:
                    raise Blocked('SSH identity query failed; see command exit code')
                report['identity'] = verify(r['stdout'], c['serial'])
                if args.action == 'wait-for-device':
                    report.update(status='PASS', notes='The board answered over SSH and is the configured one. This does not show that it was restarted.')
                elif args.action == 'logs':
                    if args.from_report is None:
                        raise Blocked('Use --from-report to retrieve remote logs')
                    previous = json.loads(args.from_report.read_text())
                    if not isinstance(previous, dict) or previous.get('action') not in ('deploy', 'test') or previous.get('evidence_class') != 'REAL_NANO' or previous.get('target') != report['target']:
                        raise Blocked('Source deployment report does not match this target')
                    directory = previous.get('remote_directory', '')
                    digest = previous.get('artifact_sha256', '')
                    schema = previous.get('log_schema', 1)
                    if schema not in (1, 2):
                        raise Blocked('Unknown deployment log schema')
                    script = labremote.retrieve(c['serial'], directory, digest, observe=schema==2)
                    r = record(ssh(c) + ['sh -s'], data=script)
                    if r['exit_code'] != 0:
                        raise Blocked('The logs on the board are not available: the run may not have ended, or files changed')
                    files = labremote.decode_logs(r['stdout'], digest, observe=schema==2)
                    report['retrieved'] = {}
                    for name, data in files.items():
                        path = out / ('retrieved-' + name)
                        path.write_bytes(data)
                        report['retrieved'][name] = {'path': str(path), 'sha256': hashlib.sha256(data).hexdigest()}
                    report['remote_exit_code'] = int(files['exit.code'])
                    if schema == 2:
                        report['telemetry_status'] = 'PASS_REAL_HW' if b'GR3D_FREQ' in files['telemetry.log'] else 'NOT_RUN'
                    report['status'] = 'PASS'
                    report['notes'] = 'PASS means log retrieval succeeded; inspect remote_exit_code for experiment result.'
                elif args.action == 'target-info':
                    script = (ROOT/'tools/device_inventory.py').read_text()
                    r = record(ssh(c) + ['python3 - --serial ' + shlex.quote(c['serial'])], data=script, timeout=300)
                    if r['exit_code']:
                        raise Blocked('Extended inventory collection failed; see command logs')
                    report['inventory'] = json.loads(r['stdout'])
                    report['status'] = 'PASS'
                    report['notes'] = 'Read-only collection completed. Look at each item for missing permissions or tools. No function was tested.'
                elif args.action in ('inventory', 'baseline'):
                    # Each command separately logged: missing packages do not hide earlier failures.
                    for line in INVENTORY.splitlines():
                        if line:
                            record(ssh(c) + ['sh -s'], data=labremote.guard(c['serial']) + line + '\n')
                    report['status'] = 'PASS' if all(r['exit_code'] == 0 for r in report['commands']) else 'FAIL'
                    report['notes'] = 'Read-only list. No function of the GPU or of other devices was tested.'
                else:
                    payload = labprobes.payload(ROOT, args.probe, c['serial'], args.device_python) if args.probe else (ROOT / 'examples/smoke.sh').read_text()
                    report['probe'] = args.probe or 'cpu-transport'
                    if args.probe:
                        report['device_python'] = args.device_python
                    digest = hashlib.sha256(payload.encode()).hexdigest()
                    report['artifact_sha256'] = digest
                    report['log_schema'] = 2
                    script = labremote.deploy(c['serial'], payload, seconds=60 if args.probe else 15, observe=True)
                    r = record(ssh(c) + ['sh -s'], data=script, timeout=80 if args.probe else 40)
                    try:
                        report['remote_directory'] = labremote.directory_from_output(r['stdout'])
                    except ValueError:
                        report['remote_directory'] = None
                    report['status'] = 'PASS' if r['exit_code'] == 0 and report['remote_directory'] is not None and (labprobes.passed(r['stdout'], args.probe) if args.probe else 'CPU_SMOKE_PASS sum=5050' in r['stdout']) and 'REMOTE_EXIT=0' in r['stdout'] else 'FAIL'
                    if args.probe and r['exit_code'] == 2:
                        report.update(status='BLOCKED', reason='Something that the test needs is missing on the board; see the logs')
                    report['notes'] = ('GPU probe ' + args.probe + '. ' if args.probe else 'CPU shell smoke only. ') + ' The files stay on the board. After a broken connection, fetch the logs with the action logs and --from-report.'
    except (Blocked, labuart.CaptureBlocked) as e:
        report.update(status='BLOCKED', reason=str(e))
    except (OSError, ValueError) as e:
        report.update(status='FAIL', reason=type(e).__name__ + ': ' + str(e))
    except KeyboardInterrupt:
        report.update(status='FAIL', reason='Interrupted by user')
    report['finished_at'] = datetime.datetime.now(datetime.timezone.utc).isoformat()
    (out / 'result.json').write_text(json.dumps(report, indent=2) + '\n')
    print(json.dumps({'status': report['status'], 'report': str(out / 'result.json')}))
    return {'PASS': 0, 'FAIL': 1, 'BLOCKED': 2, 'NOT_RUN': 3}[report['status']]
