# SPDX-License-Identifier: MIT
"""Manual pages, README files, their links, and the documents that nano-reborn-sdk installs."""
import contextlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from importlib.machinery import SourceFileLoader
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'scripts/public_edition'), str(ROOT / 'tests')]
import fat16_readme                                                             # noqa: E402
import image_content                                                            # noqa: E402
import make_sdk_lock                                                            # noqa: E402
from test_public_edition_sdk_installer import sha, tar_bytes                    # noqa: E402

MAN = ROOT / 'docs/man'
PAYLOAD = ROOT / 'examples/jetson_desktop/payload'
README = PAYLOAD / 'usr/share/doc/nano-reborn/L4T-README'
TOOL = ROOT / 'examples/public_edition/sdk_installer/nano-reborn-sdk'
PARTS = json.loads((ROOT / 'manifests/image-parts.json').read_text())['parts']
# Opened on 2026-12-23. elinux.org answers a script with a check for robots: look at its two pages in a browser.
# Open a new address before you add it here.
LINKS = {
    'https://elinux.org/Jetson_Zoo', 'https://elinux.org/Jetson_Nano',
    'https://developer.nvidia.com/embedded/community/jetson-projects', 'https://developer.nvidia.com/embedded-computing',
    'https://forums.developer.nvidia.com/c/robotics-edge-computing/jetson-systems/70',
    'https://forums.developer.nvidia.com/c/robotics-edge-computing/jetson-systems/jetson-nano/76',
    'https://developer.nvidia.com/embedded/learn/get-started-jetson-nano-devkit',
    'https://developer.nvidia.com/embedded/dlc/Jetson_Nano_Developer_Kit_User_Guide',
    'https://developer.nvidia.com/embedded/downloads', 'https://developer.nvidia.com/embedded/linux-tegra-r3276',
    'https://developer.nvidia.com/embedded/jetson-linux-archive',
    'https://docs.nvidia.com/jetson/archives/l4t-archived/l4t-3276/index.html',
    'https://docs.nvidia.com/jetson/archives/r36.4.4/DeveloperGuide/index.html',
    'https://docs.nvidia.com/jetson/l4t-multimedia/index.html', 'https://docs.nvidia.com/vpi/1.2/index.html',
    'https://docs.nvidia.com/cuda/archive/10.2/', 'https://docs.nvidia.com/cuda/archive/11.8.0/',
    'https://docs.nvidia.com/cuda/archive/12.9.1/', 'https://docs.nvidia.com/deeplearning/cudnn/archives/index.html',
    'https://docs.nvidia.com/deeplearning/tensorrt/latest/index.html', 'https://github.com/NVIDIA/jetson-gpio',
    'https://github.com/dusty-nv/jetson-inference', 'https://www.jetson-ai-lab.com/', 'https://ffmpeg.org/documentation.html',
}


def page(name):
    return next(MAN.glob('man?/%s.?' % name)).read_text().replace('\\-', '-')


def options(text):
    return set(re.findall(r'(?<![\w-])--[a-z][\w-]*', text))


