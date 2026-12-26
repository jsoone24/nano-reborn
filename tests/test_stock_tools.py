# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Nano Reborn contributors
"""examples/stock_tools: the report, the low memory warning, nvidia-docker, gst-install; the kernel fragment of the
stock drivers; the VisionWorks entries and tools of the SDK kit."""
import hashlib
import json
import os
import re
import shutil
import struct
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT / 'examples/stock_tools'
KIT = ROOT / 'examples/nano_reborn_sdk'
VW = '/opt/nano-reborn/sdk-kit/visionworks-r32'


class Case(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir)

    def program(self, name, text):
        p = self.dir / 'bin' / name
        p.parent.mkdir(exist_ok=True)
        p.write_text('#!/bin/sh\n' + text)
        p.chmod(0o755)

    def sh(self, *args, **env):
        path = '%s:%s' % (self.dir / 'bin', os.environ['PATH'])
        return subprocess.run([str(a) for a in args], env=dict(os.environ, PATH=path, HOME=str(self.dir), **env),
                              capture_output=True, text=True, cwd=self.dir)


class MemoryWarning(Case):
    def warn(self, steps, config='THRESHOLD_MB=200\nREARM_MB=100\n'):
        """The numbers in the notifications while the available memory takes the values STEPS (MB)."""
        self.program('notify-send', 'echo "$*" >> "$HOME/said"\n')
        # each sleep puts the next value in place
        rest = self.dir / 'values'
        rest.write_text(''.join('%d\n' % s for s in steps[1:]))
        self.program('sleep', 'v=$(head -n 1 "$HOME/values")\nsed -i 1d "$HOME/values"\n'
                              'echo "MemFree: 1 kB\nMemAvailable: $((v * 1024)) kB" > "$HOME/meminfo"\n')
        (self.dir / 'meminfo').write_text('MemTotal: 9 kB\nMemAvailable: %d kB\n' % (steps[0] * 1024))
        (self.dir / 'conf').write_text(config)
        r = self.sh('sh', TOOLS / 'nvmemwarning.sh', JNR_MEMINFO=str(self.dir / 'meminfo'),
                    JNR_MEMWARNING_CONFIG=str(self.dir / 'conf'), JNR_MEMWARNING_ROUNDS=str(len(steps)))
        said = self.dir / 'said'
        return r.returncode, [int(x) for x in re.findall(r'Only (\d+) MB', said.read_text())] if said.exists() else []

    def test_one_warning_until_memory_is_free_again(self):
        self.assertEqual(self.warn([900, 150, 90, 250, 120, 301, 199]), (0, [150, 199]))

    def test_threshold_and_switch(self):
        self.assertEqual(self.warn([900, 450], 'THRESHOLD_MB=500\n'), (0, [450]))
        (self.dir / 'said').unlink()
        self.assertEqual(self.warn([10], 'THRESHOLD_MB=0\n'), (0, []))
        self.assertEqual(self.warn([10], 'THRESHOLD_MB=abc\n'), (78, []))

    def test_shipped_configuration(self):
        conf = dict(l.split('=') for l in (TOOLS / 'nvmemwarning.conf').read_text().splitlines() if l[:1] not in ('#', ''))
        self.assertEqual(set(conf), {'THRESHOLD_MB', 'REARM_MB', 'INTERVAL_S'})


class Docker(Case):
    def test_arguments(self):
        run = ['--runtime=nvidia', '-e', 'NVIDIA_VISIBLE_DEVICES=all']
        self.program('docker', 'for a; do echo "[$a]"; done\n')
        for args, want in ((['run', '--rm', 'a b', 'run'], ['run'] + run + ['--rm', 'a b', 'run']),
                           (['--context', 'run', 'create', 'x'], ['--context', 'run', 'create'] + run + ['x']),
                           (['container', 'run', 'x'], ['container', 'run'] + run + ['x']),
                           (['images', 'run'], ['images', 'run']), ([], [])):
            r = self.sh('sh', TOOLS / 'nvidia-docker', *args)
            self.assertEqual(r.stdout.splitlines(), ['[%s]' % a for a in want])


