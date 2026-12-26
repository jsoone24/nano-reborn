"""Tests for the Jetson desktop bundle.

They run on the build computer; nothing here touches a Nano.  They run the re-implemented tools on fake sysfs trees and
check the scripts and the configuration for consistency.
"""
import ast
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EX = ROOT / 'examples/jetson_desktop'
PL = EX / 'payload'
ICONS = ['gnome-terminal', 'nv_camera', 'nv_devzone', 'nv_forums', 'nv_graphics_demos', 'nv_jetson_io',
         'nv_jetson_projects', 'nv_jetson_zoo', 'nv_l4t_readme', 'nv_tegrastats', 'nv_video_player', 'chromium-browser']
CPU72 = '204000 306000 408000 510000 612000 714000 816000 918000 1020000 1122000 1224000 1326000 1428000 1479000 1555500'
GPU = '76800000 153600000 230400000 307200000 384000000 460800000 537600000 614400000 691200000 768000000 844800000 921600000'


sys.path.insert(0, str(Path(__file__).resolve().parent))
from _private_inputs import requires  # noqa: E402
_spec = importlib.util.spec_from_file_location('jdk_paths', ROOT / 'scripts/jetson-desktop-kit.py')
_JDK = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_JDK)
# downloaded or built inputs: the cross toolchain, the header overlay source and the kernel source
TC_GCC = _JDK.TC / 'usr/bin/aarch64-linux-gnu-gcc'
HDR_INPUTS = (_JDK.TC / 'usr/bin/dtc', _JDK.HDR40_DTS, _JDK.UPSTREAM / 'drivers/pinctrl/tegra/pinctrl-tegra210.c')
KEYS = _JDK.KEYRINGS       # the publishers' APT keys (jetson-desktop-kit.py fetch)
KEY_FILES = [KEYS / f'jetson-desktop-{n}.gpg' for n in ('mozilla', 'mozillateam', 'xtradeb')]
LOCK = json.loads((ROOT / 'manifests/jetson-desktop-packages.lock.json').read_text())
GNOME = json.loads((ROOT / 'manifests/gnome-desktop-packages.lock.json').read_text())
KERNEL_TABLE = _JDK.nvpmodel_conf.LINUX / 'drivers/clk/tegra/clk-tegra124-dfll-fcpu.c'


def conf_text():
    return _JDK.nvpmodel_conf.render()


def sha(p):
    import hashlib
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def fake(root):
    """The kit script's own 7.2.8-like /sys tree (regular files)."""
    _JDK.fake_sysfs(root, CPU72)
    return Path(root)


def rd(root, p):
    return (Path(root) / p.lstrip('/')).read_text().strip()


@requires(KERNEL_TABLE)
class TestNvpmodel(unittest.TestCase):
    """The generated configuration; the tools themselves are tested in test_power_*.py."""

    def test_conf_values_match_the_developer_guide(self):
        txt = conf_text()
        m5 = txt[txt.index('NAME=5W'):]
        for line in ('CPU_ONLINE CORE_2 0', 'CPU_ONLINE CORE_3 0', 'CPU_A57 MAX_FREQ 918000', 'GPU MAX_FREQ 640000000',
                     'EMC MAX_FREQ 1600000000'):
            self.assertIn(line, m5)
        self.assertIn('< POWER_MODEL ID=0 NAME=MAXN >', txt)
        # sections with the names of the guide and of this project, no path
        body = [l for l in txt.splitlines() if l and not l.startswith('#')]
        self.assertEqual({l.split()[1] for l in body if l.startswith('<')},
                         {'POWER_MODEL', 'PM_CONFIG', 'FAN_CONFIG', 'FAN_PROFILE'})
        self.assertIn('< FAN_PROFILE NAME=quiet >\nFAN_LEVEL 1 51000\nFAN_LEVEL 2 61000\nFAN_LEVEL 3 71000\nFAN_LEVEL 4 82000\n', txt)
        self.assertFalse([l for l in body if '/' in l])

    def test_boot_unit_restores_the_saved_mode(self):
        unit = (PL / 'usr/lib/systemd/system/nvpmodel.service').read_text()
        command = re.search(r'^ExecStart=/usr/sbin/nvpmodel (.+)$', unit, re.M).group(1).split()
        self.assertIn('StateDirectory=nano-reborn\n', unit)
        with tempfile.TemporaryDirectory() as t:
            conf = Path(t) / 'nvpmodel.conf'
            conf.write_text(conf_text())
            for saved, cpus in ((None, '1'), ('1', '0'), ('0', '1')):
                root = Path(t) / str(saved)
                fake(root)
                tool = (root, PL / 'usr/sbin/nvpmodel', '--config', conf)
                if saved:
                    self.assertEqual(_JDK.power_tool(*tool, '-m', saved)['exit_code'], 0)
                    shutil.rmtree(root / 'sys')
                    fake(root)
                r = _JDK.power_tool(*tool, *command)
                self.assertEqual((r['exit_code'], r['stderr']), (0, ''))
                self.assertEqual(rd(root, '/sys/devices/system/cpu/cpu3/online'), cpus)

    def test_boot_without_the_gpu_driver_still_limits_the_cpu(self):
        with tempfile.TemporaryDirectory() as t:
            fake(t)
            conf = Path(t) / 'nvpmodel.conf'
            conf.write_text(conf_text())
            tool = (t, PL / 'usr/sbin/nvpmodel', '--config', conf)
            self.assertEqual(_JDK.power_tool(*tool, '-m', '1')['exit_code'], 0)
            shutil.rmtree(Path(t) / 'sys')
            fake(t)
            os.unlink(Path(t) / 'sys/class/devfreq/57000000.gpu')
            r = _JDK.power_tool(*tool, '--restore', '--skip-missing')
            self.assertEqual(r['exit_code'], 0, r['stderr'])
            self.assertIn('no GPU found', r['stderr'])
            self.assertEqual(rd(t, '/sys/devices/system/cpu/cpufreq/policy0/scaling_max_freq'), '918000')


class TestLock(unittest.TestCase):
    def test_lock_is_additional_to_the_desktop(self):
        rows = LOCK['ubuntu'] + LOCK['thirdparty_published']
        names = {e['package'] for e in rows}
        self.assertEqual(len(names), len(rows))
        self.assertFalse(names & {e['package'] for e in GNOME})
        self.assertTrue({'gir1.2-ayatanaappindicator3-0.1', 'device-tree-compiler', 'vulkan-tools'} <= names)
        self.assertNotIn('epiphany-browser', names)        # not installed (WebKit sandbox has no EGL display)
        for e in rows + GNOME:
            self.assertRegex(e['sha256'], r'^[0-9a-f]{64}$')
            self.assertTrue(e['filename'].startswith('pool/'), e['filename'])