class ManPages(unittest.TestCase):
    PYTHON = {'nvpmodel': 'usr/sbin', 'jetson_clocks': 'usr/bin', 'tegrastats': 'usr/bin'}

    def test_every_program_of_the_project_has_a_page(self):
        have = {p.name.rsplit('.', 1)[0] for p in MAN.glob('man?/*')}
        want = {p.name for d in ('usr/bin', 'usr/sbin') for p in (PAYLOAD / d).iterdir()} - {'totem'}  # a wrapper of a package
        for part in PARTS:
            for f in part.get('files', []) + part.get('copy', []):
                if re.match(r'/usr/(local/)?s?bin/|/opt/nano-reborn/sdk-kit/bin/', f['to']):
                    want.add(f['to'].rsplit('/', 1)[1])
            want |= {p.rsplit('/', 1)[1] for p in part.get('links', {}) if re.match(r'/usr/(local/)?s?bin/', p)
                     and part['name'] not in ('llama', 'whisper')}
        want |= {p.name for p in (ROOT / 'examples/nano_reborn_sdk/tools').glob('jsdk-*')}
        want |= {'jnr-samples', 'jnr-r32-run', 'jnr-vkclear', 'jnr-camera-report', 'jnr-r36-gfx', 'verify-protected', 'usb-device-mode', 'nvpmodel.conf'}
        self.assertEqual(sorted(want - have), [])
        self.assertIn({'from': 'docs/man', 'to': '/usr/share/man', 'mode': '0644'}, [c for p in PARTS for c in p.get('copy', [])])

    def test_options_of_the_python_tools(self):
        for name, d in self.PYTHON.items():
            r = subprocess.run([sys.executable, str(PAYLOAD / d / name), '-h'], capture_output=True, text=True,
                               env=dict(os.environ, PYTHONDONTWRITEBYTECODE='1'))
            own = page(name).split('.SH SEE ALSO')[0]
            self.assertEqual(options(r.stdout) - options(own), set(), name)
            other = {'--now'} | (options(page('jetson_clocks')) if name == 'nvpmodel' else set())
            self.assertEqual(options(own) - options(r.stdout) - other, set(), name)

    def test_options_of_the_installer(self):
        s = TOOL.read_text()
        own = set(re.findall(r"add_argument\('(--\w+)'", s))
        text = page('nano-reborn-sdk')
        self.assertEqual(options(text) - {'--help'}, own)
        for c in ('status', 'install', 'verify', 'remove'):
            self.assertIn('.B %s\n' % c, text)

    def test_options_of_the_c_programs(self):
        s = (ROOT / 'examples/hwenc/jnr-hwenc.c').read_text()
        own = set(re.findall(r'!strcmp\(a, "(--[a-z-]+)"\)', s))
        self.assertEqual(options(page('jnr-hwenc').split('.SH EXAMPLES')[0]), own)
        s = (ROOT / 'examples/jetson_desktop/vkwsi/jnr_vkclear.c').read_text()
        self.assertEqual(options(page('jnr-vkclear')), set(re.findall(r'!strcmp\(argv\[i\], "(--[a-z]+)"\)', s)))

    def test_options_of_the_other_programs(self):
        s = image_content.USB_DM_SCRIPT.decode()
        self.assertTrue(options(page('usb-device-mode')) - {'--now'} <= options(s))
        for name, f in (('jnr-camera-report', 'examples/argwd/src/jnr-camera-report'),
                        ('jsdk-cdi-gen', 'examples/nano_reborn_sdk/container/jsdk-cdi-gen.py'),
                        ('jsdk-vpi1-run', 'examples/nano_reborn_sdk/tools/jsdk-vpi1-run'),
                        ('jnr-r36-gfx', 'examples/nvidia_gfx_r36_bundle/jnr-r36-gfx')):
            self.assertEqual(options(page(name)) - {'--now'} - options((ROOT / f).read_text()), set(), name)

    def test_exit_status_numbers_are_in_the_programs(self):
        for name, f in (('jnr-hwenc', 'examples/hwenc/jnr-hwenc.c'), ('jsdk-vpi1-run', 'examples/nano_reborn_sdk/tools/jsdk-vpi1-run'),
                        ('jsdk-egl-x11', 'examples/nano_reborn_sdk/tools/jsdk-egl-x11'),
                        ('nvgstcapture-1.0', 'examples/jetson_desktop/payload/usr/bin/nvgstcapture-1.0'),
                        ('jnr-r36-gfx', 'examples/nvidia_gfx_r36_bundle/jnr-r36-gfx')):
            s = (ROOT / f).read_text()
            for n in re.findall(r'^\.B (\d+)$', page(name).split('.SH EXIT STATUS')[1], re.M):
                self.assertRegex(s, r'(exit|return|66 bundle|65 refused|70 pipeline)[ (]*%s\b|\b%s\b' % (n, n), name)

    def test_references_exist(self):
        have = {(p.name.rsplit('.', 1)[0], p.suffix[1:]) for p in MAN.glob('man?/*')}
        ubuntu = {('nmcli', '1'), ('grdctl', '1'), ('man', '1'), ('gpioinfo', '1')}
        for p in MAN.glob('man?/*'):
            t = p.read_text().replace('\\-', '-')
            refs = set(re.findall(r'^\.BR ([\w.-]+) \((\d)\)', t, re.M)) | set(re.findall(r'^([\w.-]+)\((\d)\)\t', t, re.M))
            self.assertEqual(refs - have - ubuntu, set(), p.name)
            so = re.fullmatch(r'\.so (\S+)\n', t)
            if so:
                self.assertTrue((MAN / so[1]).is_file(), p.name)
            else:
                self.assertRegex(t, r'(?m)^\.TH [\w.-]+ %s ' % p.suffix[1:], p.name)
                self.assertRegex(t, r'(?m)^\.SH NAME\n.* - ', p.name)

    @unittest.skipUnless(shutil.which('groff'), 'needs groff')
    def test_pages_format_without_warnings(self):
        for p in MAN.glob('man?/*'):
            if p.read_text().startswith('.so'):
                continue
            r = subprocess.run(['groff', '-t', '-man', '-Tutf8', '-ww', '-rLL=200n', '-z', str(p)], capture_output=True, text=True)
            self.assertEqual((r.returncode, r.stderr), (0, ''), p.name)