class Report(Case):
    def test_report_masks_and_writes(self):
        self.program('lsusb', 'echo "Bus 1 iSerial: ABC123 aa:bb:cc:dd:ee:ff"\necho "wlx00e04c112233 inet6 fe80::2e0:4cff:fe11:2233/64 dev_AA_BB_CC_DD_EE_01"\n')
        text = (TOOLS / 'nvidia-bug-report-tegra.sh').read_text()
        (self.dir / 'r.sh').write_text(re.sub(r'(?m)^PATH=.*$', '', text))
        r = self.sh('sh', self.dir / 'r.sh', JNR_REPORT_ANY_USER='1', JNR_REPORT_TIMEOUT='2')
        self.assertEqual(r.returncode, 0, r.stderr)
        log = self.dir / 'nvidia-bug-report-tegra.log'
        self.assertEqual(log.stat().st_mode & 0o77, 0)
        out = log.read_text(errors='replace')
        self.assertIn('Bus 1 iSerial: XXXX XX:XX:XX:XX:XX:XX', out)
        self.assertIn('wlxXXXXXXXXXXXX inet6 fe80::XXXX:XXff:feXX:XXXX/64 dev_XX_XX_XX_XX_XX_XX', out)
        self.assertIn('==== /proc/meminfo ====', out)

    def test_wrong_option(self):
        self.assertEqual(self.sh('sh', TOOLS / 'nvidia-bug-report-tegra.sh', '--x').returncode, 64)


class DramInfo(Case):
    def test_output(self):
        for f, data in (('proc/device-tree/compatible', b'nvidia,p3450-0000\0nvidia,tegra210\0'),
                        ('proc/device-tree/memory@80000000/reg', struct.pack('>4Q', 0x80000000, 0x7ee00000, 0x100000000, 0x7f200000)),
                        ('proc/meminfo', b'MemTotal: 4058000 kB\n'), ('sys/kernel/debug/clk/emc/clk_rate', b'1600000000\n'),
                        ('sys/kernel/debug/emc/max_rate', b'1600000000\n'),
                        ('sys/kernel/debug/emc/available_rates', b'204000000 1600000000\n')):
            p = self.dir / f
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(data)
        r = self.sh('sh', TOOLS / 'nv_get_dram_info', JNR_ROOT=str(self.dir))
        self.assertEqual((r.returncode, r.stdout.splitlines()), (0, [
            'Type: LPDDR4, 64 bits', 'Size: 4064 MiB', 'Usable by Linux: 3962 MiB', 'Clock now: 1600.0 MHz, 25.6 GB/s',
            'Upper limit: 1600.0 MHz, 25.6 GB/s', 'Clocks (MHz): 204.0 1600.0']), r.stderr)
        self.assertEqual(self.sh('sh', TOOLS / 'nv_get_dram_info', JNR_ROOT='/nothing').returncode, 1)