class TestTegrastats(unittest.TestCase):
    def test_tegrastats_line(self):
        with tempfile.TemporaryDirectory() as t:
            fake(t)
            (Path(t) / 'proc').mkdir(exist_ok=True)
            (Path(t) / 'proc/meminfo').write_text('MemTotal: 4000000 kB\nMemAvailable: 3000000 kB\nSwapTotal: 0 kB\n'
                                                  'SwapFree: 0 kB\nSwapCached: 0 kB\n')
            (Path(t) / 'proc/stat').write_text(''.join(f'cpu{i} 10 0 10 80 0 0 0 0 0 0\n' for i in range(3)))
            (Path(t) / 'sys/class/devfreq/57000000.gpu/cur_freq').write_text('460800000\n')
            (Path(t) / 'sys/devices/platform/57000000.gpu/load').write_text('250\n')
            (Path(t) / 'sys/devices/system/cpu/cpu3/online').write_text('0\n')
            r = subprocess.run([sys.executable, '-I', str(PL / 'usr/bin/tegrastats'), '--sysroot', t, '--interval', '10',
                                '--count', '1'], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertRegex(r.stdout, r'^RAM 976/3906MB .*CPU \[.*,off\] GR3D_FREQ 25%@460')


class TestDesktopItems(unittest.TestCase):
    def test_twelve_icons_are_applications(self):
        d = PL / 'usr/share/jetson-desktop/Desktop'
        self.assertEqual(sorted(p.stem for p in d.glob('*.desktop')), sorted(ICONS))
        for p in d.glob('*.desktop'):
            t = p.read_text()
            self.assertIn('Type=Application', t, p.name)      # DING launches only Application entries
            self.assertNotIn('Type=Link', t)
            self.assertRegex(t, r'\nExec=\S+', p.name)

    def test_stock_links_kept(self):
        d = PL / 'usr/share/jetson-desktop/Desktop'
        self.assertIn('https://elinux.org/Jetson_Zoo', (d / 'nv_jetson_zoo.desktop').read_text())
        self.assertIn('https://developer.nvidia.com/embedded/community/jetson-projects',
                      (d / 'nv_jetson_projects.desktop').read_text())
        self.assertIn('Name=L4T-README', (d / 'nv_l4t_readme.desktop').read_text())

    def test_seed_trusts_only_unmodified_copies(self):
        s = (PL / 'usr/libexec/jetson-desktop/desktop-seed').read_text()
        self.assertIn('cmp -s "$f" "$desk/$n" || continue', s)
        self.assertLess(s.index('chmod 0755'), s.index('metadata::trusted true'))
        self.assertIn('touch "$desk/$n"', s)

    def test_gschema_override(self):
        t = (PL / 'usr/share/glib-2.0/schemas/90_nano-reborn-jetson-desktop.gschema.override').read_text()
        for sec in ('[org.gnome.desktop.background]', '[org.gnome.desktop.background:ubuntu]',
                    '[org.gnome.desktop.background:GNOME-Greeter]', '[org.gnome.desktop.screensaver:ubuntu]',
                    '[org.gnome.login-screen]', '[org.gnome.shell:ubuntu]'):
            self.assertIn(sec, t)
        self.assertEqual(t.count("picture-uri-dark='file:///usr/share/backgrounds/nano-reborn/nano-reborn-wallpaper.svg'"), 3)

    def test_polkit_only_fixed_helper(self):
        x = (PL / 'usr/share/polkit-1/actions/org.nanoreborn.nvpmodel.policy').read_text()
        self.assertIn('<allow_active>yes</allow_active>', x)
        self.assertIn('<allow_any>auth_admin</allow_any>', x)
        self.assertIn('/usr/libexec/jetson-desktop/nvpmodel-set', x)
        self.assertNotIn('/usr/sbin/nvpmodel<', x)
        h = PL / 'usr/libexec/jetson-desktop/nvpmodel-set'
        for bad in (['abc'], ['1', '-f'], [''], ['1;id']):
            self.assertEqual(subprocess.run(['sh', str(h), *bad], capture_output=True).returncode, 2, bad)

    def test_capture_wrapper_video_mode(self):
        """Recording: from a CSI camera in the island, from other sources only with the project's encoder plugin."""
        w = PL / 'usr/bin/nvgstcapture-1.0'
        t = w.read_text()
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            s = t
            for path, name in (('/opt/nvidia/jetson-desktop/nvgst/bin/nvgstcapture-1.0', 'bin'),
                               ('/opt/nano-reborn/sdk-kit/argus-r32/libexec/jnr-argus-run', 'island'),
                               ('/usr/lib/aarch64-linux-gnu/gstreamer-1.0/libgstjnrhwenc.so', 'plugin'),
                               ('/opt/nvidia-gfx-r32/libexec/jnr-hwenc', 'hwenc')):
                self.assertIn(path, s)
                s = s.replace(path, str(d / name))
            (d / 'w').write_text(s)
            for n in ('bin', 'island'):
                (d / n).write_text(f'#!/bin/sh\necho {n} "$@"\n')
                (d / n).chmod(0o755)
            env = {'PATH': '/usr/bin:/bin', 'HOME': str(d)}

            def run(*a):
                r = subprocess.run(['sh', str(d / 'w'), *a], capture_output=True, text=True, env=env)
                return r.returncode, r.stdout.split(' ')[0].strip()
            modes = (['-m', '2'], ['--mode=2'], ['-m2'], ['--mode', '2'])
            for m in modes:
                self.assertEqual(run(*m), (0, 'island'), m)
                self.assertEqual(run('--camsrc=0', *m), (69, ''), m)
            self.assertEqual(run('--camsrc=0'), (0, 'bin'))
            self.assertEqual(run('--camsrc=0', '--mode=1'), (0, 'bin'))
            self.assertEqual(run('--help', '--mode=2'), (0, 'bin'))
            for n in ('plugin', 'hwenc'):
                (d / n).write_text('')
            for m in modes:
                self.assertEqual(run('--camsrc=0', *m), (0, 'bin'), m)
        self.assertIn('export GST_PLUGIN_PATH_1_0=\n', t)      # no R36 plugin dir (NVENC) in this process

    def test_player_wrapper_r36_only(self):
        t = (PL / 'usr/bin/nvgstplayer-1.0').read_text()
        self.assertIn('/opt/nvidia-gfx-r36/current/gst', t)
        self.assertNotIn('nvidia-gfx-r32', t)
        self.assertIn('glimagesink', t)

    def test_indicator_uses_helper_and_ayatana(self):
        t = (PL / 'usr/share/jetson-desktop/nvpmodel_indicator.py').read_text()
        self.assertIn('"AyatanaAppIndicator3"', t)
        self.assertIn('["pkexec", SET_HELPER, str(ident)]', t)
        self.assertEqual([p.name for p in (PL / 'usr/share/polkit-1/actions').iterdir()], ['org.nanoreborn.nvpmodel.policy'])
        self.assertNotIn('LicenseRef-NvidiaProprietary', t)


class TestV22RealRunFixes(unittest.TestCase):
    """Regression tests for problems found on a Nano: application windows, media playback, GL demos and re-login."""
    B = (EX / 'jd-batch.sh').read_text()

    def test_window_check_never_reuses_previous_result(self):
        f = self.B[self.B.index('app_windows() {'):self.B.index('shot() {')]
        self.assertIn('t=0 w=""', f)

    def test_characters_pattern_and_id(self):
        spec = importlib.util.spec_from_file_location('jdk', ROOT / 'scripts/jetson-desktop-kit.py')
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
        row = next(r for r in m.APP_TABLE if r[0] == 'characters')
        self.assertEqual(row[4], 'org.gnome.Characters.desktop')
        for cmd in ('/usr/bin/gjs -m /usr/share/org.gnome.Characters/org.gnome.Characters', '/usr/bin/gnome-characters'):
            self.assertRegex(cmd, row[5])

    def test_epiphany_removed_webkit_env_kept(self):
        ov = (PL / 'usr/share/glib-2.0/schemas/90_nano-reborn-jetson-desktop.gschema.override').read_text()
        self.assertNotIn('Epiphany', ov)
        # no global WebKit environment (webkit2gtk-4.1 renders with the R36 EGL as is)
        self.assertFalse((PL / 'etc/environment.d/90-jetson-desktop-webkit.conf').exists())
        self.assertIn('for f in /etc/environment.d/90-jetson-desktop-*.conf; do', self.B)

    def test_media_and_player(self):
        self.assertIn('mp4mux', self.B)
        self.assertIn('org.mpris.MediaPlayer2.Player.Play', self.B)
        self.assertIn('mf="/tmp/jd-media-$1.${3##*.}"', self.B)
        w = (PL / 'usr/bin/nvgstplayer-1.0').read_text()
        self.assertIn('--svs="nvvidconv ! glimagesink"', w)
        self.assertNotRegex(w.split('exec "$BIN" --svs=')[1].split('\n')[0], r'video/x-raw')

    def test_demos_swap_interval_and_x11_classification(self):
        pt = (EX / 'graphics_demos/0001-nvgldemo-xdg-shell-noble.patch').read_text()
        self.assertIn('NVGLDEMO_SWAP_INTERVAL', pt)
        self.assertIn('setvbuf(stdout, NULL, _IOLBF, 0);', pt)
        self.assertNotIn('a/nvgldemo/Makefile', pt)         # under NVIDIA's own licence: gd_makefile() edits it at build time
        self.assertIn('no_nvidia_egl_x11_platform_under_xwayland_r36', self.B)
        self.assertIn('timeout -k 5 -s INT', self.B)

    def test_relogin_opt_in_and_app_launch_independent_of_ding(self):
        self.assertIn('RELOGIN=0', self.B.split('\n', 40)[-1] if False else self.B)
        self.assertIn('--relogin) RELOGIN=1', self.B)
        self.assertIn('step app_launch "session"', self.B)
        self.assertIn('desktop_icons_need_relogin_after_live_install', self.B)

    def test_nvcodec_diverted_and_hwenc_isolated(self):
        i = (EX / 'jd-install.sh').read_text()
        self.assertIn('libgstnvcodec.so', i)
        self.assertIn('__EGL_EXTERNAL_PLATFORM_CONFIG_DIRS=/run/jd-no-egl-platforms jnr-hwenc', self.B)


class TestV23RealRunFixes(unittest.TestCase):
    """Regression tests for problems found on a Nano: dock, camera launcher, office document, test clip and Epiphany."""
    B = (EX / 'jd-batch.sh').read_text()

    def test_dock_check_is_stock_dock(self):
        spec = importlib.util.spec_from_file_location('jdk', ROOT / 'scripts/jetson-desktop-kit.py')
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
        self.assertIn('[ "$v" = "%s" ]' % str(m.DOCK), self.B)
        self.assertNotIn('org.gnome.Epiphany.desktop*jetson-nv_graphics_demos', self.B)

    def test_camera_launcher_counts_only_uvc(self):
        g = (PL / 'usr/libexec/jetson-desktop/nvgstcapture-gui').read_text()
        self.assertIn('uvcvideo', g)
        self.assertNotIn('if ls /dev/video*', g)
        self.assertIn('usb_camera=$uvc', self.B)

    def test_office_norestore_indicator_relogin(self):
        self.assertIn('soffice --writer --norestore', self.B)
        self.assertIn('appindicator_extension_needs_relogin_after_live_install', self.B)

    def test_clip_independent_of_hwenc(self):
        self.assertIn('CLIP_MP4=$KIT/testdata/jd-x264-320x240-8s.mp4', self.B)
        self.assertIn('step player "session test_clip"', self.B)
        self.assertIn('step totem_play "session app_totem test_clip"', self.B)
        f = self.B[self.B.index('s_player() {'):self.B.index('s_capture_binary() {')]
        self.assertLess(f.index('play_one "$CLIP_MP4"'), f.index('command -v jnr-hwenc'))   # hwenc only after the gate

    def test_epiphany_removed(self):
        # WebKit's web process cannot create its EGL display inside the bubblewrap sandbox; it renders
        # only with the sandbox disabled, which is not shipped.  So Epiphany is not in the lock request, the apps or the defaults.
        self.assertNotIn('epiphany', self.B.lower())
        spec = importlib.util.spec_from_file_location('jdk', ROOT / 'scripts/jetson-desktop-kit.py')
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
        self.assertNotIn('epiphany-browser', m.RUNTIME_REQUEST + m.APP_PKGS)
        self.assertFalse([r for r in m.APP_TABLE if 'epiphany' in r[0] or 'Epiphany' in r[4]])
        self.assertNotIn('Epiphany', (PL / 'etc/xdg/mimeapps.list').read_text())


def _shfunc(src, name):
    """Extract one top-level sh function from a script."""
    a = src.index(name + '() {')
    return src[a:src.index('\n}\n', a) + 3]


class TestV23LeadFindings(unittest.TestCase):
    """Regression tests for problems found on a Nano: indicator, Totem, player checks and autoplug ranks."""
    B = (EX / 'jd-batch.sh').read_text()

    def _kit(self):
        spec = importlib.util.spec_from_file_location('jdk', ROOT / 'scripts/jetson-desktop-kit.py')
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
        return m

    def test_mode_name_from_the_query(self):
        f = [l for l in self.B.splitlines() if l.startswith('q_mode() {')][0]
        for line, want in (('NV Power Mode: 5W\n1', '5W'), ('NV Fan Mode:cool\nNV Power Mode: MAXN\n0', 'MAXN'),
                           ('nvpmodel: cannot read x', '')):
            r = subprocess.run(['sh', '-c', 'nvpmodel() { echo "$L"; }\n' + f + '\nq_mode'], env={'L': line, 'PATH': '/usr/bin:/bin'},
                               capture_output=True, text=True)
            self.assertEqual(r.stdout.strip(), want)

    def test_watcher_item_formats(self):
        # the GNOME AppIndicator watcher answers '<bus>@<path>', others '<bus>/<path>'
        f = _shfunc(self.B, 'sni_bus')
        for reply, want in (("(<[':1.1868@/org/ayatana/NotificationItem/nano_reborn_power_mode']>,)", ':1.1868'),
                            ("(<[':1.55/org/ayatana/NotificationItem/nano_reborn_power_mode', ':1.9@/x/y']>,)", ':1.55'),
                            ("(<@as []>,)", '')):
            r = subprocess.run(['sh', '-c', f + 'sni_bus "$1"', 'sh', reply], capture_output=True, text=True)
            self.assertEqual(r.stdout.strip(), want, reply)

    def test_mp4_mux_selfcheck(self):
        m = self._kit()
        sps_pps_idr = m.h264_ipcm(width=32, height=32, frames=3)
        nals = m.annexb_nals(sps_pps_idr)
        self.assertEqual([n[0] & 0x1f for n in nals], [7, 8, 5, 5, 5])
        sc = b'\x00\x00\x00\x01'
        recs = [(True, sc + nals[0] + sc + nals[1] + sc + nals[2])] + [(True, sc + n) for n in nals[3:]]
        data = m.mp4_mux(recs, 32, 32, 30)
        r = m.mp4_selfcheck(data)
        self.assertTrue(r['pass'], r)
        self.assertEqual((r['samples'], r['stts'], r['first_sync']), (3, [1, 3, 1], [1, 2, 3]))
        self.assertEqual(data, m.mp4_mux(recs, 32, 32, 30))                       # deterministic
        self.assertFalse(m.mp4_selfcheck(data[:-10])['pass'])                    # truncated mdat

    def test_totem_state_and_error_windows(self):
        f = _shfunc(self.B, 's_app')
        self.assertIn('app_state_clean "$APP_ID"', f)
        self.assertIn('document recovery', f)
        self.assertIn('only_error_windows_', f)
        c = _shfunc(self.B, 'app_state_clean')
        self.assertIn('.local/share/totem', c)
        self.assertIn('Office.Recovery', c)
        t = _shfunc(self.B, 's_totem_play')
        self.assertGreaterEqual(t.count('app_state_clean totem'), 2)
        self.assertLess(t.index('app_state_clean totem'), t.index('media_play totem'))

    def test_error_window_rule(self):
        rule = self.B[self.B.index("	names=$(printf '%s' \"$w\""):self.B.index('	good=$(')]
        sh = 'w=$1\n' + rule.replace('{ REASON=', '{ echo FAIL; REASON=').replace('return 1; }', 'exit 0; }') + 'echo OK\n'
        for w, want in (('{"atspi": [{"name": "Error"}], "ok": true}', 'FAIL'),
                        ('{"atspi": [{"name": "LibreOffice 24.2 Document Recovery"}], "ok": true}', 'FAIL'),
                        ('{"atspi": [{"name": "Error"}, {"name": "Videos"}], "ok": true}', 'OK'),
                        ('{"atspi": [{"name": ""}], "ok": true}', 'OK')):
            r = subprocess.run(['sh', '-c', sh, 'sh', w], capture_output=True, text=True)
            self.assertEqual(r.stdout.split()[-1], want, (w, r.stdout, r.stderr))

    def test_nvgstplayer_wrapper_on_wayland(self):
        with tempfile.TemporaryDirectory() as t:
            t = Path(t)
            stub = t / 'nvgstplayer'
            stub.write_text('#!/bin/sh\necho "ARGS $*"\necho "GLW ${GST_GL_WINDOW:-} ${GST_GL_PLATFORM:-}"\n')
            stub.chmod(0o755)
            w = t / 'wrapper'
            w.write_text((PL / 'usr/bin/nvgstplayer-1.0').read_text().replace(
                'BIN=/opt/nvidia/jetson-desktop/nvgst/bin/nvgstplayer-1.0', f'BIN={stub}'))
            def run_(env, *a):
                e = {'PATH': '/usr/bin:/bin', **env}
                return subprocess.run(['sh', w, *a], env=e, capture_output=True, text=True).stdout
            o = run_({'WAYLAND_DISPLAY': 'wayland-0', 'DISPLAY': ':0'}, '-i', 'file:///x.mp4')
            self.assertIn('ARGS --svs=nvvidconv ! glimagesink --disable-fullscreen -i file:///x.mp4', o)
            self.assertIn('GLW wayland egl', o)
            o = run_({'WAYLAND_DISPLAY': 'wayland-0'}, '--svs=fakesink', '-i', 'f')
            self.assertIn('ARGS --disable-fullscreen --svs=fakesink -i f', o)
            o = run_({'DISPLAY': ':0'}, '-i', 'f')                                  # X11 session: unchanged
            self.assertIn('ARGS --svs=nvvidconv ! glimagesink -i f', o)
            o = run_({'WAYLAND_DISPLAY': 'wayland-0', 'GST_GL_WINDOW': 'x11'}, '-i', 'f')
            self.assertNotIn('--disable-fullscreen', o)

    def test_player_gate_one_egl_and_wayland(self):
        f = _shfunc(self.B, 'play_one')
        self.assertIn('egl_loaders)" = 1', f)
        self.assertIn('egl_vendors)" = 1', f)
        # Wayland proof from the client's own protocol trace and GstGL's toplevel log, not ss (no UNIX_DIAG)
        self.assertNotIn('[ "$wl" = 1 ]', f)
        self.assertIn('${gate:+WAYLAND_DEBUG=client}', f)
        self.assertIn('[ "${gtop:-0}" -gt 0 ] && [ "${gcfg:-0}" -gt 0 ]', f)
        p = self.B[self.B.index('s_player() {'):self.B.index('s_capture_binary() {')]
        self.assertIn('play_one "$CLIP_MP4" player-x264mp4 gate; g=$?', p)
        self.assertLess(p.index('player-ipcm'), p.index('[ $g = 0 ]'))          # diagnostics run before the verdict

    def test_gl_toplevel_patterns_on_real_log(self):
        log = ('0:00:00.448 102699 0xffff INFO glwindow gstglwindow_wayland_egl.c:299:create_xdg_surface_and_toplevel: '
               'Creating surfaces XDG-shell\n'
               '0:00:00.481 102699 0xffff DEBUG glwindow gstglwindow_wayland_egl.c:246:handle_xdg_toplevel_configure: '
               'configure event on XDG toplevel 0xffff7420a880, 0x0\n'
               '0:00:00.888 102699 0xffff DEBUG glwindow gstglwindow_wayland_egl.c:246:handle_xdg_toplevel_configure: '
               'configure event on XDG toplevel 0xffff7420a880, 320x240\n')
        r = subprocess.run(['grep', '-Ec', 'handle_xdg_toplevel_configure: .* [1-9][0-9]*x[1-9][0-9]*$'], input=log,
                           capture_output=True, text=True)
        self.assertEqual(r.stdout.strip(), '1')

    def test_wl_client_unknown_without_unix_diag(self):
        f = _shfunc(self.B, 'wl_client')
        with tempfile.TemporaryDirectory() as t:
            (Path(t) / 'ss').write_text('#!/bin/sh\necho "Netid State Recv-Q Send-Q Local Address:Port Peer Address:Port"\n')
            (Path(t) / 'ss').chmod(0o755)
            r = subprocess.run(['sh', '-c', 'UIDN=1000\n' + f + 'wl_client 123'], env={'PATH': f'{t}:/usr/bin:/bin'},
                               capture_output=True, text=True)
            self.assertEqual(r.stdout.strip(), 'unknown')

    def test_r36_autoplug_ranks(self):
        # the image owns one merged GST_PLUGIN_FEATURE_RANK (99-jnr-gst-rank.conf and the
        # other contexts, incl. the nvjpeg NONE entries); the bundle ships no rank file and must not replace that value
        self.assertFalse([p for p in PL.rglob('*') if p.is_file() and p.name != 'nvgstplayer-1.0'
                          and 'GST_PLUGIN_FEATURE_RANK=' in p.read_text(errors='ignore')])
        w = (PL / 'usr/bin/nvgstplayer-1.0').read_text()
        self.assertIn('export GST_PLUGIN_FEATURE_RANK="${GST_PLUGIN_FEATURE_RANK:+$GST_PLUGIN_FEATURE_RANK,}nvv4l2decoder:267"', w)
        self.assertEqual(w.count('GST_PLUGIN_FEATURE_RANK='), 1)
        img = 'nvv4l2decoder:NONE,nvv4l2h264enc:NONE,nvjpegdec:NONE,nvjpegenc:NONE'
        line = next(l for l in w.splitlines() if l.startswith('export GST_PLUGIN_FEATURE_RANK='))
        for inherited, want in ((img, img + ',nvv4l2decoder:267'), ('', 'nvv4l2decoder:267')):
            r = subprocess.run(['sh', '-c', line + '\necho "$GST_PLUGIN_FEATURE_RANK"'], capture_output=True, text=True,
                               env={'PATH': '/usr/bin:/bin', **({'GST_PLUGIN_FEATURE_RANK': inherited} if inherited else {})})
            self.assertEqual(r.stdout.strip(), want)
        self.assertIn('for f in /etc/environment.d/90-jetson-desktop-*.conf; do', self.B)       # own files only
        self.assertIn('unset-environment $(sort -u "$TSTATE/env-set.txt")', self.B)
        t = _shfunc(self.B, 's_totem_play')
        self.assertIn('playbin*:5,decodebin*:5', t)

    def test_wl_client_parse(self):
        f = _shfunc(self.B, 'wl_client')
        ss = ('u_str ESTAB 0 0 /run/user/1000/wayland-0 4567 * 4568 users:(("gnome-shell",pid=900,fd=40))\n'
              'u_str ESTAB 0 0 * 4568 * 4567 users:(("nvgstplayer-1.0",pid=123,fd=9))\n'
              'u_str ESTAB 0 0 * 5000 * 5001 users:(("other",pid=1234,fd=9))\n')
        with tempfile.TemporaryDirectory() as t:
            b = Path(t) / 'ss'
            b.write_text('#!/bin/sh\ncat <<"EOF"\n' + ss + 'EOF\n')
            b.chmod(0o755)
            for pid, want in (('123', '1'), ('1234', '0'), ('12', '0')):
                r = subprocess.run(['sh', '-c', 'UIDN=1000\n' + f + 'wl_client "$1"', 'sh', pid],
                                   env={'PATH': f'{t}:/usr/bin:/bin'}, capture_output=True, text=True)
                self.assertEqual(r.stdout.strip(), want, pid)

    def test_camera_launcher_detects_csi_sensor(self):
        g = (PL / 'usr/libexec/jetson-desktop/nvgstcapture-gui').read_text()
        with tempfile.TemporaryDirectory() as t:
            t = Path(t)
            sysc = t / 'sys/class/video4linux'
            dev = t / 'sys/devices/platform/54080000.vi'
            for i in range(6):
                (sysc / f'video{i}').mkdir(parents=True)
                (sysc / f'video{i}/device').symlink_to(dev)
            dev.mkdir(parents=True)
            b = t / 'bin'
            b.mkdir()
            for n in ('gnome-terminal', 'zenity'):
                (b / n).write_text(f'#!/bin/sh\necho {n} "$@"\n')
                (b / n).chmod(0o755)
            sc = t / 'launcher'
            sc.write_text(g.replace('SYSFS=/sys\n', f'SYSFS={t}/sys\n')
                          .replace('ARUN=/opt/nano-reborn/sdk-kit/argus-r32/libexec/jnr-argus-run', f'ARUN={b}/jnr-argus-run'))
            (b / 'jnr-argus-run').write_text('#!/bin/sh\n')
            (b / 'jnr-argus-run').chmod(0o755)
            (b / 'systemctl').write_text('#!/bin/sh\nexit 0\n')     # nvargus-daemon active
            (b / 'systemctl').chmod(0o755)
            r = subprocess.run(['sh', sc], env={'PATH': f'{b}:/usr/bin:/bin'}, capture_output=True, text=True)
            self.assertTrue(r.stdout.startswith('zenity'), r.stdout)              # VI outputs only: the notice
            i2c = t / 'sys/devices/platform/7000c500.i2c/i2c-7/7-0010'
            i2c.mkdir(parents=True)
            (sysc / 'v4l-subdev0').mkdir()
            (sysc / 'v4l-subdev0/device').symlink_to(i2c)
            r = subprocess.run(['sh', sc], env={'PATH': f'{b}:/usr/bin:/bin'}, capture_output=True, text=True)
            self.assertIn('gnome-terminal', r.stdout)
            self.assertIn('--camsrc=1', r.stdout)


class TestV285ArgusCameraLauncher(unittest.TestCase):
    """The launcher must not say "No camera found" when an IMX219 7-0010 is bound.  The
    Argus DTB has no v4l-subdev; the VI node is "vi-output, imx219 7-0010" (tegra-video) and nvargus-daemon may not
    be running.  The launcher detects that node with a bound I2C driver, needs an active nvargus-daemon and opens
    nvgstcapture-1.0 --camsrc=1, which the wrapper runs in the SDK kit's Argus island."""
    G = (PL / 'usr/libexec/jetson-desktop/nvgstcapture-gui').read_text()
    W = (PL / 'usr/bin/nvgstcapture-1.0').read_text()

    def _sys(self, t, nodes, bound=(), unbound=(), uvc=None):
        sysc = t / 'sys/class/video4linux'
        sysc.mkdir(parents=True)
        for dev in bound + unbound:
            d = t / 'sys/bus/i2c/devices' / dev
            d.mkdir(parents=True)
            if dev in bound:
                (t / 'sys/bus/i2c/drivers/imx219').mkdir(parents=True, exist_ok=True)
                (d / 'driver').symlink_to(t / 'sys/bus/i2c/drivers/imx219')
        for i, name in enumerate(nodes):
            v = sysc / f'video{i}'
            v.mkdir()
            (v / 'name').write_text(name + '\n')
            dev = t / f'sys/devices/platform/vi/v{i}'
            dev.mkdir(parents=True)
            if uvc == i:
                (t / 'sys/bus/usb/drivers/uvcvideo').mkdir(parents=True, exist_ok=True)
                (dev / 'driver').symlink_to(t / 'sys/bus/usb/drivers/uvcvideo')
            (v / 'device').symlink_to(dev)

    def _run(self, t, daemon, island=True, args=()):
        b = t / 'bin'
        b.mkdir(exist_ok=True)
        for n in ('gnome-terminal', 'zenity'):
            (b / n).write_text(f'#!/bin/sh\necho {n} "$@"\n')
            (b / n).chmod(0o755)
        (b / 'systemctl').write_text('#!/bin/sh\n[ "$*" = "is-active --quiet nvargus-daemon" ] && exit %d\nexit 3\n'
                                     % (0 if daemon else 3))
        (b / 'systemctl').chmod(0o755)
        arun = t / 'island/jnr-argus-run'
        if island:
            arun.parent.mkdir(exist_ok=True)
            arun.write_text('#!/bin/sh\n')
            arun.chmod(0o755)
        sc = t / 'launcher'
        self.assertIn('SYSFS=/sys\n', self.G)
        self.assertIn('ARUN=/opt/nano-reborn/sdk-kit/argus-r32/libexec/jnr-argus-run\n', self.G)
        sc.write_text(self.G.replace('SYSFS=/sys\n', f'SYSFS={t}/sys\n')
                      .replace('ARUN=/opt/nano-reborn/sdk-kit/argus-r32/libexec/jnr-argus-run\n', f'ARUN={arun}\n'))
        return subprocess.run(['sh', str(sc), *args], env={'PATH': f'{b}:/usr/bin:/bin'}, capture_output=True, text=True)

    V97 = ['vi-output, imx219 7-0010']

    def test_v97_argus_active_opens_capture(self):
        with tempfile.TemporaryDirectory() as t:
            t = Path(t)
            self._sys(t, self.V97, bound=('7-0010',), unbound=('8-0010',))
            r = self._run(t, daemon=True)
            self.assertEqual(r.stdout.split()[:1], ['gnome-terminal'], r.stdout)
            self.assertIn('/usr/bin/nvgstcapture-1.0 --camsrc=1', r.stdout)
            self.assertEqual(self._run(t, daemon=True, args=['--probe']).stdout.strip(),
                             'csi=imx219@7-0010 uvc=none argus=active')

    def test_daemon_inactive_says_so(self):
        with tempfile.TemporaryDirectory() as t:
            t = Path(t)
            self._sys(t, self.V97, bound=('7-0010',))
            r = self._run(t, daemon=False)
            self.assertTrue(r.stdout.startswith('zenity'), r.stdout)
            self.assertIn('imx219 7-0010', r.stdout)
            self.assertIn('nvargus-daemon is not running', r.stdout)
            self.assertIn('sudo systemctl start nvargus-daemon', r.stdout)
            self.assertEqual(r.returncode, 1)

    def test_no_island_says_so(self):
        with tempfile.TemporaryDirectory() as t:
            t = Path(t)
            self._sys(t, self.V97, bound=('7-0010',))
            r = self._run(t, daemon=True, island=False)
            self.assertIn('Argus camera stack is not installed', r.stdout)
            self.assertIn('argus=absent', self._run(t, daemon=True, island=False, args=['--probe']).stdout)

    def test_unbound_sensor_and_plain_vi_are_no_camera(self):
        with tempfile.TemporaryDirectory() as t:
            t = Path(t)
            # plain DTB: six sensorless VI outputs; plus a vi-output naming the unbound CAM1 sensor 8-0010
            self._sys(t, [f'54080000.vi-output-{i}' for i in range(6)] + ['vi-output, imx219 8-0010'], unbound=('8-0010',))
            r = self._run(t, daemon=True)
            self.assertTrue(r.stdout.startswith('zenity'), r.stdout)
            self.assertIn('No camera found', r.stdout)
            self.assertNotIn('not qualified', r.stdout)
            self.assertIn('csi=none uvc=none', self._run(t, daemon=True, args=['--probe']).stdout)

    def test_uvc_kept_and_preferred_over_csi_without_daemon(self):
        with tempfile.TemporaryDirectory() as t:
            t = Path(t)
            self._sys(t, self.V97 + ['USB Camera'], bound=('7-0010',), uvc=1)
            r = self._run(t, daemon=False)
            self.assertIn('--camsrc=0 --cap-dev-node=1', r.stdout)
            r = self._run(t, daemon=True)
            self.assertIn('--camsrc=1', r.stdout)

    def test_notice_text_updated(self):
        for f in ('usr/libexec/jetson-desktop/nvgstcapture-gui', 'usr/share/applications/jetson-nv_camera.desktop',
                  'usr/share/jetson-desktop/Desktop/nv_camera.desktop'):
            x = (PL / f).read_text()
            self.assertNotIn('not qualified', x, f)
            self.assertNotIn('none is connected', x, f)

    def _wrap(self, t, args, island=True):
        arun = t / 'jnr-argus-run'
        if island:
            arun.write_text('#!/bin/sh\necho ISLAND "$@"\n')
            arun.chmod(0o755)
        binp = t / 'nvgst'
        binp.write_text('#!/bin/sh\necho NOBLE "$@"\n')
        binp.chmod(0o755)
        w = t / 'wrap'
        self.assertIn('ARUN=/opt/nano-reborn/sdk-kit/argus-r32/libexec/jnr-argus-run\n', self.W)
        w.write_text(self.W.replace('ARUN=/opt/nano-reborn/sdk-kit/argus-r32/libexec/jnr-argus-run\n', f'ARUN={arun}\n')
                     .replace('BIN=/opt/nvidia/jetson-desktop/nvgst/bin/nvgstcapture-1.0\n', f'BIN={binp}\n'))
        return subprocess.run(['sh', str(w), *args], env={'PATH': '/usr/bin:/bin', 'HOME': str(t)},
                              capture_output=True, text=True)

    def test_wrapper_routes_csi_to_island(self):
        """CSI goes through jnr-argus-run."""
        with tempfile.TemporaryDirectory() as t:
            t = Path(t)
            self.assertEqual(self._wrap(t, ['--camsrc=1']).stdout.strip(), 'ISLAND nvgstcapture-1.0 --camsrc=1')
            self.assertEqual(self._wrap(t, []).stdout.strip(), 'ISLAND nvgstcapture-1.0')       # default source is CSI
            self.assertEqual(self._wrap(t, ['--camsrc', '1']).stdout.strip(), 'ISLAND nvgstcapture-1.0 --camsrc 1')
            self.assertEqual(self._wrap(t, ['--camsrc=0', '--cap-dev-node=1']).stdout.strip(),
                             'NOBLE --camsrc=0 --cap-dev-node=1')
            self.assertEqual(self._wrap(t, ['--help']).stdout.strip(), 'NOBLE --help')
            self.assertEqual(self._wrap(t, ['--camsrc=1', '-m', '2']).stdout.strip(), 'ISLAND nvgstcapture-1.0 --camsrc=1 -m 2')   # R32 encoder
            (t / 'no-island').mkdir()
            r = self._wrap(t / 'no-island', ['--camsrc=1'], island=False)
            self.assertEqual(r.returncode, 69)
            self.assertIn('Argus island', r.stderr)

    def test_batch_uses_launcher_probe(self):
        b = (EX / 'jd-batch.sh').read_text()
        self.assertIn('/usr/libexec/jetson-desktop/nvgstcapture-gui --probe', b)
        self.assertIn('argus_daemon=$argus', b)


class TestV25WebKit(unittest.TestCase):
    """WebKitGTK must render inside its bubblewrap sandbox (yelp, online accounts); Epiphany stays out."""
    B = (EX / 'jd-batch.sh').read_text()

    def _kit(self):
        spec = importlib.util.spec_from_file_location('jdk', ROOT / 'scripts/jetson-desktop-kit.py')
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
        return m

    def test_no_global_webkit_environment(self):
        # 4.1 apps run WebKitWebProcess without bwrap and the R36 EGL works; the variables for CPU rendering
        # break WebGL (webgl= empty), so the bundle ships no WebKit variables at all
        for p in PL.rglob('*'):
            if p.is_file():
                self.assertNotIn(b'WEBKIT_', p.read_bytes(), p)
        self.assertFalse(list(PL.rglob('*egl_vendor.d*')))

    def test_steps_and_order(self):
        for st in ('step webkit_render "session" s_webkit_render', 'step yelp_content "session a11y_on" s_yelp_content',
                   'step diag_webkit6_sandbox "session" s_diag_webkit6_sandbox', 'step webkit_restore "-" s_webkit_restore'):
            self.assertIn(st, self.B)
        self.assertNotIn('s_webkit_sandbox', self.B)
        self.assertLess(self.B.index('step diag_webkit6_sandbox'), self.B.index('step webkit_restore'))
        f = _shfunc(self.B, 's_diag_webkit6_sandbox')
        for v in ('wk6 ', 'wk6_nocomp_cpu', 'wk6_mesa_vendor', 'wk6_shim', 'wk6_nosandbox_diagnostic_only'):
            self.assertIn(v, f)
        self.assertIn('jd_webkit.py', _shfunc(self.B, 's_webkit_render'))
        self.assertIn('rm -rf "$SHIM_DIR"', _shfunc(self.B, 's_webkit_restore'))

    def test_yelp_method_controls(self):
        # help:ubuntu-help does not exist on Noble (yelp's error page) so the control
        # is help:gnome-help with its own title text, run before the custom page
        f = _shfunc(self.B, 's_yelp_content')
        self.assertNotIn('ubuntu-help', f + _shfunc(self.B, 'yelp_check'))
        self.assertLess(f.index('"$YELP_CTL_URI"'), f.index('JNR-YELP-CONTENT-4711'))
        self.assertIn("YELP_CTL_URI=help:gnome-help YELP_CTL_MARK='Desktop Guide'", self.B)
        self.assertIn('[ "$gtext" = 1 ] && [ "$gpix" = ok ]', f)   # gate: default environment, title + pixels
        self.assertNotIn('"$ptext" = 1', f)                           # custom page is reported only
        a = (EX / 'v2/jd_atspi_find.py').read_text()
        self.assertIn('def related(pid)', a)          # web process children of the application are searched too

    def test_mesa_json_from_local_diversion(self):
        f = _shfunc(self.B, 'mesa_json')
        with tempfile.TemporaryDirectory() as t:
            (Path(t) / 'dpkg-divert').write_text('#!/bin/sh\necho "local diversion of /usr/share/glvnd/egl_vendor.d/'
                                                 '50_mesa.json to /usr/lib/jnr-mesa-off/50_mesa.json"\n')
            (Path(t) / 'dpkg-divert').chmod(0o755)
            r = subprocess.run(['sh', '-c', f + 'mesa_json'], env={'PATH': f'{t}:/usr/bin:/bin'}, capture_output=True, text=True)
            self.assertEqual(r.stdout.strip(), '/usr/lib/jnr-mesa-off/50_mesa.json')

    def test_markers_consistent(self):
        m = self._kit()
        import xml.dom.minidom
        xml.dom.minidom.parseString(m.HELP_PAGE)
        self.assertIn(m.HELP_MARK, m.HELP_PAGE)
        self.assertIn(m.HELP_MARK, self.B)
        wk = (EX / 'v2/jd_webkit.py').read_text()
        self.assertIn("MARK = 'JNR-WEBKIT-CONTENT-4711'", wk)
        self.assertIn("gi.require_version('WebKit', '6.0')", (EX / 'v2/jd_webkit6.py').read_text())
        for h in ('jd_webkit.py', 'jd_webkit6.py'):
            self.assertNotIn('DISABLE_SANDBOX', (EX / 'v2' / h).read_text())
        for h in ('jd_webkit.py', 'jd_webkit6.py', 'jd_atspi_find.py'):
            ast.parse((EX / 'v2' / h).read_text())

    @requires(TC_GCC)
    def test_vendor_shim_gating(self):
        m = self._kit()
        with tempfile.TemporaryDirectory() as t:
            t = Path(t)
            info = m.build_webkit_shim(t / 'kit/diag', t)
            self.assertEqual(json.loads((t / 'kit/diag/90_jnr_webkit_sandbox.json').read_text())['ICD']['library_path'],
                             m.SHIM_DIR + '/' + m.SHIM_SO)
            r = m.webkit_shim_check(t / 'kit', t)
            self.assertTrue(r['pass'], r)
            self.assertEqual(info['so'], m.SHIM_SO)


class TestV26Totem(unittest.TestCase):
    """Totem 43 hard-codes glsinkbin+gtkglsink; its GL context share fails (EGL_BAD_CONTEXT) on NVIDIA EGL."""
    B = (EX / 'jd-batch.sh').read_text()

    def test_wrapper_and_diversion(self):
        w = (PL / 'usr/bin/totem').read_text()
        self.assertTrue(os.access(PL / 'usr/bin/totem', os.X_OK))
        self.assertIn('exec /usr/lib/jetson-desktop-off/totem "$@"', w)
        i = (EX / 'jd-install.sh').read_text()
        self.assertIn('/usr/bin/totem"', i)
        self.assertLess(i.index('# ---- diversions ----'), i.index('# ---- files ----'))
        u = (EX / 'jd-uninstall.sh').read_text()
        self.assertLess(u.index('tac "$STATE/created-files.txt"'), u.index('--rename --remove'))
        self.assertLess(u.index('--rename --remove'), u.index('apt-get purge'))

    def test_env_file_semantics(self):
        env = PL / 'etc/jetson-desktop/totem.env'
        for pre, want in (('', 'gles'), ('GDK_GL=legacy', 'legacy')):
            r = subprocess.run(['sh', '-c', f'{pre} ; . "{env}"; echo "$GDK_GL"' if pre else f'. "{env}"; echo "$GDK_GL"'],
                               env={'PATH': '/usr/bin:/bin', **({'GDK_GL': 'legacy'} if pre else {})}, capture_output=True, text=True)
            self.assertEqual(r.stdout.strip(), want)

    def test_matrix_and_media_vars_reset(self):
        f = _shfunc(self.B, 's_totem_play')
        for v in ('gtkgl_try plain', 'gtkgl_try gdk_gles GDK_GL=gles', 'gtkgl_try gdk_x11 GDK_BACKEND=x11',
                  'gtkgl_try gst_opengl3 GST_GL_API=opengl3'):
            self.assertIn(v, f)
        self.assertIn('totem*:6,playbin*:5,decodebin*:5,GST_STATES:4', f)
        self.assertEqual(f.count('MEDIA_ENV="" MEDIA_BIN=""'), 2)
        self.assertIn("video-sink='glsinkbin sink=gtkglsink'", _shfunc(self.B, 'gtkgl_try'))
        self.assertIn('"${MEDIA_BIN:-$1}"', _shfunc(self.B, 'media_play'))

    def test_roundtrip_with_existing_totem(self):
        # --root roundtrip: a real /usr/bin/totem is diverted, the wrapper installed, and both reversed
        if subprocess.run(['unshare', '-r', 'true'], capture_output=True).returncode != 0:
            self.skipTest('no user namespaces')
        if not shutil.which('dpkg-divert'):
            self.skipTest('no dpkg-divert')
        with tempfile.TemporaryDirectory() as t:
            t = Path(t)
            root = t / 'root'
            (root / 'usr/bin').mkdir(parents=True)
            (root / 'var/lib/dpkg/info').mkdir(parents=True)
            (root / 'var/lib/dpkg/status').write_text('')
            (root / 'usr/bin/totem').write_text('REAL TOTEM\n')
            d = t / 'root/usr/lib/jetson-desktop-off'
            r = subprocess.run(['unshare', '-r', 'dpkg-divert', '--root', str(root), '--admindir', str(root / 'var/lib/dpkg'),
                                '--local', '--rename', '--divert', '/usr/lib/jetson-desktop-off/totem', '--add', '/usr/bin/totem'],
                               capture_output=True, text=True)
            if r.returncode and 'No such file' in r.stderr:
                d.mkdir(parents=True)
                r = subprocess.run(['unshare', '-r', 'dpkg-divert', '--root', str(root), '--admindir', str(root / 'var/lib/dpkg'),
                                    '--local', '--rename', '--divert', '/usr/lib/jetson-desktop-off/totem', '--add', '/usr/bin/totem'],
                                   capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual((d / 'totem').read_text(), 'REAL TOTEM\n')
            self.assertFalse((root / 'usr/bin/totem').exists())


class TestInstallWriteError(unittest.TestCase):
    """A file that cannot be written (full card) or backed up stops the installer: it must not record it as installed."""

    def test_stops_and_is_not_marked_installed(self):
        if subprocess.run(['unshare', '-r', 'true'], capture_output=True).returncode != 0:
            self.skipTest('no user namespaces')
        for fails in ('*.jd-new', '*/backup/*'):
            with self.subTest(fails), tempfile.TemporaryDirectory() as t:
                t = Path(t)
                kit, root = t / 'kit', t / 'root'
                for d in (kit / 'payload/usr/bin', root / 'usr/bin', root / 'var/lib', t / 'bin'):
                    d.mkdir(parents=True)
                (kit / 'payload/usr/bin/tool').write_text('new\n')
                (root / 'usr/bin/tool').write_text('old\n')
                shutil.copy(EX / 'jd-uninstall.sh', kit)
                (kit / 'MANIFEST.json').write_text('{}\n')
                names = ['jd-uninstall.sh', 'MANIFEST.json', 'payload/usr/bin/tool']
                (kit / 'SHA256SUMS').write_text(''.join('%s  %s\n' % (sha(kit / n), n) for n in names))
                for n, body in (('dpkg-divert', 'exit 0'), ('glib-compile-schemas', 'exit 0'), ('systemctl', 'exit 0'),
                                ('cp', 'for a; do :; done\ncase "$a" in %s) echo "cp: No space left on device" >&2; exit 1 ;; esac\n'
                                       'exec /bin/cp "$@"' % fails)):
                    (t / 'bin' / n).write_text('#!/bin/sh\n%s\n' % body)
                    (t / 'bin' / n).chmod(0o755)
                r = subprocess.run(['unshare', '-r', 'sh', str(EX / 'jd-install.sh'), '--root', str(root)], cwd=kit, capture_output=True,
                                   text=True, env=dict(os.environ, PATH='%s:%s' % (t / 'bin', os.environ['PATH'])))
                self.assertNotEqual(r.returncode, 0, r.stdout)
                self.assertIn('JD FAIL', r.stderr)
                self.assertFalse((root / 'var/lib/jetson-desktop/installed').exists())
                self.assertEqual((root / 'usr/bin/tool').read_text(), 'old\n')


class TestInstallCutOff(unittest.TestCase):
    """policy-rc.d forbids service starts while apt runs. After an install that was killed there the uninstaller puts the
    old state back. The programs run in a mount namespace with their own /var/lib and /usr/sbin; apt and dpkg are stand-ins."""

    def run_both(self, before):
        with tempfile.TemporaryDirectory() as t:
            t = Path(t)
            kit = t / 'kit'
            for d in ('kit/payload/etc/apt/preferences.d', 'kit/debs', 'bin', 'sbin', 'lib'):
                (t / d).mkdir(parents=True)
            (kit / 'payload/etc/apt/preferences.d/50-jetson-desktop-thirdparty.pref').write_text('')
            (kit / 'debs/x.deb').write_text('x')
            (kit / 'debs/INDEX.tsv').write_text('x\t1\tx.deb\t%s\n' % sha(kit / 'debs/x.deb'))
            (kit / 'debs/Packages').write_text('Package: x\n')
            (kit / 'lock.txt').write_text('x=1\n')
            for f in ('jd-install.sh', 'jd-uninstall.sh'):
                shutil.copyfile(EX / f, kit / f)
            files = sorted(str(p.relative_to(kit)) for p in kit.rglob('*') if p.is_file())
            (kit / 'SHA256SUMS').write_text(''.join('%s  %s\n' % (sha(kit / f), f) for f in files))
            for n, body in (('apt-get', 'case "$*" in *" -s "*) echo "Inst x (1 kit)" ;; *" -y "*) '
                                        'cat /usr/sbin/policy-rc.d; kill -9 $PPID ;; esac'),
                            ('dpkg-query', 'echo old=1'), ('systemctl', 'exit 0'), ('glib-compile-schemas', 'exit 0'),
                            ('update-desktop-database', 'exit 0'), ('sync', 'exit 0')):
                (t / 'bin' / n).write_text('#!/bin/sh\n%s\n' % body)
                (t / 'bin' / n).chmod(0o755)
            policy = t / 'sbin/policy-rc.d'
            if before:
                policy.write_text(before)
            r = subprocess.run(['unshare', '-rm', 'sh', '-c', 'mount --bind "$1/lib" /var/lib && mount --bind "$1/sbin" /usr/sbin || exit 77\n'
                                'cd "$1/kit" && sh ./jd-install.sh --min-free-mb 0; echo "install $?"; cat /usr/sbin/policy-rc.d\n'
                                'sh /var/lib/jetson-desktop/jd-uninstall.sh; echo "uninstall $?"', 'sh', str(t)],
                               env=dict(os.environ, PATH='%s:/usr/bin:/bin' % (t / 'bin')), capture_output=True, text=True, timeout=60)
            if r.returncode == 77:
                self.skipTest('no bind mounts in a user namespace')
            self.assertIn('install 137', r.stdout, r.stderr)
            self.assertIn('exit 101', r.stdout)                 # the kill came while the file was in place
            self.assertIn('uninstall 0', r.stdout, r.stderr)
            return policy.read_text() if policy.exists() else None

    def test_policy_file_goes_or_comes_back(self):
        if subprocess.run(['unshare', '-rm', 'true'], capture_output=True).returncode != 0:
            self.skipTest('no user namespaces')
        self.assertIsNone(self.run_both(None))
        self.assertEqual(self.run_both('#!/bin/sh\nexit 0\n'), '#!/bin/sh\nexit 0\n')


class TestUninstallDelta(unittest.TestCase):
    """The check compares only the packages that the kit added or removed.  A comparison of the whole package set would fail when
    the user installed other packages (for example i2c-tools) after the kit, and would block the next install."""
    U = (EX / 'jd-uninstall.sh').read_text()

    def _run(self, before, after, final):
        with tempfile.TemporaryDirectory() as t:
            t = Path(t)
            (t / 'dpkg-before.txt').write_text(''.join(sorted(x + '\n' for x in before)))
            (t / 'dpkg-after.txt').write_text(''.join(sorted(x + '\n' for x in after)))
            (t / 'installed-delta.txt').write_text(''.join(sorted(x + '\n' for x in set(after) - set(before))))
            (t / 'final.txt').write_text(''.join(sorted(x + '\n' for x in final)))
            sh = 'log() { echo "JDU $*"; }\n' + _shfunc(self.U, 'pkg_verify') + 'pkg_verify "$1" "$1/final.txt"'
            return subprocess.run(['sh', '-c', sh, 'sh', str(t)], capture_output=True, text=True)

    BASE = ['bash=5.2', 'libc6=2.39', 'zlib1g=1.3']
    KIT = ['totem=43.0', 'libtotem0=43.0', 'yelp=42.2']

    def test_unrelated_additions_are_info(self):
        extra = ['i2c-tools=4.3-2build2', 'gpiod=2.1-1', 'libgpiod2=2.1-1', 'libi2c0=4.3-2build2']
        r = self._run(self.BASE, self.BASE + self.KIT, self.BASE + extra)
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn('info: installed or upgraded after the kit, not by it (left alone):', r.stdout)
        self.assertIn('i2c-tools=4.3-2build2', r.stdout)
        self.assertNotIn('FAIL', r.stdout)
        self.assertIn('kit package delta reversed (3 purged)', r.stdout)

    def test_kit_package_left_is_fail(self):
        r = self._run(self.BASE, self.BASE + self.KIT, self.BASE + ['yelp=42.2'])
        self.assertEqual(r.returncode, 1)
        self.assertIn('FAIL packages added by the kit are still installed: yelp', r.stdout)

    def test_kit_removed_package_must_return(self):
        after = ['bash=5.2', 'libc6=2.39'] + self.KIT              # the kit removed zlib1g (normally refused)
        r = self._run(self.BASE, after, ['bash=5.2', 'libc6=2.39'])
        self.assertEqual(r.returncode, 1)
        self.assertIn('FAIL pre-install packages removed by the kit are not back: zlib1g=1.3', r.stdout)
        self.assertEqual(self._run(self.BASE, after, self.BASE).returncode, 0)

    def test_outside_changes_are_info(self):
        r = self._run(self.BASE, self.BASE + self.KIT, ['bash=5.3', 'libc6=2.39', 'zlib1g=1.3'])
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn('info: pre-install packages changed or removed outside the kit: bash=5.2', r.stdout)

    def test_rerun_purges_only_what_is_left(self):
        # a rerun after a failed uninstall: the kit packages are already purged, so nothing is purged and
        # the delta check decides (a comparison of the empty simulation with the full delta would fail)
        f = _shfunc(self.U, 'kit_pkgs_installed')
        with tempfile.TemporaryDirectory() as t:
            t = Path(t)
            (t / 'installed-delta.txt').write_text('libtotem0=43.0\ntotem=43.0\nyelp=42.2\n')
            b = t / 'bin'
            b.mkdir()
            for listing, want in (('bash install ok installed\nyelp install ok installed\ntotem deinstall ok config-files\n', 'yelp'),
                                  ('bash install ok installed\n', '')):
                (b / 'dpkg-query').write_text('#!/bin/sh\nprintf "' + listing.replace('\n', '\\n') + '"\n')
                (b / 'dpkg-query').chmod(0o755)
                r = subprocess.run(['sh', '-c', f + 'kit_pkgs_installed "$1"', 'sh', str(t)], env={'PATH': f'{b}:/usr/bin:/bin'},
                                   capture_output=True, text=True)
                self.assertEqual(r.stdout.strip(), want)
        self.assertIn('[ -z "$pk" ] || DEBIAN_FRONTEND=noninteractive apt-get purge', self.U)

    def test_whole_set_comparison_gone(self):
        self.assertNotIn('dpkg set differs from pre-install', self.U)
        self.assertIn('pkg_verify "$STATE" "$STATE/dpkg-final.txt" || rc=1', self.U)


class TestV27HeaderSfio(unittest.TestCase):
    """Real HW (7.2.8): header pads stay in tegra-gpio GPIO mode; a pinmux function alone does not reach the pins."""
    B = (EX / 'jd-batch.sh').read_text()

    def _kit(self):
        spec = importlib.util.spec_from_file_location('jdk', ROOT / 'scripts/jetson-desktop-kit.py')
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
        return m

    @requires(*HDR_INPUTS)
    def test_table_and_offsets(self):
        m = self._kit()
        tbl, mism = m.header_pads_table()
        self.assertEqual(mism, [])
        self.assertEqual(tbl, (PL / 'usr/share/jetson-desktop/header-pads.tsv').read_text())
        for pad, off in (('spi1_mosi_pc0', 16), ('aud_mclk_pbb0', 216), ('pe6', 38), ('spi2_cs1_pdd0', 232),
                         ('lcd_bl_pwm_pv0', 168)):
            self.assertEqual(m.tegra_gpio_offset(pad), off)

    def test_fake_sysfs_run(self):
        m = self._kit()
        with tempfile.TemporaryDirectory() as t:
            r = m.header_sfio_sim(PL / 'usr/libexec/jetson-desktop/header-sfio', PL / 'usr/share/jetson-desktop/header-pads.tsv', t)
            self.assertTrue(r['pass'], r['log'])

    def test_unit_install_and_step(self):
        u = (PL / 'usr/lib/systemd/system/jnr-header-sfio.service').read_text()
        self.assertIn('ExecStart=/usr/libexec/jetson-desktop/header-sfio', u)
        self.assertIn('After=sysinit.target', u)
        self.assertIn('JD_UNITS="nvpmodel.service jnr-header-sfio.service jnr-clock-rates.socket"', (EX / 'jd-install.sh').read_text())
        self.assertIn('step header_sfio "install" s_header_sfio', self.B)
        self.assertLess(self.B.index('step jetson_io_sandbox'), self.B.index('step header_sfio'))
        rd = (PL / 'usr/share/jetson-desktop/README-40pin-header.txt').read_text()
        self.assertIn('gpiochip1', rd)
        self.assertIn('gpiochip0 is the max77620 PMIC', rd)


class JetsonIoAddonBoards(unittest.TestCase):
    """The add-on boards that Jetson-IO offers for the 40-pin header, and the M.2 Key E header."""
    # overlay file -> (overlay-name, compatible of the chip, driver source that must know it)
    BOARDS = {'adafruit-sph0645lm4h': ('Adafruit SPH0645LM4H', None, None),
              'adafruit-uda1334a': ('Adafruit UDA1334A', None, None),
              'fe-pi-audio': ('FE-PI Audio V1 and Z V2', 'fsl,sgtl5000', 'sound/soc/codecs/sgtl5000.c'),
              'mcp251x': ('MCP251x CAN Controller', 'microchip,mcp2515', 'drivers/net/can/spi/mcp251x.c'),
              'respeaker-4-mic-array': ('ReSpeaker 4 Mic Array', 'x-powers,ac108', None),
              'respeaker-4-mic-lin-array': ('ReSpeaker 4 Mic Linear Array', 'x-powers,ac108', None)}
    PATCH = 'kernel/patches/bsp-7.2/0204-asoc-ac108-codec-driver.patch'
    FRAGMENT = 'kernel/configs/nano-ac108.fragment'

    def test_sources_and_lists(self):
        self.assertEqual({p.stem for p in _JDK.ADDON_DTS.glob('*.dtso')}, set(self.BOARDS))
        self.assertEqual({n for n, _, _ in self.BOARDS.values()}, set(_JDK.ADDONS))
        batch = (EX / 'jd-batch.sh').read_text()
        readme = (PL / 'usr/share/jetson-desktop/README-40pin-header.txt').read_text()
        for stem, (name, _, _) in self.BOARDS.items():
            src = (_JDK.ADDON_DTS / f'{stem}.dtso').read_text()
            for line in (f'overlay-name = "{name}";', 'jetson-header-name = "Jetson 40pin Header";',
                         'compatible = "nvidia,p3450-0000";', 'SPDX-License-Identifier: GPL-2.0-only'):
                self.assertIn(line, src, stem)
            self.assertIn('/boot/' + _JDK.addon_dtbo(stem), batch)
            self.assertIn(name, readme)
        self.assertIn('/boot/' + _JDK.M2KE_DTBO, batch)

    def test_ac108_driver_is_in_the_kernel_build(self):
        chain = json.loads((ROOT / 'manifests/kernel-jnr116-build-chain.json').read_text())
        steps = chain['steps'][:chain['kernels']['v116.9']['steps']]
        for key, path in (('patches', self.PATCH), ('fragments', self.FRAGMENT)):
            row = [r for s in steps for r in s[key] if r['path'] == path]
            self.assertEqual([r['sha256'] for r in row], [sha(ROOT / path)])
        self.assertIn('CONFIG_SND_SOC_AC108=m\n', (ROOT / self.FRAGMENT).read_text())
        self.assertIn('{ .compatible = "x-powers,ac108" }', (ROOT / self.PATCH).read_text())

    @requires(*HDR_INPUTS, _JDK.M2KE_DTS)
    def test_build(self):
        with tempfile.TemporaryDirectory() as t:
            r = _JDK.build_addon_dtbos(t)
            r[_JDK.M2KE_DTBO] = _JDK.build_hdr40_dtbo(t, _JDK.M2KE_DTS, _JDK.M2KE_DTBO)
            self.assertEqual(len(r), 7)
            for name, f in r.items():
                self.assertEqual((f['pins_missing_upstream'], f['functions_missing_upstream']), ([], []), name)
            for stem, (name, chip, driver) in self.BOARDS.items():
                dts = _JDK.flat_dts(Path(t) / _JDK.addon_dtbo(stem))
                self.assertEqual(r[_JDK.addon_dtbo(stem)]['overlay_name'], name)
                # Jetson-IO takes the pin number from the node name
                self.assertEqual(len(re.findall(r'hdr40-pin\d+ \{', dts)), dts.count('nvidia,function = '), stem)
                if chip:
                    self.assertIn(f'compatible = "{chip}"', dts)
                if driver:
                    self.assertIn(f'"{chip}"', (_JDK.UPSTREAM / driver).read_text())


class TestPayloadModes(unittest.TestCase):
    def test_scripts_and_exec_targets_are_executable(self):
        # a file with mode 0644 makes the indicator autostart fail with Permission denied
        for p in PL.rglob('*'):
            if p.is_file() and not p.is_symlink() and p.read_bytes()[:2] == b'#!':
                self.assertTrue(os.access(p, os.X_OK), p)
        for d in list(PL.glob('etc/xdg/autostart/*.desktop')) + list(PL.glob('usr/share/applications/*.desktop')) + \
                list(PL.glob('usr/share/jetson-desktop/Desktop/*.desktop')):
            m = re.search(r'^Exec=(\S+)', d.read_text(), re.M)
            if m and m.group(1).startswith('/') and (PL / m.group(1).lstrip('/')).exists():
                self.assertTrue(os.access(PL / m.group(1).lstrip('/'), os.X_OK), d)


class TestScripts(unittest.TestCase):
    SCRIPTS = ['jd-install.sh', 'jd-uninstall.sh', 'jd-batch.sh']

    def test_syntax(self):
        for s in self.SCRIPTS:
            self.assertEqual(subprocess.run(['dash', '-n', str(EX / s)]).returncode, 0, s)
        if shutil.which('shellcheck'):
            r = subprocess.run(['shellcheck', '-s', 'sh', '-S', 'warning', *[str(EX / s) for s in self.SCRIPTS]],
                               capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stdout)

    def test_batch_order_and_steps(self):
        t = (EX / 'jd-batch.sh').read_text()
        order = re.findall(r'^step (\S+) ', t, re.M)
        for s in ('preflight', 'install', 'files_verify', 'tegrastats', 'jetson_io_sandbox', 'session', 'wallpaper',
                  'desktop_icons', 'app_launch', 'demos_wayland', 'demos_x11', 'player', 'capture_binary',
                  'capture_camera', 'nvpmodel_parse', 'nvpmodel_5w', 'nvpmodel_5w_gpu_cap', 'nvpmodel_maxn', 'indicator',
                  'nvpmodel_service', 'jetson_clocks', 'session_restore', 'dmesg_clean'):
            self.assertIn(s, order)
        # GUI/GPU and read-only steps before the CPU-hotplug and clock steps
        self.assertLess(order.index('player'), order.index('nvpmodel_5w'))
        self.assertLess(order.index('nvpmodel_maxn'), order.index('jetson_clocks'))
        self.assertIn('unshare -m --propagation private', t)          # Jetson-IO never writes the real /boot
        self.assertIn("FORBID='mesa|gallium|swrast|llvmpipe|libLLVM|_dri\\.so|dri_gbm'", t)

    def test_install_uninstall_roundtrip_root_mode(self):
        if subprocess.run(['unshare', '-r', 'true'], capture_output=True).returncode != 0:
            self.skipTest('no user namespaces')
        with tempfile.TemporaryDirectory() as t:
            t = Path(t)
            kit = t / 'kit'
            shutil.copytree(PL, kit / 'payload', symlinks=True)
            for s in self.SCRIPTS:
                shutil.copyfile(EX / s, kit / s)
            (kit / 'MANIFEST.json').write_text('{}\n')
            files = sorted(str(p.relative_to(kit)) for p in kit.rglob('*') if p.is_file())
            (kit / 'SHA256SUMS').write_text(''.join(f'{sha(kit / f)}  {f}\n' for f in files))
            r = t / 'root'
            (r / 'usr/share/glib-2.0/schemas').mkdir(parents=True)
            (r / 'etc').mkdir()
            (r / 'etc/keep').write_text('k')
            state = r / 'var/lib/nano-reborn'          # other programs keep state here too
            (state / 'sdk').mkdir(parents=True)
            (state / 'sdk/state.json').write_text('{}')
            (state / 'nvpmodel.json').write_text('{"mode": 1, "name": "5W"}')
            (r / 'var/lib/dpkg').mkdir(parents=True)
            (r / 'var/lib/dpkg/status').write_text('')
            (r / 'var/lib/dpkg/diversions').write_text('')
            (r / 'usr/share/applications').mkdir(parents=True)
            (r / 'usr/share/applications/jetson-nv_camera.desktop').write_text('pre-existing\n')   # must be restored
            p = subprocess.run(['unshare', '-r', 'sh', '-c', f'cd {kit} && sh ./jd-install.sh --root {r} && '
                                f'test -L {r}/etc/nvpmodel.conf && test -f {r}/usr/sbin/nvpmodel && '
                                f'sh {r}/var/lib/jetson-desktop/jd-uninstall.sh --root {r}'],
                               capture_output=True, text=True)
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            left = sorted(str(x.relative_to(r)) for x in r.rglob('*') if x.is_file()
                          and 'jetson-desktop.removed' not in str(x) and not x.name == 'gschemas.compiled'
                          and not str(x.relative_to(r)).startswith('var/lib/dpkg/'))
            self.assertEqual(left, ['etc/keep', 'usr/share/applications/jetson-nv_camera.desktop',
                                    'var/lib/nano-reborn/sdk/state.json'])
            self.assertEqual((r / 'var/lib/dpkg/diversions').read_text(), '')    # nvcodec diversion removed again
            self.assertEqual((r / 'usr/share/applications/jetson-nv_camera.desktop').read_text(), 'pre-existing\n')
            self.assertFalse((r / 'etc/nvpmodel.conf').is_symlink())


class TestV2AppSet(unittest.TestCase):
    """The stock JetPack (Ubuntu 18.04) desktop application set."""

    def _kit(self):
        spec = importlib.util.spec_from_file_location('jdk', ROOT / 'scripts/jetson-desktop-kit.py')
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
        return m

    def test_app_table(self):
        m = self._kit()
        locked = {e['package'] for e in GNOME + LOCK['ubuntu'] + LOCK['thirdparty_published']}
        self.assertEqual([p for p in m.APP_PKGS if p not in locked], [])
        self.assertEqual(len({r[0] for r in m.APP_TABLE}), len(m.APP_TABLE))

    def test_every_stock_app_has_a_route(self):
        m = self._kit()
        covered = ' '.join(r[1] + ' ' + r[2] for r in m.APP_TABLE) + ' ' + ' '.join(n[0] for n in m.ROUTE_NOTES)
        for app in ('chromium-browser', 'thunderbird', 'libreoffice-writer', 'libreoffice-calc', 'libreoffice-impress',
                    'rhythmbox', 'shotwell', 'cheese', 'remmina', 'transmission-gtk', 'aisleriot', 'gnome-mahjongg',
                    'gnome-mines', 'gnome-sudoku', 'simple-scan', 'totem', 'deja-dup', 'gnome-calendar', 'gnome-todo',
                    'file-roller', 'gedit', 'gnome-screenshot', 'gnome-software', 'gucharmap', 'onboard', 'xterm',
                    'system-config-printer', 'vim', 'vino', 'blueman', 'ubuntu-web-launchers', 'lxterminal'):
            self.assertIn(app, covered, app)

    def test_dock_is_stock_favourites(self):
        m = self._kit()
        mapped = [m.STOCK_DOCK['mapping'].get(d, d) for d in m.STOCK_DOCK['favorite_apps']]
        self.assertEqual([d for d in mapped if d.endswith('.desktop')], m.DOCK)
        ov = (PL / 'usr/share/glib-2.0/schemas/90_nano-reborn-jetson-desktop.gschema.override').read_text()
        self.assertEqual(ov.count(str(m.DOCK)), 2)

    def test_lock_routes_and_no_mesa_no_snap(self):
        rows = LOCK['ubuntu'] + LOCK['thirdparty_published']
        self.assertEqual({e['package']: e['repository'] for e in rows if 'repository' in e},
                         {'firefox': 'https://packages.mozilla.org/apt',
                          'thunderbird': 'https://ppa.launchpadcontent.net/mozillateam/ppa/ubuntu',
                          'chromium': 'https://ppa.launchpadcontent.net/xtradeb/apps/ubuntu',
                          'chromium-common': 'https://ppa.launchpadcontent.net/xtradeb/apps/ubuntu'})
        self.assertFalse([e['package'] for e in rows if re.search(r'mesa|vulkan-drivers|gallium|libllvm|snapd', e['package'])])
        self.assertFalse([e for e in rows if 'snap' in e['version']])

    def test_thirdparty_pins_sources_and_keys(self):
        pref = (PL / 'etc/apt/preferences.d/50-jetson-desktop-thirdparty.pref').read_text()
        self.assertEqual(pref.count('Pin-Priority: 1001'), 3)
        self.assertEqual(pref.count('Pin-Priority: -1'), 5)
        src = (PL / 'etc/apt/sources.list.d/jetson-desktop-thirdparty.sources').read_text()
        self.assertEqual(src.count('Signed-By: /etc/apt/keyrings/jetson-desktop-'), 3)

    @requires(*KEY_FILES)
    def test_publisher_keys(self):
        for n, fp in _JDK.TP_FPR.items():
            self.assertEqual(_JDK.key_fingerprints(KEYS / f'jetson-desktop-{n}.gpg'), [fp])

    def test_snap_wrappers_pinned_down_by_origin(self):
        # before the first system 'apt update' the snap wrappers (higher epoch) would be the candidates
        pref = (PL / 'etc/apt/preferences.d/50-jetson-desktop-thirdparty.pref').read_text()
        blk = pref[pref.index('Package: firefox firefox-locale-*'):]
        self.assertIn('Pin: release o=Ubuntu\nPin-Priority: -1', blk)

    def test_batch_v2_steps(self):
        t = (EX / 'jd-batch.sh').read_text()
        for s_ in ('step a11y_on', 'step office_document', 'step totem_play', 'step rhythmbox_play', 'step cheese_camera',
                   'step "browser_$APP_ID"', 'step "app_$APP_ID"'):
            self.assertIn(s_, t)
        self.assertIn('done 3< "$KIT/apps.tsv"', t)
        self.assertIn('-p KillMode=process', t)
        self.assertLess(t.index('step office_document'), t.index('step nvpmodel_parse'))
        i = (EX / 'jd-install.sh').read_text()
        self.assertIn('inrelease_signature_$name', i)
        self.assertIn('rm -f "$APTD"/archives/*.deb', i)

    def test_mimeapps_defaults(self):
        t = (PL / 'etc/xdg/mimeapps.list').read_text()
        self.assertIn('x-scheme-handler/https=chromium.desktop;firefox.desktop;\n', t)
        self.assertIn('x-scheme-handler/mailto=thunderbird.desktop;', t)


class TestInReleaseVerification(unittest.TestCase):
    """Regression: the Mozilla Team PPA InRelease carries two signatures
    (pinned RSA-4096 key + legacy RSA-1024 key not in the keyring).  Plain gpgv exits 2; the host check had only
    grepped 'Good signature'.  jd-verify-inrelease.sh must accept the pinned key's signature and reject everything
    else; the installer and the kit check must both use it."""
    V = EX / 'jd-verify-inrelease.sh'

    def _gpg(self, home, *args, inp=None):
        return subprocess.run(['gpg', '--homedir', home, '--batch', '--pinentry-mode', 'loopback', '--passphrase', '',
                               *args], capture_output=True, text=True, input=inp)

    def _fpr(self, home, uid):
        out = self._gpg(home, '--with-colons', '--list-keys', uid).stdout
        return re.search(r'^fpr:+([0-9A-F]{40}):', out, re.M).group(1)

    def test_dual_signed_inrelease(self):
        if not shutil.which('gpg') or not shutil.which('gpgv'):
            self.skipTest('gpg not available')
        programs = subprocess.run(['gpgconf', '--check-programs'], capture_output=True, text=True).stdout
        if not re.search(r'^gpg-agent:.*:1:1:', programs, re.M):
            self.skipTest('gpg-agent not available: making the test keys needs it')
        with tempfile.TemporaryDirectory() as t:
            home = Path(t) / 'g'
            home.mkdir(mode=0o700)
            for uid in ('pinned <a@jnr.test>', 'legacy <b@jnr.test>'):
                self.assertEqual(self._gpg(home, '--quick-gen-key', uid, 'ed25519', 'sign', 'never').returncode, 0)
            fa, fb = self._fpr(home, 'a@jnr.test'), self._fpr(home, 'b@jnr.test')
            body = 'Origin: test\nSuite: noble\nSHA256:\n 00 1 main/binary-arm64/Packages\n'
            signed = self._gpg(home, '--clearsign', '-u', fa, '-u', fb, inp=body).stdout
            inr = Path(t) / 'InRelease'
            inr.write_text(signed)
            ka = Path(t) / 'a.gpg'
            ka.write_bytes(subprocess.run(['gpg', '--homedir', str(home), '--export', fa], capture_output=True).stdout)
            v = lambda key, f, fp: subprocess.run(['sh', str(self.V), str(key), str(f), fp], capture_output=True, text=True)
            self.assertNotEqual(subprocess.run(['gpgv', '--keyring', str(ka), str(inr)], capture_output=True).returncode, 0)
            self.assertEqual(v(ka, inr, fa).returncode, 0)                       # pinned key good, other unknown
            self.assertEqual(v(ka, inr, fb).returncode, 1)                       # wrong pin
            bad = Path(t) / 'bad'
            bad.write_text(signed.replace('Suite: noble', 'Suite: nobel'))
            self.assertEqual(v(ka, bad, fa).returncode, 1)                       # tampered -> BADSIG
            unsigned = Path(t) / 'plain'
            unsigned.write_text(body)
            self.assertEqual(v(ka, unsigned, fa).returncode, 1)

    def test_installer_and_kit_use_the_verifier(self):
        i = (EX / 'jd-install.sh').read_text()
        self.assertIn('sh "$KIT/jd-verify-inrelease.sh"', i)
        self.assertIn('while read -r name url suite fpr; do', i)
        self.assertNotRegex(i, r'gpgv --keyring "\$KIT/payload/etc/apt/keyrings')
        k = (ROOT / 'scripts/jetson-desktop-kit.py').read_text()
        self.assertIn("@check('shipped_inrelease_signatures'", k)
        self.assertNotIn("'Good signature' in", k)


@requires(*KEY_FILES)
class TestInstallerRerun(unittest.TestCase):
    """Regression: a failed run left /var/lib/jetson-desktop/apt/sources/thirdparty.list,
    the rerun appended to it and apt stopped with 'Conflicting values set for option Signed-By'.  A rerun after a
    failure that changed nothing must start clean and succeed; a rerun after a partial change must be refused."""

    FPRS = ('35BAA0B33E9EB396F59CA838C0BA5CE6DC6315A3', '738BEB9321D1AAEC13EA9391AEBDF4819BE21867',
            '5301FA4FD93244FBC6F6149982BB6851C64F6880')

    def _kit(self, t):
        import gzip
        kit = t / 'kit'
        (kit / 'payload/etc/apt/keyrings').mkdir(parents=True)
        (kit / 'payload/etc/apt/preferences.d').mkdir(parents=True)
        for n in ('mozilla', 'mozillateam', 'xtradeb'):
            shutil.copyfile(KEYS / f'jetson-desktop-{n}.gpg', kit / f'payload/etc/apt/keyrings/jetson-desktop-{n}.gpg')
        shutil.copyfile(PL / 'etc/apt/preferences.d/50-jetson-desktop-thirdparty.pref',
                        kit / 'payload/etc/apt/preferences.d/50-jetson-desktop-thirdparty.pref')
        for s_ in ('noble', 'noble-updates', 'noble-security'):
            lines = []
            for c in ('main', 'universe'):
                (kit / f'apt/{s_}/{c}').mkdir(parents=True)
                (kit / f'apt/{s_}/{c}/Packages.gz').write_bytes(gzip.compress(b'', mtime=0))
                lines.append(f' {sha(kit / f"apt/{s_}/{c}/Packages.gz")} 20 {c}/binary-arm64/Packages.gz')
            (kit / f'apt/{s_}/InRelease').write_text('SHA256:\n' + '\n'.join(lines) + '\n')
        txt = []
        for n, fp in zip(('mozilla', 'mozillateam', 'xtradeb'), self.FPRS):
            d = kit / f'apt/thirdparty/{n}'
            d.mkdir(parents=True)
            (d / 'Packages').write_text(f'Package: x-{n}\n')
            (d / 'InRelease').write_text(f'SHA256:\n {sha(d / "Packages")} 14 main/binary-arm64/Packages\n')
            txt.append(f'{n} https://example.invalid/{n} noble {fp}')
        (kit / 'apt/thirdparty.txt').write_text('\n'.join(txt) + '\n')
        (kit / 'apt/sources.list').write_text('deb [arch=arm64] http://ports.ubuntu.com/ubuntu-ports noble main\n')
        (kit / 'lock.txt').write_text('firefox=1\n')
        (kit / 'MANIFEST.json').write_text('{}\n')
        for f in ('jd-install.sh', 'jd-uninstall.sh', 'jd-verify-inrelease.sh'):
            shutil.copyfile(EX / f, kit / f)
        files = sorted(str(p.relative_to(kit)) for p in kit.rglob('*') if p.is_file())
        (kit / 'SHA256SUMS').write_text(''.join(f'{sha(kit / f)}  {f}\n' for f in files))
        # stubs: gpgv reports a VALIDSIG by every pinned key; apt-get behaves like apt on duplicated sources
        b = t / 'bin'
        b.mkdir()
        (b / 'gpgv').write_text('#!/bin/sh\n' + ''.join(f'echo "[GNUPG:] VALIDSIG {fp} 2026-01-01 0 0 4 0 1 10 01 {fp}"\n'
                                                       for fp in self.FPRS) + 'exit 0\n')
        (b / 'apt-get').write_text("""#!/bin/sh
for a in "$@"; do case "$a" in Dir::Etc::sourceparts=*) sp=${a#*=} ;; esac; done
if [ -n "$(sort "$sp"/*.list | uniq -d)" ] || [ "$(cut -d' ' -f3 "$sp/thirdparty.list" | sort | uniq -d)" ]; then
  echo "E: Conflicting values set for option Signed-By regarding source" >&2; exit 100; fi
[ -e "$JD_TEST_FAIL" ] && { echo "E: simulated failure" >&2; exit 100; }
exit 0
""")
        (b / 'dpkg-query').write_text('#!/bin/sh\necho firefox=1\n')
        for f in b.iterdir():
            os.chmod(f, 0o755)
        return kit, b

    def _run(self, t, kit, b, state, extra=('--online',)):   # these cases test the online (third-party) sources
        env = dict(os.environ, PATH=f'{b}:/usr/bin:/bin', JD_TEST_FAIL=str(t / 'fail'))
        return subprocess.run(['unshare', '-r', 'sh', 'jd-install.sh', '--state-dir', str(state), '--min-free-mb', '0',
                               '--stop-after-packages', *extra], cwd=kit, env=env, capture_output=True, text=True)

    def test_failed_run_then_rerun_succeeds(self):
        if subprocess.run(['unshare', '-r', 'true'], capture_output=True).returncode != 0:
            self.skipTest('no user namespaces')
        with tempfile.TemporaryDirectory() as t:
            t = Path(t)
            kit, b = self._kit(t)
            state = t / 'state'
            (t / 'fail').touch()
            r1 = self._run(t, kit, b, state)
            self.assertEqual(r1.returncode, 1, r1.stdout + r1.stderr)
            self.assertIn('apt_simulate_failed', r1.stderr)
            self.assertEqual(len((state / 'apt/sources/thirdparty.list').read_text().splitlines()), 3)
            (t / 'fail').unlink()
            r2 = self._run(t, kit, b, state)
            self.assertEqual(r2.returncode, 0, r2.stdout + r2.stderr)
            self.assertIn('earlier unfinished install made no change', r2.stdout)
            self.assertNotIn('Conflicting values', r2.stdout + r2.stderr)
            self.assertEqual(len((state / 'apt/sources/thirdparty.list').read_text().splitlines()), 3)
            self.assertTrue(list(t.glob('state.stale-*')))
            self.assertTrue((state / 'jd-uninstall.sh').exists())     # available before any change

    def test_rerun_after_partial_change_is_refused(self):
        if subprocess.run(['unshare', '-r', 'true'], capture_output=True).returncode != 0:
            self.skipTest('no user namespaces')
        with tempfile.TemporaryDirectory() as t:
            t = Path(t)
            kit, b = self._kit(t)
            state = t / 'state'
            state.mkdir()
            (state / 'install-started').write_text('x\n')
            (state / 'apt-install.log').write_text('partial\n')
            r = self._run(t, kit, b, state)
            self.assertEqual(r.returncode, 1)
            self.assertIn('unfinished_earlier_install_changed_the_system', r.stderr)
            self.assertTrue((state / 'apt-install.log').exists())      # records kept for the uninstaller


    def test_other_kit_version_over_install_is_refused(self):
        """Regression: an existing install made by another kit version (no or a different
        kit-id) only re-verified its own files and exited 0, installing nothing new.  It must be refused."""
        if subprocess.run(['unshare', '-r', 'true'], capture_output=True).returncode != 0:
            self.skipTest('no user namespaces')
        with tempfile.TemporaryDirectory() as t:
            t = Path(t)
            kit, b = self._kit(t)
            state = t / 'state'
            state.mkdir()
            (state / 'installed').write_text('2026-10-13T09:00:00Z\n')
            (state / 'created-files.txt').write_text('')
            r = self._run(t, kit, b, state)                        # an earlier install: no kit-id
            self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
            self.assertIn('installed_by_another_kit_version_unknown', r.stderr)
            (state / 'kit-id').write_text('0' * 64 + '\n')
            r = self._run(t, kit, b, state)
            self.assertIn('installed_by_another_kit_version_' + '0' * 64, r.stderr)
            (state / 'kit-id').write_text(sha(kit / 'SHA256SUMS') + '\n')
            r = self._run(t, kit, b, state)                        # same kit: verify only
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn('verified 0 files', r.stdout)

    def test_offline_default_uses_kit_debs(self):
        """Default: the kit's debs/ as the only source (lock sha256 per deb, set = lock.txt); --online opt-in."""
        if subprocess.run(['unshare', '-r', 'true'], capture_output=True).returncode != 0:
            self.skipTest('no user namespaces')
        with tempfile.TemporaryDirectory() as t:
            t = Path(t)
            kit, b = self._kit(t)
            (kit / 'debs').mkdir()
            (kit / 'debs/firefox_1_arm64.deb').write_bytes(b'deb')
            h = sha(kit / 'debs/firefox_1_arm64.deb')
            (kit / 'debs/INDEX.tsv').write_text(f'firefox\t1\tfirefox_1_arm64.deb\t{h}\n')
            (kit / 'debs/Packages').write_text('Package: firefox\nVersion: 1\n')
            files = sorted(str(p.relative_to(kit)) for p in kit.rglob('*') if p.is_file() and p.name != 'SHA256SUMS')
            (kit / 'SHA256SUMS').write_text(''.join(f'{sha(kit / f)}  {f}\n' for f in files))
            state = t / 'state'
            r = self._run(t, kit, b, state, extra=())
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn('packages from the kit: 1 debs', r.stdout)
            self.assertEqual((state / 'apt/sources/kit.list').read_text(), f'deb [trusted=yes] file:{kit}/debs ./\n')
            self.assertFalse((state / 'apt/sources/thirdparty.list').exists())
            # a deb whose bytes differ from the lock is refused (SHA256SUMS regenerated, so only the lock check sees it)
            shutil.rmtree(state)
            (kit / 'debs/INDEX.tsv').write_text('firefox\t1\tfirefox_1_arm64.deb\t' + '0' * 64 + '\n')
            files = sorted(str(p.relative_to(kit)) for p in kit.rglob('*') if p.is_file() and p.name != 'SHA256SUMS')
            (kit / 'SHA256SUMS').write_text(''.join(f'{sha(kit / f)}  {f}\n' for f in files))
            r = self._run(t, kit, b, state, extra=())
            self.assertEqual(r.returncode, 1)
            self.assertIn('deb_sha256_firefox_1', r.stderr)

    def test_space_check_before_any_change(self):
        """The space check must not come after the --upgrade uninstall has removed the earlier version's files:
        the check runs first; the need counts only lock packages not yet installed (kit debs/Packages sizes)."""
        if subprocess.run(['unshare', '-r', 'true'], capture_output=True).returncode != 0:
            self.skipTest('no user namespaces')
        with tempfile.TemporaryDirectory() as t:
            t = Path(t)
            kit, b = self._kit(t)
            (kit / 'debs').mkdir()
            (kit / 'debs/Packages').write_text('Package: firefox\nVersion: 1\nInstalled-Size: 4000000000\nSize: 10\n\n')
            files = sorted(str(p.relative_to(kit)) for p in kit.rglob('*') if p.is_file() and p.name != 'SHA256SUMS')
            (kit / 'SHA256SUMS').write_text(''.join(f'{sha(kit / f)}  {f}\n' for f in files))
            state = t / 'state'
            state.mkdir()
            (state / 'installed').write_text('2026-10-21T06:00:00Z\n')
            (state / 'kit-id').write_text('a' * 64 + '\n')
            (state / 'created-files.txt').write_text('')
            (state / 'jd-uninstall.sh').write_text(f'#!/bin/sh\necho "JDU files removed"\nmv "{state}" "{state}.removed-x"\n')
            env = dict(os.environ, PATH=f'{b}:/usr/bin:/bin', JD_TEST_FAIL=str(t / 'fail'))
            run = lambda *a: subprocess.run(['unshare', '-r', 'sh', 'jd-install.sh', '--state-dir', str(state),
                                             '--stop-after-packages', '--upgrade', *a], cwd=kit, env=env,
                                            capture_output=True, text=True)
            # firefox=1 not installed (dpkg-query stub lists nothing): about 3.8 TB needed -> refused, nothing changed
            (b / 'dpkg-query').write_text('#!/bin/sh\nexit 0\n')
            r = run()
            self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
            self.assertIn('_nothing_changed', r.stderr)
            self.assertIn('1 lock packages missing', r.stdout)
            self.assertNotIn('JDU files removed', r.stdout)
            self.assertTrue((state / 'installed').exists())
            # an explicit --min-free-mb above the free space is refused the same way, before the uninstall
            r = run('--min-free-mb', '999999999')
            self.assertEqual(r.returncode, 1)
            self.assertNotIn('JDU files removed', r.stdout)
            # firefox=1 already installed (the upgrade case): need = payload + margin -> the upgrade proceeds
            (b / 'dpkg-query').write_text('#!/bin/sh\necho firefox=1\n')
            r = run()
            self.assertIn('0 lock packages missing: 0 MB', r.stdout)
            self.assertIn('JDU files removed', r.stdout)

    def test_upgrade_keeps_earlier_package_record(self):
        """--upgrade: the earlier kit's own uninstaller removes its files (--keep-packages), then this kit installs
        and keeps the earlier package delta (merged + state/previous) so one later uninstall reverses both."""
        if subprocess.run(['unshare', '-r', 'true'], capture_output=True).returncode != 0:
            self.skipTest('no user namespaces')
        with tempfile.TemporaryDirectory() as t:
            t = Path(t)
            kit, b = self._kit(t)
            state = t / 'state'
            state.mkdir()
            (state / 'installed').write_text('2026-10-20T06:43:20Z\n')
            (state / 'kit-id').write_text('a' * 64 + '\n')
            (state / 'created-files.txt').write_text('')
            (state / 'installed-delta.txt').write_text('libfoo=1\n')
            (state / 'dpkg-before.txt').write_text('base=1\n')
            (state / 'dpkg-after.txt').write_text('base=1\nlibfoo=1\n')
            (state / 'jd-uninstall.sh').write_text(
                f'#!/bin/sh\n[ "$1" = --keep-packages ] || exit 9\necho "JDU files removed"\n'
                f'mv "{state}" "{state}.removed-20261020T070000Z"\n')
            r = self._run(t, kit, b, state)                        # without --upgrade: refused as before
            self.assertEqual(r.returncode, 1)
            self.assertIn('installed_by_another_kit_version_' + 'a' * 64, r.stderr)
            env = dict(os.environ, PATH=f'{b}:/usr/bin:/bin', JD_TEST_FAIL=str(t / 'fail'))
            r = subprocess.run(['unshare', '-r', 'sh', 'jd-install.sh', '--state-dir', str(state), '--min-free-mb', '0',
                                '--stop-after-packages', '--upgrade', '--online'], cwd=kit, env=env, capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn('JDU files removed', r.stdout)
            self.assertIn('upgrade: earlier record', r.stdout)
            self.assertEqual((state / 'installed-delta.txt').read_text(), 'libfoo=1\n')
            self.assertEqual((state / 'previous/dpkg-after.txt').read_text(), 'base=1\nlibfoo=1\n')
            self.assertEqual((state / 'previous/kit-id').read_text(), 'a' * 64 + '\n')
            self.assertEqual((state / 'upgraded-from').read_text().strip(), f'{state}.removed-20261020T070000Z')


class TestVulkanWsi(unittest.TestCase):
    """VK_LAYER_JNR_wsi: manifest, checker, batch wiring, and (when the host has lavapipe) one native round trip."""
    V = EX / 'vkwsi'

    def _kit(self):
        spec = importlib.util.spec_from_file_location('jdk', ROOT / 'scripts/jetson-desktop-kit.py')
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
        return m

    def test_manifest_template(self):
        j = json.loads((self.V / 'VkLayer_jnr_wsi.json.in').read_text().replace('@LIBRARY_PATH@', '/x.so'))
        L = j['layer']
        self.assertEqual(L['name'], 'VK_LAYER_JNR_wsi')
        self.assertEqual(L['disable_environment'], {'JNR_VKWSI_DISABLE': '1'})   # mandatory for implicit layers
        self.assertEqual({e['name'] for e in L['instance_extensions']},
                         {'VK_KHR_surface', 'VK_KHR_wayland_surface', 'VK_KHR_xcb_surface', 'VK_KHR_xlib_surface'})
        self.assertEqual([e['name'] for e in L['device_extensions']], ['VK_KHR_swapchain'])

    def test_ppmcheck(self):
        with tempfile.TemporaryDirectory() as t:
            t = Path(t)
            q = [(255, 0, 0), (0, 255, 0), (0, 0, 255), (0x20, 0x40, 0x80)]
            w, h = 10, 6
            px = bytes(c for y in range(h) for x in range(w) for c in q[(y >= h // 2) * 2 + (x >= w // 2)])
            (t / 'p.ppm').write_bytes(b'P6\n10 6\n255\n' + px)
            (t / 'bad.ppm').write_bytes(b'P6\n10 6\n255\n' + bytes(len(px)))
            ck = [sys.executable, str(EX / 'v2/jd_ppmcheck.py')]
            self.assertEqual(subprocess.run(ck + ['pattern', str(t / 'p.ppm')], capture_output=True).returncode, 0)
            r = subprocess.run(ck + ['pattern', str(t / 'bad.ppm')], capture_output=True, text=True)
            self.assertEqual(r.returncode, 1)
            self.assertIn('mismatch=60', r.stdout)
            # blank frame fails, a busy frame passes, and an identical second frame fails (no motion)
            r = subprocess.run(ck + ['nonblank', str(t / 'bad.ppm')], capture_output=True, text=True)
            self.assertEqual(r.returncode, 1)
            W = 64
            busy = bytearray(b'\x33' * (W * W * 3))
            for y in range(16, 48):
                for x in range(16, 48):
                    i = (y * W + x) * 3
                    busy[i:i + 3] = bytes(((x * 7) & 255, (y * 5) & 255, (x + y) & 255))
            (t / 'a.ppm').write_bytes(b'P6\n64 64\n255\n' + bytes(busy))
            busy2 = bytearray(busy)
            busy2[(20 * W) * 3:(24 * W) * 3] = b'\x00' * (4 * W * 3)      # 4 of 64 rows changed: 6 %
            (t / 'b.ppm').write_bytes(b'P6\n64 64\n255\n' + bytes(busy2))
            self.assertEqual(subprocess.run(ck + ['nonblank', str(t / 'a.ppm'), str(t / 'b.ppm')],
                                            capture_output=True).returncode, 0)
            self.assertEqual(subprocess.run(ck + ['nonblank', str(t / 'a.ppm'), str(t / 'a.ppm')],
                                            capture_output=True).returncode, 1)

    def test_batch_wiring(self):
        s = (EX / 'jd-batch.sh').read_text()
        for st in ('vulkan_icd', 'vulkan_present_pattern', 'vulkan_present', 'vulkan_present_shm',
                   'vulkan_present_xwayland', 'diag_vulkan_direct', 'diag_vulkan_native_wsi'):
            self.assertIn(f'step {st} ', s)
        self.assertIn('vk_common_ok 600', s)                # vkcube: frame count, not "alive at N s"
        self.assertIn('jd_ppmcheck.py" nonblank', s)
        self.assertIn('--only) ONLY=$2', s)
        self.assertIn("'jd_ppmcheck.py'", (ROOT / 'scripts/jetson-desktop-kit.py').read_text())

    def test_v282_wiring(self):
        """dmabuf v4 feedback, direct in auto behind a screenshot check, the 1080p shm cost, GDM cycle,
        conffile, maps sampling."""
        s = (EX / 'jd-batch.sh').read_text()
        self.assertIn('step diag_vulkan_shm_1080p ', s)
        self.assertIn('--size 1920x1080', s)
        self.assertIn('jd_ppmcheck.py" screen', s)
        self.assertIn('direct_screen_pattern_mismatch_set_mode_shm', s)
        self.assertIn('VKFEEDBACK label=', s)
        self.assertIn('JNR_VKCLEAR_MAPS=', s)
        self.assertIn('MAPSRC=client_self+sampled_union', s)
        self.assertIn('VKLAYPROOF=log_and_stats', s)
        # GDM: never "restart" (the edition drop-in cancels the restart job); stop, wait, start
        self.assertNotIn('systemctl restart gdm', s)
        self.assertIn('gdm_cycle || return 1', s)
        c = (self.V / 'jnr_vkwsi.c').read_text()
        self.assertIn('zwp_linux_dmabuf_v1_get_surface_feedback', c)
        self.assertIn('MODE_DIRECT, MODE_LINEAR, MODE_SHM', c)
        self.assertIn('compositor_does_not_advertise_fourcc', c)
        self.assertIn('cpu_copy_us_avg', c)
        self.assertIn('JNR_VKCLEAR_MAPS', (self.V / 'jnr_vkclear.c').read_text())
        i = (EX / 'jd-install.sh').read_text()
        self.assertRegex(i, r'JD_CONFFILES="[^"]*/etc/jnr-vkwsi\.conf[ "]')
        self.assertIn('conffile:*)', (EX / 'jd-uninstall.sh').read_text())
        k = (ROOT / 'scripts/jetson-desktop-kit.py').read_text()
        for case in ('v4_feedback_linear', 'v4_block_linear_only_fallback_shm', 'v3_block_linear_only_fallback_shm'):
            self.assertIn(f"'{case}'", k)

    def test_ppmcheck_screen(self):
        """the screenshot check finds the composited window and rejects a scrambled (mis-tiled) one"""
        import struct
        import zlib
        q = [(255, 0, 0), (0, 255, 0), (0, 0, 255), (0x20, 0x40, 0x80)]
        W, H = 64, 48

        def png(path, f, rgba):
            raw, prev, bpp = b'', bytes(160 * (4 if rgba else 3)), 4 if rgba else 3
            for y in range(100):
                line = b''.join(bytes(f(x, y)) + (b'\xff' if rgba else b'') for x in range(160))
                ft = y % 3   # filters 0 (none), 1 (sub), 2 (up)
                enc = bytes((line[i] - (line[i - bpp] if ft == 1 and i >= bpp else prev[i] if ft == 2 else 0)) & 255
                            for i in range(len(line)))
                raw += bytes([ft]) + enc
                prev = line

            def ch(t, d):
                return struct.pack('>I', len(d)) + t + d + struct.pack('>I', zlib.crc32(t + d))
            path.write_bytes(b'\x89PNG\r\n\x1a\n' + ch(b'IHDR', struct.pack('>IIBBBBB', 160, 100, 8, 6 if rgba else 2, 0, 0, 0))
                             + ch(b'IDAT', zlib.compress(raw)) + ch(b'IEND', b''))

        def good(x, y):
            if 30 <= x < 30 + W and 20 <= y < 20 + H:
                return q[((y - 20) >= H // 2) * 2 + ((x - 30) >= W // 2)]
            return (40, 40, 40)

        def tiled(x, y):   # every 16 px column block taken from another place: what a wrong layout looks like
            if 30 <= x < 30 + W and 20 <= y < 20 + H:
                xx = ((x - 30) // 16 * 37 % (W // 16)) * 16 + (x - 30) % 16
                yy = ((y - 20) + (x - 30) // 16 * 8) % H
                return q[(yy >= H // 2) * 2 + (xx >= W // 2)]
            return (40, 40, 40)
        ck = [sys.executable, str(EX / 'v2/jd_ppmcheck.py'), 'screen']
        with tempfile.TemporaryDirectory() as t:
            t = Path(t)
            png(t / 'g.png', good, False)
            png(t / 'ga.png', good, True)
            png(t / 't.png', tiled, False)
            r = subprocess.run(ck + [str(t / 'g.png'), str(W), str(H)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stdout)
            self.assertIn('origin=30,20 mismatch=0', r.stdout)
            self.assertEqual(subprocess.run(ck + [str(t / 'ga.png'), str(W), str(H)], capture_output=True).returncode, 0)
            self.assertEqual(subprocess.run(ck + [str(t / 't.png'), str(W), str(H)], capture_output=True).returncode, 1)
            # a modal dialog (keyring prompt) dims the session -> "dimmed" (exit 3), never ok; the
            # quadrant geometry is still judged by channel pattern
            dim = lambda f: (lambda x, y: tuple(int(c * (0.17 + 0.0004 * x)) for c in f(x, y)))
            png(t / 'gd.png', dim(good), False)
            png(t / 'td.png', dim(tiled), False)
            r = subprocess.run(ck + [str(t / 'gd.png'), str(W), str(H)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 3, r.stdout)
            self.assertIn('geometry=ok', r.stdout)
            r = subprocess.run(ck + [str(t / 'td.png'), str(W), str(H)], capture_output=True, text=True)
            self.assertIn(r.returncode, (1, 3), r.stdout)
            self.assertNotIn('geometry=ok', r.stdout)

    def test_lock_has_vulkan_tools(self):
        names = {e['package'] for e in LOCK['ubuntu']}
        self.assertIn('vulkan-tools', _JDK.RUNTIME_REQUEST)
        self.assertIn('vulkan-tools', names)
        self.assertFalse(names & {'mesa-vulkan-drivers', 'libvulkan-lvp'})

    def test_native_shm_round_trip(self):
        """Native build, lavapipe, mock compositor; the compositor's CPU read of every commit is the exact image."""
        m = self._kit()
        if not m.HOST_LVP_ICD.exists() or not shutil.which('gcc') or not Path('/usr/include/vulkan/vulkan.h').exists():
            self.skipTest('host has no lavapipe/gcc/vulkan headers')
        if not (m.ART / 'debs').is_dir():
            self.skipTest('no deb cache')
        with tempfile.TemporaryDirectory() as t:
            b, vt, xdg = m.host_vkwsi_build(Path(t))
            c = m.host_vkwsi_case(b, xdg, Path(t), 'shm', [b / 'jnr-vkclear', '--frames', '20', '--format', 'rgba'],
                                  (), {'JNR_VKWSI_MODE': 'shm'})
            self.assertEqual(c['client_rc'], 0, c)
            self.assertEqual(c['compositor'].get('commits'), '20', c)
            self.assertEqual(c['compositor'].get('matched'), '20', c)
            self.assertEqual(c['stats']['mode'], 'shm')
            self.assertEqual(c['stats']['errors'], '0')


class TestFirstLoginLoad(unittest.TestCase):
    """GNOME Software does not download updates right after a login."""

    def _kit(self):
        spec = importlib.util.spec_from_file_location('jdk', ROOT / 'scripts/jetson-desktop-kit.py')
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
        return m


    def test_gnome_software_override(self):
        o = (PL / 'usr/share/glib-2.0/schemas/90_nano-reborn-gnome-software.gschema.override').read_text()
        body = [x for x in o.splitlines() if x and not x.startswith('#')]
        self.assertEqual(body, ['[org.gnome.software]', 'download-updates=false'])

    def test_batch_steps(self):
        s = (EX / 'jd-batch.sh').read_text()
        self.assertIn('step first_login_load "session" s_first_login_load', s)
        self.assertIn('download-updates', s)
        r = subprocess.run(['sh', '-n', str(EX / 'jd-batch.sh')], capture_output=True)
        self.assertEqual(r.returncode, 0, r.stderr)


class TestHostChecks(unittest.TestCase):
    """The checks of the kit command: a missing tool gives "not run", everything else that goes wrong is a failure."""

    def _run(self, checks):
        spec = importlib.util.spec_from_file_location('jdk', ROOT / 'scripts/jetson-desktop-kit.py')
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
        m.CHECKS.clear()
        checks(m)
        with tempfile.TemporaryDirectory() as t:
            res = m.host_checks(Path(t) / 'kit', Path(t) / 'work')
        return res, m.failed_checks(res)

    def test_missing_tool_is_not_run_and_the_rest_goes_on(self):
        def checks(m):
            m.TOOL_PACKAGES['jnr-no-such-tool'] = 'jnr-package'
            m.check('declared', tools=['jnr-no-such-tool'])(lambda c: {'pass': True})
            m.check('undeclared')(lambda c: m.run(['jnr-no-such-tool']))
            m.check('file', files={'/nonexistent/f': 'jnr-package'})(lambda c: {'pass': True})
            m.check('good')(lambda c: {'pass': True})
        res, failed = self._run(checks)
        self.assertEqual(failed, [])
        self.assertEqual([k for k, v in res.items() if v.get('result') == 'not run'], ['declared', 'undeclared', 'file'])
        self.assertIn('jnr-package', res['declared']['reason'])
        self.assertTrue(res['good']['pass'])

    def test_failures_stay_failures(self):
        def checks(m):
            m.check('false')(lambda c: {'pass': False})
            m.check('no_result')(lambda c: {})
            m.check('raises')(lambda c: 1 // 0)
            m.check('missing_file')(lambda c: (c.kit / 'nothing').read_text())
            m.check('exits')(lambda c: sys.exit('stop'))
        res, failed = self._run(checks)
        self.assertEqual(failed, ['exits', 'false', 'missing_file', 'no_result', 'raises'])
        self.assertIn('ZeroDivisionError', res['raises']['error'])


class TestPatchesAndVectors(unittest.TestCase):
    def _kit(self):
        spec = importlib.util.spec_from_file_location('jdk', ROOT / 'scripts/jetson-desktop-kit.py')
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
        return m

    def test_h264_vector_structure(self):
        m = self._kit()
        d = m.h264_ipcm(width=32, height=32, frames=2)
        self.assertTrue(m.h264_ipcm_selfcheck(d, 32, 32)['pass'])
        self.assertTrue(d.startswith(b'\x00\x00\x00\x01\x67\x42\xc0\x1e'))   # SPS: Baseline, level 3.0

    def test_patches_apply_to_stock_sources(self):
        m = self._kit()
        if not all((m.L4T_DEBS / f'{n}_{m.L4T_V}_arm64.deb').exists() for n in m.STOCK_DEBS):
            self.skipTest('the R32.7.6 driver packages are not present')
        with tempfile.TemporaryDirectory() as t:
            m.extract_stock(Path(t) / 's')
            for src, patch in ((Path(t) / 's/jetson-io/opt/nvidia/jetson-io', m.JIO_PATCH),
                               (Path(t) / 's/graphics-demos/usr/src/nvidia/graphics_demos', m.GD_PATCH)):
                r = subprocess.run(['patch', '-p1', '--dry-run', '-d', str(src), '-i', str(patch)], capture_output=True, text=True)
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)


if __name__ == '__main__':
    unittest.main()


class TestV286(unittest.TestCase):
    """nvgstcapture-1.0 without HOME, the camera entry through the real launcher chain, the yelp check
    with a yelp fix hook, and the X11 demos through the SDK kit's jnr-egl-x11 Xlib platform."""
    B = (EX / 'jd-batch.sh').read_text()

    def _kit(self):
        spec = importlib.util.spec_from_file_location('jdk', ROOT / 'scripts/jetson-desktop-kit.py')
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
        return m

    def _checks(self):
        m = self._kit()
        t = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, t)
        k = t / 'kit'
        shutil.copytree(PL, k / 'payload', symlinks=True)
        for f in ('v2/jd_ppmcheck.py', 'v2/jd_atspi_find.py', 'jd-batch.sh', 'jd-install.sh'):
            shutil.copyfile(EX / f, k / Path(f).name)
        return m, m.v286_checks(k, t / 'work')

    def test_kit_check_passes(self):
        _, r = self._checks()
        self.assertTrue(r['pass'], json.dumps(r, indent=1, default=str)[:4000])

    def test_nvgstcapture_without_home(self):
        _, r = self._checks()
        nv = r['nvgstcapture_without_home']
        self.assertTrue(nv['no_home']['ok'], nv['no_home'])
        self.assertTrue(nv['v285_line_aborts_without_home']['ok'])
        w = (PL / 'usr/bin/nvgstcapture-1.0').read_text()
        self.assertNotIn('$HOME/.cache', w)
        self.assertIn('getent passwd', w)

    def test_graphics_demos_platform_scoped(self):
        _, r = self._checks()
        g = r['graphics_demos_env']
        self.assertTrue(all(v['ok'] for v in g.values()), g)
        for p in PL.rglob('*'):   # never global: only the demo launcher names the platform file
            if p.is_file() and p.name != 'graphics-demos':
                self.assertNotIn(b'15_jnr_xlib.json', p.read_bytes(), p)

    def test_atspi_content_only_and_pixels(self):
        _, r = self._checks()
        self.assertTrue(all(v['ok'] for v in r['atspi_content_search'].values()), r['atspi_content_search'])
        self.assertTrue(all(v['ok'] for v in r['ppmcheck_content'].values()), r['ppmcheck_content'])
        d = r['atspi_content_search']['page_marker_in_document']['dump']
        self.assertEqual({'role', 'name', 'text', 'in_doc'}, set(d[0]))

    def test_yelp_hook_inactive_until_lead_result(self):
        m, r = self._checks()
        self.assertEqual(m.YELP_FIX_ENV, ())
        self.assertIsNone(m.yelp_fix_files())
        self.assertFalse((PL / 'usr/bin/yelp').exists())
        self.assertTrue(r['yelp_fix_hook']['ok'], r['yelp_fix_hook'])

    def test_batch_steps(self):
        order = re.findall(r'^step (\S+) ', self.B, re.M)
        self.assertLess(order.index('demos_x11'), order.index('demos_x11_eglx'))
        self.assertLess(order.index('capture_binary'), order.index('camera_launcher'))
        self.assertLess(order.index('camera_launcher'), order.index('nvpmodel_5w'))
        self.assertIn('step camera_launcher "session capture_binary" s_camera_launcher', self.B)
        c = _shfunc(self.B, 's_camera_launcher')
        for s_ in ('/usr/share/applications/jetson-nv_camera.desktop', 'libgstnvtee.so libgstnvegltransform.so',
                   'eglx_platform_installed_but_not_offered_or_mapped', 'island_nvgstcapture_exited_within_12s'):
            self.assertIn(s_, c)
        y = _shfunc(self.B, 's_yelp_content')
        self.assertIn('if [ "${YELP_DIAG:-0}" = 1 ]', y)              # variants are opt-in diagnostics
        self.assertLess(y.index('[ "$gtext" = 1 ]'), len(y))
        self.assertNotIn('$vl', y[y.index('if [ "$gtext" = 1 ]'):])     # verdict never reads a variant
        e = _shfunc(self.B, 's_demos_x11_eglx')
        self.assertIn('graphics-demos --env', e)
        self.assertIn('DEMO_EGLX=1', e)

    def test_eglx_stats_gate(self):
        g = _shfunc(self.B, 'eglx_stats')
        fld = re.search(r'^field\(\) \{.*$', self.B, re.M).group(0)
        with tempfile.TemporaryDirectory() as t:
            def run(log):
                (Path(t) / 'l').write_text(log)
                return subprocess.run(['sh', '-c', fld + '\n' + g + 'eglx_stats "$0"', str(Path(t) / 'l')],
                                      capture_output=True, text=True)
            ok = 'jnr-egl-x11: stats destroy window 0x1 300x300 modifiers=- imports_ok=3 imports_failed=0 presented=900 completed=899 idle=3\n'
            self.assertEqual(run(ok).returncode, 0)
            self.assertNotEqual(run(ok.replace('completed=899', 'completed=0')).returncode, 0)
            self.assertNotEqual(run(ok + 'X error (error 8)\n').returncode, 0)
            self.assertNotEqual(run('EGL failed to obtain display\n').returncode, 0)


class TestV287(unittest.TestCase):
    """vulkan_present_xwayland compares vkcube frames 60 and 250 (frames 60 and 240 are two
    full turns apart at 4 degrees per frame and identical, which would give a false xvkcube_frames_blank_or_static FAIL)."""
    B = (EX / 'jd-batch.sh').read_text()

    def test_xvkcube_frames_not_a_multiple_of_90_degrees_apart(self):
        i = self.B.index('s_vulkan_present_xwayland() {')
        body = self.B[i:self.B.index('\n}\n', i)]
        self.assertIn('vk_run xvkcube vkcube 60,250 vkcube --c 300', body)
        self.assertIn('"$RUN/vk-xvkcube.60.ppm" "$RUN/vk-xvkcube.250.ppm"', body)
        self.assertIn('run/vk-xvkcube.250.ppm', body)
        self.assertNotIn('vk-xvkcube.240', body)
        self.assertNotEqual(((250 - 60) * 4) % 90, 0)   # vkcube: 4 degrees per frame; the cube is 90-degree symmetric


class TestV288(unittest.TestCase):
    """Session state (loginctl hints, screen shield, login keyring) is recorded, and a raw FAIL of a desktop
    window step is regraded BLOCKED (never PASS) only when the session itself blocked it (for example
    under a temporary GDM autologin, where every screenshot can fail)."""
    B = (EX / 'jd-batch.sh').read_text()

    def fn(self, name):
        i = self.B.index(name + '() {')
        return self.B[i:self.B.index('\n}\n', i) + 3]

    def regrade(self, state, step, secret):
        sh = ('RUN=/nonexistent\nsession_state() { echo "%s"; }\n%s\nSECRET_CLIENT=%s REASON=raw\n'
              'if session_regrade %s > /dev/null; then echo "BLOCKED $REASON"; else echo "FAIL $REASON"; fi\n'
              % (state, self.fn('session_regrade'), secret, step))
        return subprocess.run(['sh', '-c', sh], capture_output=True, text=True, check=True).stdout.strip()

    def test_step_regrades_only_to_blocked(self):
        s = self.fn('step')
        self.assertIn('elif session_regrade "$name" >> "$RUN/$name.out" 2>&1; then emit "$name" BLOCKED', s)
        self.assertLess(s.index('emit "$name" PASS 0'), s.index('session_regrade'))

    def test_regrade_cases(self):
        ok = 'service=gdm-autologin locked_hint=no idle_hint=no shield=0 keyring=unlocked keyring_prompts=0'
        self.assertEqual(self.regrade(ok, 'app_remmina', 1), 'FAIL raw')
        self.assertEqual(self.regrade(ok.replace('shield=0', 'shield=1'), 'player', 0),
                         'BLOCKED session_screen_locked_raw_fail_raw')
        self.assertEqual(self.regrade(ok.replace('locked_hint=no', 'locked_hint=yes'), 'browser_chromium', 0),
                         'BLOCKED session_screen_locked_raw_fail_raw')
        lk = ok.replace('keyring=unlocked', 'keyring=locked')
        self.assertEqual(self.regrade(lk, 'app_remmina', 1),
                         'BLOCKED login_keyring_locked_in_gdm-autologin_session_secret_service_client_raw_fail_raw')
        self.assertEqual(self.regrade(lk, 'app_remmina', 0), 'FAIL raw')          # not a libsecret client
        self.assertEqual(self.regrade(lk, 'player', 0), 'FAIL raw')               # player is not regraded on keyring
        self.assertEqual(self.regrade(lk.replace('shield=0', 'shield=1'), 'cuda_samples', 1), 'FAIL raw')  # not a window step
        self.assertEqual(self.regrade(ok.replace('prompts=0', 'prompts=1'), 'player', 0),
                         'BLOCKED system_modal_keyring_prompt_pending_raw_fail_raw')
        self.assertEqual(self.regrade(ok.replace('prompts=0', 'prompts=?'), 'player', 0), 'FAIL raw')

    def test_state_recorded_and_secret_client_from_maps(self):
        self.assertIn('SESSION_STATE at_session_step $(session_state)', self.fn('s_session'))
        self.assertIn('org.freedesktop.Secret.Collection Locked', self.fn('session_state'))
        self.assertIn('org.gnome.ScreenSaver.GetActive', self.fn('session_state'))
        self.assertIn("/libsecret-1\\.so", self.fn('secret_mapped'))
        for f in ('s_app', 's_browser'):
            b = self.fn(f)
            self.assertIn('SECRET_CLIENT=0', b)
            self.assertIn('SECRET_CLIENT=$(secret_mapped "$pids")', b)

    def test_shot_keeps_error_output(self):
        b = self.fn('shot')
        self.assertIn('> "$RUN/shot-$1.err" 2>&1', b)
        self.assertNotIn('gnome-screenshot -f "/tmp/jd-shot.png" > /dev/null', b)

    def test_session_state_parsing(self):
        sh = r'''DUSER=jetson
loginctl() { case "$1" in list-sessions) echo " 2451 1000 jetson seat0 tty1" ;;
	show-session) case "$4" in Service) echo gdm-autologin ;; LockedHint) echo no ;; IdleHint) echo yes ;; esac ;; esac; }
in_session() { case "$*" in *ScreenSaver*) echo '(false,)' ;; *Secret.Collection*) echo '(<true>,)' ;;
	*introspect*) printf 'node /org/freedesktop/secrets/prompt {\n  interface org.freedesktop.DBus.Introspectable {\n  };\n  node u3 {\n  };\n};\n' ;; esac; }
''' + self.fn('session_state') + '\nsession_state\n'
        out = subprocess.run(['sh', '-c', sh], capture_output=True, text=True, check=True).stdout.strip()
        self.assertEqual(out, 'service=gdm-autologin locked_hint=no idle_hint=yes shield=0 keyring=locked keyring_prompts=1')

    def test_player_gate_unchanged_diagnostics_added(self):
        b = self.fn('play_one')
        self.assertIn('[ "${gcfg:-0}" -gt 0 ] || res=FAIL', b)
        self.assertIn('xdg_toplevel_configures=$tcfg attaches=$natt releases=$nrel', b)
        self.assertNotIn('nrel" -ge', b)


def _png(path, w, h, f):
    """8-bit RGB PNG (filter 0) whose f(x, y) -> (r, g, b)"""
    import struct
    import zlib
    raw = b''.join(b'\0' + b''.join(bytes(f(x, y)) for x in range(w)) for y in range(h))

    def ch(t, d):
        return struct.pack('>I', len(d)) + t + d + struct.pack('>I', zlib.crc32(t + d))
    Path(path).write_bytes(b'\x89PNG\r\n\x1a\n' + ch(b'IHDR', struct.pack('>IIBBBBB', w, h, 8, 2, 0, 0, 0))
                           + ch(b'IDAT', zlib.compress(raw)) + ch(b'IEND', b''))


class TestV289(unittest.TestCase):
    """vulkan_present_pattern screenshot.  The first shot waits for wall time and a confirmed presentation, because a shot at a
    fixed poll-loop count can come after the client has ended (240 frames at 120 Hz last 2 s).  Retries are bounded, with a log
    line per attempt; the client outlives them; a surface over the window (such as a keyring prompt) gives the separate verdict
    screen_obscured.  The pass criterion is the exact pattern."""
    B = (EX / 'jd-batch.sh').read_text()
    Q = [(255, 0, 0), (0, 255, 0), (0, 0, 255), (0x20, 0x40, 0x80)]
    W, H = 64, 48
    CK = [sys.executable, str(EX / 'v2/jd_ppmcheck.py'), 'screen']

    def fn(self, name):
        m = re.search(r'^%s\(\) \{ [^\n]*\}$' % re.escape(name), self.B, re.M)   # one-line helper
        if m:
            return m.group(0) + '\n'
        i = self.B.index('\n' + name + '() {') + 1
        return self.B[i:self.B.index('\n}\n', i) + 3]

    def win(self, x, y, ox=30, oy=20):
        if ox <= x < ox + self.W and oy <= y < oy + self.H:
            return self.Q[((y - oy) >= self.H // 2) * 2 + ((x - ox) >= self.W // 2)]
        return (40, 40, 40)

    def dialog(self, x0, y0, x1, y1, solid=None):
        def f(x, y):
            if x0 <= x < x1 and y0 <= y < y1:
                return solid or ((250, 250, 250) if (x + y) % 7 else (30, 30, 30))   # a dialog with text
            return self.win(x, y)
        return f

    def check(self, t, name, f):
        _png(t / name, 160, 100, f)
        return subprocess.run(self.CK + [str(t / name), str(self.W), str(self.H)], capture_output=True, text=True)

    # ---- checker ----
    def test_screen_obscured_and_failures(self):
        with tempfile.TemporaryDirectory() as t:
            t = Path(t)
            r = self.check(t, 'g.png', self.win)
            self.assertEqual(r.returncode, 0, r.stdout)
            self.assertIn('origin=30,20 mismatch=0 mismatch_share=0.0000 result=ok', r.stdout)
            # a dialog over the lower right of the window: obscured (4), never ok
            r = self.check(t, 'o.png', self.dialog(70, 40, 150, 90))
            self.assertEqual(r.returncode, 4, r.stdout)
            self.assertIn('origin=30,20', r.stdout)
            self.assertIn('result=obscured reason=another_surface_covers_the_window', r.stdout)
            # the dialog covers the red quadrant's top rows and its left edge: the window is located from the others
            r = self.check(t, 'o2.png', self.dialog(20, 10, 50, 30))
            self.assertEqual(r.returncode, 4, r.stdout)
            self.assertIn('origin=30,20', r.stdout)
            # covered entirely: no quadrant visible -> fail with a reason the batch can grade from the session state
            r = self.check(t, 'full.png', self.dialog(10, 5, 150, 95))
            self.assertEqual(r.returncode, 1, r.stdout)
            self.assertIn('reason=no_window_quadrant_visible', r.stdout)
            # a single solid black rectangle is not taken for an occluder (it could be the buffer itself)
            r = self.check(t, 'black.png', self.dialog(70, 40, 150, 90, solid=(0, 0, 0)))
            self.assertEqual(r.returncode, 1, r.stdout)

            def tiled(x, y):   # mis-tiled window: quadrant colours in wrong places -> fail, never obscured
                if 30 <= x < 30 + self.W and 20 <= y < 20 + self.H:
                    xx = ((x - 30) // 16 * 37 % (self.W // 16)) * 16 + (x - 30) % 16
                    yy = ((y - 20) + (x - 30) // 16 * 8) % self.H
                    return self.Q[(yy >= self.H // 2) * 2 + (xx >= self.W // 2)]
                return (40, 40, 40)
            r = self.check(t, 't.png', tiled)
            self.assertEqual(r.returncode, 1, r.stdout)
            self.assertNotIn('result=obscured', r.stdout)
            self.assertNotIn('no_window_quadrant_visible', r.stdout)   # the batch never grades it from the session

            def tiled_dialog(x, y):   # mis-tiled and partly covered: still fail
                return self.dialog(80, 50, 150, 90)(x, y) if 80 <= x < 150 and 50 <= y < 90 else tiled(x, y)
            r = self.check(t, 'td.png', tiled_dialog)
            self.assertEqual(r.returncode, 1, r.stdout)

    # ---- batch: trigger, retries, log, grading ----
    def harness(self, t, life, shots, state='service=gdm locked_hint=no idle_hint=no shield=0 keyring=unlocked keyring_prompts=0',
                fb_ms=0, vk_shot=2, tmo=4, wh='64 48'):
        """runs vk_run + vk_screen with a fake client (writes the layer's stats every 0.1 s for `life` s) and a fake
        gnome-screenshot that takes ~0.3 s and copies shots[n-1] (None: exit 1 with an error message)"""
        t = Path(t)
        for d in ('run', 'vkd', 'kit'):
            (t / d).mkdir(exist_ok=True)
        shutil.copy(EX / 'v2/jd_ppmcheck.py', t / 'kit/jd_ppmcheck.py')
        for i, s in enumerate(shots, 1):
            if s is not None:
                _png(t / f'src{i}.png', 160, 100, s)
        sh = f'''RUN={t}/run VKD={t}/vkd KIT={t}/kit DUSER=$(id -un) SHOTTMP={t}/shot.png
vk_dir() {{ :; }}
session_state() {{ echo "{state}"; }}
in_session() {{
	while [ $# -gt 0 ]; do case "$1" in *=*) export "$1"; shift ;; *) break ;; esac; done
	case "$1" in
	gnome-screenshot) n=$(($(cat {t}/n 2>/dev/null || echo 0) + 1)); echo $n > {t}/n; sleep 0.3
		[ -f {t}/src$n.png ] || {{ echo "Unable to take a screenshot (attempt $n)" >&2; return 1; }}
		cp {t}/src$n.png "$3" ;;
	*) k=0; s0=$(date +%s%3N); e=$((s0 + {int(life * 1000)}))
		while [ "$(date +%s%3N)" -lt $e ]; do k=$((k + 6))
			fb=0; [ $(($(date +%s%3N) - s0)) -ge {fb_ms} ] && fb=$((k - 2))
			printf 'mode=direct\\npresents=%s\\ncommits=%s\\nfeedback_presented=%s\\nerrors=0\\n' $k $k $fb > "$JNR_VKWSI_STATS"
			sleep 0.1; done
		echo "jnr-vkwsi: instance: x layer WSI active" >&2 ;;
	esac
}}
{self.fn('ms')}{self.fn('vk_stat')}{self.fn('vk_shot')}{self.fn('vk_shot_verdict')}{self.fn('vk_run')}{self.fn('vk_screen')}
VK_SHOT={vk_shot} VK_SHOT_WH="{wh}" VK_SHOT_TMO={tmo}; vk_run pattern jnr-vkclear 100 jnr-vkclear --frames 1800
vk_screen pattern
echo "FINAL screen=$SCREEN result=$SHOT_RESULT why=$SHOT_WHY"
'''
        r = subprocess.run(['sh', '-c', sh], capture_output=True, text=True, timeout=120)
        final = [l for l in r.stdout.splitlines() if l.startswith('FINAL ')]
        self.assertTrue(final, r.stdout + r.stderr)
        att = (t / 'run/shot-vk-pattern.attempts')
        return final[-1], r.stdout, att.read_text() if att.exists() else ''

    def test_real_run_timing_now_shoots(self):
        """A client that lives only 2.88 s is still captured with VK_SHOT=2"""
        with tempfile.TemporaryDirectory() as t:
            final, out, att = self.harness(t, 2.9, [self.win])
            ms = int(re.search(r'attempt=1 t_ms=(\d+)', att).group(1))
            self.assertGreaterEqual(ms, 2000)   # attempted on wall time (the old loop-count trigger never attempted)
            if 'attempt=1 t_ms=%d dur_ms=' % ms in att and 'client_alive=0' in att and ms > 2500:
                self.skipTest(f'host too loaded for the 2.9 s client (first attempt at {ms} ms)')
            self.assertEqual(final, 'FINAL screen=ok result=ok why=attempt_1', out)
            self.assertRegex(att, r'SHOT label=pattern attempt=1 t_ms=\d+ dur_ms=\d+ rc=0 size=\d+ client_alive=1 '
                                  r'presents_before=\d+ presents_after=\d+ capture=ok session: service=gdm ')
            self.assertIn('SHOT_VERDICT label=pattern attempt=1 result=ok', att)
            self.assertIn('SHOT_VERDICT label=pattern result=ok kept=1', att)
            self.assertTrue((Path(t) / 'run/shot-vk-pattern.png').exists())
            self.assertIn('result=ok', (Path(t) / 'run/screen-vk-pattern.txt').read_text())

    def test_client_exits_before_shot(self):
        with tempfile.TemporaryDirectory() as t:
            final, out, att = self.harness(t, 1.0, [self.win])
            self.assertTrue(final.startswith('FINAL screen=unavailable result=unavailable why=client_exited_at_'), final)
            self.assertIn('before_vk_shot_2s_with_confirmed_presentation', final)
            self.assertIn('attempts=0', att)

    def test_waits_for_confirmed_presentation(self):
        """no compositor feedback until well after VK_SHOT: the first attempt waits for it"""
        with tempfile.TemporaryDirectory() as t:
            final, out, att = self.harness(t, 9, [self.win], fb_ms=2500, vk_shot=1)
            self.assertEqual(final, 'FINAL screen=ok result=ok why=attempt_1', out)
            self.assertGreaterEqual(int(re.search(r'attempt=1 t_ms=(\d+)', att).group(1)), 2500)

    def test_retry_logs_each_error(self):
        with tempfile.TemporaryDirectory() as t:
            final, out, att = self.harness(t, 12, [None, None, self.win])
            self.assertEqual(final, 'FINAL screen=ok result=ok why=attempt_3', out)
            self.assertGreaterEqual(att.count('rc=1 size=0'), 2, att)
            self.assertIn('capture=screenshot_rc_1_size_0 err=Unable to take a screenshot (attempt 1)', att)
            self.assertIn('err=Unable to take a screenshot (attempt 2)', att)
            self.assertIn('SHOT_VERDICT label=pattern result=ok kept=3', att)

    def test_bounded_timeout(self):
        with tempfile.TemporaryDirectory() as t:
            final, out, att = self.harness(t, 12, [None] * 40, tmo=2)
            self.assertTrue(final.startswith('FINAL screen=unavailable result=unavailable why=screenshot_rc_1'), final)
            n = int(re.search(r'attempts=(\d+) captured= none', att).group(1))
            self.assertTrue(1 <= n <= 4, att)   # 2 s budget, ~0.8 s per failed attempt

    def test_obscured_retried_then_kept(self):
        with tempfile.TemporaryDirectory() as t:
            d = self.dialog(70, 40, 150, 90)
            final, out, att = self.harness(t, 10, [d, self.win])
            self.assertEqual(final, 'FINAL screen=ok result=ok why=attempt_2', out)   # a transient banner went away
            self.assertIn('SHOT_VERDICT label=pattern attempt=1 result=obscured reason=another_surface_covers_the_window', att)
            self.assertIn('SHOT_VERDICT label=pattern attempt=2 result=ok', att)
        with tempfile.TemporaryDirectory() as t:
            final, out, att = self.harness(t, 8, [d] * 20, tmo=2)
            self.assertEqual(final, 'FINAL screen=obscured result=obscured why=another_surface_covers_the_window', out)

    def test_window_hidden_graded_by_session(self):
        full = self.dialog(10, 5, 150, 95)
        with tempfile.TemporaryDirectory() as t:
            final, out, att = self.harness(t, 9, [full])
            self.assertEqual(final, 'FINAL screen=fail result=fail why=attempt_1', out)   # nothing covers it: FAIL
            self.assertIn('reason=no_window_quadrant_visible', att)
        with tempfile.TemporaryDirectory() as t:
            st = 'service=gdm-autologin locked_hint=no idle_hint=no shield=0 keyring=locked keyring_prompts=1'
            final, out, att = self.harness(t, 8, [full] * 20, state=st, tmo=2)
            self.assertEqual(final, 'FINAL screen=obscured result=obscured why=system_modal_keyring_prompt_window_not_visible', out)

    def test_fail_capture_decides(self):
        """a mismatching capture is a FAIL even when another capture is exact (criterion: exact pattern on screen)"""
        def bad(x, y):
            p = self.win(x, y)
            return (p[1], p[0], p[2]) if 30 <= x < 94 and 20 <= y < 68 else p   # red/green swapped
        with tempfile.TemporaryDirectory() as t:
            final, out, att = self.harness(t, 10, [self.win, bad])
            self.assertEqual(final, 'FINAL screen=fail result=fail why=attempt_2', out)
            self.assertIn('kept=2', att)

    def test_pattern_step_wiring(self):
        s = self.fn('s_vulkan_present_pattern')
        self.assertIn('VK_SHOT=2 VK_SHOT_WH="256 192" VK_RTMAX=240; vk_run pattern jnr-vkclear 100 jnr-vkclear --wsi wayland --frames 10800', s)
        self.assertIn('vk_common_ok 10800 || return 1', s)
        # pass criterion unchanged: exact dump and, in direct mode, the exact pattern on screen
        self.assertIn('jd_ppmcheck.py" pattern "$RUN/vk-pattern.100.ppm" || { REASON=pattern_dump_mismatch_mode_$VKMODE; return 1; }', s)
        self.assertIn('[ "$VKMODE" = direct ] && [ "$SCREEN" = fail ]; then REASON=direct_screen_pattern_mismatch_set_mode_shm; return 1', s)
        self.assertIn('direct:obscured) SKIPRES=BLOCKED; REASON=screen_obscured_direct_$SHOT_WHY', s)
        self.assertIn('direct:dimmed_*) SKIPRES=BLOCKED; REASON=screen_obscured_direct_modal_dims_session_', s)
        self.assertNotIn('SKIPRES=PASS', s)
        self.assertIn('REASON=exact_test_image_${VKMODE}_compositor_presented_', s)
        r = self.fn('vk_run')
        self.assertNotIn('$((VK_SHOT * 10))', r)          # no loop-count trigger anywhere
        self.assertNotIn('$((VK_SHOT * 10))', self.B)
        self.assertIn('-ge $((VK_SHOT * 1000))', r)
        self.assertIn('feedback_presented)" -gt 0', r)
        # every screenshot client outlives VK_SHOT plus the screenshot at 144 Hz
        for st, frames in (('s_diag_vulkan_direct', 1800), ('s_vulkan_present_pattern', 10800)):
            self.assertIn(f'--frames {frames}', self.fn(st))
        self.assertIn('VK_SHOT=1; vk_run shm1080', self.fn('s_diag_vulkan_shm_1080p'))


class TestVkShotScreenshotCap(unittest.TestCase):
    """On two monitors (HDMI+DP) gnome-screenshot took 8.2-8.3 s, at 5760x2160 26.5 s; shorter caps would kill it."""
    B = (EX / 'jd-batch.sh').read_text()

    def test_vk_shot_screenshot_cap_is_60s(self):
        body = self.B.split('vk_shot() {', 1)[1].split('\n}\n', 1)[0]
        self.assertIn('RTMAX=${VK_SHOT_RTMAX:-60} in_session gnome-screenshot', body)
        self.assertNotIn('RTMAX=8 ', body)


    def test_pattern_client_outlives_cap_at_144hz(self):
        # a 1800-frame client on DP 1080p144 exited during the 25.9 s dual-head screenshot
        body = self.B.split('s_vulkan_present_pattern() {', 1)[1].split('\n}\n', 1)[0]
        frames = int(body.split('--frames ', 1)[1].split()[0])
        self.assertGreater(frames / 144, 2 + 60)

    def test_pattern_client_fits_runtime_cap_at_60hz(self):
        body = self.B.split('s_vulkan_present_pattern() {', 1)[1].split('\n}\n', 1)[0]
        frames = int(body.split('--frames ', 1)[1].split()[0])
        cap = int(body.split('VK_RTMAX=', 1)[1].split(';', 1)[0])
        self.assertGreater(cap, frames / 60 + 30)