class Texts(unittest.TestCase):
    def test_index_names_every_file(self):
        idx = (README / 'INDEX.txt').read_text()
        links = next(p for p in PARTS if p['name'] == 'documents')['links']
        names = {p.name for p in README.iterdir()} | {p.rsplit('/', 1)[1] for p in links}
        self.assertEqual(set(re.findall(r'^(README-[\w-]+\.txt)$', idx, re.M)) | {'INDEX.txt'}, names)

    def test_plain_ascii_and_width(self):
        for p in README.glob('*.txt'):
            t = p.read_text(encoding='ascii')
            for n, line in enumerate(t.splitlines(), 1):
                self.assertTrue(len(line) <= 80 or 'https://' in line, '%s:%d' % (p.name, n))

    def test_links_were_opened(self):
        found = {}
        files = list(README.glob('*.txt')) + list(MAN.glob('man?/*')) + list((PAYLOAD / 'usr/share').rglob('*.desktop'))
        for p in files:
            for u in re.findall(r'https?://[^\s"<>]+', p.read_text().replace('\\-', '-')):
                found.setdefault(u.rstrip('.,'), p.name)
        self.assertEqual({u: f for u, f in found.items() if u not in LINKS}, {})
        for name, u in (('nv_jetson_zoo', 'https://elinux.org/Jetson_Zoo'), ('nv_devzone', 'https://developer.nvidia.com/embedded-computing'),
                        ('nv_jetson_projects', 'https://developer.nvidia.com/embedded/community/jetson-projects'),
                        ('nv_forums', 'https://forums.developer.nvidia.com/c/robotics-edge-computing/jetson-systems/70')):
            self.assertIn('Exec=xdg-open %s\n' % u, (PAYLOAD / ('usr/share/jetson-desktop/Desktop/%s.desktop' % name)).read_text())

    def test_usb_text_fits_the_configuration(self):
        t = (README / 'README-usb-dev-mode.txt').read_text()
        net = image_content.USB_DM_NETWORKD['/etc/systemd/network/40-jnr-l4tbr0.network']
        net = net.decode() if isinstance(net, bytes) else net
        self.assertIn('Address=192.168.55.1/24', net)
        self.assertIn('PoolOffset=100', net)
        for w in ('192.168.55.1 ', '192.168.55.100', 'fe80::1', image_content.USB_DM_UNIT, '40-jnr-l4tbr0.network'):
            self.assertIn(w, t)

    def test_units_that_the_texts_mask_can_be_masked(self):
        """systemctl mask makes a link in /etc/systemd/system and refuses when the unit file itself is there."""
        texts = [p.read_text().replace('\\-', '-') for p in list(README.glob('*.txt')) + list(MAN.glob('man?/*'))]
        texts += [(ROOT / 'examples/argwd/src/README.camera').read_text(), image_content.usb_dm_readme('full', '0').decode()]
        units = {u for t in texts for u in re.findall(r'systemctl mask (?:--now )?([\w@.-]+)', t)}
        self.assertIn(image_content.USB_DM_UNIT, units)
        placed = {f['to'] for p in PARTS for f in p.get('files', [])}
        for u in units:
            self.assertNotIn('/etc/systemd/system/' + u, placed)
        self.assertIn('/usr/lib/systemd/system/' + image_content.USB_DM_UNIT, placed)

    def test_usb_drive_has_the_texts(self):
        for ed in ('full', 'modern'):
            fs = fat16_readme.Fat16(image_content.usb_dm_image(ed, '0123456789ab', 1791417600, ROOT / image_content.USB_DM_TEXT_DIR))
            first = fs.read(b'README  TXT').decode('ascii')
            for name, f in image_content.USB_DM_TEXTS:
                self.assertIn(name, first)
                base, ext = name.split('.')
                self.assertEqual(fs.read(base.ljust(8).encode() + ext.encode()),
                                 (README / f).read_text().replace('\n', '\r\n').encode())


