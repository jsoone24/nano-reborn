"""List the hardware and software of a Nano. tools/lab sends this file over SSH to Python 3.6 or newer.

It only reads: it installs nothing, writes to no bus, and leaves out environment
variables, command lines of processes and files with credentials. The output has the
serial number and network addresses of the board, so do not publish it.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import subprocess
import time
from urllib.parse import urlsplit


def public_repo_url(value):
    parsed = urlsplit(value)
    host = parsed.hostname or ''
    allowed = host == 'repo.download.nvidia.com' or host == 'developer.download.nvidia.com' or host == 'ubuntu.com' or host.endswith('.ubuntu.com')
    if not allowed:
        return '<custom-repository-redacted>'
    return parsed.scheme + '://' + host + parsed.path


def run(name, argv, timeout=15, expected=(0,)):
    result = dict(name=name, command=argv, started_unix=time.time())
    try:
        proc = subprocess.run(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)
        result.update(exit_code=proc.returncode,
                      stdout=proc.stdout[:1048576].decode('utf-8', 'replace'),
                      stderr=proc.stderr[:1048576].decode('utf-8', 'replace'))
        result['status'] = 'PASS_REAL_HW' if proc.returncode in expected else 'BLOCKED'
        if len(proc.stdout) > 1048576 or len(proc.stderr) > 1048576:
            result.update(status='BLOCKED', reason='Output truncated at 1 MiB')
    except (OSError, subprocess.TimeoutExpired) as exc:
        result.update(exit_code=124 if isinstance(exc, subprocess.TimeoutExpired) else 127,
                      status='BLOCKED', reason=type(exc).__name__)
    result['finished_unix'] = time.time()
    return result


def read_file(path, binary=False):
    try:
        data = Path(path).read_bytes()
        return {'path': str(path), 'bytes': len(data), 'sha256': hashlib.sha256(data).hexdigest(),
                'value': data.hex() if binary else data.rstrip(b'\0').decode('utf-8', 'replace')}
    except OSError as exc:
        return {'path': str(path), 'status': 'BLOCKED', 'reason': type(exc).__name__}


def collect(serial):
    dt = Path('/proc/device-tree')
    model = (dt/'model').read_bytes().rstrip(b'\0').decode()
    compat = (dt/'compatible').read_bytes().rstrip(b'\0').decode().split('\0')
    actual = (dt/'serial-number').read_bytes().rstrip(b'\0').decode()
    if platform.machine() != 'aarch64' or not model.startswith('NVIDIA Jetson Nano') or 'nvidia,tegra210' not in compat or serial != actual:
        raise ValueError('Original Nano identity mismatch')
    result = dict(evidence_class='REAL_NANO', read_only=True, uid=os.geteuid(),
                  model=model, compatible=compat, serial=actual, started_unix=time.time())
    specs = [
        ('os', ['cat', '/etc/os-release', '/etc/nv_tegra_release']),
        ('kernel', ['uname', '-a']),
        ('packages', ['dpkg-query', '-W', '-f=${db:Status-Abbrev} ${binary:Package}\t${Version}\n']),
        ('partitions', ['lsblk', '-b', '-o', 'NAME,SIZE,TYPE,FSTYPE,MOUNTPOINT,PARTUUID']),
        ('partition-table', ['sfdisk', '--json', '/dev/mmcblk0']),
        ('mounts', ['findmnt', '-J', '-o', 'TARGET,SOURCE,FSTYPE,OPTIONS']),
        ('storage', ['df', '-h']),
        ('memory', ['free', '-h']),
        ('swap', ['swapon', '--show']),
        ('python', ['python3', '--version']),
        ('gcc', ['gcc', '--version']),
        ('glibc', ['getconf', 'GNU_LIBC_VERSION']),
        ('cuda-compiler', ['/usr/local/cuda/bin/nvcc', '--version']),
        ('library-cache', ['ldconfig', '-p']),
        ('docker', ['docker', 'version', '--format', '{{.Server.Version}}']),
        ('containerd', ['containerd', '--version']),
        ('runc', ['runc', '--version']),
        ('nvpmodel', ['nvpmodel', '-q']),
        ('network-address', ['ip', '-j', 'address', 'show']),
        ('network-link', ['ip', '-s', 'link', 'show']),
        ('network-route', ['ip', 'route', 'show']),
        ('usb', ['lsusb']),
        ('usb-topology', ['lsusb', '-t']),
        ('modules', ['lsmod']),
        ('clock-summary', ['cat', '/sys/kernel/debug/clk/clk_summary']),
        ('display-modes', ['env', 'DISPLAY=:0', 'xrandr', '--query']),
        ('graphics', ['env', 'DISPLAY=:0', 'glxinfo', '-B']),
        ('gstreamer', ['gst-inspect-1.0', '--version']),
        ('encoder', ['gst-inspect-1.0', 'nvv4l2h264enc']),
        ('decoder', ['gst-inspect-1.0', 'nvv4l2decoder']),
    ]
    result['commands'] = [run(name, argv) for name, argv in specs]
    result['commands'].append(run('tegrastats', ['timeout', '--signal=TERM', '--kill-after=2', '4', 'tegrastats', '--interval', '1000'], timeout=8, expected=(124,)))
    # Never store entire kernel/system journals. Match only hardware-related lines.
    for name, argv in [('dmesg-tegra', ['dmesg']), ('journal-kernel-tegra', ['journalctl', '-k', '--no-pager', '-n', '2000'])]:
        row = run(name, argv)
        text = row.get('stdout', '')
        row['stdout'] = '\n'.join(line for line in text.splitlines() if re.search(r'tegra|nvgpu|nvhost|nvmap|host1x|gm20b|gpu|iommu|firmware|soctherm|nvdec|msenc|vi\b|csi\b', line, re.I))
        result['commands'].append(row)
    result['apt_sources'] = []
    files = [Path('/etc/apt/sources.list')] + list(Path('/etc/apt/sources.list.d').glob('*.list')) + list(Path('/etc/apt/sources.list.d').glob('*.sources'))
    for path in files:
        if not path.is_file():
            continue
        urls = []
        for line in path.read_text().splitlines():
            if line.lstrip().startswith('#'):
                continue
            urls.extend(public_repo_url(value) for value in re.findall(r'https?://[^\s\]]+', line))
        result['apt_sources'].append(dict(file=path.name, public_urls=sorted(set(urls)), raw_contents_retained=False))
    result['device_tree'] = []
    for path in sorted(dt.rglob('*')):
        # DT property values are data, never commands. Avoid dumping unrelated nodes.
        if not path.is_file():
            continue
        rel = str(path.relative_to(dt))
        if (path.name in ('compatible', 'status') and re.search(r'gpu|host1x|nvdec|msenc|nvenc|isp|csi|vi@|clock|regulator|thermal|iommu', rel, re.I)) or rel in ('nvidia,dtsfilename', 'nvidia,boardids') or rel.startswith('chosen/plugin-manager/ids/'):
            result['device_tree'].append(read_file(path, binary=path.name not in ('compatible', 'status', 'nvidia,dtsfilename')))
    result['sysfs'] = []
    for pattern in ('/sys/class/thermal/thermal_zone*/type', '/sys/class/thermal/thermal_zone*/temp', '/sys/devices/57000000.gpu/devfreq/*/cur_freq', '/sys/devices/gpu.0/load', '/sys/block/mmcblk0/device/type', '/sys/devices/pwm-fan/target_pwm', '/sys/devices/pwm-fan/rpm_measured'):
        import glob
        result['sysfs'].extend(read_file(p) for p in glob.glob(pattern))
    result['boot_control'] = []
    path = Path('/etc/nv_boot_control.conf')
    if path.is_file():
        result['boot_control'] = [line for line in path.read_text().splitlines() if line.startswith(('TNSPEC ', 'COMPATIBLE_SPEC ', 'TEGRA_CHIPID '))]
    result['finished_unix'] = time.time()
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--serial', required=True)
    args = parser.parse_args()
    print(json.dumps(collect(args.serial), sort_keys=True))
