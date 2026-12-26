import contextlib
import io
import json
import shutil
import socket
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
import lablib as lab
import labremote
import base64

GOOD = 'ARCH=aarch64\nMODEL=NVIDIA Jetson Nano Developer Kit\nCOMPAT=nvidia,p3448-0000|nvidia,tegra210|\nSERIAL=123\n'

class LabTests(unittest.TestCase):
    def test_target(self):
        self.assertEqual(lab.verify(GOOD, '123')['SERIAL'], '123')
        for output in (GOOD.replace('tegra210', 'tegra234'), GOOD.replace('Nano', 'Orin Nano').replace('tegra210', 'tegra234'), GOOD.replace('aarch64', 'x86_64'), GOOD.replace('123', '999')):
            with self.assertRaises(lab.Blocked): lab.verify(output, '123')
    def test_timeout(self):
        self.assertEqual(lab.run([sys.executable, '-c', 'import time; time.sleep(5)'], timeout=.05)['exit_code'], 124)
    def test_failure(self):
        self.assertEqual(lab.run([sys.executable, '-c', 'raise SystemExit(7)'])['exit_code'], 7)
    def test_missing_executable(self):
        self.assertEqual(lab.run(['/nonexistent-lab-command'])['exit_code'], 127)
    def test_config_and_ssh(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'target.json'; kh = Path(d) / 'known_hosts'; kh.write_text('test-only fixture')
            c = dict(host='nano.example', user='tester', serial='123', port=22, known_hosts=str(kh))
            p.write_text(json.dumps(c)); loaded = lab.config(p)
            self.assertIn('StrictHostKeyChecking=yes', lab.ssh(loaded))
            for key, value in [('host', '-oProxyCommand=bad'), ('user', 'x;id'), ('port', True), ('serial', 'REPLACE')]:
                invalid = dict(c); invalid[key] = value; p.write_text(json.dumps(invalid))
                with self.assertRaises(lab.Blocked): lab.config(p)
    def test_lock(self):
        with tempfile.TemporaryDirectory() as d, patch.object(lab, 'ROOT', Path(d)):
            with lab.lock('same-physical-serial'):
                with self.assertRaises(lab.Blocked):
                    with lab.lock('same-physical-serial'): pass
            with lab.lock('same-physical-serial'): pass
    def test_private_control_socket(self):
        with tempfile.TemporaryDirectory() as d, socket.socket(socket.AF_UNIX) as sock:
            path = Path(d) / 'master'
            sock.bind(str(path)); path.chmod(0o600)
            self.assertEqual(lab.control_socket(path), str(path))
            c = dict(host='fixture', user='tester', serial='123', port=22,
                     known_hosts='/fixture', control_path=str(path))
            command = lab.ssh(c)
            self.assertIn(str(path), command)
            self.assertIn('StrictHostKeyChecking=yes', command)
            self.assertIn('BatchMode=yes', command)
            path.chmod(0o666)
            with self.assertRaises(lab.Blocked): lab.control_socket(path)
            path.chmod(0o600); Path(d).chmod(0o755)
            with self.assertRaises(lab.Blocked): lab.control_socket(path)
    def test_control_socket_rejects_regular_file_and_symlink(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'regular'; path.touch(mode=0o600)
            link = Path(d) / 'link'; link.symlink_to(path)
            for candidate in (path, link, Path(d)/'absent'):
                with self.assertRaises(lab.Blocked): lab.control_socket(candidate)
    def workflow(self, replies, action='test'):
        # lab.main sets umask 077 for its private reports; restore the caller's umask so later tests in the same
        # process do not inherit it (dpkg-deb refuses a DEBIAN directory of mode 0700)
        import os
        self.addCleanup(os.umask, os.umask(0o022))
        with tempfile.TemporaryDirectory() as d, patch.object(lab, 'ROOT', Path(d)):
            root = Path(d); (root/'examples').mkdir(); (root/'examples/smoke.sh').write_text('echo CPU_SMOKE_PASS sum=5050\n')
            commands = []
            def fake(cmd, **kw):
                if cmd[0] == 'git': return dict(stdout='fixture', stderr='', exit_code=0)
                commands.append((cmd, kw))
                rc, output = replies.pop(0)
                return dict(command=cmd, exit_code=rc, stdout=output, stderr='fixture')
            with patch.object(lab, 'config', return_value=dict(host='fixture', user='fixture', port=22, serial='123', known_hosts='/fixture')), patch.object(lab, 'run', side_effect=fake), contextlib.redirect_stdout(io.StringIO()):
                code = lab.main([action])
            report = json.loads(next((root/'artifacts').glob('*/result.json')).read_text())
            return code, commands, report
    def test_disconnect_prevents_deploy(self):
        code, commands, _ = self.workflow([(255, '')])
        self.assertEqual(code, 2); self.assertEqual(len(commands), 1)
    def test_wrong_target_prevents_deploy(self):
        code, commands, _ = self.workflow([(0, GOOD.replace('123', 'bad'))])
        self.assertEqual(code, 2); self.assertEqual(len(commands), 1)
    def test_mock_smoke(self):
        code, commands, _ = self.workflow([(0, GOOD), (0, 'REMOTE_DIR=/tmp/nano-reborn-lab.abcdefghij\nCPU_SMOKE_PASS sum=5050\nREMOTE_EXIT=0\n')])
        self.assertEqual(code, 0)
        self.assertIn('sha256sum -c', commands[1][1]['data'])
    def test_generated_shell_locally(self):
        # Runs the generated script on this computer, without the check of the board identity.
        _, commands, _ = self.workflow([(0, GOOD), (0, 'REMOTE_DIR=/tmp/nano-reborn-lab.abcdefghij\nCPU_SMOKE_PASS sum=5050\nREMOTE_EXIT=0\n')])
        body = labremote.deploy_body('echo CPU_SMOKE_PASS sum=5050\n')
        for tamper in (False, True):
            script = body.replace(base64.b64encode(b'echo CPU_SMOKE_PASS sum=5050\n').decode(), base64.b64encode(b'echo TAMPERED\n').decode()) if tamper else body
            result = lab.run(['sh', '-s'], data=script)
            directory = next(line.split('=', 1)[1] for line in result['stdout'].splitlines() if line.startswith('REMOTE_DIR='))
            try:
                self.assertEqual(result['exit_code'] == 0, not tamper)
                if not tamper:
                    self.assertIn('CPU_SMOKE_PASS sum=5050', (Path(directory)/'stdout.log').read_text())
                else:
                    self.assertFalse((Path(directory)/'stdout.log').exists())
            finally:
                self.assertTrue(directory.startswith('/tmp/nano-reborn-lab.'))
                shutil.rmtree(directory)
    def test_deploy_disconnect(self):
        code, _, _ = self.workflow([(0, GOOD), (255, '')])
        self.assertEqual(code, 1)
    def test_false_success(self):
        code, _, _ = self.workflow([(0, GOOD), (0, '')])
        self.assertEqual(code, 1)
    def test_workflow_restores_umask(self):
        import os
        before = os.umask(0o002)
        try:
            sub = LabTests('test_target')        # its own cleanup stack: the restore runs at doCleanups
            self.assertEqual(sub.workflow([(255, '')])[0], 2)
            self.assertEqual(os.umask(0o002), 0o077)   # lab.main's private umask while the workflow's test runs
            sub.doCleanups()
            self.assertEqual(os.umask(0o002), 0o002)
        finally:
            os.umask(before)

if __name__ == '__main__': unittest.main()