class Documents(unittest.TestCase):
    """The installer with a FAT16 image, a whole archive, and components that are documents only."""

    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.t = Path(td.name)
        self.src, self.root = self.t / 'usb', self.t / 'root'
        self.src.mkdir()
        self.root.mkdir()
        lic = b'LICENCE\n'
        (self.src / 'LICENSE.txt').write_bytes(lic)
        self.text = bytes(range(256)) * 30                                      # several clusters
        img = image_content.fat16_image([('INDEX.TXT', b'index\r\n'), ('README_1.TXT', self.text)], 'L4T-README', 1, 1791417600)
        img = img.replace(b'README_1TXT', b'README~1TXT', 1)
        self.img = img

        def comp(name, archive, data, dest, **more):
            (self.src / archive).write_bytes(data)
            a = {'url': 'https://example.invalid/' + archive, 'size': len(data), 'sha256': sha(data), 'kind': 'tar.gz'}
            a.update(more.pop('entry', {}))
            return dict({'name': name, 'version': '1', 'licence': 'l', 'dest': dest, 'installed_bytes': 10,
                         'licence_member': {'archive_sha256': sha(data), 'member': 'LICENSE'}, 'archives': [a]}, **more)
        fat = {'image_sha256': sha(img), 'name': 'README~1.TXT'}
        self.lock = {'schema': 'nano-reborn-sdk-lock-v1', 'edition': 'test',
                     'licences': [{'id': 'l', 'title': 'L', 'pre': {'url': 'https://example.invalid/LICENSE.txt', 'size': len(lic),
                                                                    'sha256': sha(lic)}}],
                     'lib_dirs': [], 'components': [
                         comp('readme', 'init.tar.gz', tar_bytes({'opt/x.img': img, 'LICENSE': lic}), '/', documents=True,
                              entry={'place': [{'path': '/usr/share/doc/o/README-usb.txt', 'sha256': sha(self.text), 'size': len(self.text),
                                                  'mode': '0644', 'member': 'opt/x.img', 'fat16': fat}]}),
                         comp('manual', 'doc.tar.gz', tar_bytes({'doc/a.html': b'a', 'LICENSE': lic}), '/opt/nano-reborn/sdk/manual',
                              documents=True, optional=True),
                         comp('lib', 'lib.tar.gz', tar_bytes({'l/libx.so': b'x', 'LICENSE': lic}), '/',
                              entry={'place': [{'path': '/opt/nano-reborn/sdk/lib/libx.so', 'sha256': sha(b'x'), 'size': 1, 'mode': '0644'}]})]}

    def run_tool(self, *args, answer='y\n' * 9):
        (self.t / 'lock.json').write_text(json.dumps(self.lock))
        r = subprocess.run([sys.executable, str(TOOL), *args], input=answer, capture_output=True, text=True,
                           env=dict(os.environ, NANO_REBORN_SDK_LOCK=str(self.t / 'lock.json'), NANO_REBORN_SDK_ROOT=str(self.root),
                                    PYTHONDONTWRITEBYTECODE='1'))
        self.out = r.stdout + r.stderr
        return r.returncode

    def install(self, *names):
        return self.run_tool('install', '--from', str(self.src), *[x for n in names for x in ('--component', n)])

    def files(self):
        return sorted(str(p.relative_to(self.root)) for p in self.root.rglob('*') if p.is_file() and 'state.json' not in p.name)

    def test_documents_alone(self):
        self.assertEqual(self.install('readme'), 0, self.out)
        self.assertEqual(self.files(), ['usr/share/doc/o/README-usb.txt'])      # no marker, no loader configuration
        self.assertEqual((self.root / 'usr/share/doc/o/README-usb.txt').read_bytes(), self.text)
        self.assertEqual(self.install('readme'), 0, self.out)
        self.assertEqual(len(self.files()), 1)
        self.assertEqual(self.run_tool('verify'), 0, self.out)
        (self.root / 'usr/share/doc/o/README-usb.txt').write_bytes(b'changed')
        self.assertEqual(self.run_tool('verify'), 1, self.out)
        self.assertEqual(self.run_tool('remove'), 0, self.out)
        self.assertEqual(self.files(), [])

    def test_optional_only_by_name(self):
        self.assertEqual(self.install(), 0, self.out)
        self.assertFalse((self.root / 'opt/nano-reborn/sdk/manual').exists())
        self.assertTrue((self.root / 'etc/nano-reborn/sdk-installed').exists())
        self.assertEqual(self.run_tool('status'), 0)
        self.assertRegex(self.out, r'manual +1 +only with --component')
        self.assertEqual(self.install('manual'), 0, self.out)
        self.assertEqual((self.root / 'opt/nano-reborn/sdk/manual/doc/a.html').read_bytes(), b'a')
        self.assertEqual(self.run_tool('verify'), 0, self.out)
        self.assertIn('manual: the lock has no list of its files', self.out)
        self.assertEqual(self.run_tool('remove'), 0, self.out)
        self.assertEqual(self.files(), [])

    def test_unknown_name(self):
        self.assertEqual(self.install('nothing'), 2)
        self.assertIn('no part has the name nothing', self.out)
        self.assertEqual(self.files(), [])

    def test_no_answer_installs_nothing(self):
        self.assertEqual(self.run_tool('install', '--from', str(self.src), '--component', 'readme', answer=''), 0, self.out)
        self.assertEqual(self.files(), [])

    def test_wrong_file_in_the_image(self):
        self.lock['components'][0]['archives'][0]['place'][0]['sha256'] = sha(b'other')
        self.assertEqual(self.install('readme'), 2)
        self.assertIn('SHA-256 does not match', self.out)
        self.assertEqual(self.files(), [])

    def test_fat16_reader(self):
        m = types.ModuleType('nrsdk')
        with mock.patch.object(sys, 'dont_write_bytecode', True):
            SourceFileLoader('nrsdk', str(TOOL)).exec_module(m)
        p = self.t / 'i.img'
        p.write_bytes(self.img)
        self.assertEqual(m.fat16_file(p, 'README~1.TXT'), self.text)
        self.assertEqual(m.fat16_file(p, 'INDEX.TXT'), b'index\r\n')
        for data, name in ((self.img, 'NONE.TXT'), (self.img[:100], 'INDEX.TXT'), (b'', 'INDEX.TXT'), (bytes(1 << 16), 'INDEX.TXT'),
                           (self.img[:512] + bytes(64 * 512) + self.img[65 * 512:], 'README~1.TXT')):       # the last one: no cluster chain
            p.write_bytes(data)
            with self.assertRaises(m.Stop):
                m.fat16_file(p, name)


