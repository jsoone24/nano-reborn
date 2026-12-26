"""Tests of the RTL8168h RX-stall watch (RTL8168_RXWATCH_PY in scripts/public_edition/image_content.py).

The script runs against a simulated system: a clock, interface counters that follow a scenario, and recorded commands.
No network and no network adapter are used, so the behaviour of a real adapter is not tested here."""
import os
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts/public_edition'))
import image_content as content  # noqa: E402


def load():
    m = types.ModuleType('rxwatch')
    exec(compile(content.RTL8168_RXWATCH_PY, 'rtl8168-rxwatch', 'exec'), m.__dict__)
    return m


class FakeSys:
    """A clock plus per-call counters. scenario(t) -> dict(carrier, up, rx, tx, missed); probe_answers(t) -> bool."""

    def __init__(self, scenario, gw='192.168.1.1', owner='nm', probe_answers=lambda t: False, monitor_only=False,
                 l3_rc=0, routes='default via 192.168.1.1 proto dhcp metric 100\n'):
        self.t, self.scenario, self.gw, self.owner, self.answers = 0.0, scenario, gw, owner, probe_answers
        self.l3_rc, self.routes = l3_rc, routes
        self.monitor_only, self.cmds, self.logs, self.kmsg, self.captures = monitor_only, [], [], [], []
        self.reset_at = None

    def sample(self, ifname, missed=False):
        s = dict(self.scenario(self.t, self.reset_at))
        if not missed:
            s.pop('missed', None)
        return s

    def run(self, argv, timeout=30):
        self.cmds.append((self.t, argv))
        if argv[:3] == ['ip', '-4', 'route'] and 'default' in argv:
            return (0, 'default via %s proto dhcp metric 100\n' % self.gw) if self.gw else (0, '')
        if argv[0] == 'ping':
            self.t += 6
            return (0, '') if self.answers(self.t) else (1, '')
        if argv[:4] == ['ip', 'link', 'set', 'eth0'] and argv[4] == 'up':
            self.reset_at = self.t
        if argv[:2] == ['systemctl', 'is-active']:
            want = {'nm': 'NetworkManager.service', 'networkd': 'systemd-networkd.service'}.get(self.owner)
            return (0, 'active\n') if argv[2] == want else (3, 'inactive\n')
        if argv[:2] == ['nmcli', '-g']:
            return 0, '100 (connected)\n'
        if argv[:3] == ['nmcli', 'device', 'connect'] or argv[:2] == ['networkctl', 'reconfigure']:
            return self.l3_rc, ''
        if argv[:5] == ['ip', '-4', 'route', 'show', 'dev']:
            return 0, self.routes
        return 0, ''

    def now(self):
        return self.t

    def sleep(self, s):
        self.t += s

    def log(self, msg, kmsg=False):
        self.logs.append(msg)
        if kmsg:
            self.kmsg.append(msg)

    def exists(self, p):
        return self.monitor_only and p.endswith('monitor-only')

    def write_capture(self, name, text):
        self.captures.append((name, text))

    def ran(self, *prefix):
        return [a for _, a in self.cmds if a[:len(prefix)] == list(prefix)]


def up(rx, tx, missed):
    return {'carrier': True, 'up': True, 'rx': rx, 'tx': tx, 'missed': missed}