class GstInstall(Case):
    def test_refusals(self):
        for a in (['--version=1.14.5'], ['--version=x'], ['--version=1.24.2', '--prefix=/usr'], ['--jobs=0', '--version=1.24.2']):
            self.assertEqual(self.sh('sh', TOOLS / 'gst-install', *a).returncode, 64, a)

    def test_order_and_checksum(self):
        src = self.dir / 'src'
        for m in ('gstreamer', 'gst-plugins-base', 'gst-plugins-good', 'gst-plugins-bad', 'gst-plugins-ugly', 'gst-libav'):
            (src / m / (m + '-1.24.2')).mkdir(parents=True)
            f = m + '-1.24.2.tar.xz'
            subprocess.run(['tar', '-cJf', f, m + '-1.24.2'], cwd=src / m, check=True)
            (src / m / (f + '.sha256sum')).write_text(
                '%s  %s\n' % (hashlib.sha256((src / m / f).read_bytes()).hexdigest(), f))
        for n in ('meson', 'ninja'):
            self.program(n, 'echo %s "$*" >> "$HOME/calls"\n' % n)
        args = ['--version=1.24.2', '--no-packages', '--prefix=%s/new' % self.dir]
        env = {'GST_INSTALL_URL': src.as_uri(), 'TMPDIR': str(self.dir)}
        r = self.sh('sh', TOOLS / 'gst-install', *args, **env)
        self.assertEqual(r.returncode, 0, r.stderr)
        calls = (self.dir / 'calls').read_text().splitlines()
        self.assertEqual(len(calls), 18)
        self.assertRegex(calls[0], r'^meson setup .*/b-gstreamer .* --prefix=%s/new ' % self.dir)
        multi = subprocess.run(['cc', '-print-multiarch'], capture_output=True, text=True).stdout.strip()
        self.assertIn('LD_LIBRARY_PATH=%s/new/lib/%s\n' % (self.dir, multi), r.stdout)
        self.assertIn('GST_PLUGIN_PATH=%s/new/lib/%s/gstreamer-1.0' % (self.dir, multi), r.stdout)
        self.assertEqual(list(self.dir.glob('gst-install.*')), [])
        (src / 'gst-plugins-base/gst-plugins-base-1.24.2.tar.xz').write_bytes(b'x')
        r = self.sh('sh', TOOLS / 'gst-install', *args, **env)
        self.assertEqual((r.returncode, 'wrong checksum' in r.stderr), (1, True))


class Lists(unittest.TestCase):
    def test_every_script_parses(self):
        for p in [q for q in TOOLS.iterdir() if q.read_bytes()[:2] == b'#!'] + list((KIT / 'tools').glob('jsdk-visionworks-*')):
            self.assertEqual(subprocess.run(['sh', '-n', str(p)]).returncode, 0, p)
            self.assertTrue(p.stat().st_mode & 0o100, p)

    def test_kernel_fragment_is_in_both_kernels(self):
        path = 'kernel/configs/nano-stock-drivers.fragment'
        data = (ROOT / path).read_bytes()
        chain = json.loads((ROOT / 'manifests/kernel-jnr116-build-chain.json').read_text())
        for k in chain['kernels'].values():
            rows = [r for s in chain['steps'][:k['steps']] for r in s['fragments'] if r['path'] == path]
            self.assertEqual([r['sha256'] for r in rows], [hashlib.sha256(data).hexdigest()])
        names = re.findall(r'(?m)^(?:# )?(CONFIG_\w+)(?:=[ym]$| is not set$)', data.decode())
        self.assertEqual(len(names), len(set(names)))
        self.assertIn('CONFIG_INET_ESP', names)

    def test_visionworks_entries(self):
        d = json.loads((ROOT / 'manifests/public-edition/sdk-archives.json').read_text())
        rows = [a for a in d['archives'] if a['name'].startswith('libvisionworks')]
        self.assertEqual({a['name'].split()[0] for a in rows},
                         {'libvisionworks', 'libvisionworks-dev', 'libvisionworks-samples'})
        known = {x['id'] for x in json.loads((ROOT / 'manifests/public-edition/sdk-licences.json').read_text())['licences']}
        for a in rows:
            self.assertIn(a['licence'], known)
            for ed in ('full', 'modern'):
                self.assertTrue(all(dst.startswith(VW + '/') for _, dst in a['place'][ed]))
                self.assertTrue(any(dst.endswith('/copyright') for _, dst in a['place'][ed]), a['name'])
        for ed in ('full', 'modern'):
            self.assertEqual(d['links'][ed]['/usr/include/VX'], VW + '/include/VX')
        for p in (KIT / 'pkgconfig').glob('visionworks*.pc'):
            self.assertIn('prefix=%s\n' % VW, p.read_text())


if __name__ == '__main__':
    unittest.main()