class Lock(unittest.TestCase):
    ROWS = {a['name']: a for a in json.loads(make_sdk_lock.ARCHIVES.read_text())['archives'] if a.get('documents')}

    def test_rows(self):
        self.assertEqual(sorted(self.ROWS), ['cuda-documentation-10.2', 'cuda-release-notes', 'jetson-linux-readme', 'tensorrt-documentation-8.2'])
        text, manual = (README / 'README-documents.txt').read_text() + (README / 'INDEX.txt').read_text(), page('nano-reborn-sdk')
        for n, a in self.ROWS.items():
            self.assertIn('--component %s\n' % n, text)
            self.assertIn(n, manual)
        self.assertIn(self.ROWS['jetson-linux-readme']['fat16_files']['to'], manual)
        licences = {l['id'] for l in json.loads(make_sdk_lock.LICENCES.read_text())['licences']}
        for a in self.ROWS.values():
            self.assertIn(a['licence'], licences)
            if 'unpack_to' in a:
                self.assertIn(a['unpack_to'], manual)
                self.assertIn(a['unpack_to'], text)

    def test_fat16_rule_and_whole_archive(self):
        a = self.ROWS['jetson-linux-readme']
        place = {a['sha256']: []}
        make_sdk_lock.fat16_files({a['sha256']: a}, {a['sha256']: {a['fat16_files']['image']: {'sha256': 'ab', 'size': 1, 'mode': '0644'}}}, place)
        self.assertEqual(len(place[a['sha256']]), 5)
        self.assertEqual(place[a['sha256']][1]['fat16'], {'image_sha256': 'ab', 'name': 'README~1.TXT'})
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
            make_sdk_lock.fat16_files({a['sha256']: a}, {a['sha256']: {}}, place)
        d = self.ROWS['cuda-documentation-10.2']
        c = make_sdk_lock.whole_archive(d, {'x/EULA.txt': {'sha256': 'cd', 'size': 5, 'mode': '0644'}})
        self.assertEqual((c['dest'], c['installed_bytes'], c['archives'][0]['kind']), (d['unpack_to'], 5, 'deb'))
        self.assertNotIn('place', c['archives'][0])
        with self.assertRaises(SystemExit):
            make_sdk_lock.whole_archive(dict(d, unpack_to='/usr/share/x'), {})


if __name__ == '__main__':
    unittest.main()
