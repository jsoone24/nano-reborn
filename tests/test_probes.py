import os
import contextlib,io,json,sys,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
sys.path.insert(0,str(Path(__file__).resolve().parent/'device'))
import lablib,labprobes,labremote,common
ROOT=Path(__file__).resolve().parents[1]
class ProbeTests(unittest.TestCase):
    def test_identity_prevents_host_gpu_access(self):
        with patch.object(common.platform,'machine',return_value='x86_64'):
            with self.assertRaises(common.Blocked):common.identity('fixture')
    def test_bundle_blocked_on_host(self):
        # Real generated shell in a scratch directory. It must stop before loading GPU libraries.
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/'smoke.sh';path.write_text(labprobes.payload(ROOT,'cuda','fixture'))
            r=lablib.run(['sh',str(path)])
            self.assertEqual(r['exit_code'],2)
            self.assertIn('Physical aarch64 Nano required',r['stdout'])
            self.assertFalse(labprobes.passed(r['stdout'],'cuda'))
    def test_probe_marker_not_sufficient(self):
        self.assertFalse(labprobes.passed('DEVICE_PROBE_PASS cuda','cuda'))
        report=dict(probe='cuda',status='PASS',evidence_class='REAL_NANO',measurement={'iterations':20})
        text=json.dumps(report)+'\nDEVICE_PROBE_PASS cuda\n'
        self.assertTrue(labprobes.passed(text,'cuda'))
        self.assertFalse(labprobes.passed(text+json.dumps(report),'cuda'))
        self.assertFalse(labprobes.passed(text.replace('REAL_NANO','MOCK'),'cuda'))
    def test_device_python_validation(self):
        for path in ('relative/python','/tmp/x;touch /tmp/bad','/tmp/../bin/python','/tmp/$(id)'):
            with self.assertRaises(ValueError):labprobes.payload(ROOT,'pytorch','fixture',path)
        with tempfile.TemporaryDirectory() as d:
            python=Path(d)/'python';python.symlink_to(sys.executable)
            script=Path(d)/'smoke.sh';script.write_text(labprobes.payload(ROOT,'pytorch','fixture',str(python)))
            r=lablib.run(['sh',str(script)])
            self.assertEqual(r['exit_code'],2)
            self.assertIn('Physical aarch64 Nano required',r['stdout'])
    def test_unsafe_timeout_rejected(self):
        for value in (True,0,-1,121,'15; id'):
            with self.assertRaises(ValueError):labremote.deploy_body('true',value)
    def test_reboot_and_rollback_never_connect(self):
        self.addCleanup(os.umask, os.umask(0o022))
        with tempfile.TemporaryDirectory() as d,patch.object(lablib,'ROOT',Path(d)):
            for action in ('reboot','rollback'):
                with patch.object(lablib,'config',side_effect=AssertionError('Must not read target or connect')),contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(lablib.main([action]),2)
    def test_device_probe_python36_syntax(self):
        import ast
        for path in (ROOT/'tests/device').glob('*.py'):ast.parse(path.read_text(),feature_version=(3,6))