class Script(unittest.TestCase):
    M = load()

    def test_self_test_passes_in_a_subprocess(self):
        with tempfile.TemporaryDirectory() as t:
            p = Path(t) / 'rtl8168-rxwatch'
            p.write_text(content.RTL8168_RXWATCH_PY)
            r = subprocess.run([sys.executable, '-I', str(p), '--self-test'], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertEqual(r.stdout.count(' PASS'), 13)
            self.assertNotIn(' FAIL', r.stdout)
            self.assertEqual(subprocess.run([sys.executable, '-I', str(p)], capture_output=True).returncode, 64)
            self.assertEqual(subprocess.run([sys.executable, '-I', str(p), '-x'], capture_output=True).returncode, 64)

    def test_lanstall_pattern_recovers_through_networkmanager(self):
        # the stall: rx and tx frozen, rx_missed rising, carrier up; after the link reset RX moves again
        def sc(t, reset_at):
            if reset_at is not None and t > reset_at:
                return up(3290246 + int(t - reset_at) * 10, 183604 + int(t - reset_at), 0)
            if t < 100:
                return up(3290000 + int(t) * 5, 183500 + int(t), 3300)
            return up(3290246, 183604, 3300 + int(t - 100))
        s = FakeSys(sc)
        self.M.watch('eth0', s, interval=5, stall=30, per_hour=3, verify=30, rounds=40)
        self.assertEqual(len(s.ran('ip', 'link', 'set', 'eth0', 'down')), 1)
        self.assertEqual(s.ran('nmcli', 'device', 'connect'), [['nmcli', 'device', 'connect', 'eth0']])
        self.assertTrue(any(m.startswith('RX STALL on eth0') for m in s.kmsg), s.logs)
        self.assertTrue(any(m.startswith('RECOVERY ok on eth0') for m in s.kmsg), s.logs)
        self.assertEqual(len(s.captures), 1)
        for k in ('ethtool -S eth0', 'ethtool -d eth0', 'tc -s qdisc show dev eth0', '/proc/interrupts'):
            self.assertIn(k, s.captures[0][1])
        # detection happened about STALL s after the freeze, not earlier
        t_down = [t for t, a in s.cmds if a == ['ip', 'link', 'set', 'eth0', 'down']][0]
        self.assertGreaterEqual(t_down, 130)
        self.assertLess(t_down, 160)

    def _stall_then_reset(self, **kw):
        def sc(t, reset_at):
            if reset_at is not None and t > reset_at:
                return up(500 + int(t), 100, 0)
            return up(500, 100, 7 + int(t))
        s = FakeSys(sc, **kw)
        self.M.watch('eth0', s, interval=5, stall=30, rounds=20)
        return s

    def test_failed_l3_reactivation_is_reported_failed(self):
        # an L3 step that exits non-zero must not be logged as RECOVERY ok
        s = self._stall_then_reset(l3_rc=2)
        self.assertTrue(any(m.startswith('RECOVERY FAILED on eth0') and 'nmcli device connect rc=2' in m for m in s.kmsg), s.logs)

    def test_no_route_after_recovery_is_reported_failed(self):
        s = self._stall_then_reset(routes='')
        self.assertTrue(any(m.startswith('RECOVERY FAILED on eth0') and 'rx moving' in m for m in s.kmsg), s.logs)

    def test_networkd_owner_uses_networkctl(self):
        def sc(t, reset_at):
            if reset_at is not None and t > reset_at:
                return up(500 + int(t), 100, 0)
            return up(500, 100, 7 + int(t))
        s = FakeSys(sc, owner='networkd')
        self.M.watch('eth0', s, interval=5, stall=30, rounds=20)
        self.assertEqual(s.ran('networkctl', 'reconfigure'), [['networkctl', 'reconfigure', 'eth0']])
        self.assertEqual(s.ran('nmcli', 'device', 'connect'), [])

    def test_quiet_link_without_missed_frames_is_never_reset(self):
        # idle LAN, no gateway route (or a dead one), nothing transmitted: rx frozen for minutes but no evidence
        for gw in (None, '192.168.1.1'):
            s = FakeSys(lambda t, r: up(1000, 200, 5), gw=gw)
            self.M.watch('eth0', s, interval=5, stall=30, rounds=200)
            self.assertEqual(s.ran('ip', 'link', 'set'), [], gw)
            # logged once per episode, probed at growing intervals (30 s doubling to 600 s), not every cycle
            self.assertEqual(sum(m.startswith('quiet link, no action') for m in s.logs), 1, s.logs)
            if gw:
                self.assertLessEqual(len(s.ran('ping')), 8, s.t)

    def test_answered_probe_is_healthy(self):
        # rx frozen only because nothing was sent to us: the gateway ping answers and rx moves
        state = {'rx': 1000}

        def sc(t, r):
            return up(state['rx'], 200 + int(t), 5)

        def answers(t):
            state['rx'] += 3
            return True
        s = FakeSys(sc, probe_answers=answers)
        self.M.watch('eth0', s, interval=5, stall=30, rounds=100)
        self.assertEqual(s.ran('ip', 'link', 'set'), [])

    def test_tx_moving_and_no_answer_is_a_stall(self):
        def sc(t, reset_at):
            if reset_at is not None and t > reset_at:
                return up(2000 + int(t), 300 + int(t), None)
            return up(2000, 300 + int(t), None)   # no rx_missed counter readable
        s = FakeSys(sc)
        self.M.watch('eth0', s, interval=5, stall=30, rounds=20)
        self.assertEqual(len(s.ran('ip', 'link', 'set', 'eth0', 'down')), 1)

    def test_monitor_only_logs_and_does_not_act(self):
        s = FakeSys(lambda t, r: up(100, 50, 7 + int(t)), monitor_only=True)
        self.M.watch('eth0', s, interval=5, stall=30, rounds=40)
        self.assertEqual(s.ran('ip', 'link', 'set'), [])
        self.assertTrue(any('monitor only' in m for m in s.kmsg))
        # one capture and one stall report per episode, however long it lasts
        self.assertEqual(len(s.captures), 1)
        self.assertEqual(sum(m.startswith('RX STALL') for m in s.kmsg), 1)

    def test_rate_limit_three_per_hour_then_not_recovered(self):
        # a stall that never clears: three resets, then NOT_RECOVERED; never a reboot
        s = FakeSys(lambda t, r: up(100, 50, 7 + int(t)))
        self.M.watch('eth0', s, interval=5, stall=30, per_hour=3, verify=10, rounds=200)
        self.assertEqual(len(s.ran('ip', 'link', 'set', 'eth0', 'down')), 3)
        self.assertEqual(sum(m.startswith('NOT_RECOVERED') for m in s.kmsg), 1, s.kmsg)
        self.assertTrue(any(m.startswith('RECOVERY FAILED') for m in s.kmsg))
        self.assertFalse([a for _, a in s.cmds if a[0] in ('reboot', 'systemctl') and 'reboot' in a])

    def test_carrier_down_is_not_a_stall(self):
        s = FakeSys(lambda t, r: dict(up(100, 50, 7 + int(t)), carrier=False))
        self.M.watch('eth0', s, interval=5, stall=30, rounds=50)
        self.assertEqual(s.cmds, [])


class Integration(unittest.TestCase):
    def test_rule_starts_the_watch_for_r8169_8168_only(self):
        net = [l for l in content.RTL8168_RULES.decode().splitlines() if 'SUBSYSTEM=="net"' in l]
        self.assertEqual(len(net), 1)
        for k in ('DRIVERS=="r8169"', 'ATTRS{vendor}=="0x10ec"', 'ATTRS{device}=="0x8168"',
                  'ENV{SYSTEMD_WANTS}+="jnr-rtl8168-rxwatch@$name.service"'):
            self.assertIn(k, net[0])

    def test_unit(self):
        u = content.RTL8168_RXWATCH_UNIT.decode()
        for k in ('BindsTo=sys-subsystem-net-devices-%i.device', 'ExecStart=/usr/lib/nano-reborn/rtl8168-rxwatch %I',
                  'Restart=on-failure'):
            self.assertIn(k, u)
        self.assertEqual(content.RTL8168_RXWATCH_PY.splitlines()[0], '#!/usr/bin/python3')


if __name__ == '__main__':
    unittest.main()
